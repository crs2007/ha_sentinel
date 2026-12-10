"""Orchestrates fetch → track → decide → install → notify pipeline."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from packaging.version import InvalidVersion, Version
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from . import backup, notifier, policy_engine
from .github_client import GitHubClient
from .models import Decision, SentinelConfig, UpdateCandidate
from .providers.addon import AddonProvider
from .providers.core import CoreProvider
from .providers.hacs import HacsProvider
from .providers.marketplace import MarketplaceProvider
from .version_tracker import VersionTracker

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)
TRACKER_UPDATE_CONCURRENCY = 4


def _version_reached(current: str, target: str) -> bool:
    """Return whether an installed version reached a pending target version."""
    try:
        return Version(current) >= Version(target)
    except InvalidVersion:
        return current == target


def is_restart_causing(candidate: UpdateCandidate) -> bool:
    return candidate.provider == "core" and candidate.slug in ("core", "os")


def install_order(candidate: UpdateCandidate) -> int:
    """Supervisor first, then add-ons and community updates, then Core and OS."""
    if candidate.provider == "core":
        return {"supervisor": 0, "core": 3, "os": 4}.get(candidate.slug, 0)
    return {"addon": 1, "hacs": 2, "marketplace": 2}.get(candidate.provider, 2)


class UpdateManager:
    def __init__(self, hass: "HomeAssistant", config: SentinelConfig) -> None:
        self.hass = hass
        self.config = config
        self._pending_store = Store(hass, 1, "ha_sentinel.pending_install")
        self._pending_install: dict | None = None
        self._cycle_status: list[str] = []
        self.tracker = VersionTracker(hass, GitHubClient(async_get_clientsession(hass)))
        self._lock = asyncio.Lock()
        self._candidate_cache: list[tuple[UpdateCandidate, object]] = []
        self._providers = [
            CoreProvider(hass),
            AddonProvider(hass),
            MarketplaceProvider(hass),
            HacsProvider(hass),
        ]

    async def async_init(self) -> None:
        await self.tracker.async_load()
        data = await self._pending_store.async_load()
        self._pending_install = data.get("pending_install") if data else None

    async def _save_pending_install(self) -> None:
        await self._pending_store.async_save({"pending_install": self._pending_install})

    async def _reconcile_pending_install(
        self,
        candidates: list[tuple[UpdateCandidate, object]],
        succeeded_providers: set[str],
    ) -> None:
        """Report the result of a Core or OS install that restarted Home Assistant."""
        pending = self._pending_install
        self._cycle_status = []
        if not pending or pending["provider"] not in succeeded_providers:
            return

        offered = next(
            (
                candidate
                for candidate, _ in candidates
                if candidate.provider == pending["provider"]
                and candidate.slug == pending["slug"]
            ),
            None,
        )
        installed = offered is None or _version_reached(
            offered.current_version, pending["new_version"]
        )
        label = f"{pending['name']} {pending['new_version']}"
        if installed:
            self._cycle_status.append(f"✔ Previous restart-causing install completed: {label}")
        else:
            self._cycle_status.append(f"✘ Previous restart-causing install did not complete: {label}")

        self._pending_install = None
        await self._save_pending_install()

    async def run_cycle(self, install: bool = True) -> list[tuple[UpdateCandidate, Decision, bool | None]]:
        """Run one cycle; cycles are serialised so concurrent callers wait."""
        async with self._lock:
            return await self._run_cycle_locked(install)

    async def _run_cycle_locked(self, install: bool) -> list[tuple[UpdateCandidate, Decision, bool | None]]:
        available = [p for p in self._providers if p.available]

        fetch_results = await asyncio.gather(
            *[p.fetch_candidates() for p in available],
            return_exceptions=True,
        )

        all_candidates: list[tuple[UpdateCandidate, "UpdateProvider"]] = []
        errors: dict[str, str] = {}
        for provider, result in zip(available, fetch_results):
            if isinstance(result, Exception):
                _LOGGER.warning("Provider %s fetch failed: %s", provider.name, result)
                errors[provider.name] = str(result) or type(result).__name__
                continue
            for candidate in result:
                all_candidates.append((candidate, provider))

        tracker_semaphore = asyncio.Semaphore(TRACKER_UPDATE_CONCURRENCY)

        async def track(candidate: UpdateCandidate) -> None:
            async with tracker_semaphore:
                await self.tracker.update(candidate)

        await asyncio.gather(*(track(candidate) for candidate, _ in all_candidates))

        await self._reconcile_pending_install(
            all_candidates,
            {
                provider.name
                for provider, result in zip(available, fetch_results)
                if not isinstance(result, Exception)
            },
        )
        self._candidate_cache = list(all_candidates)

        self.tracker.prune(
            {p.name for p, r in zip(available, fetch_results) if not isinstance(r, Exception)},
            {(c.provider, c.slug) for c, _ in all_candidates},
        )
        await self.tracker.async_save()

        decided = [
            (c, p, policy_engine.decide(c, self.config, self.tracker))
            for c, p in all_candidates
        ]
        outcomes: dict[int, bool | None] = {}

        if install:
            to_install = sorted(
                (i for i, (_, _, d) in enumerate(decided) if d.action == "INSTALL"),
                key=lambda i: install_order(decided[i][0]),
            )
            addon_indices = [
                i for i in to_install if decided[i][0].provider == "addon"
            ]
            addon_backup_ok = True
            if addon_indices and self.config.backup_before_upgrade:
                addon_backup_ok = await backup.create_addon_backup(
                    self.hass, [decided[i][0] for i in addon_indices]
                )
                if not addon_backup_ok:
                    for i in addon_indices:
                        outcomes[i] = False
            # Restart-causing installs (core/os) must be last and at most one per
            # cycle: they kill this process, abandoning anything queued after them.
            restart_idx = [i for i in to_install if is_restart_causing(decided[i][0])]
            normal_idx = [i for i in to_install if i not in restart_idx]
            for i in normal_idx:
                candidate, provider = decided[i][:2]
                if (
                    candidate.provider == "addon"
                    and self.config.backup_before_upgrade
                ):
                    if addon_backup_ok:
                        outcomes[i] = await self._install_one(
                            candidate, provider, backup_already_created=True
                        )
                    continue
                outcomes[i] = await self._install_one(candidate, provider)

            if restart_idx:
                i = restart_idx[0]
                # Write the summary first: the install below may restart HA.
                await notifier.notify_summary(
                    self.hass, self._build_results(decided, outcomes), errors,
                    self.config.breaking_threshold,
                    self._cycle_status,
                )
                outcomes[i] = await self._install_one(*decided[i][:2], persist_restart=True)
                for skipped in restart_idx[1:]:
                    _LOGGER.info(
                        "Deferring %s to next cycle: one restart-causing install per cycle",
                        decided[skipped][0].slug,
                    )

        results = self._build_results(decided, outcomes)
        await notifier.notify_summary(
            self.hass, results, errors, self.config.breaking_threshold,
            self._cycle_status,
        )
        return results

    @staticmethod
    def _build_results(decided, outcomes):
        return [(c, d, outcomes.get(i)) for i, (c, _, d) in enumerate(decided)]

    async def _install_one(
        self,
        candidate: UpdateCandidate,
        provider,
        persist_restart: bool = False,
        backup_already_created: bool = False,
    ) -> bool:
        if (
            self.config.backup_before_upgrade
            and candidate.backup_supported
            and not backup_already_created
        ):
            if not await backup.create_backup(self.hass, candidate):
                _LOGGER.error(
                    "Skipping install of %s/%s: backup failed", candidate.provider, candidate.slug
                )
                return False
        if persist_restart:
            self._pending_install = {
                "provider": candidate.provider,
                "slug": candidate.slug,
                "name": candidate.name,
                "current_version": candidate.current_version,
                "new_version": candidate.new_version,
            }
            await self._save_pending_install()
        try:
            await provider.install(candidate)
            _LOGGER.info("Installed %s %s", candidate.name, candidate.new_version)
            return True
        except Exception as exc:  # noqa: BLE001
            if persist_restart:
                self._pending_install = None
                await self._save_pending_install()
            _LOGGER.error(
                "Failed to install %s/%s v%s -> v%s: %s",
                candidate.provider,
                candidate.slug,
                candidate.current_version,
                candidate.new_version,
                exc,
            )
            return False

    async def check_now(self) -> list[tuple[UpdateCandidate, Decision, bool | None]]:
        """Fetch and decide without installing."""
        return await self.run_cycle(install=False)

    async def install_slug(self, slug: str, provider_name: str | None = None) -> None:
        """Install a specific slug, bypassing dry-run and the stability delay only.

        Blocklist and pre-update backup are still enforced. Raises
        ServiceValidationError when the slug is unknown, blocked, or fails.
        """
        from homeassistant.exceptions import ServiceValidationError

        if any(item.casefold() == slug.casefold() for item in self.config.blocklist):
            raise ServiceValidationError(f"{slug} is on the blocklist")
        async with self._lock:
            await self._install_slug_locked(slug, provider_name)

    async def _install_slug_locked(self, slug: str, provider_name: str | None) -> None:
        from homeassistant.exceptions import ServiceValidationError

        requested = slug.casefold()
        for candidate, provider in self._candidate_cache:
            provider_matches = (
                provider_name is None
                or provider.name == provider_name
                or {provider.name, provider_name} == {"hacs", "marketplace"}
            )
            identifiers = {
                candidate.slug.casefold(),
                candidate.install_target.casefold()
                if candidate.install_target
                else "",
                *(alias.casefold() for alias in candidate.aliases),
            }
            if not provider_matches or requested not in identifiers:
                continue

            candidate_identifiers = {
                candidate.slug.casefold(),
                *(alias.casefold() for alias in candidate.aliases),
            }
            candidate_providers = {candidate.provider}
            if candidate.provider == "marketplace":
                candidate_providers.add("hacs")
            elif candidate.provider == "hacs":
                candidate_providers.add("marketplace")
            qualified_identifiers = {
                f"{candidate_provider}:{identifier}"
                for candidate_provider in candidate_providers
                for identifier in candidate_identifiers
            }
            if any(
                str(blocked).casefold()
                in candidate_identifiers | qualified_identifiers
                for blocked in self.config.blocklist
            ):
                raise ServiceValidationError(f"{candidate.slug} is on the blocklist")
            if not await self._install_one(candidate, provider):
                raise ServiceValidationError(f"Install of {slug} failed; see log")
            self._candidate_cache = [
                item for item in self._candidate_cache if item[0] is not candidate
            ]
            return
        raise ServiceValidationError(f"No pending update found for {slug}")
