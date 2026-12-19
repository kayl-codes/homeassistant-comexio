"""The saved admin session in a real entry: loaded at setup, written at unload, deleted with the entry."""

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.const import DOMAIN
from custom_components.comexio.session_cookie import SessionKeeper

from .conftest import HOST

# Synthetic; a real value is 32 hex characters and as secret as the admin password.
SAVED = "0123456789abcdef0123456789abcdef"
FRESH = "fedcba9876543210fedcba9876543210"


def _key(entry: MockConfigEntry) -> str:
    return f"{DOMAIN}_session_{entry.entry_id}"


def _record(entry: MockConfigEntry, **data: str) -> dict[str, Any]:
    key = _key(entry)
    return {"version": 1, "minor_version": 1, "key": key, "data": data}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_saved_session_of_the_entry_is_offered_to_its_api(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
) -> None:
    hass_storage[_key(mock_config_entry)] = _record(mock_config_entry, cookie=SAVED, host=HOST, username="admin")

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    keeper = mock_comexio_api[0].session_keeper
    assert isinstance(keeper, SessionKeeper)
    assert keeper.take(HOST, "admin") == SAVED


async def test_a_session_saved_for_another_host_is_not_offered(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
) -> None:
    hass_storage[_key(mock_config_entry)] = _record(
        mock_config_entry, cookie=SAVED, host="192.168.1.99", username="admin"
    )

    await _setup(hass, mock_config_entry)

    keeper = mock_comexio_api[0].session_keeper
    assert keeper is not None
    assert keeper.take(HOST, "admin") is None


async def test_a_session_the_api_remembered_is_written_when_the_entry_unloads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
) -> None:
    """A reload builds a new keeper from the store: what the delayed save still holds must be on disk by then."""
    await _setup(hass, mock_config_entry)
    keeper = mock_comexio_api[0].session_keeper
    assert keeper is not None
    keeper.remember(FRESH, HOST, "admin")

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass_storage[_key(mock_config_entry)]["data"] == {"cookie": FRESH, "host": HOST, "username": "admin"}


async def test_a_session_comexio_dropped_is_erased_from_the_store_when_the_entry_unloads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
) -> None:
    """A forget the delayed save has not written yet must not leave the dead cookie for the next start."""
    hass_storage[_key(mock_config_entry)] = _record(mock_config_entry, cookie=SAVED, host=HOST, username="admin")
    await _setup(hass, mock_config_entry)
    keeper = mock_comexio_api[0].session_keeper
    assert keeper is not None
    keeper.forget()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass_storage[_key(mock_config_entry)]["data"] == {}


async def test_removing_the_entry_removes_its_saved_session(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
) -> None:
    hass_storage[_key(mock_config_entry)] = _record(mock_config_entry, cookie=SAVED, host=HOST, username="admin")
    await _setup(hass, mock_config_entry)

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _key(mock_config_entry) not in hass_storage
