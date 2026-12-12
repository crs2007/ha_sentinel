"""Restart-causing install recovery (issue #3)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ha_sentinel import update_manager as um
from custom_components.ha_sentinel.models import SentinelConfig


def _manager():
    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker"), \
         patch.object(um, "async_get_clientsession"), patch.object(um, "Store") as store_class:
        store_class.return_value.async_save = AsyncMock()
        manager = um.UpdateManager(MagicMock(), SentinelConfig())
    return manager


@pytest.mark.asyncio
async def test_pending_restart_install_is_reported_as_success_after_update_disappears():
    manager = _manager()
    manager._pending_install = {
        "provider": "core",
        "slug": "core",
        "name": "Home Assistant",
        "current_version": "2026.10.0",
        "new_version": "2026.11.0",
    }

    await manager._reconcile_pending_install([], {"core"})

    assert manager._cycle_status == [
        "✔ Previous restart-causing install completed: Home Assistant 2026.11.0"
    ]
    assert manager._pending_install is None
    manager._pending_store.async_save.assert_awaited_once_with({"pending_install": None})


@pytest.mark.asyncio
async def test_pending_restart_install_is_reported_as_failed_when_old_version_remains():
    manager = _manager()
    candidate = um.UpdateCandidate(
        provider="core",
        slug="core",
        name="Home Assistant",
        current_version="2026.10.0",
        new_version="2026.11.0",
    )
    manager._pending_install = {
        "provider": "core",
        "slug": "core",
        "name": candidate.name,
        "current_version": candidate.current_version,
        "new_version": candidate.new_version,
    }

    await manager._reconcile_pending_install([(candidate, object())], {"core"})

    assert manager._cycle_status == [
        "✘ Previous restart-causing install did not complete: Home Assistant 2026.11.0"
    ]
    assert manager._pending_install is None


@pytest.mark.asyncio
async def test_changed_but_below_target_version_is_still_reported_as_failed():
    manager = _manager()
    candidate = um.UpdateCandidate(
        provider="core",
        slug="core",
        name="Home Assistant",
        current_version="2026.10.5",
        new_version="2026.11.0",
    )
    manager._pending_install = {
        "provider": "core",
        "slug": "core",
        "name": candidate.name,
        "current_version": "2026.10.0",
        "new_version": "2026.11.0",
    }

    await manager._reconcile_pending_install([(candidate, object())], {"core"})

    assert "did not complete" in manager._cycle_status[0]


@pytest.mark.asyncio
async def test_pending_restart_record_is_retained_when_provider_fetch_fails():
    manager = _manager()
    manager._pending_install = {
        "provider": "core",
        "slug": "core",
        "name": "Home Assistant",
        "current_version": "2026.10.0",
        "new_version": "2026.11.0",
    }

    await manager._reconcile_pending_install([], set())

    assert manager._pending_install is not None
    manager._pending_store.async_save.assert_not_awaited()
