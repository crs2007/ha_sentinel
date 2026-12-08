"""Supervisor partial-backup helper — called before installs when configured."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .models import UpdateCandidate
from .supervisor import has_supervisor, supervisor_client

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


def _build_payload(candidate: UpdateCandidate) -> dict | None:
    """Return the partial-backup options, or None if provider is unsupported."""
    name = f"pre-update-{candidate.slug}-{candidate.new_version}"
    if candidate.provider == "core":
        # Covers home-assistant, os, and supervisor slugs — all backed up via
        # the homeassistant snapshot scope in the Supervisor API.
        return {"homeassistant": True, "name": name}
    if candidate.provider == "addon":
        return {"addons": [candidate.slug], "name": name}
    return None  # Community repository updates live outside Supervisor's backup scope


async def create_backup(hass: "HomeAssistant", candidate: UpdateCandidate) -> bool:
    """Create a targeted partial backup before installing a candidate.

    Returns True if the backup completed successfully, False otherwise.
    A failed backup is logged as a warning; the caller aborts the install.
    """
    if not has_supervisor(hass):
        _LOGGER.debug("Skipping backup for %s — not a supervised install", candidate.slug)
        return False

    payload = _build_payload(candidate)
    if payload is None:
        _LOGGER.debug("Skipping backup for %s — provider %s not supported", candidate.slug, candidate.provider)
        return False

    from aiohasupervisor.models import PartialBackupOptions

    options = PartialBackupOptions(
        name=payload["name"],
        homeassistant=payload.get("homeassistant"),
        addons=set(payload["addons"]) if "addons" in payload else None,
    )
    try:
        # Not a background job: the call returns once the backup is done, or raises.
        await supervisor_client(hass).backups.partial_backup(options)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("Backup request failed for %s: %s", candidate.slug, exc or type(exc).__name__)
        return False
    _LOGGER.info("Backup created before upgrading %s to %s", candidate.name, candidate.new_version)
    return True
