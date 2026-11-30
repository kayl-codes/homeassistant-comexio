"""Doorstation plan hint: the Repair while a Doorstation's extension is outside the IO function plan."""

from typing import Any

from aiocomexio.doorstation import Doorstation
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.comexio.const import CONF_FUNCTION_PLAN_IO_EXTENSIONS, CONF_INCLUDE_OFFLINE_EXTENSIONS, DOMAIN

from .conftest import SERVER_ID

EXTENSION = "UD 1"
ISSUE_ID = f"doorstation_not_in_function_plan_{SERVER_ID}"
IMPORT_IOS = "import_ios"


@pytest.fixture
def api_returns(api_returns: dict[str, Any]) -> dict[str, Any]:
    """A Doorstation on extension 2 ("UD 1") that is online, with its bell buttons DI1 and DI2 active."""
    extension = api_returns["get_raw_config"]["FubModules"]["1"]["2"]
    extension["extension"]["Identifier"] = "1000-2000-4001"  # a serial number: the extension is online
    inoutput = extension["inoutput"]
    for io_id, identifier in ((22, "DI1"), (23, "DI2")):
        inoutput[str(io_id)] = {
            "Id": io_id,
            "Identifier": identifier,
            "Description": f"Klingel {identifier}",
            "InOutputTypeId": 1,
            "Value": "0",
            "Active": True,
        }
    api_returns["get_doorstations"] = ({2: Doorstation(ext_id=2, camera_id=7, name=EXTENSION)}, None)
    return api_returns


@pytest.fixture
def entry(mock_config_entry: MockConfigEntry) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        minor_version=mock_config_entry.minor_version,
        data=mock_config_entry.data,
        options={CONF_INCLUDE_OFFLINE_EXTENSIONS: True},
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_doorstation_outside_the_function_plan_gets_a_repair(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _setup(hass, entry)

    issue = _issue(hass)

    assert issue is not None
    assert issue.translation_placeholders == {"server_id": SERVER_ID, "extensions": EXTENSION}


@pytest.mark.usefixtures("mock_comexio_api")
async def test_selecting_the_extension_in_the_options_removes_the_repair(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _setup(hass, entry)
    assert _issue(hass) is not None

    hass.config_entries.async_update_entry(
        entry, options=entry.options | {CONF_FUNCTION_PLAN_IO_EXTENSIONS: [EXTENSION]}
    )
    await hass.async_block_till_done()

    assert _issue(hass) is None


@pytest.mark.usefixtures("mock_comexio_api")
async def test_switching_the_io_import_off_removes_the_repair(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _setup(hass, entry)
    assert _issue(hass) is not None

    hass.config_entries.async_update_entry(entry, options=entry.options | {IMPORT_IOS: False})
    await hass.async_block_till_done()

    assert _issue(hass) is None


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_selection_only_in_the_entry_data_does_not_count(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    # The wiring (managed_io_groups) reads the options alone, so the hint must not take the data's copy for a selection.
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=mock_config_entry.minor_version,
        data=mock_config_entry.data | {CONF_FUNCTION_PLAN_IO_EXTENSIONS: [EXTENSION]},
        options={CONF_INCLUDE_OFFLINE_EXTENSIONS: True},
    )
    await _setup(hass, entry)

    assert _issue(hass) is not None
