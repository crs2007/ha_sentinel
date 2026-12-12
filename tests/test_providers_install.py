"""Install-path error handling (issue #2) and Supervisor-client providers."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohasupervisor import (
    SupervisorAuthenticationError,
    SupervisorBadRequestError,
    SupervisorNotFoundError,
)

from custom_components.ha_sentinel.models import UpdateCandidate
from custom_components.ha_sentinel.providers.addon import AddonProvider
from custom_components.ha_sentinel.providers.core import CoreProvider
from custom_components.ha_sentinel.providers.hacs import HacsProvider


def _cand(provider, slug):
    return UpdateCandidate(provider=provider, slug=slug, name=slug, current_version="1", new_version="2")


def _info(version, latest):
    return SimpleNamespace(version=version, version_latest=latest)


def _addon_entry(slug, version, latest, update_available):
    return SimpleNamespace(
        slug=slug, name=slug.upper(), version=version, version_latest=latest, update_available=update_available
    )


def _client():
    client = MagicMock()
    for attr in ("homeassistant", "os", "supervisor"):
        getattr(client, attr).info = AsyncMock()
        getattr(client, attr).update = AsyncMock()
    client.addons.list = AsyncMock(return_value=[])
    client.store.addon_changelog = AsyncMock(return_value="")
    client.store.update_addon = AsyncMock()
    return client


def _patched(module, client):
    return patch(f"custom_components.ha_sentinel.providers.{module}.supervisor_client", return_value=client)


# ── availability ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cls", [AddonProvider, CoreProvider])
def test_available_follows_hassio(cls):
    hass = MagicMock()
    hass.config.components = {"hassio"}
    assert cls(hass).available is True
    hass.config.components = set()
    assert cls(hass).available is False


# ── installs ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_addon_install_ok():
    client = _client()
    with _patched("addon", client):
        await AddonProvider(MagicMock()).install(_cand("addon", "core_ssh"))
    client.store.update_addon.assert_awaited_once_with("core_ssh")


@pytest.mark.asyncio
async def test_addon_install_supervisor_error_raises():
    client = _client()
    client.store.update_addon.side_effect = SupervisorBadRequestError("nope")
    with _patched("addon", client), pytest.raises(SupervisorBadRequestError):
        await AddonProvider(MagicMock()).install(_cand("addon", "core_ssh"))


@pytest.mark.asyncio
async def test_core_unknown_slug_raises():
    with pytest.raises(ValueError):
        await CoreProvider(MagicMock()).install(_cand("core", "bogus"))


@pytest.mark.asyncio
@pytest.mark.parametrize("slug,attr", [("core", "homeassistant"), ("os", "os"), ("supervisor", "supervisor")])
async def test_core_install_calls_matching_update(slug, attr):
    client = _client()
    with _patched("core", client):
        await CoreProvider(MagicMock()).install(_cand("core", slug))
    getattr(client, attr).update.assert_awaited_once()


@pytest.mark.asyncio
async def test_core_install_supervisor_error_raises():
    client = _client()
    client.homeassistant.update.side_effect = SupervisorAuthenticationError("forbidden")
    with _patched("core", client), pytest.raises(SupervisorAuthenticationError):
        await CoreProvider(MagicMock()).install(_cand("core", "core"))


@pytest.mark.asyncio
async def test_hacs_install_error_propagates():
    hass = MagicMock()
    repo = MagicMock()
    repo.async_install = AsyncMock(side_effect=RuntimeError("boom"))
    hass.data = {"hacs": MagicMock()}
    hass.data["hacs"].repositories.get_by_full_name.return_value = repo
    with pytest.raises(RuntimeError):
        await HacsProvider(hass).install(_cand("hacs", "a/b"))


@pytest.mark.asyncio
async def test_hacs_install_repo_not_found_raises():
    hass = MagicMock()
    hass.data = {"hacs": MagicMock()}
    hass.data["hacs"].repositories.get_by_full_name.return_value = None
    with pytest.raises(ValueError):
        await HacsProvider(hass).install(_cand("hacs", "a/b"))


# ── fetches ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_addon_fetch_error_propagates():
    client = _client()
    client.addons.list.side_effect = SupervisorAuthenticationError("unauthorized")
    with _patched("addon", client), pytest.raises(SupervisorAuthenticationError):
        await AddonProvider(MagicMock()).fetch_candidates()


@pytest.mark.asyncio
async def test_core_fetch_tolerates_not_found_and_reports_candidates():
    client = _client()
    hass = MagicMock()
    hass.states.get.return_value = None
    client.homeassistant.info.return_value = _info("2026.10.0", "2026.11.0")
    client.os.info.side_effect = SupervisorNotFoundError("no os")
    client.supervisor.info.return_value = _info("1", "1")
    with _patched("core", client):
        cands = await CoreProvider(hass).fetch_candidates()
    assert [c.slug for c in cands] == ["core"]


@pytest.mark.asyncio
async def test_core_fetch_uses_update_entity_release_summary():
    client = _client()
    client.homeassistant.info.return_value = _info("2026.10.0", "2026.11.0")
    client.os.info.side_effect = SupervisorNotFoundError("no os")
    client.supervisor.info.return_value = _info("1", "1")
    hass = MagicMock()
    entity_state = SimpleNamespace(attributes={"release_summary": "Backward-incompatible changes"})
    hass.states.get.side_effect = lambda entity_id: (
        entity_state if entity_id == "update.home_assistant_core_update" else None
    )

    with _patched("core", client):
        candidates = await CoreProvider(hass).fetch_candidates()

    assert candidates[0].slug == "core"
    assert candidates[0].release_notes == "Backward-incompatible changes"


@pytest.mark.asyncio
async def test_core_fetch_raises_when_all_endpoints_fail():
    client = _client()
    for attr in ("homeassistant", "os", "supervisor"):
        getattr(client, attr).info.side_effect = SupervisorAuthenticationError("unauthorized")
    with _patched("core", client), pytest.raises(RuntimeError):
        await CoreProvider(MagicMock()).fetch_candidates()


@pytest.mark.asyncio
async def test_addon_fetch_returns_candidate_with_changelog():
    client = _client()
    client.addons.list.return_value = [
        _addon_entry("a", "1.0", "2.0", True),
        _addon_entry("b", "1.0", "1.0", False),
    ]
    client.store.addon_changelog.return_value = "BREAKING CHANGE: x"
    with _patched("addon", client):
        cands = await AddonProvider(MagicMock()).fetch_candidates()
    assert [c.slug for c in cands] == ["a"]
    assert "BREAKING" in cands[0].release_notes
    client.store.addon_changelog.assert_awaited_once_with("a")


@pytest.mark.asyncio
async def test_addon_fetch_survives_changelog_failure():
    client = _client()
    client.addons.list.return_value = [_addon_entry("a", "1.0", "2.0", True)]
    client.store.addon_changelog.side_effect = SupervisorNotFoundError("none")
    with _patched("addon", client):
        cands = await AddonProvider(MagicMock()).fetch_candidates()
    assert cands[0].release_notes is None


# ── notifier ──────────────────────────────────────────────────────────────────

def test_summary_lists_provider_errors():
    from custom_components.ha_sentinel.notifier import build_summary

    assert "Provider errors: addon (HTTP 401)" in build_summary([], {"addon": "HTTP 401"})


@pytest.mark.asyncio
async def test_notifier_dedups_and_dismisses_stale():
    from custom_components.ha_sentinel import notifier
    from custom_components.ha_sentinel.models import Decision

    hass = MagicMock()
    hass.data = {}
    res = [(_cand("addon", "x"), Decision("NOTIFY_ONLY", "r"), None)]
    with patch.object(notifier, "async_create") as create, patch.object(notifier, "async_dismiss") as dismiss:
        await notifier.notify_summary(hass, res)
        await notifier.notify_summary(hass, res)  # identical -> skipped
        assert create.call_count == 1
        await notifier.notify_summary(hass, [])  # nothing left -> dismissed
        dismiss.assert_called_once()
