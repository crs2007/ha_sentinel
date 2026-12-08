"""Provider for installed Home Assistant Marketplace repositories."""
from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlparse

from homeassistant.helpers import entity_registry as er

from ..models import UpdateCandidate
from .base import UpdateProvider

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def _is_beta(version: str) -> bool:
    value = version.lower()
    return any(tag in value for tag in ("beta", "rc", "dev", "alpha"))


def _repository_slug(release_url: str | None, fallback: str) -> str:
    """Derive owner/repository from Marketplace release links when possible."""
    if release_url:
        parsed = urlparse(release_url)
        parts = [part for part in parsed.path.split("/") if part]
        if parsed.hostname == "github.com" and len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
    return fallback


class MarketplaceProvider(UpdateProvider):
    """Read Marketplace-owned update entities and install through update.install."""

    name = "marketplace"

    def __init__(self, hass: "HomeAssistant") -> None:
        super().__init__(hass)

    def _config_entries(self):
        return self.hass.config_entries.async_entries("marketplace")

    @property
    def available(self) -> bool:
        entries = self._config_entries()
        return isinstance(entries, list) and bool(entries)

    async def fetch_candidates(self) -> list[UpdateCandidate]:
        registry = er.async_get(self.hass)
        candidates: list[UpdateCandidate] = []

        for config_entry in self._config_entries():
            entities = er.async_entries_for_config_entry(
                registry, config_entry.entry_id
            )
            for entity in entities:
                if entity.domain != "update":
                    continue

                state = self.hass.states.get(entity.entity_id)
                if state is None or state.state != "on":
                    # Off, unknown, and unavailable entities are not installable.
                    continue

                attributes = state.attributes
                current = str(attributes.get("installed_version") or "")
                latest = str(attributes.get("latest_version") or "")
                if not latest or not current or current == latest:
                    continue

                release_url = attributes.get("release_url")
                slug = _repository_slug(release_url, entity.entity_id)
                name = (
                    attributes.get("title")
                    or attributes.get("friendly_name")
                    or entity.original_name
                    or entity.entity_id
                )
                candidates.append(
                    UpdateCandidate(
                        provider=self.name,
                        slug=slug,
                        name=str(name),
                        current_version=current,
                        new_version=latest,
                        release_notes=attributes.get("release_summary"),
                        release_url=release_url,
                        is_beta=_is_beta(latest),
                        backup_supported=False,
                        install_target=entity.entity_id,
                        aliases=(entity.entity_id,),
                    )
                )

        return candidates

    async def install(self, candidate: UpdateCandidate) -> None:
        entity_id = candidate.install_target or candidate.slug
        await self.hass.services.async_call(
            "update",
            "install",
            {"entity_id": entity_id},
            blocking=True,
        )
