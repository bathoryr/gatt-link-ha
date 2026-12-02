"""Coordinate GATT Link BLE updates with Home Assistant."""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import override

from bleak.backends.device import BLEDevice
from gatt_link_ble import (
    ConnectionMode,
    GattConnectionError,
    GattDeviceState,
    GattLinkClient,
    GattLinkError,
    GattSensorData,
)
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import (
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .const import (
    ADVERTISEMENT_POLL_COOLDOWN_SECONDS,
    CONF_ADDRESS,
    CONF_CONNECTION_MODE,
    CONF_SCAN_INTERVAL,
    CONNECTION_MODE_ADVERTISEMENT_TRIGGERED,
    CONNECTION_MODE_POLL_AND_DISCONNECT,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .repairs import (
    async_delete_proxy_slots_issue,
    async_handle_connection_error,
)

_LOGGER = logging.getLogger(__name__)
CONNECTION_RETRY_INTERVAL = timedelta(seconds=30)


class GattLinkCoordinator(TimestampDataUpdateCoordinator[GattDeviceState]):
    """Fetch sensor state and manage the BLE connection lifecycle."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the coordinator from a config entry."""
        self._config_entry = config_entry
        address = config_entry.data.get(CONF_ADDRESS)
        if not isinstance(address, str):
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="invalid_address",
            )
        self.address = format_mac(address)
        self.device_name = config_entry.title

        configured_mode = config_entry.options.get(
            CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE
        )
        self.advertisement_triggered = (
            configured_mode == CONNECTION_MODE_ADVERTISEMENT_TRIGGERED
        )
        try:
            self.connection_mode = ConnectionMode(
                CONNECTION_MODE_POLL_AND_DISCONNECT
                if self.advertisement_triggered
                else configured_mode
            )
        except ValueError as err:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="invalid_connection_mode",
            ) from err

        self._scan_interval = config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        if type(self._scan_interval) is not int or self._scan_interval < 1:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="invalid_scan_interval",
            )

        self._client: GattLinkClient | None = None
        self._push_start_task: asyncio.Task[None] | None = None
        self._push_started = False
        self._shutdown = False
        self._unavailable_logged = False
        self._connection_status = "starting"
        self._last_successful_communication: datetime | None = None
        self._last_error = "none"
        self._reconnect_count = 0
        self._has_connected_once = False
        self._connection_recovery_pending = False
        self._push_callback_last_updated: datetime | None = None
        self._unsub_freshness_check: Callable[[], None] | None = None
        self._unsub_bluetooth_callback: Callable[[], None] | None = None
        self._unsub_connection_retry: Callable[[], None] | None = None

        update_interval = (
            timedelta(seconds=self._scan_interval)
            if (
                self.connection_mode is ConnectionMode.POLL_AND_DISCONNECT
                and not self.advertisement_triggered
            )
            else None
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=update_interval,
            always_update=(self.connection_mode is ConnectionMode.POLL_AND_DISCONNECT),
        )

    def start_freshness_check(self) -> None:
        """Track freshness after the first successful coordinator refresh."""
        freshness_check_interval = (
            ADVERTISEMENT_POLL_COOLDOWN_SECONDS
            if self.advertisement_triggered
            else self._scan_interval
        )
        if (
            self.connection_mode is ConnectionMode.POLL_AND_DISCONNECT
            and self._unsub_freshness_check is None
        ):
            self._unsub_freshness_check = async_track_time_interval(
                self.hass,
                self._async_check_data_freshness,
                timedelta(seconds=freshness_check_interval),
            )

    def start_connection_recovery(self) -> None:
        """Retry startup when Bluetooth sees the configured device again."""
        if self.advertisement_triggered:
            _LOGGER.debug(
                "Waiting for a passive connectable advertisement from %s",
                self.device_name,
            )
            return
        _LOGGER.debug(
            "Registering connectable-device discovery callback for %s (mode=%s)",
            self.device_name,
            self.connection_mode.value,
        )
        self._unsub_bluetooth_callback = bluetooth.async_register_callback(
            self.hass,
            self._async_handle_device_discovered,
            {"address": self.address.upper(), "connectable": True},
            bluetooth.BluetoothScanningMode.ACTIVE,
            replay=bluetooth.BluetoothCallbackReplay.NEWEST_FIRST,
        )
        if self.connection_mode is ConnectionMode.PUSH:
            self._unsub_connection_retry = async_track_time_interval(
                self.hass,
                self._async_retry_connection,
                CONNECTION_RETRY_INTERVAL,
            )
            _LOGGER.debug(
                "Scheduled fallback connection retries for %s every %s",
                self.device_name,
                CONNECTION_RETRY_INTERVAL,
            )

    @property
    def data_is_fresh(self) -> bool:
        """Return whether the latest polled state is within its freshness window."""
        if self.connection_mode is not ConnectionMode.POLL_AND_DISCONNECT:
            return True
        if self.last_update_success_time is None:
            return False
        freshness_window = (
            ADVERTISEMENT_POLL_COOLDOWN_SECONDS * 2
            if self.advertisement_triggered
            else self._scan_interval * 2
        )
        return dt_util.utcnow() - self.last_update_success_time <= timedelta(
            seconds=freshness_window
        )

    @property
    def connection_status(self) -> str:
        """Return the latest connection lifecycle state."""
        return self._connection_status

    @property
    def data_freshness(self) -> str:
        """Return whether the latest sensor data is fresh, stale, or unknown."""
        if self._last_successful_communication is None:
            return "unknown"
        if (
            not self.last_update_success
            or not self.data_is_fresh
            or self._connection_status in {"reconnecting", "unavailable"}
        ):
            return "stale"
        return "fresh"

    @property
    def last_successful_communication(self) -> datetime | None:
        """Return the timestamp of the most recent valid device state."""
        return self._last_successful_communication

    @property
    def last_error(self) -> str:
        """Return a stable, non-sensitive error code for the latest failure."""
        return self._last_error

    @property
    def reconnect_count(self) -> int:
        """Return successful recoveries since this coordinator was created."""
        return self._reconnect_count

    @property
    def data_age_seconds(self) -> int | None:
        """Return seconds since the latest valid device state, if available."""
        if self._last_successful_communication is None:
            return None
        return max(
            0,
            int(
                (dt_util.utcnow() - self._last_successful_communication).total_seconds()
            ),
        )

    @callback
    def _async_check_data_freshness(self, _now: datetime) -> None:
        """Refresh entity availability when polled data becomes stale."""
        if not self._shutdown and not self.data_is_fresh:
            self.async_update_listeners()

    @override
    async def _async_update_data(self) -> GattDeviceState:
        """Connect to the device and return its latest sensor state."""
        if self.connection_mode is ConnectionMode.POLL_AND_DISCONNECT:
            ble_device = self._get_live_ble_device()
            if ble_device is None:
                self._set_connection_error("unavailable", "device_unavailable")
                self._log_unavailable()
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="bluetooth_device_unavailable",
                )

            self._connection_status = "connecting"
            client = GattLinkClient(
                ble_device,
                mode=ConnectionMode.POLL_AND_DISCONNECT,
                name=self.device_name,
            )
            _LOGGER.debug(
                "Starting poll-and-disconnect client for %s",
                self.device_name,
            )
            try:
                state = await client.poll()
            except GattLinkError as err:
                _LOGGER.debug(
                    "Poll failed for %s (%s)",
                    self.device_name,
                    type(err).__name__,
                )
                if isinstance(err, GattConnectionError):
                    self._set_connection_error("unavailable", "connection_failed")
                    self._log_unavailable()
                else:
                    self._set_connection_error("unavailable", "read_failed")
                async_handle_connection_error(self.hass, self._config_entry, err)
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="read_failed",
                ) from err
            except Exception:
                self._set_connection_error("unavailable", "read_failed")
                self._log_unavailable()
                raise
            self._record_success()
            self._log_recovered()
            _LOGGER.debug("Poll succeeded for %s", self.device_name)
            async_delete_proxy_slots_issue(self.hass, self._config_entry)
            self.start_freshness_check()
            self._stop_connection_recovery()
            return state

        if self._client is None:
            ble_device = self._get_live_ble_device()
            if ble_device is None:
                if not self._unavailable_logged:
                    self._log_ble_reachability_diagnostics()
                self._set_connection_error("unavailable", "device_unavailable")
                self._log_unavailable()
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="bluetooth_device_unavailable",
                )
            self._connection_status = (
                "reconnecting" if self._connection_recovery_pending else "connecting"
            )
            client = GattLinkClient(
                self._get_ble_device_for_reconnect,
                mode=ConnectionMode.PUSH,
                name=self.device_name,
                state_callback=self._handle_state_update,
                disconnect_callback=self._handle_disconnect,
            )
            _LOGGER.debug("Starting PUSH client for %s", self.device_name)
            self._push_started = True
            self._push_callback_last_updated = None
            start_task = self._config_entry.async_create_task(
                self.hass,
                client.start(),
                f"Start GATT Link client for {self.device_name}",
            )
            self._push_start_task = start_task
            try:
                await start_task
            except GattLinkError as err:
                self._push_started = False
                _LOGGER.debug(
                    "PUSH client start failed for %s (%s)",
                    self.device_name,
                    type(err).__name__,
                )
                if isinstance(err, GattConnectionError):
                    self._set_connection_error("unavailable", "connection_failed")
                    self._log_unavailable()
                else:
                    self._set_connection_error("unavailable", "read_failed")
                async_handle_connection_error(self.hass, self._config_entry, err)
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="connection_failed",
                ) from err
            except Exception:
                self._push_started = False
                self._set_connection_error("unavailable", "connection_failed")
                self._log_unavailable()
                raise
            finally:
                if self._push_start_task is start_task:
                    self._push_start_task = None
            self._client = client
            self._connection_status = (
                "connected"
                if self.connection_mode is ConnectionMode.PUSH
                else "available"
            )
            self._last_error = "none"
            self._log_recovered()
            _LOGGER.debug("PUSH client started for %s", self.device_name)
            async_delete_proxy_slots_issue(self.hass, self._config_entry)
            self._stop_connection_recovery()

        return self._client.state

    @callback
    def _async_handle_device_discovered(
        self,
        service_info: BluetoothServiceInfoBleak,
        _change: BluetoothChange,
    ) -> None:
        """Retry setup as soon as HA sees the configured connectable device."""
        if self._shutdown:
            return
        _LOGGER.debug(
            "HA discovery callback for %s (change=%s, connectable=%s, "
            "rssi=%s); requesting refresh",
            self.device_name,
            _change,
            service_info.connectable,
            service_info.rssi,
        )
        if (
            service_info.connectable
            and format_mac(service_info.address) == self.address
        ):
            _LOGGER.debug(
                "Matched connectable BLEDevice from discovery callback for %s",
                self.device_name,
            )
        else:
            _LOGGER.debug(
                "Discovery callback for %s did not match (connectable=%s)",
                self.device_name,
                service_info.connectable,
            )
            return
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _async_retry_connection(self, _now: datetime) -> None:
        """Retry push startup periodically if a discovery event was missed."""
        if not self._shutdown and self._client is None:
            _LOGGER.debug(
                "PUSH fallback retry fired for %s; requesting refresh",
                self.device_name,
            )
            self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _stop_connection_recovery(self) -> None:
        """Stop startup retries after the first successful connection or poll."""
        if self._unsub_bluetooth_callback is not None:
            self._unsub_bluetooth_callback()
            self._unsub_bluetooth_callback = None
        if self._unsub_connection_retry is not None:
            self._unsub_connection_retry()
            self._unsub_connection_retry = None
        _LOGGER.debug("Stopped startup recovery for %s", self.device_name)

    @callback
    def _get_live_ble_device(self) -> BLEDevice | None:
        """Return Home Assistant's current BLE device for this address."""
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass,
            self.address,
            connectable=True,
        )
        connectable_lookup = ble_device is not None
        discovered_lookup = False
        discovered_count = 0

        if ble_device is None:
            discovered_services = bluetooth.async_discovered_service_info(
                self.hass,
                connectable=True,
            )
            discovered_services = list(discovered_services)
            discovered_count = len(discovered_services)
            for service_info in discovered_services:
                if format_mac(service_info.address) == self.address:
                    ble_device = service_info.device
                    discovered_lookup = True
                    break

        resolution_source = (
            "connectable lookup"
            if connectable_lookup
            else "discovered devices"
            if discovered_lookup
            else None
        )
        if ble_device is not None and _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Bluetooth resolved %s via %s",
                self.device_name,
                resolution_source,
            )
        elif ble_device is None and _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Bluetooth could not resolve %s (discovered devices checked: %s)",
                self.device_name,
                discovered_count,
            )
            scanner_devices = bluetooth.async_scanner_devices_by_address(
                self.hass,
                self.address,
                connectable=False,
            )
            advertisement = bluetooth.async_last_service_info(
                self.hass,
                self.address,
                connectable=False,
            )
            connectable_advertisement = bluetooth.async_last_service_info(
                self.hass,
                self.address,
                connectable=True,
            )
            _LOGGER.debug(
                "HA scanner history for %s: advertisement=%s "
                "(reported_connectable=%s), connectable_history=%s",
                self.device_name,
                "present" if advertisement is not None else "absent",
                advertisement.connectable if advertisement is not None else None,
                "present" if connectable_advertisement is not None else "absent",
            )
            _LOGGER.debug(
                "HA scanners seeing %s: %s",
                self.device_name,
                [
                    (
                        f"#{index}(scanner_connectable="
                        f"{scanner_device.scanner.connectable}, "
                        f"scanning={scanner_device.scanner.scanning}, "
                        f"rssi={scanner_device.advertisement.rssi})"
                    )
                    for index, scanner_device in enumerate(scanner_devices, start=1)
                ],
            )
        return ble_device

    @callback
    def _log_ble_reachability_diagnostics(self) -> None:
        """Log why Home Assistant cannot currently resolve a connectable device."""
        diagnostics_fn = getattr(
            bluetooth, "async_address_reachability_diagnostics", None
        )
        intent_type = getattr(bluetooth, "BluetoothReachabilityIntent", None)
        if not callable(diagnostics_fn) or intent_type is None:
            _LOGGER.debug("Bluetooth reachability diagnostics are unavailable")
            return

        try:
            diagnostics = diagnostics_fn(
                self.hass,
                self.address,
                intent_type.CONNECTION,
            )
        except Exception as err:
            _LOGGER.debug(
                "Unable to collect Bluetooth reachability diagnostics (%s)",
                type(err).__name__,
            )
            return

        _LOGGER.warning("Bluetooth reachability diagnostics: %s", diagnostics)

    @callback
    def _get_ble_device_for_reconnect(self) -> BLEDevice:
        """Resolve a currently connectable device for a GATT connection."""
        if (ble_device := self._get_live_ble_device()) is None:
            self._set_connection_error("unavailable", "device_unavailable")
            self.async_update_listeners()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="bluetooth_device_unavailable",
            )
        return ble_device

    @callback
    def _set_connection_error(self, status: str, error: str) -> None:
        """Record a stable connection state for a failed operation."""
        self._connection_status = status
        self._last_error = error

    @callback
    def _record_success(self, communication_timestamp: datetime | None = None) -> bool:
        """Record communication if its timestamp advances from the last success."""
        timestamp = (
            communication_timestamp
            if communication_timestamp is not None
            else dt_util.utcnow()
        )
        if (
            communication_timestamp is not None
            and self._last_successful_communication is not None
            and communication_timestamp <= self._last_successful_communication
        ):
            return False
        if self._connection_recovery_pending and self._has_connected_once:
            self._reconnect_count += 1
            self._connection_recovery_pending = False
        self._has_connected_once = True
        self._connection_status = (
            "connected" if self.connection_mode is ConnectionMode.PUSH else "available"
        )
        self._last_successful_communication = timestamp
        self._last_error = "none"
        return True

    @callback
    def _log_unavailable(self) -> None:
        """Log an offline transition once."""
        if not self._unavailable_logged:
            _LOGGER.warning(
                "%s is offline: Bluetooth connection unavailable", self.device_name
            )
            self._unavailable_logged = True

    @callback
    def _log_recovered(self) -> None:
        """Log a recovery transition once."""
        if self._unavailable_logged:
            _LOGGER.info(
                "%s is online: Bluetooth connection recovered", self.device_name
            )
            self._unavailable_logged = False

    @callback
    def _publish_state_without_success(self, state: GattDeviceState) -> None:
        """Publish metadata or retained state without marking sensor success."""
        self.data = state
        self.async_update_listeners()

    @callback
    def _handle_state_update(self, state: GattDeviceState) -> None:
        """Publish PUSH states and record only actual sensor communication."""
        if not self._push_started or self._shutdown:
            return

        communication_received = False
        if self._push_callback_last_updated is None:
            self._push_callback_last_updated = state.last_updated
            communication_received = (
                state.sensors != GattSensorData()
                and self._record_success(state.last_updated)
            )
        elif state.last_updated != self._push_callback_last_updated:
            self._push_callback_last_updated = state.last_updated
            communication_received = self._record_success(state.last_updated)

        if communication_received:
            self._log_recovered()
            async_delete_proxy_slots_issue(self.hass, self._config_entry)
            self.async_set_updated_data(state)
        else:
            self._publish_state_without_success(state)

    @callback
    def _handle_disconnect(self) -> None:
        """Mark push entities unavailable while the client reconnects."""
        if self._shutdown:
            return
        self._connection_status = "reconnecting"
        self._last_error = "connection_lost"
        self._push_callback_last_updated = None
        self._connection_recovery_pending = True
        self._log_unavailable()
        self.async_set_update_error(
            UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="connection_lost",
            )
        )

    async def async_shutdown(self) -> None:
        """Stop the BLE client and coordinator refresh tasks."""
        self._shutdown = True
        self._connection_status = "unavailable"
        self._last_error = "none"
        try:
            self._stop_connection_recovery()
            if self._unsub_freshness_check is not None:
                self._unsub_freshness_check()
            if self._push_start_task is not None:
                self._push_start_task.cancel()
                await asyncio.gather(self._push_start_task, return_exceptions=True)
            if self._client is not None:
                stop_task = self._config_entry.async_create_task(
                    self.hass,
                    self._client.stop(),
                    f"Stop GATT Link client for {self.device_name}",
                )
                try:
                    await asyncio.shield(stop_task)
                except asyncio.CancelledError:
                    await stop_task
                    raise
        finally:
            await super().async_shutdown()


type GattLinkConfigEntry = ConfigEntry[GattLinkCoordinator]
