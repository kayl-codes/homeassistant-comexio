"""The backup sensor and the backup fields of the options form."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.helpers.entity import Entity
import pytest

from custom_components.comexio import SERVER_LEVEL_UNIQUE_ID_SUFFIXES
from custom_components.comexio.config_backup import PROBLEM_NOT_ABSOLUTE, PROBLEM_NOT_ALLOWED, StoredBackup
from custom_components.comexio.const import (
    CONF_CONFIG_BACKUP_DIRECTORY,
    CONFIG_BACKUP_MAX_COUNT_CHOICES,
    CONFIG_BACKUP_MAX_COUNT_DEFAULT,
    config_backup_signal,
)
from custom_components.comexio.options_flow import ComexioOptionsFlow
from custom_components.comexio.sensor import ComexioConfigBackupSensor

SERVER = "iosrv1"
TAKEN = datetime(2026, 12, 19, 8, 30, 15, tzinfo=UTC)
ABSOLUTE = str(Path(__file__).resolve().parent)  # absolute on every platform


def _sensor(last: StoredBackup | None) -> ComexioConfigBackupSensor:
    coordinator = SimpleNamespace(config_backup=SimpleNamespace(last=last, async_load=AsyncMock()), server_id=SERVER)
    return ComexioConfigBackupSensor(coordinator, SERVER)  # type: ignore[arg-type]


def test_the_sensor_is_unknown_until_the_first_backup() -> None:
    sensor = _sensor(None)

    assert sensor.native_value is None
    assert sensor.extra_state_attributes is None


def test_the_sensor_shows_the_moment_and_the_file() -> None:
    sensor = _sensor(StoredBackup("/config/comexio_backups/x.cfg", TAKEN, 852_000, "11.1.5"))

    assert sensor.native_value == TAKEN
    assert sensor.extra_state_attributes == {
        "path": "/config/comexio_backups/x.cfg",
        "size": 852_000,
        "version": "11.1.5",
    }


def test_the_sensor_is_a_diagnostic_timestamp_with_a_stable_id() -> None:
    sensor = _sensor(None)

    assert sensor.device_class == SensorDeviceClass.TIMESTAMP
    assert sensor.entity_category == EntityCategory.DIAGNOSTIC
    assert sensor.unique_id == f"comexio_{SERVER}_config_backup"
    assert "path" in sensor._unrecorded_attributes  # the path is not history


def test_the_orphan_cleanup_keeps_the_sensor() -> None:
    assert "config_backup" in SERVER_LEVEL_UNIQUE_ID_SUFFIXES


def test_the_count_choices_hold_the_default() -> None:
    assert CONFIG_BACKUP_MAX_COUNT_DEFAULT in CONFIG_BACKUP_MAX_COUNT_CHOICES


# --- the options form ---


def _flow(allowed: bool = True) -> ComexioOptionsFlow:
    flow = ComexioOptionsFlow(SimpleNamespace(entry_id="e1", data={}, options={}))
    elsewhere = Path(ABSOLUTE).parent / "ha_config"  # a configuration directory that does not hold ABSOLUTE
    config = SimpleNamespace(is_allowed_path=lambda _path: allowed, path=lambda *parts: str(elsewhere.joinpath(*parts)))

    async def run(function: Any, *args: Any) -> Any:
        return function(*args)

    flow.hass = SimpleNamespace(config=config, async_add_executor_job=run)  # type: ignore[assignment]
    return flow


def _validate(flow: ComexioOptionsFlow, user_input: dict) -> dict:
    errors: dict = {}
    asyncio.run(flow._async_validate_backup_directory(user_input, errors))
    return errors


@pytest.mark.parametrize(
    ("directory", "allowed", "errors"),
    [
        (ABSOLUTE, True, {}),
        (f"  {ABSOLUTE}  ", True, {}),
        ("", True, {}),
        ("   ", False, {}),  # blank means the default: nothing to refuse
        (None, True, {}),
        ("backups", True, {CONF_CONFIG_BACKUP_DIRECTORY: PROBLEM_NOT_ABSOLUTE}),
        ("../backups", True, {CONF_CONFIG_BACKUP_DIRECTORY: PROBLEM_NOT_ABSOLUTE}),
        (ABSOLUTE, False, {CONF_CONFIG_BACKUP_DIRECTORY: PROBLEM_NOT_ALLOWED}),
    ],
)
def test_the_directory_must_be_absolute_and_allowed(directory: str | None, allowed: bool, errors: dict) -> None:
    user_input = {CONF_CONFIG_BACKUP_DIRECTORY: directory}

    assert _validate(_flow(allowed), user_input) == errors


def test_the_directory_is_saved_trimmed_and_a_missing_field_is_left_alone() -> None:
    user_input = {CONF_CONFIG_BACKUP_DIRECTORY: f"  {ABSOLUTE}  "}
    _validate(_flow(), user_input)

    assert user_input[CONF_CONFIG_BACKUP_DIRECTORY] == ABSOLUTE
    assert _validate(_flow(False), {}) == {}


def test_the_options_form_does_not_resolve_the_path_on_the_event_loop() -> None:
    flow = _flow()
    flow.hass.async_add_executor_job = AsyncMock(return_value=None)  # type: ignore[method-assign]

    _validate(flow, {CONF_CONFIG_BACKUP_DIRECTORY: ABSOLUTE})

    flow.hass.async_add_executor_job.assert_awaited_once()


def test_a_sensor_write_follows_the_signal() -> None:
    sensor = _sensor(None)
    sensor.hass = MagicMock()
    sensor.async_on_remove = MagicMock()
    sensor.async_write_ha_state = MagicMock()
    with (
        patch("custom_components.comexio.sensor.async_dispatcher_connect") as connect,
        patch.object(Entity, "async_added_to_hass", AsyncMock()),
    ):
        asyncio.run(sensor.async_added_to_hass())

    connect.assert_called_once()
    assert connect.call_args.args[1] == config_backup_signal(SERVER)
    sensor.coordinator.config_backup.async_load.assert_awaited_once()
    assert connect.call_args.args[2] == sensor.async_write_ha_state  # the signal writes the state
