# Copilot Instructions for gatt-link-ha

## Repository purpose and architecture

GATT Link is a Home Assistant custom integration for Nordic Thingy and compatible Bluetooth SIG Environmental Sensing devices. `custom_components/gatt_link/` contains all integration code.

- `gatt-link-ble` is the BLE boundary: discovery data, client lifecycle, GATT access, characteristic reads, notifications, and payload parsing belong there. Do not add direct BLE parsing or a new BLE dependency to the integration.
- `coordinator.py` owns the `GattLinkCoordinator`, config-entry runtime state, push/poll connection modes, refresh and recovery behavior, stale-data tracking, and translated lifecycle failures.
- `__init__.py` creates and stores the coordinator, forwards the sensor platform, and reloads entries on option changes or entity-registry changes.
- `config_flow.py` filters automatic setup by supported advertised services; manual setup and reconfiguration accept a MAC address and validate it before creating/updating an entry.
- `sensor.py` defines measurement and diagnostic sensors from entity descriptions and adds entities dynamically from `GattDeviceState.supported_features`. When data is unavailable initially, registered entity IDs are retained.
- `entity.py` provides the shared coordinator and device-registry behavior. Diagnostic sensors override availability so lifecycle information remains visible.
- `diagnostics.py` exports config-entry and lifecycle state and redacts `address` and `unique_id`.
- `repairs.py` creates Home Assistant issue-registry guidance for Bluetooth proxy connection-slot exhaustion.

The implementation guide is `docs/architecture.md`; contributor scope is summarized in `docs/README.md`.

## BLE and Home Assistant conventions

- Keep integration code under `custom_components/gatt_link/`; use `PLATFORMS = (Platform.SENSOR,)` and typed config entries (`GattLinkConfigEntry = ConfigEntry[GattLinkCoordinator]`) for config-entry runtime data.
- Preserve all connection modes: `push` uses a persistent `GattLinkClient` and notifications; `poll_and_disconnect` polls on its configured interval; `advertisement_triggered` passively waits for a connectable advertisement, then polls once and disconnects, with no startup refresh or interval polling and a five-hour cooldown.
- Resolve BLE devices through Home Assistant's Bluetooth APIs and `format_mac(address)`. Normalize addresses rather than comparing raw strings.
- Automatic Bluetooth setup recognizes Thingy UUID `ef680100-9b35-4933-9b10-52ffa9740042`, Environmental Sensing UUID `0000181a-0000-1000-8000-00805f9b34fb`, and Battery Service UUID `0000180f-0000-1000-8000-00805f9b34fb`; manual setup accepts a MAC address without that advertisement filter. `gatt-link-ble` inspects actual GATT services after connecting and determines available characteristics there, so don't add unadvertised services to the Bluetooth manifest.
- Sensor descriptions use Home Assistant entity descriptions, translation keys, device classes, units, state classes, and characteristic UUID sets. Add user-facing names and enum state labels to both `strings.json` and `translations/en.json`.
- Data timestamps reflect successful communication, not failed polls or retained reconnect state. Diagnostic data age updates independently on a 30-second timer.
- Options changing connection mode or polling interval reload the config entry. Polling intervals must be positive integer seconds.
- Diagnostics and logs must not expose raw Bluetooth addresses or unique IDs. `TO_REDACT` covers config-entry addresses and `unique_id`.

## Build and test commands

This project uses `uv`; do not use raw `pip`.

```bash
# Create or update the environment
uv sync --dev

# Run format and lint checks
uv run ruff format --check .
uv run ruff check .

# Run strict type checking
uv run mypy custom_components tests

# Run the full test suite
uv run pytest
```

Run one test file or one test:

```bash
uv run pytest tests/test_sensor.py
uv run pytest tests/test_sensor.py::test_push_updates_sensor_and_availability
uv run pytest tests/test_config_flow.py::test_manual_flow_filters_unsupported_devices
```

CI also runs locked dependencies and enforces 95% coverage:

```bash
uv run --locked pytest --cov=custom_components.gatt_link \
  --cov-report=term-missing \
  --cov-report=json:/tmp/gatt-link-coverage.json \
  --cov-fail-under=95
```

Before finishing a code change, run `uv sync --dev` followed by Ruff formatting, Ruff linting, strict mypy, and pytest. CI validation also uses the Home Assistant hassfest and HACS actions for integration metadata.

## Testing conventions

- Tests use `pytest-homeassistant-custom-component`, pytest async support, and fixtures in `tests/conftest.py`.
- Mock the integration BLE boundary through `FakeGattLinkClientFactory`; `mock_gatt_link_client` patches `GattLinkClient` and Home Assistant's Bluetooth device lookup.
- Reuse `tests/helpers.py` for default `GattDeviceState`, sensor features, push callbacks, poll behavior, and shutdown gates.
- Prefer focused tests for a changed behavior: config flow in `test_config_flow.py`, setup/coordinator lifecycle in `test_init.py`, sensors and diagnostics in `test_sensor.py`, redaction in `test_diagnostics.py`, and repairs in `test_repairs.py`.

## Releases and metadata

- Use Conventional Commits. `python-semantic-release` updates `project.version` in `pyproject.toml`, `manifest.json`, and `uv.lock`, then creates GitHub tags/releases. This integration is not published to PyPI.
- Keep `hacs.json`, `manifest.json`, Home Assistant minimum version, supported service UUIDs, entity translations, and integration version metadata consistent.
