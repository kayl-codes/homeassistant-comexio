"""IOs Comexio resets to 0 by itself (a key press) are buttons, not switches, in a real setup.

The rule itself (const.io_is_momentary, unsupported_ios.io_platform) is pinned by tests/unit/test_momentary_io.py;
these tests cover what the platforms and the cleanup make of it: the entities, the press, the old switch's removal.
"""

import copy
import logging
from typing import Any
from unittest.mock import patch

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.const import CONF_INCLUDE_OFFLINE_EXTENSIONS, DOMAIN
from tests.common import load_json_fixture

from .conftest import SERVER_ID

# A Multiroom-Server (extension type 32: Next1 is a key press aiocomexio knows) and a Doorstation (type 16:
# Screenshot1 is in const.MOMENTARY_IO_EXCEPTIONS for that type); each also has a plain relay.
MULTIROOM = {
    "extension": {"Id": 9, "Name": "MR", "Identifier": "9009-0001-0002", "TypeId": 32},
    "inoutput": {
        "91": {"Id": 91, "Identifier": "Next1", "InOutputTypeId": 83, "IntIsOutput": 1, "Value": "0", "Active": True},
        "92": {"Id": 92, "Identifier": "Q1", "InOutputTypeId": 84, "IntIsOutput": 1, "Value": "0", "Active": True},
    },
}
DOORSTATION = {
    "extension": {"Id": 10, "Name": "DS1", "Identifier": "9009-0001-0003", "TypeId": 16},
    "inoutput": {
        "101": {
            "Id": 101,
            "Identifier": "Screenshot1",
            "InOutputTypeId": 131,
            "IntIsOutput": 1,
            "Value": "0",
            "Active": True,
        },
        "102": {
            "Id": 102,
            "Identifier": "NameLED1",
            "InOutputTypeId": 84,
            "IntIsOutput": 1,
            "Value": "0",
            "Active": True,
        },
    },
}
IO_TYPES = {type_id: {"binary": True, "min": 0, "max": 1, "unit": "0/1"} for type_id in ("83", "84", "131")}
IO_INPUT_TYPES = {type_id: {"input": False} for type_id in IO_TYPES}

WEBHOOK_URL = f"/api/webhook/comexio_{SERVER_ID}"
NEXT_BUTTON = f"button.{SERVER_ID}_mr_next1"
SCREENSHOT_BUTTON = f"button.{SERVER_ID}_ds1_screenshot1"
KEY_PRESSES = {  # entity_id: (IO id, extension name, identifier) as the press writes them
    NEXT_BUTTON: ("91", "MR", "Next1"),
    SCREENSHOT_BUTTON: ("101", "DS1", "Screenshot1"),
}
RELAYS = (f"switch.{SERVER_ID}_mr_q1", f"switch.{SERVER_ID}_ds1_nameled1")


@pytest.fixture
def api_returns(api_returns: dict[str, Any]) -> dict[str, Any]:
    config = load_json_fixture("config_basic.json")
    # Copies: a test that changes an extension (offline) must not change the constants for the next one.
    config["FubModules"]["1"]["9"] = copy.deepcopy(MULTIROOM)
    config["FubModules"]["1"]["10"] = copy.deepcopy(DOORSTATION)
    return {**api_returns, "get_raw_config": config, "set_value": True}


@pytest.fixture
def api_attributes() -> dict[str, Any]:
    return {
        "io_types": {**load_json_fixture("io_types.json"), **IO_TYPES},
        "io_input_types": {**load_json_fixture("io_input_types.json"), **IO_INPUT_TYPES},
    }


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _entity_ids(hass: HomeAssistant, entry: MockConfigEntry, domain: str) -> set[str]:
    return {
        e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id) if e.domain == domain
    }


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_key_press_is_a_button_and_a_relay_stays_a_switch(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)

    buttons = _entity_ids(hass, mock_config_entry, BUTTON_DOMAIN)
    switches = _entity_ids(hass, mock_config_entry, SWITCH_DOMAIN)
    assert set(KEY_PRESSES) <= buttons
    assert {entity_id.replace("button.", "switch.") for entity_id in KEY_PRESSES}.isdisjoint(switches)
    assert set(RELAYS) <= switches


