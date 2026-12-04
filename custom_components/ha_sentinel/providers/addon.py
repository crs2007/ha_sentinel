"""Provider for Home Assistant add-on updates via Home Assistant's Supervisor client."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ..models import UpdateCandidate
from ..supervisor import has_supervisor, supervisor_client
from .base import UpdateProvider

if TYPE_CHECKING:
    from aiohasupervisor import SupervisorClient
    from homeassistant.core import HomeAssistant


def _is_beta(version: str) -> bool:
    v = version.lower()
    return any(tag in v for tag in ("beta", "rc", "dev", "alpha"))


class AddonProvider(UpdateProvider):
    name = "addon"

    def __init__(self, hass: "HomeAssistant") -> None:
        super().__init__(hass)

    @property
    def available(self) -> bool:
        return has_supervisor(self.hass)

    async def fetch_candidates(self) -> list[UpdateCandidate]:
        client = supervisor_client(self.hass)
        candidates: list[UpdateCandidate] = []

        addons = await asyncio.wait_for(client.addons.list(), timeout=30)

        for addon in addons:
            current = addon.version or ""
            latest = addon.version_latest or ""
            if not current or not latest or current == latest:
                continue
            if not addon.update_available:
                continue
            notes = await self._fetch_changelog(client, addon.slug)
            candidates.append(
                UpdateCandidate(
                    provider=self.name,
                    slug=addon.slug,
                    name=addon.name or addon.slug,
                    current_version=current,
                    new_version=latest,
                    release_notes=notes,
                    is_beta=_is_beta(latest),
                    backup_supported=True,
                )
            )

        return candidates

    async def _fetch_changelog(self, client: "SupervisorClient", slug: str) -> str | None:
        """Best-effort add-on changelog for breaking-change keyword scoring."""
        try:
            text = await asyncio.wait_for(client.store.addon_changelog(slug), timeout=15)
        except Exception:  # noqa: BLE001
            return None
        # Only the newest entries matter; changelogs list newest first.
        return text[:4000] if text else None

    async def install(self, candidate: UpdateCandidate) -> None:
        # The client raises a SupervisorError unless the Supervisor reports success.
        await supervisor_client(self.hass).store.update_addon(candidate.slug)
