"""Tests for backup.py — payload logic and create_backup integration."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohasupervisor import SupervisorBadRequestError

from custom_components.ha_sentinel.backup import (
    _build_payload,
    create_addon_backup,
    create_backup,
)
from custom_components.ha_sentinel.models import UpdateCandidate


def _cand(provider: str = "core", slug: str = "core") -> UpdateCandidate:
    return UpdateCandidate(
        provider=provider,
        slug=slug,
        name="Test",
        current_version="1.0.0",
        new_version="1.1.0",
        backup_supported=True,
    )


# ── payload builder ───────────────────────────────────────────────────────────

def test_core_payload_uses_homeassistant_scope():
    payload = _build_payload(_cand(provider="core", slug="core"))
    assert payload is not None
    assert payload["homeassistant"] is True
    assert "name" in payload


def test_os_payload_uses_homeassistant_scope():
    payload = _build_payload(_cand(provider="core", slug="os"))
    assert payload is not None
    assert payload["homeassistant"] is True


def test_addon_payload_uses_addons_scope():
    payload = _build_payload(_cand(provider="addon", slug="core_ssh"))
    assert payload is not None
    assert payload["addons"] == ["core_ssh"]
    assert "name" in payload


def test_hacs_payload_is_none():
    payload = _build_payload(_cand(provider="hacs", slug="user/repo"))
    assert payload is None


def test_backup_name_contains_slug_and_version():
    payload = _build_payload(_cand(provider="addon", slug="mosquitto"))
    assert "mosquitto" in payload["name"]
    assert "1.1.0" in payload["name"]


# ── create_backup integration ─────────────────────────────────────────────────

def _hass(supervised: bool = True) -> MagicMock:
    hass = MagicMock()
    hass.config.components = {"hassio"} if supervised else set()
    return hass


def _client(side_effect=None) -> MagicMock:
    client = MagicMock()
    client.backups.partial_backup = AsyncMock(side_effect=side_effect)
    return client


def _patched(client):
    return patch("custom_components.ha_sentinel.backup.supervisor_client", return_value=client)


@pytest.mark.asyncio
async def test_backup_skipped_without_supervisor():
    client = _client()
    with _patched(client):
        result = await create_backup(_hass(supervised=False), _cand())
    assert result is False
    client.backups.partial_backup.assert_not_awaited()


@pytest.mark.asyncio
async def test_backup_skipped_for_hacs_provider():
    client = _client()
    with _patched(client):
        result = await create_backup(_hass(), _cand(provider="hacs", slug="user/repo"))
    assert result is False
    client.backups.partial_backup.assert_not_awaited()


@pytest.mark.asyncio
async def test_core_backup_uses_homeassistant_scope():
    client = _client()
    with _patched(client):
        result = await create_backup(_hass(), _cand(provider="core", slug="core"))
    assert result is True
    (options,), _ = client.backups.partial_backup.call_args
    assert options.homeassistant is True
    assert options.addons is None
    assert options.name == "pre-update-core-1.1.0"


@pytest.mark.asyncio
async def test_addon_backup_uses_addons_scope():
    client = _client()
    with _patched(client):
        result = await create_backup(_hass(), _cand(provider="addon", slug="core_ssh"))
    assert result is True
    (options,), _ = client.backups.partial_backup.call_args
    assert options.addons == {"core_ssh"}
    assert options.homeassistant is None


@pytest.mark.asyncio
async def test_combined_addon_backup_covers_all_candidates():
    client = _client()
    candidates = [
        _cand(provider="addon", slug="core_ssh"),
        _cand(provider="addon", slug="mosquitto"),
    ]
    with _patched(client):
        result = await create_addon_backup(_hass(), candidates)

    assert result is True
    (options,), _ = client.backups.partial_backup.call_args
    assert options.addons == {"core_ssh", "mosquitto"}
    assert options.homeassistant is None
    assert options.name.startswith("pre-update-addons-")


@pytest.mark.asyncio
async def test_combined_addon_backup_failure_returns_false():
    client = _client(side_effect=OSError("offline"))
    with _patched(client):
        result = await create_addon_backup(
            _hass(), [_cand(provider="addon", slug="core_ssh")]
        )

    assert result is False


@pytest.mark.asyncio
async def test_backup_returns_false_on_supervisor_error():
    client = _client(side_effect=SupervisorBadRequestError("internal error"))
    with _patched(client):
        result = await create_backup(_hass(), _cand(provider="addon", slug="core_ssh"))
    assert result is False


@pytest.mark.asyncio
async def test_backup_returns_false_on_exception():
    client = _client(side_effect=OSError("connection refused"))
    with _patched(client):
        result = await create_backup(_hass(), _cand(provider="addon", slug="core_ssh"))
    assert result is False


# ── backup_supported flag on providers ────────────────────────────────────────

def test_addon_candidates_have_backup_supported():
    from custom_components.ha_sentinel.models import UpdateCandidate
    c = UpdateCandidate(
        provider="addon", slug="core_ssh", name="SSH", backup_supported=True,
        current_version="10.1.0", new_version="10.2.0",
    )
    assert c.backup_supported is True


def test_hacs_candidates_do_not_have_backup_supported():
    from custom_components.ha_sentinel.models import UpdateCandidate
    c = UpdateCandidate(
        provider="hacs", slug="user/repo", name="Repo", backup_supported=False,
        current_version="1.0", new_version="1.1",
    )
    assert c.backup_supported is False
