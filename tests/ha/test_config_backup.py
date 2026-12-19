"""The configuration backup before an OS update in a real setup: the sensor and the file in the config directory.

The pure parts (file name, rights, pruning, record) are pinned by tests/unit/test_config_backup.py; the start
sequence with a failing backup by tests/unit/test_os_update_install.py.
"""

from pathlib import Path
import shutil
from typing import Any

from aiocomexio import ComexioConnectionError
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.comexio.const import (
    CONF_CONFIG_BACKUP_DIRECTORY,
    CONF_CONFIG_BACKUP_MAX_COUNT,
    DOMAIN,
)
from custom_components.comexio.coordinator import ComexioCoordinator
from custom_components.comexio.os_update_install import _async_back_up

from .conftest import SERVER_ID

ENTITY_ID = f"sensor.{SERVER_ID}_config_backup"
UNIQUE_ID = f"comexio_{SERVER_ID}_config_backup"
CONFIG = b"synthetic configuration, no real data"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> ComexioCoordinator:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


@pytest.fixture(autouse=True)
def clean_backup_directory(hass: HomeAssistant) -> Any:
    """The test configuration directory is shared by all tests: start and leave it without backups."""
    directory = hass.config.path("comexio_backups")
    shutil.rmtree(directory, ignore_errors=True)
    yield
    shutil.rmtree(directory, ignore_errors=True)


def _files(hass: HomeAssistant) -> list[Path]:
    directory = Path(hass.config.path("comexio_backups"))
    return sorted(directory.iterdir()) if directory.exists() else []


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_sensor_is_a_diagnostic_and_unknown_before_the_first_backup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)

    entity = er.async_get(hass).async_get(ENTITY_ID)
    assert entity is not None
    assert (entity.unique_id, entity.entity_category) == (UNIQUE_ID, EntityCategory.DIAGNOSTIC)
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "unknown"


async def test_a_backup_lands_in_the_default_directory_and_the_sensor_follows(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, api_returns: dict[str, Any], mock_comexio_api: Any
) -> None:
    api_returns["download_configuration"] = CONFIG
    coordinator = await _setup(hass, mock_config_entry)

    assert await _async_back_up(coordinator)
    await hass.async_block_till_done()

    (written,) = _files(hass)
    assert written.read_bytes() == CONFIG
    assert written.name.startswith(f"Konfiguration_{SERVER_ID}_")
    assert written.suffix == ".cfg"
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state not in ("unknown", "unavailable")
    assert state.attributes["path"] == str(written)
    assert state.attributes["size"] == len(CONFIG)
    assert state.attributes["version"] in written.name


async def test_only_the_configured_number_of_backups_stays(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, api_returns: dict[str, Any], mock_comexio_api: Any
) -> None:
    api_returns["download_configuration"] = CONFIG
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options={CONF_CONFIG_BACKUP_MAX_COUNT: "1"})
    coordinator = await _setup(hass, mock_config_entry)
    directory = Path(hass.config.path("comexio_backups"))
    directory.mkdir()
    old = directory / f"Konfiguration_{SERVER_ID}_11.1.0_2020-01-01_000000.cfg"
    old.write_bytes(b"old")

    assert await _async_back_up(coordinator)

    assert old not in _files(hass)
    (kept,) = _files(hass)
    assert kept.read_bytes() == CONFIG  # the new backup stays, not the old one


async def test_a_directory_outside_the_allowed_ones_is_not_written_to(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    api_returns: dict[str, Any],
    mock_comexio_api: Any,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    api_returns["download_configuration"] = CONFIG
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options={CONF_CONFIG_BACKUP_DIRECTORY: str(elsewhere)})
    coordinator = await _setup(hass, mock_config_entry)

    assert not await _async_back_up(coordinator)

    assert list(elsewhere.iterdir()) == []
    assert _files(hass) == []


async def test_a_failed_download_writes_nothing_and_leaves_the_sensor_unknown(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, api_returns: dict[str, Any], mock_comexio_api: Any
) -> None:
    api_returns["download_configuration"] = ComexioConnectionError("down")
    coordinator = await _setup(hass, mock_config_entry)

    assert not await _async_back_up(coordinator)
    await hass.async_block_till_done()

    assert _files(hass) == []
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "unknown"


async def test_the_last_backup_is_still_shown_after_a_reload(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, api_returns: dict[str, Any], mock_comexio_api: Any
) -> None:
    api_returns["download_configuration"] = CONFIG
    coordinator = await _setup(hass, mock_config_entry)
    assert await _async_back_up(coordinator)
    await hass.async_block_till_done()
    before = hass.states.get(ENTITY_ID)
    assert before is not None

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    after = hass.states.get(ENTITY_ID)
    assert after is not None
    for attribute in ("path", "size", "version"):
        assert after.attributes[attribute] == before.attributes[attribute]
    assert after.state == before.state
