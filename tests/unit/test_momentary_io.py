"""The rule behind the IO buttons: a writable IO that Comexio resets to 0 by itself is a key press.

const.io_is_momentary reads the `momentary` flag: aiocomexio's (Multiroom-Server, Touchpanel) or the one
const.flag_momentary_io_exceptions sets for const.MOMENTARY_IO_EXCEPTIONS (the Doorstation's Screenshot1, which
aiocomexio does not flag yet), by extension type and identifier; unsupported_ios.io_platform turns it into the
"button" platform.
"""

from typing import Any

import pytest

from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.const import (
    MOMENTARY_IO_EXCEPTIONS,
    extension_type_ids,
    flag_momentary_io_exceptions,
    io_is_momentary,
)
from custom_components.comexio.unsupported_ios import io_has_entity, io_platform
from tests.common import load_json_fixture

DOORSTATION_TYPE = "16"
MULTIROOM_TYPE = 32


def _io(identifier: str, **fields: Any) -> dict[str, Any]:
    """A writable digital IO as parse_config builds it; a test overrides what it varies."""
    return {
        "identifier": identifier,
        "ext_id": "10",
        "is_binary": True,
        "is_input": False,
        "quickbus": None,
        "momentary": False,
        **fields,
    }


def _fub_modules(type_id: Any, ext_id: str = "10") -> dict[str, Any]:
    """A raw $FubModules with one extension of the given TypeId under the group key ext_id."""
    return {"1": {ext_id: {"extension": {"Id": int(ext_id), "Name": "EXT", "TypeId": type_id}, "inoutput": {}}}}


@pytest.mark.parametrize(
    ("io", "momentary"),
    [
        # The flag, by aiocomexio or flag_momentary_io_exceptions.
        (_io("Next1", momentary=True), True),
        # It holds where the IO type table has no row and is_binary is only a guess by identifier.
        (_io("DisplayOn1", momentary=True, is_binary=False), True),
        # Without the flag the name alone makes no key press.
        (_io("Screenshot1"), False),
        (_io("Q1"), False),
        # An input is never written, whatever its flag.
        (_io("Next1", momentary=True, is_input=True), False),
        # A Quickbus IO repeats its identifier per device and its writes are refused.
        (_io("Next1", momentary=True, quickbus={"device_id": "3", "name": "MT1"}), False),
    ],
)
def test_which_ios_are_a_key_press(io: dict[str, Any], momentary: bool) -> None:
    assert io_is_momentary(io) is momentary


def test_an_io_without_direction_or_flags_is_no_key_press() -> None:
    assert io_is_momentary({"identifier": "Screenshot1", "is_binary": True, "momentary": True}) is False


@pytest.mark.parametrize(
    ("io", "type_id", "flagged"),
    [
        # The Doorstation's Screenshot1, in any case, its TypeId as number or text (also with a leading zero).
        (_io("Screenshot1"), DOORSTATION_TYPE, True),
        (_io("SCREENSHOT1"), int(DOORSTATION_TYPE), True),
        (_io("screenshot1"), "016", True),
        # By device type and identifier alone, like aiocomexio's flag: no row in the IO type table still counts.
        (_io("Screenshot1", is_binary=False), DOORSTATION_TYPE, True),
        # The same identifier on another module is no Doorstation's key press (Sourcery, PR #357).
        (_io("Screenshot1"), MULTIROOM_TYPE, False),
        # A TypeId that is no id: missing, a bool, negative, a float, too long, not ASCII digits.
        (_io("Screenshot1"), None, False),
        (_io("Screenshot1"), True, False),
        (_io("Screenshot1"), -16, False),
        (_io("Screenshot1"), 16.0, False),
        (_io("Screenshot1"), "0" * 18 + "16", False),
        (_io("Screenshot1"), "１６", False),
        # Another IO of the Doorstation.
        (_io("NameLED1"), DOORSTATION_TYPE, False),
        # An input, a Quickbus IO.
        (_io("Screenshot1", is_input=True), DOORSTATION_TYPE, False),
        (_io("Screenshot1", quickbus={"device_id": "3", "name": "MT1"}), DOORSTATION_TYPE, False),
        # An IO of an extension the config does not name.
        (_io("Screenshot1", ext_id="11"), DOORSTATION_TYPE, False),
    ],
)
def test_the_exceptions_are_flagged_by_extension_type_and_identifier(
    io: dict[str, Any], type_id: Any, flagged: bool
) -> None:
    flag_momentary_io_exceptions([io], _fub_modules(type_id))

    assert io["momentary"] is flagged


