"""Doorstation plan hint: which Doorstations have a bell while their extension is outside the IO function plan."""

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from aiocomexio.doorstation import Doorstation
import pytest

from custom_components.comexio import doorstation_plan_hint as hint_module
from custom_components.comexio.coordinator import ComexioCoordinator
from custom_components.comexio.doorstation import DoorstationTracker
from custom_components.comexio.doorstation_plan_hint import DoorstationPlanHint, doorstations_without_plan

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


SERVER = "srv"
ENTRY_ID = "entry-1"


@pytest.fixture
def raised(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The Repair writer and the issue registry of the module, replaced; the first is what the tests count."""
    create = MagicMock()
    monkeypatch.setattr(hint_module, "async_create_entry_issue", create)
    monkeypatch.setattr(hint_module, "ir", MagicMock())
    return create


def _update(hint: DoorstationPlanHint, *, names: tuple[str, ...] = (NAME,), import_ios: bool = True) -> None:
    ios = [io for name in names for io in [_io(str(EXT_ID + names.index(name)), name)]]
    hint.update(
        doorstations=_doorstations(*names),
        ios=ios,
        selected_extensions=[],
        offline_extensions=[],
        import_ios=import_ios,
    )


def test_the_repair_is_written_on_every_poll_but_the_warning_only_when_the_names_change(
    raised: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)

    with caplog.at_level(logging.WARNING):
        _update(hint)
        _update(hint)
        _update(hint, names=(NAME, OTHER_NAME))

    # Written again each poll: a repair removed behind our back (not one the user ignored) comes back.
    assert raised.call_count == 3
    assert raised.call_args.kwargs["translation_placeholders"] == {"server_id": SERVER, "extensions": "BELL, DOOR"}
    assert [r.levelno for r in caplog.records].count(logging.WARNING) == 2


def test_the_repair_is_cleared_when_no_doorstation_is_left_or_the_io_import_is_off(
    raised: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)
    _update(hint)

    with caplog.at_level(logging.INFO):
        _update(hint, import_ios=False)

    assert raised.call_count == 1  # nothing written with the import off
    assert hint_module.ir.async_delete_issue.call_args.args[2] == f"doorstation_not_in_plan_{SERVER}"
    assert "Repair cleared" in caplog.text


def test_a_failing_check_never_reaches_the_poll_and_logs_each_error_class_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    raised_errors: list[Exception] = [
        ValueError("io-1 is broken"),
        ValueError("io-2 is broken"),
        TypeError("x"),
        ValueError("io-3 is broken"),
    ]

    def broken(*_: Any) -> list[str]:
        raise raised_errors.pop(0)

    monkeypatch.setattr(hint_module, "doorstations_without_plan", broken)
    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)

    with caplog.at_level(logging.DEBUG):
        _update(hint)
        _update(hint)  # the same class with another message: debug only
        errors_after_same_class = len([r for r in caplog.records if r.levelno == logging.ERROR])
        _update(hint)  # another class: logged again
        _update(hint)  # the first class again, no check worked in between: not again

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors_after_same_class == 1
    assert len(errors) == 2
    assert all(r.exc_info is not None for r in errors)


def test_a_failing_check_names_the_repair_it_leaves_standing(
    raised: MagicMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)
    _update(hint)

    def broken(*_: Any) -> list[str]:
        raise ValueError("broken")

    monkeypatch.setattr(hint_module, "doorstations_without_plan", broken)
    with caplog.at_level(logging.ERROR):
        _update(hint)

    assert f"Repair left as of the last check: {NAME}" in caplog.text


def test_a_check_that_fails_before_any_worked_touches_no_repair(
    raised: MagicMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # After a reload: a Repair raised before it may still stand, a broken first check must neither clear nor raise it.
    def broken(*_: Any) -> list[str]:
        raise ValueError("broken")

    monkeypatch.setattr(hint_module, "doorstations_without_plan", broken)
    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)
    with caplog.at_level(logging.ERROR):
        _update(hint)

    raised.assert_not_called()
    hint_module.ir.async_delete_issue.assert_not_called()
    assert "Repair left as of the last check: none recorded in this run" in caplog.text


def test_a_check_that_works_again_lets_the_same_error_class_log_its_traceback_again(
    raised: MagicMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = hint_module.doorstations_without_plan

    def broken(*_: Any) -> list[str]:
        raise ValueError("broken")

    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)
    with caplog.at_level(logging.ERROR):
        monkeypatch.setattr(hint_module, "doorstations_without_plan", broken)
        _update(hint)
        monkeypatch.setattr(hint_module, "doorstations_without_plan", real)
        _update(hint)
        monkeypatch.setattr(hint_module, "doorstations_without_plan", broken)
        _update(hint)

    assert [r.levelno for r in caplog.records].count(logging.ERROR) == 2


def test_a_failing_delete_does_not_report_the_repair_as_cleared(
    raised: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)
    _update(hint)
    hint_module.ir.async_delete_issue.side_effect = RuntimeError("registry gone")

    with caplog.at_level(logging.INFO):
        _update(hint, import_ios=False)

    assert "Repair cleared" not in caplog.text
    assert f"Repair left as of the last check: {NAME}" in caplog.text


def test_a_doorstation_that_comes_back_after_the_repair_was_cleared_warns_again(
    raised: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationPlanHint(MagicMock(), SERVER, ENTRY_ID)

    with caplog.at_level(logging.WARNING):
        _update(hint)
        _update(hint, import_ios=False)
        _update(hint)

    assert raised.call_count == 2
    assert [r.levelno for r in caplog.records].count(logging.WARNING) == 2


def _coordinator(tracker: DoorstationTracker) -> SimpleNamespace:
    return SimpleNamespace(
        doorstations=tracker,
        doorstation_plan_hint=MagicMock(),
        config_entry=SimpleNamespace(data={}, options={}),
        offline_extensions=set(),
    )


def test_the_coordinator_leaves_the_hint_alone_until_a_doorstation_read_answered() -> None:
    # After a reload the tracker is empty: a failed first read must not clear a Repair that still holds.
    tracker = DoorstationTracker()
    coordinator = _coordinator(tracker)

    ComexioCoordinator._update_doorstation_plan_hint(coordinator, [])
    coordinator.doorstation_plan_hint.update.assert_not_called()

    tracker.update({EXT_ID: Doorstation(ext_id=EXT_ID, camera_id=1, name=NAME)})
    ComexioCoordinator._update_doorstation_plan_hint(coordinator, [])
    coordinator.doorstation_plan_hint.update.assert_called_once()