@pytest.mark.parametrize("entity_id", list(KEY_PRESSES))
async def test_pressing_writes_a_single_one_without_repeating_it(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], entity_id: str
) -> None:
    await _setup(hass, mock_config_entry)
    api = mock_comexio_api[0]
    api.set_value.reset_mock()

    await hass.services.async_call(BUTTON_DOMAIN, SERVICE_PRESS, {"entity_id": entity_id}, blocking=True)

    io_id, ext_name, identifier = KEY_PRESSES[entity_id]
    # repeat=False: a second write is a second key press.
    api.set_value.assert_awaited_once_with("io", io_id, 1, ext_name, identifier, repeat=False)


async def test_a_refused_press_is_reported(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> None:
    await _setup(hass, mock_config_entry)
    api = mock_comexio_api[0]
    api.set_value.reset_mock()
    api.set_value.return_value = False

    with pytest.raises(HomeAssistantError, match="Failed to press IO DS1 Screenshot1"):
        await hass.services.async_call(BUTTON_DOMAIN, SERVICE_PRESS, {"entity_id": SCREENSHOT_BUTTON}, blocking=True)

    # The error follows the refused write, not the press as such.
    api.set_value.assert_awaited_once_with("io", "101", 1, "DS1", "Screenshot1", repeat=False)


@pytest.mark.usefixtures("mock_comexio_api")
@pytest.mark.parametrize(("include_offline", "expected"), [(False, set()), (True, set(KEY_PRESSES))])
async def test_the_buttons_of_an_offline_extension_follow_the_include_offline_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    api_returns: dict[str, Any],
    include_offline: bool,
    expected: set[str],
) -> None:
    # An extension whose Identifier is no serial number is offline (aiocomexio.is_extension_offline).
    for ext_id in ("9", "10"):
        api_returns["get_raw_config"]["FubModules"]["1"][ext_id]["extension"]["Identifier"] = ""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={**mock_config_entry.options, CONF_INCLUDE_OFFLINE_EXTENSIONS: include_offline}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _entity_ids(hass, mock_config_entry, BUTTON_DOMAIN) & set(KEY_PRESSES) == expected


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_pushed_value_of_a_key_press_changes_no_state_and_fails_nothing(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The Web-IO command of Next1 pushes its value; the coordinator takes it, the button has no state to take it."""
    await _setup(hass, mock_config_entry)
    coordinator = hass.data[DOMAIN][mock_config_entry.entry_id]
    state_before = hass.states.get(NEXT_BUTTON).state
    client = await hass_client_no_auth()

    response = await client.post(WEBHOOK_URL, json={"type": "io", "ext": "MR", "io": "Next1", "value": 1})
    await hass.async_block_till_done()

    assert response.status == 200
    # The push reached the coordinator: a handler that dropped it would leave the polled 0.
    assert coordinator.io_states["91"] == 1
    assert hass.states.get(NEXT_BUTTON).state == state_before
    assert state_before != STATE_UNAVAILABLE
    assert "Traceback" not in caplog.text


@pytest.mark.usefixtures("mock_comexio_api")
@pytest.mark.parametrize(
    ("references", "level"),
    [("0", logging.INFO), ("2", logging.WARNING), ("?", logging.WARNING)],
)
async def test_the_switch_an_earlier_version_made_of_such_an_io_is_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    references: str,
    level: int,
) -> None:
    mock_config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old_switch = registry.async_get_or_create(
        SWITCH_DOMAIN, DOMAIN, f"comexio_{SERVER_ID}_mr_next1", config_entry=mock_config_entry
    )

    # The count itself is HA's lookup (tests/unit/test_repairs_*); here only what the cleanup makes of it.
    with (
        caplog.at_level(logging.INFO, logger="custom_components.comexio"),
        patch("custom_components.comexio.count_referencing_automations_and_scripts", return_value=references) as count,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert registry.async_get(old_switch.entity_id) is None
    assert NEXT_BUTTON in _entity_ids(hass, mock_config_entry, BUTTON_DOMAIN)
    count.assert_called_once_with(hass, [old_switch.entity_id])
    lines = [r for r in caplog.records if "Removing stale-platform entity" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].levelno == level
    assert old_switch.entity_id in lines[0].getMessage()
    assert f"referencing it: {references}" in lines[0].getMessage()
