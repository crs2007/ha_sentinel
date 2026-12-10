"""Storage-backed version stability tracker."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.helpers.storage import Store
from packaging.version import InvalidVersion, Version

from .const import STORAGE_KEY, STORAGE_VERSION
from .models import UpdateCandidate

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .github_client import GitHubClient


GITHUB_RETRY_INTERVAL = timedelta(hours=24)
STARVATION_MINIMUM_VERSION_AGE = timedelta(days=2)


def _natural_key(v: str) -> tuple:
    """Numeric-aware ordering for non-PEP440 tags ('v1.10' > 'v1.9')."""
    return tuple(
        (0, int(tok), "") if tok.isdigit() else (1, 0, tok)
        for tok in re.findall(r"\d+|[^\d.\-_+ ]+", v.lstrip("vV"))
    )


def _compare(a: str, b: str) -> int:
    try:
        va, vb = Version(a), Version(b)
        return (va > vb) - (va < vb)
    except InvalidVersion:
        ka, kb = _natural_key(a), _natural_key(b)
        return (ka > kb) - (ka < kb)


def _version_gt(a: str, b: str) -> bool:
    return _compare(a, b) > 0


def _version_lt(a: str, b: str) -> bool:
    return _compare(a, b) < 0


class VersionTracker:
    def __init__(self, hass: "HomeAssistant", github_client: "GitHubClient | None" = None) -> None:
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._tracked: dict[str, dict] = {}
        self._saved_snapshot: str | None = None
        self._github_client = github_client

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if data and "tracked" in data:
            self._tracked = data["tracked"]
        else:
            self._tracked = {}
        self._saved_snapshot = json.dumps(self._tracked, sort_keys=True)

    async def async_save(self) -> None:
        """Persist only when the tracked data changed since the last save."""
        snapshot = json.dumps(self._tracked, sort_keys=True)
        if snapshot == self._saved_snapshot:
            return
        await self._store.async_save({"tracked": self._tracked})
        self._saved_snapshot = snapshot

    def prune(self, succeeded_providers: set[str], seen: set[tuple[str, str]]) -> None:
        """Drop records no longer offered. Only for providers whose fetch succeeded."""
        for key in list(self._tracked):
            provider, _, slug = key.partition(":")
            if provider in succeeded_providers and (provider, slug) not in seen:
                del self._tracked[key]

    def _key(self, candidate: UpdateCandidate) -> str:
        return f"{candidate.provider}:{candidate.slug}"

    async def update(self, candidate: UpdateCandidate) -> None:
        """Update tracking record. Uses GitHub published_at if available, else first_seen."""
        key = self._key(candidate)
        record = self._tracked.get(key)

        # Marketplace keeps the update entity IDs from HACS migration, but
        # Sentinel's old HACS records were keyed by repository slug. Preserve
        # the stability window when that canonical repository slug still maps.
        if record is None and candidate.provider == "marketplace":
            legacy_key = f"hacs:{candidate.slug}"
            legacy_record = self._tracked.get(legacy_key)
            if (
                legacy_record
                and legacy_record.get("version") == candidate.new_version
            ):
                record = legacy_record
                self._tracked[key] = record
                self._tracked.pop(legacy_key, None)

        if record is None or _version_gt(candidate.new_version, record["version"]):
            resolved = await self._resolve_date(candidate)
            now = datetime.now(UTC).isoformat()
            # Keep the age of the outstanding update stream as the offered
            # version advances. Otherwise weekly releases can reset a seven
            # day delay forever. The current release still gets its own
            # first_seen age and must age at least two days before the
            # starvation escape hatch can make it eligible.
            streak_since = (
                record.get("streak_since", record.get("first_seen"))
                if record and record.get("current_version", candidate.current_version)
                == candidate.current_version
                else resolved["date"]
            )
            self._tracked[key] = {
                "version": candidate.new_version,
                "current_version": candidate.current_version,
                "first_seen": resolved["date"],
                "streak_since": streak_since,
                "date_source": resolved["source"],
                "github_checked_at": now,
            }
        elif _version_lt(candidate.new_version, record["version"]):
            # Rolled back: restart tracking immediately for the offered version.
            self._tracked.pop(key, None)
            resolved = await self._resolve_date(candidate)
            self._tracked[key] = {
                "version": candidate.new_version,
                "current_version": candidate.current_version,
                "first_seen": resolved["date"],
                "streak_since": resolved["date"],
                "date_source": resolved["source"],
                "github_checked_at": datetime.now(UTC).isoformat(),
            }
        else:
            if record.get("current_version") != candidate.current_version:
                # A completed update starts a fresh stability window for the
                # next installed-to-latest transition.
                record["current_version"] = candidate.current_version
                record["streak_since"] = datetime.now(UTC).isoformat()
            # Same version: retry GitHub only if we're still using first_seen
            if (
                record.get("date_source") != "github"
                and self._github_client
                and self._github_retry_due(record)
            ):
                record["github_checked_at"] = datetime.now(UTC).isoformat()
                resolved = await self._resolve_date(candidate)
                if resolved["source"] == "github":
                    record["first_seen"] = resolved["date"]
                    record["date_source"] = "github"

    @staticmethod
    def _github_retry_due(record: dict) -> bool:
        """Negative lookups are cached for 24h to protect the GitHub rate limit."""
        checked = record.get("github_checked_at")
        if not checked:
            return True
        return datetime.now(UTC) - datetime.fromisoformat(checked) >= GITHUB_RETRY_INTERVAL

    async def _resolve_date(self, candidate: UpdateCandidate) -> dict:
        """Return {"date": ISO str, "source": "github" | "first_seen"}."""
        if self._github_client and candidate.release_url:
            dt = await self._github_client.get_release_date(candidate.release_url)
            if dt is not None:
                return {"date": dt.isoformat(), "source": "github"}
        return {"date": datetime.now(UTC).isoformat(), "source": "first_seen"}

    def is_stable(self, candidate: UpdateCandidate, delay_days: int) -> bool:
        key = self._key(candidate)
        record = self._tracked.get(key)
        if record is None:
            return False
        first_seen = datetime.fromisoformat(record["first_seen"])
        now = datetime.now(UTC)
        if now - first_seen >= timedelta(days=delay_days):
            return True

        # If the update stream has remained outstanding for a full delay
        # window, allow a newer release after it has itself aged two days.
        streak_since = datetime.fromisoformat(
            record.get("streak_since", record["first_seen"])
        )
        return (
            now - streak_since >= timedelta(days=delay_days)
            and now - first_seen >= STARVATION_MINIMUM_VERSION_AGE
        )

    def delay_remaining_seconds(self, candidate: UpdateCandidate, delay_days: int) -> int:
        key = self._key(candidate)
        record = self._tracked.get(key)
        if record is None:
            return delay_days * 86400
        first_seen = datetime.fromisoformat(record["first_seen"])
        elapsed = datetime.now(UTC) - first_seen
        remaining = timedelta(days=delay_days) - elapsed
        return max(0, int(remaining.total_seconds()))

    def get_record(self, candidate: UpdateCandidate) -> dict | None:
        return self._tracked.get(self._key(candidate))
