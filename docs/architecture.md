# Architecture

This document is the integration implementation guide for maintainers and contributors.

![GATT Link Home Assistant architecture overview](images/gatt-link-ha-architecture-overview.jpeg)

## Product scope
GATT Link connects supported Bluetooth devices into Home Assistant through the `gatt-link-ble` library. The integration is responsible for discovery, config flow, entity lifecycle, translations, diagnostics, and repair handling.

## Core responsibilities
- Bluetooth discovery and config flow
- coordinator-driven push, interval polling, and advertisement-triggered polling
- sensor entity creation and registry hygiene
- availability, freshness, and connection lifecycle diagnostics
- diagnostics redaction and repair issue handling
- Home Assistant metadata and marketplace readiness

## Key files
- `custom_components/gatt_link/__init__.py`
- `custom_components/gatt_link/config_flow.py`
- `custom_components/gatt_link/coordinator.py`
- `custom_components/gatt_link/entity.py`
- `custom_components/gatt_link/sensor.py`
- `custom_components/gatt_link/diagnostics.py`
- `custom_components/gatt_link/repairs.py`

Diagnostic-category sensors expose connection status, data freshness, last successful communication, last error, reconnect count, and data age. They remain available when device measurement entities are unavailable.

## HA compatibility
HACS metadata sets the minimum Home Assistant version to 2026.11. The project requires Python 3.14.2 or newer and uses strict typing and code quality checks.

## Verification
The project validates with:

```bash
uv sync --dev
uv run ruff format --check .
uv run ruff check .
uv run mypy custom_components tests
uv run pytest
```
