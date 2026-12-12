"""Provider for HA Core, OS, and Supervisor updates via Home Assistant's Supervisor client."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from aiohasupervisor import SupervisorError, SupervisorNotFoundError

from ..models import UpdateCandidate
from ..supervisor import has_supervisor, supervisor_client
from .base import UpdateProvider

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)
# (slug, display name, client attribute)
_ENDPOINTS = [
    ("core", "home-assistant", "homeassistant"),
    ("os", "Home Assistant OS", "os"),
    ("supervisor", "Supervisor", "supervisor"),
]
_UPDATE_ENTITIES = {
    "core": "update.home_assistant_core_update",
    "os": "update.home_assistant_operating_system_update",
    "supervisor": "update.home_assistant_supervisor_update",
}


def _is_beta(version: str) -> bool:
    v = version.lower()
    return any(tag in v for tag in ("beta", "rc", "dev", "alpha"))


class CoreProvider(UpdateProvider):
    name = "core"

    def __init__(self, hass: "HomeAssistant") -> None:
        super().__init__(hass)

    def _release_notes(self, slug: str) -> str | None:
        """Read release notes exposed by HA's update entity when available."""
        entity_id = _UPDATE_ENTITIES.get(slug)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return None
        notes = state.attributes.get("release_summary")
        return str(notes) if notes else None

    @property
    def available(self) -> bool:
        return has_supervisor(self.hass)

    async def fetch_candidates(self) -> list[UpdateCandidate]:
        client = supervisor_client(self.hass)
        candidates: list[UpdateCandidate] = []

        failures: list[str] = []

        async def fetch_one(slug: str, name: str, attr: str) -> None:
            try:
                info = await asyncio.wait_for(getattr(client, attr).info(), timeout=30)
            except SupervisorNotFoundError as exc:  # e.g. OS info on a non-HAOS install
                _LOGGER.debug("Supervisor %s info not available: %s", attr, exc)
                return
            except SupervisorError as exc:
                failures.append(f"{slug}: {exc or type(exc).__name__}")
                return
            except Exception as exc:  # noqa: BLE001
                failures.append(f"{slug}: {exc or type(exc).__name__}")
                return
            current = info.version or ""
            latest = info.version_latest or ""
            if current and latest and current != latest:
                candidates.append(
                    UpdateCandidate(
                        provider=self.name,
                        slug=slug,
                        name=name,
                        current_version=current,
                        new_version=latest,
                        release_notes=self._release_notes(slug),
                        is_beta=_is_beta(latest),
                        # home-assistant and os updates are backed up via the
                        # Supervisor homeassistant snapshot scope; supervisor
                        # self-updates are low-risk and don't need a snapshot.
                        backup_supported=(slug in ("core", "os")),
                    )
                )

        await asyncio.gather(*(fetch_one(*e) for e in _ENDPOINTS))
        order = {slug: i for i, (slug, _, _) in enumerate(_ENDPOINTS)}
        candidates.sort(key=lambda c: order[c.slug])

        if failures:
            _LOGGER.warning("Core provider endpoint errors: %s", "; ".join(failures))
            if not candidates:
                raise RuntimeError("; ".join(failures))

        return candidates

    async def install(self, candidate: UpdateCandidate) -> None:
        attr = {"core": "homeassistant", "os": "os", "supervisor": "supervisor"}.get(candidate.slug)
        if attr is None:
            raise ValueError(f"Unknown core update slug: {candidate.slug!r}")
        # The client raises a SupervisorError unless the Supervisor reports success.
        await getattr(supervisor_client(self.hass), attr).update()
