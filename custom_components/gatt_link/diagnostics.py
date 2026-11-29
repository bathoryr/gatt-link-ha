"""Diagnostics support for GATT Link."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_ADDRESS
from .coordinator import GattLinkConfigEntry

TO_REDACT = {CONF_ADDRESS, "unique_id"}


async def async_get_config_entry_diagnostics(
    _hass: HomeAssistant,
    entry: GattLinkConfigEntry,
) -> dict[str, Any]:
    """Return redacted config-entry and latest device diagnostics."""
    state = entry.runtime_data.data
    device_state: dict[str, Any] | None = None
    if state is not None:
        device_state = asdict(state)
        device_state["last_updated"] = state.last_updated.isoformat()
        device_state["supported_features"] = sorted(state.supported_features)

    coordinator = entry.runtime_data
    last_communication = coordinator.last_successful_communication
    lifecycle = {
        "connection_status": coordinator.connection_status,
        "data_freshness": coordinator.data_freshness,
        "last_successful_communication": (
            last_communication.isoformat() if last_communication is not None else None
        ),
        "last_error": coordinator.last_error,
        "reconnect_count": coordinator.reconnect_count,
        "data_age_seconds": coordinator.data_age_seconds,
    }

    return async_redact_data(
        {
            "config_entry": entry.as_dict(),
            "device_state": device_state,
            "lifecycle": lifecycle,
        },
        TO_REDACT,
    )
