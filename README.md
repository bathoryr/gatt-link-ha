# GATT Link

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/bathoryr/gatt-link-ha)
[![GitHub release](https://img.shields.io/github/v/release/bathoryr/gatt-link-ha)](https://github.com/bathoryr/gatt-link-ha/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

This project is based on the [original GATT Link integration](https://github.com/infoyouth/gatt-link-ha), which focused on Nordic Thingy environmental sensors. It keeps the GATT Link name and extends support to compatible connectable Bluetooth LE devices with supported GATT characteristics, including battery-profile devices that do not advertise their Battery Service.

Add a device by MAC address or through Bluetooth discovery. The integration connects only when its selected mode calls for it: continuously for Push, on a schedule for Poll and disconnect, or after a fresh connectable advertisement for Advertisement-triggered mode. It exposes supported readings such as temperature, humidity, pressure, eCO2, TVOC, and battery level as Home Assistant entities.

## Quick links

[![Open in Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start?domain=gatt_link)
[![Add Integration via HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?repository=bathoryr/gatt-link-ha)

* **Source & issues:** [GitHub repository](https://github.com/bathoryr/gatt-link-ha) | [Report a bug](https://github.com/bathoryr/gatt-link-ha/issues)

## Installation

1. Install GATT Link from HACS.
2. Restart Home Assistant.
3. Ensure Bluetooth is available through a local adapter or a Home Assistant Bluetooth proxy.
4. Open the setup link above or go to Settings > Devices & services and add the integration.
5. Enter the nearby device's Bluetooth MAC address. Devices advertising a supported service can also be added from Home Assistant's Bluetooth discovery flow.

Setup requires the device's Bluetooth MAC address, but no password or token. To replace the configured device later, enter its new MAC address in the integration's **Reconfigure** action.

## Supported devices and sensors

Supported devices include:

- Nordic Thingy:52 and Thingy:53 devices advertising the Thingy environment service (Thingy:53 support is based on the shared Thingy UUID/parser implementation and still needs broader physical-hardware validation)
- Connectable Bluetooth SIG Environmental Sensing devices that advertise service 0x181A and expose supported characteristics
- Connectable devices that advertise the standard Battery Service (0x180F); devices with an unadvertised battery service can be added by MAC address
- Other connectable devices can be added by MAC address; entities are created for supported characteristics found after connecting, including standard Battery Level when available

Current entities include:

| Entity | Unit / type | Default |
| --- | --- | --- |
| Temperature | °C | Enabled |
| Humidity | % | Enabled |
| Pressure | hPa | Enabled |
| eCO2 | ppm | Enabled |
| TVOC | ppb | Enabled |
| Battery | % | Enabled |
| Illuminance (raw) | Device clear-channel reading; not lux | Disabled |

The raw illuminance value is a device reading and not a calibrated lux value. It is disabled by default; enable it from the entity registry if you need that data.

## Connection modes

The default mode is Push notifications. This keeps the device connected and updates entities when notifications arrive.

Poll and disconnect is also available for lower proxy load. It reads data on a configured interval and then disconnects. The default interval is 300 seconds; it can be changed in the integration's options (minimum 1 second). This is useful when a Bluetooth proxy has limited connection slots.

Advertisement-triggered mode uses passive scanning and waits for a matching connectable advertisement before making one GATT connection, reading the available data, and disconnecting. It has no timed polling or setup-time connection attempt and allows at most one poll every five hours. The polling interval option does not apply. Use this mode for devices that should remain asleep between their own advertisements.

If an ESP32 proxy cannot connect because its connection slots may be in use, the integration raises a repair issue and suggests switching the device to Poll and disconnect or freeing a connection slot. The issue clears after a successful connection.

## Diagnostic entities

The integration adds diagnostic-category entities for connection status, data freshness, last successful communication, last error, reconnect count, and data age. They remain available when ordinary sensor readings are unavailable.

In Push mode, connection status reflects the persistent BLE connection. In Poll and disconnect and Advertisement-triggered modes, **Available** means the most recent poll connected successfully; the BLE connection is closed after each poll. Data freshness is **Stale** when a poll fails, the polling data exceeds two configured intervals (or ten hours in Advertisement-triggered mode), or a Push connection is lost. Data age is shown in seconds and refreshes periodically. The reconnect count tracks successful recoveries since the config entry was loaded.

The battery sensor retains its last successfully read value when other sensor readings become stale or unavailable. Use the last-communication and data-freshness entities to determine how current that value is.

## Troubleshooting

- Device not discovered automatically: enter its MAC address in the integration setup flow; it must be powered, nearby, and connectable.
- Connection fails through an ESP32 proxy: free a connection slot or switch the device to Poll and disconnect.
- Values update less often than expected: check the selected connection mode and polling interval.
- Measurement entities are unavailable: confirm Bluetooth range, adapter availability, and proxy reachability. The battery sensor retains its last reading; check data freshness and last communication to assess it.
- Need diagnostics: use the integration diagnostics export; addresses and IDs are automatically redacted.

## Contributor documentation

For implementation notes and integration architecture details, see [docs/README.md](docs/README.md).

## Removing GATT Link

1. Open Settings > Devices & services.
2. Remove the GATT Link entry for each configured device.
3. If installed through HACS, uninstall the integration there.
4. Restart Home Assistant to complete cleanup.