def test_a_flag_aiocomexio_set_is_never_taken_back() -> None:
    io = _io("Next1", momentary=True)

    flag_momentary_io_exceptions([io], _fub_modules(MULTIROOM_TYPE))

    assert io["momentary"] is True


@pytest.mark.parametrize("fub_modules", [None, [], {}, {"1": None}, {"1": {"10": "junk"}}, {"1": {"10": {}}}])
def test_an_unreadable_config_flags_nothing(fub_modules: Any) -> None:
    io = _io("Screenshot1")

    flag_momentary_io_exceptions([io], fub_modules)

    assert io["momentary"] is False


def _extension(ext_id: int, name: str, type_id: int, io_id: int) -> dict[str, Any]:
    """A raw $FubModules["1"] member: an online extension of the given type with one writable Screenshot1."""
    io = {"Id": io_id, "Identifier": "Screenshot1", "InOutputTypeId": 131, "IntIsOutput": 1, "Value": "0"}
    return {
        "extension": {"Id": ext_id, "Name": name, "Identifier": f"9009-0001-{ext_id:04d}", "TypeId": type_id},
        "inoutput": {str(io_id): {**io, "Active": True}},
    }


def test_parse_config_flags_the_screenshot1_of_a_doorstation_only(parsing_api: ComexioAPI) -> None:
    """The wiring in ComexioAPI.parse_config, against a real parse of a raw config."""
    parsing_api.io_types = {**parsing_api.io_types, "131": {"binary": True, "min": 0, "max": 1, "unit": "0/1"}}
    parsing_api.io_input_types = {**parsing_api.io_input_types, "131": {"input": False}}
    config = load_json_fixture("config_basic.json")
    # Group keys other than the extension Ids: the rule follows the key the IOs carry as ext_id, not the Id.
    config["FubModules"]["1"]["7"] = _extension(10, "DS1", int(DOORSTATION_TYPE), 701)
    config["FubModules"]["1"]["8"] = _extension(11, "MR", MULTIROOM_TYPE, 801)

    ios = {io["ext_name"]: io for io in parsing_api.parse_config(config)["io"] if io["identifier"] == "Screenshot1"}

    assert ios["DS1"]["momentary"] is True
    assert ios["MR"]["momentary"] is False


def test_an_extension_group_sent_as_array_is_read_by_index() -> None:
    # Comexio sends a gap-free id group as a JSON array; the index is the group key the IOs carry as ext_id.
    group = [{}, {"extension": {"TypeId": 16}}]

    assert extension_type_ids({"1": group}) == {"1": DOORSTATION_TYPE}


@pytest.mark.parametrize(
    ("io", "platform"),
    [
        (_io("Next1", momentary=True), "button"),
        (_io("Screenshot1"), "switch"),
        (_io("Screenshot1", is_input=True), "binary_sensor"),
    ],
)
def test_a_key_press_gets_the_button_platform(io: dict[str, Any], platform: str) -> None:
    assert io_platform(io) == platform
    assert io_has_entity(io, include_offline=False) is True


def test_an_unsupported_io_gets_no_button_even_if_flagged() -> None:
    # io_platform asks for the reason an IO gets no entity first: a measurement-only output (kWh) is not a key press.
    io = _io("Next1", momentary=True, is_binary=False, unit="kWh")

    assert io_platform(io) is None
    assert io_has_entity(io, include_offline=False) is False


def test_the_exception_list_holds_canonical_type_ids_and_upper_case_identifiers() -> None:
    # The TypeId is compared as canonical text and the identifier upper-cased, so any other spelling never matches.
    for type_id, identifiers in MOMENTARY_IO_EXCEPTIONS.items():
        assert type_id == str(int(type_id))
        assert all(identifier == identifier.upper() for identifier in identifiers)
