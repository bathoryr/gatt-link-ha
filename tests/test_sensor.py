"""Tests for dynamically created GATT Link sensors."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import custom_components.gatt_link.sensor as sensor_module
import pytest
from bleak.backends.device import BLEDevice
from custom_components.gatt_link.const import (
    CONF_CONNECTION_MODE,
    CONF_SCAN_INTERVAL,
    CONNECTION_MODE_POLL_AND_DISCONNECT,
    DOMAIN,
)
from gatt_link_ble import GattSensorData
from gatt_link_ble.const import (
    BATTERY_LEVEL_CHAR_UUID,
    TEMPERATURE_CHAR_UUID,
    THINGY_COLOR_CHAR_UUID,
)
from gatt_link_ble.exceptions import GattConnectionError
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothServiceInfoBleak,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from tests.helpers import DEFAULT_STATE, FakeGattLinkClientFactory

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


def _state_value(hass: HomeAssistant, entity_id: str) -> str:
    """Return an entity state, failing clearly if the entity is missing."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


@pytest.mark.asyncio
async def test_only_supported_sensors_are_added(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
) -> None:
    """The sensor platform creates entities only for present characteristics."""
    mock_gatt_link_client.state = replace(
        DEFAULT_STATE,
        supported_features=frozenset({TEMPERATURE_CHAR_UUID, BATTERY_LEVEL_CHAR_UUID}),
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert set(hass.states.async_entity_ids("sensor")) == {
        "sensor.thingy_temperature",
        "sensor.thingy_battery",
        "sensor.thingy_connection_status",
        "sensor.thingy_data_freshness",
        "sensor.thingy_last_successful_communication",
        "sensor.thingy_last_error",
        "sensor.thingy_reconnect_count",
        "sensor.thingy_data_age",
    }
    assert _state_value(hass, "sensor.thingy_temperature") == "20.0"
    assert _state_value(hass, "sensor.thingy_battery") == "90"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_illuminance_sensor_is_disabled_by_default(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
) -> None:
    """The raw Thingy light channel is present but disabled by default."""
    mock_gatt_link_client.state = replace(
        DEFAULT_STATE,
        sensors=replace(DEFAULT_STATE.sensors, illuminance=123),
        supported_features=frozenset({THINGY_COLOR_CHAR_UUID}),
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor",
        DOMAIN,
        "aa:bb:cc:dd:ee:ff_illuminance",
    )
    assert entity_id is not None
    registry_entry = registry.async_get(entity_id)
    assert registry_entry is not None
    assert registry_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None

    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.async_block_till_done()

    assert len(mock_gatt_link_client.clients) == 2
    assert hass.states.get(entity_id) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_push_updates_sensor_and_availability(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Push callbacks update the value and reconnects restore availability."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    client = mock_gatt_link_client.clients[0]
    client.publish(
        replace(
            DEFAULT_STATE,
            sensors=replace(DEFAULT_STATE.sensors, temperature=23.5),
        )
    )
    await hass.async_block_till_done()
    assert _state_value(hass, "sensor.thingy_temperature") == "23.5"

    client.disconnect()
    client.disconnect()
    await hass.async_block_till_done()
    assert _state_value(hass, "sensor.thingy_temperature") == STATE_UNAVAILABLE
    assert [
        record.message
        for record in caplog.records
        if record.message == "Thingy is offline: Bluetooth connection unavailable"
    ] == ["Thingy is offline: Bluetooth connection unavailable"]

    client.publish(DEFAULT_STATE)
    client.publish(DEFAULT_STATE)
    await hass.async_block_till_done()
    assert _state_value(hass, "sensor.thingy_temperature") == "20.0"
    assert [
        record.message
        for record in caplog.records
        if record.message == "Thingy is online: Bluetooth connection recovered"
    ] == ["Thingy is online: Bluetooth connection recovered"]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_push_diagnostics_track_discovery_and_reconnect(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
    mock_ble_device: BLEDevice,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Diagnostic entities remain visible through startup failure and recovery."""
    device_available = False
    monkeypatch.setattr(
        bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: mock_ble_device if device_available else None,
    )
    register_callback = Mock(return_value=Mock())
    monkeypatch.setattr(bluetooth, "async_register_callback", register_callback)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert _state_value(hass, "sensor.thingy_connection_status") == "unavailable"
    assert _state_value(hass, "sensor.thingy_data_freshness") == "unknown"
    assert _state_value(hass, "sensor.thingy_last_error") == "device_unavailable"
    assert _state_value(hass, "sensor.thingy_reconnect_count") == "0"
    assert (
        _state_value(hass, "sensor.thingy_last_successful_communication") == "unknown"
    )
    assert _state_value(hass, "sensor.thingy_data_age") == "unknown"

    device_available = True
    register_callback.call_args.args[1](
        SimpleNamespace(
            address="AA:BB:CC:DD:EE:FF",
            connectable=True,
            rssi=-60,
            device=mock_ble_device,
        ),
        Mock(),
    )
    await hass.async_block_till_done()

    assert _state_value(hass, "sensor.thingy_connection_status") == "connected"
    assert _state_value(hass, "sensor.thingy_data_freshness") == "fresh"
    assert _state_value(hass, "sensor.thingy_last_error") == "none"
    assert _state_value(hass, "sensor.thingy_reconnect_count") == "0"
    assert (
        _state_value(hass, "sensor.thingy_last_successful_communication") != "unknown"
    )
    assert _state_value(hass, "sensor.thingy_data_age") != "unknown"

    client = mock_gatt_link_client.clients[0]
    client.disconnect()
    await hass.async_block_till_done()
    assert _state_value(hass, "sensor.thingy_connection_status") == "reconnecting"
    assert _state_value(hass, "sensor.thingy_data_freshness") == "stale"
    assert _state_value(hass, "sensor.thingy_last_error") == "connection_lost"

    client.publish(DEFAULT_STATE)
    await hass.async_block_till_done()
    assert _state_value(hass, "sensor.thingy_connection_status") == "connected"
    assert _state_value(hass, "sensor.thingy_data_freshness") == "fresh"
    assert _state_value(hass, "sensor.thingy_last_error") == "none"
    assert _state_value(hass, "sensor.thingy_reconnect_count") == "1"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_push_initialization_callback_precedes_sensor_data(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
) -> None:
    """Capability initialization is not sensor communication until readings arrive."""
    mock_gatt_link_client.publish_on_start = False
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data
    client = mock_gatt_link_client.clients[0]

    initialization_timestamp = dt_util.utcnow()
    client.publish(
        replace(
            DEFAULT_STATE,
            sensors=GattSensorData(),
            supported_features=frozenset({TEMPERATURE_CHAR_UUID}),
            last_updated=initialization_timestamp,
        ),
        advance_timestamp=False,
    )

    assert coordinator.connection_status == "connected"
    assert coordinator.last_successful_communication is None
    assert coordinator.data_freshness == "unknown"

    sensor_timestamp = initialization_timestamp + timedelta(seconds=1)
    client.publish(
        replace(
            DEFAULT_STATE,
            supported_features=frozenset({TEMPERATURE_CHAR_UUID}),
            sensors=replace(DEFAULT_STATE.sensors, temperature=21.5),
            last_updated=sensor_timestamp,
        ),
        advance_timestamp=False,
    )

    assert coordinator.last_successful_communication == sensor_timestamp
    assert coordinator.data_freshness == "fresh"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_push_start_without_sensor_data_keeps_timestamp_unknown(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
) -> None:
    """A PUSH connection or subscription alone is not device data communication."""
    mock_gatt_link_client.publish_on_start = False
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data

    assert coordinator.connection_status == "connected"
    assert coordinator.last_successful_communication is None
    assert coordinator.data_freshness == "unknown"
    assert _state_value(hass, "sensor.thingy_connection_status") == "connected"
    assert _state_value(hass, "sensor.thingy_data_freshness") == "unknown"
    assert (
        _state_value(hass, "sensor.thingy_last_successful_communication") == "unknown"
    )
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_push_reconnect_rejects_retained_sensor_state(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
) -> None:
    """Retained sensor values on reconnect are not new communication."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data
    client = mock_gatt_link_client.clients[0]

    initial_timestamp = coordinator.last_successful_communication
    assert initial_timestamp is not None

    client.disconnect()
    assert coordinator.connection_status == "reconnecting"

    client.publish(
        replace(
            DEFAULT_STATE,
            sensors=replace(DEFAULT_STATE.sensors, temperature=20.0),
            supported_features=frozenset({TEMPERATURE_CHAR_UUID}),
            last_updated=initial_timestamp,
        ),
        advance_timestamp=False,
    )

    assert coordinator.connection_status == "reconnecting"
    assert coordinator.last_successful_communication == initial_timestamp
    assert coordinator.reconnect_count == 0
    assert coordinator.data_freshness == "stale"
    assert _state_value(hass, "sensor.thingy_temperature") == STATE_UNAVAILABLE

    sensor_timestamp = initial_timestamp + timedelta(seconds=1)
    client.publish(
        replace(
            DEFAULT_STATE,
            sensors=replace(DEFAULT_STATE.sensors, temperature=21.5),
            supported_features=frozenset({TEMPERATURE_CHAR_UUID}),
            last_updated=sensor_timestamp,
        ),
        advance_timestamp=False,
    )

    assert coordinator.connection_status == "connected"
    assert coordinator.last_successful_communication == sensor_timestamp
    assert coordinator.reconnect_count == 1
    assert coordinator.data_freshness == "fresh"
    assert _state_value(hass, "sensor.thingy_temperature") == "21.5"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_push_timestamp_tracks_communication_only(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PUSH timestamps change for notifications, not empty refreshes or disconnects."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    coordinator = entry.runtime_data
    initial_timestamp = coordinator.last_successful_communication
    assert initial_timestamp is not None

    refresh_timestamp = initial_timestamp + timedelta(minutes=1)
    monkeypatch.setattr(dt_util, "utcnow", lambda: refresh_timestamp)
    await coordinator.async_refresh()
    assert coordinator.last_successful_communication == initial_timestamp

    client = mock_gatt_link_client.clients[0]
    client.disconnect()
    assert coordinator.last_successful_communication == initial_timestamp

    notification_timestamp = refresh_timestamp + timedelta(minutes=1)
    monkeypatch.setattr(dt_util, "utcnow", lambda: notification_timestamp)
    client.publish(
        replace(DEFAULT_STATE, last_updated=notification_timestamp),
        advance_timestamp=False,
    )
    assert coordinator.last_successful_communication == notification_timestamp
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_poll_timestamp_tracks_success_and_failure(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful polls update timestamps while failed polls preserve them."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        options={
            CONF_CONNECTION_MODE: CONNECTION_MODE_POLL_AND_DISCONNECT,
            CONF_SCAN_INTERVAL: 37,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    coordinator = entry.runtime_data
    initial_timestamp = coordinator.last_successful_communication
    assert initial_timestamp is not None

    mock_gatt_link_client.poll_error = GattConnectionError("read failed")
    failed_timestamp = initial_timestamp + timedelta(minutes=1)
    monkeypatch.setattr(dt_util, "utcnow", lambda: failed_timestamp)
    await coordinator.async_refresh()
    assert coordinator.last_successful_communication == initial_timestamp

    mock_gatt_link_client.poll_error = None
    success_timestamp = failed_timestamp + timedelta(minutes=1)
    monkeypatch.setattr(dt_util, "utcnow", lambda: success_timestamp)
    await coordinator.async_refresh()
    assert coordinator.last_successful_communication == success_timestamp
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_data_age_listener_cleanup(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The data-age timer is registered once and unsubscribed on unload."""
    unsubscribe = Mock()
    interval_calls: list[object] = []

    def track(_hass: HomeAssistant, action: object, interval: object) -> object:
        interval_calls.append((action, interval))
        return unsubscribe

    monkeypatch.setattr(sensor_module, "async_track_time_interval", track)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert len(interval_calls) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    unsubscribe.assert_called_once_with()


@pytest.mark.asyncio
async def test_push_callbacks_after_unload_are_ignored(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Late state, disconnect, and recovery callbacks cannot revive unloaded data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data
    client = mock_gatt_link_client.clients[0]
    original_state = coordinator.data
    assert original_state is not None

    client.stop_gate = asyncio.Event()
    unload_task = hass.async_create_task(
        hass.config_entries.async_unload(entry.entry_id)
    )
    try:
        await client.stop_entered.wait()
        assert client.stop_in_progress
        assert client.active
        client.publish(
            replace(
                DEFAULT_STATE,
                sensors=replace(DEFAULT_STATE.sensors, temperature=29.0),
            )
        )
        client.disconnect()
    finally:
        client.stop_gate.set()

    assert await unload_task
    assert client.stop_calls == 1
    assert not client.active
    assert _state_value(hass, "sensor.thingy_temperature") == STATE_UNAVAILABLE

    client.publish(
        replace(
            DEFAULT_STATE,
            sensors=replace(DEFAULT_STATE.sensors, temperature=30.0),
        )
    )
    client.disconnect()
    client.publish(
        replace(
            DEFAULT_STATE,
            sensors=replace(DEFAULT_STATE.sensors, temperature=31.0),
        )
    )
    await hass.async_block_till_done()

    assert coordinator.data is original_state
    assert coordinator.last_update_success
    assert _state_value(hass, "sensor.thingy_temperature") == STATE_UNAVAILABLE

    create_task = Mock()
    monkeypatch.setattr(hass, "async_create_task", create_task)
    coordinator._async_handle_device_discovered(
        cast(BluetoothServiceInfoBleak, Mock()),
        cast(BluetoothChange, Mock()),
    )
    coordinator._async_retry_connection(dt_util.utcnow())
    create_task.assert_not_called()


@pytest.mark.asyncio
async def test_poll_failure_marks_sensor_unavailable_then_recovers(
    hass: HomeAssistant,
    mock_gatt_link_client: FakeGattLinkClientFactory,
) -> None:
    """A transient polling failure marks sensors unavailable until the next read."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thingy",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        options={
            CONF_CONNECTION_MODE: CONNECTION_MODE_POLL_AND_DISCONNECT,
            CONF_SCAN_INTERVAL: 37,
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data
    entity_id = "sensor.thingy_temperature"
    assert _state_value(hass, entity_id) == "20.0"

    mock_gatt_link_client.poll_error = GattConnectionError("temporary read failure")
    await coordinator.async_refresh()

    assert not coordinator.last_update_success
    assert _state_value(hass, entity_id) == STATE_UNAVAILABLE
    assert _state_value(hass, "sensor.thingy_connection_status") == "unavailable"
    assert _state_value(hass, "sensor.thingy_data_freshness") == "stale"
    assert _state_value(hass, "sensor.thingy_last_error") == "connection_failed"
    assert mock_gatt_link_client.outstanding_operations == 0
    assert mock_gatt_link_client.active_clients == ()

    mock_gatt_link_client.poll_error = None
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert _state_value(hass, entity_id) == "20.0"
    assert _state_value(hass, "sensor.thingy_connection_status") == "available"
    assert _state_value(hass, "sensor.thingy_data_freshness") == "fresh"
    assert _state_value(hass, "sensor.thingy_last_error") == "none"
    assert _state_value(hass, "sensor.thingy_reconnect_count") == "0"
    assert mock_gatt_link_client.outstanding_operations == 0
    assert mock_gatt_link_client.active_clients == ()
    assert await hass.config_entries.async_unload(entry.entry_id)
