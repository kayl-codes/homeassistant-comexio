"""Doorstation plan hint: which Doorstations have a bell while their extension is outside the IO function plan."""

from typing import Any

from aiocomexio.doorstation import Doorstation

from custom_components.comexio.doorstation_plan_hint import doorstations_without_plan

NAME = "DOOR"
OTHER_NAME = "BELL"
EXT_ID = 14


def _io(ext_id: str, ext_name: str, identifier: str = "DI1") -> dict[str, Any]:
    return {
        "id": f"io-{ext_id}-{identifier}",
        "ext_id": ext_id,
        "ext_name": ext_name,
        "identifier": identifier,
        "is_binary": True,
        "is_input": True,
    }


def _doorstations(*names: str | None) -> dict[int, Doorstation]:
    return {
        EXT_ID + index: Doorstation(ext_id=EXT_ID + index, camera_id=index + 1, name=name)
        for index, name in enumerate(names)
    }


def test_a_doorstation_whose_extension_is_selected_is_not_reported() -> None:
    result = doorstations_without_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME)], [NAME], [])

    assert result == []


def test_a_doorstation_outside_the_selection_is_reported() -> None:
    result = doorstations_without_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME)], [], [])

    assert result == [NAME]


def test_an_offline_extension_is_not_reported() -> None:
    result = doorstations_without_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME)], [], [NAME])

    assert result == []


def test_a_doorstation_without_bell_buttons_is_not_reported() -> None:
    result = doorstations_without_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME, "PIR1")], [], [])

    assert result == []


def test_a_doorstation_whose_extension_has_no_name_is_skipped() -> None:
    result = doorstations_without_plan(_doorstations(None), [_io(str(EXT_ID), "")], [], [])

    assert result == []


def test_the_extension_name_of_the_ios_is_used_before_the_name_of_the_page() -> None:
    result = doorstations_without_plan(_doorstations("UD 1"), [_io(str(EXT_ID), NAME)], [], [])

    assert result == [NAME]


def test_several_missing_extensions_come_back_sorted_and_once_each() -> None:
    ios = [_io(str(EXT_ID), OTHER_NAME), _io(str(EXT_ID + 1), NAME), _io(str(EXT_ID + 2), OTHER_NAME)]

    result = doorstations_without_plan(_doorstations(OTHER_NAME, NAME, OTHER_NAME), ios, [], [])

    assert result == [OTHER_NAME, NAME]


def test_a_selected_extension_leaves_only_the_others_in_the_list() -> None:
    ios = [_io(str(EXT_ID), OTHER_NAME), _io(str(EXT_ID + 1), NAME)]

    result = doorstations_without_plan(_doorstations(OTHER_NAME, NAME), ios, [NAME], [])

    assert result == [OTHER_NAME]
