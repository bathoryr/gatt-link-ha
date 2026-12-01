"""Config flow for the GATT Link integration."""

import re
from typing import Any, override

import probatio
from gatt_link_ble.const import BATTERY_SERVICE_UUID
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ADDRESS,
    CONF_CONNECTION_MODE,
    CONF_SCAN_INTERVAL,
    CONNECTION_MODE_ADVERTISEMENT_TRIGGERED,
    CONNECTION_MODE_POLL_AND_DISCONNECT,
    CONNECTION_MODE_PUSH,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

SUPPORTED_SERVICE_UUIDS = frozenset(
    {
        BATTERY_SERVICE_UUID,
        "ef680100-9b35-4933-9b10-52ffa9740042",
        "0000181a-0000-1000-8000-00805f9b34fb",
    }
)
_MAC_ADDRESS_PATTERN = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\Z")


class GattLinkConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle GATT Link device setup."""

    VERSION = 1

    _address: str | None
    _name: str | None

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle Bluetooth discovery."""
        if not _is_supported_device(discovery_info):
            return self.async_abort(reason="no_devices_found")
        return await self._async_prepare_device(discovery_info)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow adding a device by its Bluetooth address."""
        if user_input is not None:
            address = _normalize_address(user_input.get(CONF_ADDRESS))
            if address is None:
                return self.async_show_form(
                    step_id="user",
                    data_schema=_address_schema(),
                    errors={"base": "invalid_address"},
                )
            return await self._async_prepare_address(
                address,
                _discovered_device_name(self.hass, address),
            )

        return self.async_show_form(
            step_id="user",
            data_schema=_address_schema(),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow replacing the configured Bluetooth device."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            address = _normalize_address(user_input.get(CONF_ADDRESS))
            if address is None:
                return self.async_show_form(
                    step_id="reconfigure",
                    data_schema=_address_schema(),
                    errors={"base": "invalid_address"},
                    description_placeholders={"name": entry.title},
                )

            configured_entry = (
                self.hass.config_entries.async_entry_for_domain_unique_id(
                    DOMAIN, address
                )
            )
            if (
                configured_entry is not None
                and configured_entry.entry_id != entry.entry_id
            ):
                return self.async_show_form(
                    step_id="reconfigure",
                    data_schema=_address_schema(),
                    errors={"base": "already_configured"},
                    description_placeholders={"name": entry.title},
                )

            name = _discovered_device_name(self.hass, address) or address
            return self.async_update_reload_and_abort(
                entry,
                unique_id=address,
                title=name,
                data={CONF_ADDRESS: address},
            )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_address_schema(),
            description_placeholders={"name": entry.title},
        )

    async def _async_prepare_device(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Set up device identity and ask for confirmation."""
        return await self._async_prepare_address(
            discovery_info.address,
            discovery_info.name,
        )

    async def _async_prepare_address(
        self,
        address: str,
        name: str | None = None,
    ) -> ConfigFlowResult:
        """Set up device identity and ask for confirmation."""
        normalized_address = _normalize_address(address)
        if normalized_address is None:
            return self.async_abort(reason="invalid_device")
        self._address = normalized_address
        self._name = name or normalized_address
        await self.async_set_unique_id(normalized_address)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding the discovered device."""
        if self._address is None:
            return self.async_abort(reason="invalid_device")

        if user_input is not None:
            return self.async_create_entry(
                title=self._name or self._address,
                data={CONF_ADDRESS: self._address},
            )

        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={"name": self._name or self._address},
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return GattLinkOptionsFlow()


class GattLinkOptionsFlow(OptionsFlow):
    """Configure the device connection mode."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle connection options."""
        if user_input is not None:
            scan_interval = user_input[CONF_SCAN_INTERVAL]
            if (
                isinstance(scan_interval, bool)
                or not isinstance(scan_interval, (int, float))
                or scan_interval < 1
                or scan_interval % 1
            ):
                return self.async_show_form(
                    step_id="init",
                    data_schema=self._options_schema(),
                    errors={"base": "invalid_scan_interval"},
                )

            return self.async_create_entry(
                title="",
                data={
                    CONF_CONNECTION_MODE: user_input[CONF_CONNECTION_MODE],
                    CONF_SCAN_INTERVAL: int(scan_interval),
                },
            )

        return self.async_show_form(
            step_id="init",
            data_schema=self._options_schema(),
        )

    def _options_schema(self) -> probatio.Schema:
        """Build the connection options form schema."""
        return probatio.Schema(
            {
                probatio.Required(
                    CONF_CONNECTION_MODE,
                    default=self.config_entry.options.get(
                        CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE
                    ),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            CONNECTION_MODE_PUSH,
                            CONNECTION_MODE_POLL_AND_DISCONNECT,
                            CONNECTION_MODE_ADVERTISEMENT_TRIGGERED,
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key=CONF_CONNECTION_MODE,
                    )
                ),
                probatio.Required(
                    CONF_SCAN_INTERVAL,
                    default=self.config_entry.options.get(
                        CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        step=1,
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )


def _is_supported_device(discovery_info: BluetoothServiceInfoBleak) -> bool:
    """Check whether an advertisement includes a supported service."""
    return not SUPPORTED_SERVICE_UUIDS.isdisjoint(discovery_info.service_uuids)


def _address_schema() -> probatio.Schema:
    """Build the Bluetooth address form schema."""
    return probatio.Schema(
        {
            probatio.Required(CONF_ADDRESS): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT)
            )
        }
    )


def _normalize_address(value: object) -> str | None:
    """Validate and normalize a colon- or hyphen-delimited Bluetooth address."""
    if not isinstance(value, str):
        return None
    address = value.strip().replace("-", ":")
    if not _MAC_ADDRESS_PATTERN.fullmatch(address):
        return None
    return format_mac(address)


def _discovered_device_name(hass: HomeAssistant, address: str) -> str | None:
    """Return a known device name without requiring a supported advertised service."""
    return next(
        (
            info.name
            for info in async_discovered_service_info(hass, connectable=True)
            if format_mac(info.address) == address and info.name
        ),
        None,
    )
