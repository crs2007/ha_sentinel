"""Config-entry service lifecycle (issue #13)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ha_sentinel import async_setup, async_unload_entry
from custom_components.ha_sentinel.const import (
    DOMAIN,
    SERVICE_CHECK_NOW,
    SERVICE_DISMISS,
    SERVICE_INSTALL_NOW,
)


@pytest.mark.asyncio
async def test_global_services_resolve_loaded_runtime_data():
    manager = SimpleNamespace(
        check_now=AsyncMock(),
        install_slug=AsyncMock(),
    )
    entry = SimpleNamespace(runtime_data=SimpleNamespace(manager=manager))
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = [entry]
    registered = {}
    hass.services.async_register.side_effect = (
        lambda domain, service, handler: registered.__setitem__((domain, service), handler)
    )

    with patch("custom_components.ha_sentinel.async_register_admin_service") as admin_register:
        assert await async_setup(hass, {}) is True

    assert (DOMAIN, SERVICE_CHECK_NOW) in registered
    assert (DOMAIN, SERVICE_DISMISS) in registered
    await registered[(DOMAIN, SERVICE_CHECK_NOW)](MagicMock())
    manager.check_now.assert_awaited_once()

    install_handler = admin_register.call_args.args[3]
    await install_handler(SimpleNamespace(data={"slug": "core", "provider": "core"}))
    manager.install_slug.assert_awaited_once_with("core", "core")


@pytest.mark.asyncio
async def test_unload_clears_runtime_data_without_removing_global_services():
    entry = SimpleNamespace(runtime_data=object())
    hass = MagicMock()

    assert await async_unload_entry(hass, entry) is True

    assert entry.runtime_data is None
    hass.services.async_remove.assert_not_called()
