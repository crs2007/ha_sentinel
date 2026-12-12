"""Tests for Home Assistant Marketplace update-entity integration."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ha_sentinel.models import UpdateCandidate
from custom_components.ha_sentinel.providers.marketplace import MarketplaceProvider


def _hass_with_marketplace(entity_entries=None, states=None):
    hass = MagicMock()
    config_entry = SimpleNamespace(entry_id="marketplace_entry")
    hass.config_entries.async_entries.return_value = [config_entry]
    state_by_entity = states or {}
    hass.states.get.side_effect = state_by_entity.get
    registry_entries = entity_entries or []
    return hass, config_entry, registry_entries


def test_available_when_marketplace_config_entry_exists():
    hass, _, _ = _hass_with_marketplace()
    assert MarketplaceProvider(hass).available is True


def test_unavailable_when_marketplace_config_entry_is_missing():
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = []
    assert MarketplaceProvider(hass).available is False


@pytest.mark.asyncio
async def test_fetch_reads_marketplace_update_entities_and_metadata():
    entity = SimpleNamespace(
        domain="update",
        entity_id="update.my_integration",
        original_name=None,
    )
    state = SimpleNamespace(
        state="on",
        attributes={
            "title": "My Integration",
            "installed_version": "1.0.0",
            "latest_version": "1.2.0",
            "release_summary": "Bug fixes",
            "release_url": "https://github.com/example/my-integration/releases/tag/1.2.0",
        },
    )
    hass, config_entry, entities = _hass_with_marketplace(
        entity_entries=[entity], states={entity.entity_id: state}
    )

    with (
        patch(
            "custom_components.ha_sentinel.providers.marketplace.er.async_get",
            return_value=object(),
        ),
        patch(
            "custom_components.ha_sentinel.providers.marketplace.er.async_entries_for_config_entry",
            return_value=entities or [entity],
        ) as entries_for_config,
    ):
        candidates = await MarketplaceProvider(hass).fetch_candidates()

    entries_for_config.assert_called_once()
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.provider == "marketplace"
    assert candidate.slug == "example/my-integration"
    assert candidate.name == "My Integration"
    assert candidate.current_version == "1.0.0"
    assert candidate.new_version == "1.2.0"
    assert candidate.release_notes == "Bug fixes"
    assert candidate.install_target == entity.entity_id
    assert candidate.aliases == (entity.entity_id,)
    assert candidate.backup_supported is False
    assert config_entry.entry_id == "marketplace_entry"


@pytest.mark.asyncio
async def test_fetch_skips_entities_without_an_installable_update():
    entities = [
        SimpleNamespace(domain="update", entity_id="update.off", original_name="Off"),
        SimpleNamespace(
            domain="update", entity_id="update.unavailable", original_name="Unavailable"
        ),
        SimpleNamespace(domain="sensor", entity_id="sensor.not_update", original_name="Sensor"),
    ]
    states = {
        "update.off": SimpleNamespace(
            state="off",
            attributes={"installed_version": "1.0", "latest_version": "2.0"},
        ),
        "update.unavailable": SimpleNamespace(
            state="unavailable",
            attributes={"installed_version": "1.0", "latest_version": "2.0"},
        ),
    }
    hass, _, _ = _hass_with_marketplace(states=states)

    with (
        patch(
            "custom_components.ha_sentinel.providers.marketplace.er.async_get",
            return_value=object(),
        ),
        patch(
            "custom_components.ha_sentinel.providers.marketplace.er.async_entries_for_config_entry",
            return_value=entities,
        ),
    ):
        assert await MarketplaceProvider(hass).fetch_candidates() == []


@pytest.mark.asyncio
async def test_install_calls_standard_update_install_action():
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    candidate = UpdateCandidate(
        provider="marketplace",
        slug="example/my-integration",
        name="My Integration",
        current_version="1.0.0",
        new_version="1.2.0",
        install_target="update.my_integration",
    )

    await MarketplaceProvider(hass).install(candidate)

    hass.services.async_call.assert_awaited_once_with(
        "update",
        "install",
        {"entity_id": "update.my_integration"},
        blocking=True,
    )

