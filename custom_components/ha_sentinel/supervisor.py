"""Access to the Supervisor through Home Assistant's own client.

Calling http://supervisor directly with SUPERVISOR_TOKEN is deprecated and stops
working in Home Assistant 2027.6, so every Supervisor call goes through the
aiohasupervisor client that the hassio integration shares.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers.hassio import is_hassio

if TYPE_CHECKING:
    from aiohasupervisor import SupervisorClient
    from homeassistant.core import HomeAssistant


def has_supervisor(hass: "HomeAssistant") -> bool:
    """True when the hassio integration is loaded, i.e. there is a Supervisor to ask."""
    return is_hassio(hass)


def supervisor_client(hass: "HomeAssistant") -> "SupervisorClient":
    """Home Assistant's shared Supervisor client; only valid when has_supervisor() is true."""
    from homeassistant.components.hassio import get_supervisor_client

    return get_supervisor_client(hass)
