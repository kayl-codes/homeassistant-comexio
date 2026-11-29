"""The rule behind the IO buttons: a writable digital IO that Comexio resets to 0 by itself is a key press.

const.io_is_momentary reads aiocomexio's `momentary` flag (Multiroom-Server, Touchpanel) and
const.MOMENTARY_IO_EXCEPTIONS (the Doorstation's Screenshot1, which the flag does not cover yet);
unsupported_ios.io_platform turns it into the "button" platform.
"""

from typing import Any

import pytest

from custom_components.comexio.const import MOMENTARY_IO_EXCEPTIONS, io_is_momentary
from custom_components.comexio.unsupported_ios import io_has_entity, io_platform


def _io(identifier: str, **fields: Any) -> dict[str, Any]:
    """A writable digital IO as parse_config builds it; a test overrides what it varies."""
    return {
        "identifier": identifier,
        "is_binary": True,
        "is_input": False,
        "quickbus": None,
        "momentary": False,
        **fields,
    }


@pytest.mark.parametrize(
    ("io", "momentary"),
    [
        # aiocomexio's flag.
        (_io("Next1", momentary=True), True),
        # Its flag holds where the IO type table has no row and is_binary is only a guess by identifier.
        (_io("DisplayOn1", momentary=True, is_binary=False), True),
        # The exception list: any case, but only for a digital output. (Once aiocomexio flags Screenshot1 itself
        # and the entry is dropped from the list, these two rows move to `momentary=True`.)
        (_io("Screenshot1"), True),
        (_io("SCREENSHOT1"), True),
        (_io("Screenshot1", is_binary=False), False),
        # A plain relay and a plain digital output.
        (_io("Q1"), False),
        (_io("NameLED1"), False),
        # An input is never written, whatever its name or flag.
        (_io("Screenshot1", is_input=True), False),
        (_io("Next1", momentary=True, is_input=True), False),
        # A Quickbus IO repeats its identifier per device and its writes are refused.
        (_io("Screenshot1", quickbus={"device_id": "3", "name": "MT1"}), False),
        (_io("Next1", momentary=True, quickbus={"device_id": "3", "name": "MT1"}), False),
    ],
)
def test_which_ios_are_a_key_press(io: dict[str, Any], momentary: bool) -> None:
    assert io_is_momentary(io) is momentary


def test_an_io_without_direction_or_flags_is_no_key_press() -> None:
    assert io_is_momentary({"identifier": "Screenshot1", "is_binary": True}) is False


@pytest.mark.parametrize(
    ("io", "platform"),
    [
        (_io("Next1", momentary=True), "button"),
        (_io("Screenshot1"), "button"),
        (_io("Q1"), "switch"),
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


def test_the_exception_list_holds_upper_case_identifiers() -> None:
    # io_is_momentary compares the upper-cased identifier, so an entry in another case would never match.
    assert all(identifier == identifier.upper() for identifier in MOMENTARY_IO_EXCEPTIONS)
