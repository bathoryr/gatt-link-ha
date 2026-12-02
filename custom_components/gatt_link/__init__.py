"""Home Assistant integration for GATT Link BLE devices."""

import asyncio
import logging
import time

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_registry import EventEntityRegistryUpdatedData
from homeassistant.helpers.event import async_track_entity_registry_updated_event

from .const import ADVERTISEMENT_POLL_COOLDOWN_SECONDS
from .coordinator import GattLinkConfigEntry, GattLinkCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = (Platform.SENSOR,)

WAKE_UP_DELAY_SECONDS = 2.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GattLinkConfigEntry,
) -> bool:
    """Set up a GATT Link device from a config entry."""
    coordinator = GattLinkCoordinator(hass, entry)
    entry.runtime_data = coordinator
    coordinator.start_connection_recovery()
    if not coordinator.advertisement_triggered:
        await coordinator.async_refresh()
    _register_advertisement_poll(hass, entry, coordinator)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entity_ids = [
        registry_entry.entity_id
        for registry_entry in er.async_entries_for_config_entry(
            er.async_get(hass),
            entry.entry_id,
        )
    ]
    if entity_ids:

        @callback
        def _async_entity_registry_updated(
            event: Event[EventEntityRegistryUpdatedData],
        ) -> None:
            if event.data["action"] == "update" and "disabled_by" in event.data.get(
                "changes", {}
            ):
                hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))

        entry.async_on_unload(
            async_track_entity_registry_updated_event(
                hass,
                entity_ids,
                _async_entity_registry_updated,
            )
        )
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: GattLinkConfigEntry,
) -> bool:
    """Unload a GATT Link device."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_reload_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> None:
    """Reload the integration when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


def _register_advertisement_poll(
    hass: HomeAssistant,
    entry: GattLinkConfigEntry,
    coordinator: GattLinkCoordinator,
) -> None:
    """Register a Bluetooth callback to poll once when a connectable ad arrives."""
    if not coordinator.advertisement_triggered:
        return

    last_adv_poll_time: float | None = None
    poll_scheduled = False
    device_address = coordinator.address.upper()
    callback_addresses = tuple(dict.fromkeys((device_address, device_address.lower())))

    async def _async_delayed_refresh() -> None:
        nonlocal poll_scheduled
        try:
            await asyncio.sleep(WAKE_UP_DELAY_SECONDS)
            await coordinator.async_request_refresh()
        finally:
            poll_scheduled = False

    @callback
    def _async_on_advertisement(
        service_info: bluetooth.BluetoothServiceInfoBleak,
    ) -> None:
        nonlocal last_adv_poll_time, poll_scheduled
        if (
            not service_info.connectable
            or format_mac(service_info.address) != coordinator.address
            or poll_scheduled
        ):
            return
        now = time.monotonic()
        if (
            last_adv_poll_time is not None
            and now - last_adv_poll_time < ADVERTISEMENT_POLL_COOLDOWN_SECONDS
        ):
            return
        last_adv_poll_time = now
        poll_scheduled = True
        _LOGGER.debug(
            "Connectable advertisement received for %s; scheduling a poll",
            coordinator.device_name,
        )
        hass.async_create_task(_async_delayed_refresh())

    unregister_callbacks = [
        bluetooth.async_register_advertisement_callback(
            hass,
            _async_on_advertisement,
            callback_address,
        )
        for callback_address in callback_addresses
    ]

    @callback
    def _async_unregister_advertisement_callbacks() -> None:
        for unregister in unregister_callbacks:
            unregister()

    entry.async_on_unload(_async_unregister_advertisement_callbacks)
