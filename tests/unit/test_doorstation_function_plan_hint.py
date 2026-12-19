"""Doorstation plan hint: which Doorstations have a bell while their extension is outside the IO function plan."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aiocomexio.doorstation import Doorstation
import pytest

from custom_components.comexio import coordinator as coordinator_module, doorstation_function_plan_hint as hint_module
from custom_components.comexio.coordinator import ComexioCoordinator
from custom_components.comexio.doorstation import DoorstationTracker
from custom_components.comexio.doorstation_function_plan_hint import (
    DoorstationFunctionPlanHint,
    doorstations_without_function_plan,
)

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
    result = doorstations_without_function_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME)], [NAME], [])

    assert result == []


def test_a_doorstation_outside_the_selection_is_reported() -> None:
    result = doorstations_without_function_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME)], [], [])

    assert result == [NAME]


def test_an_offline_extension_is_not_reported() -> None:
    result = doorstations_without_function_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME)], [], [NAME])

    assert result == []


def test_a_doorstation_without_bell_buttons_is_not_reported() -> None:
    result = doorstations_without_function_plan(_doorstations(NAME), [_io(str(EXT_ID), NAME, "PIR1")], [], [])

    assert result == []


@pytest.mark.parametrize(
    ("page_name", "io_name"), [(None, ""), ("", ""), ("  ", ""), (NAME, "  ")], ids=["none", "empty", "blank", "io"]
)
def test_a_doorstation_whose_extension_has_no_name_is_skipped(page_name: str | None, io_name: str) -> None:
    # A blank name would list an empty bullet in the Repair, naming nothing the user could select. A blank IO name
    # wins over the page's name (it is not empty), so it is the name checked.
    result = doorstations_without_function_plan(_doorstations(page_name), [_io(str(EXT_ID), io_name)], [], [])

    assert result == []


def test_a_blank_page_name_does_not_hide_the_name_of_the_ios() -> None:
    result = doorstations_without_function_plan(_doorstations("  "), [_io(str(EXT_ID), NAME)], [], [])

    assert result == [NAME]


def test_the_extension_name_of_the_ios_is_used_before_the_name_of_the_page() -> None:
    result = doorstations_without_function_plan(_doorstations("UD 1"), [_io(str(EXT_ID), NAME)], [], [])

    assert result == [NAME]


def test_several_missing_extensions_come_back_sorted_and_once_each() -> None:
    ios = [_io(str(EXT_ID), OTHER_NAME), _io(str(EXT_ID + 1), NAME), _io(str(EXT_ID + 2), OTHER_NAME)]

    result = doorstations_without_function_plan(_doorstations(OTHER_NAME, NAME, OTHER_NAME), ios, [], [])

    assert result == [OTHER_NAME, NAME]


def test_a_selected_extension_leaves_only_the_others_in_the_list() -> None:
    ios = [_io(str(EXT_ID), OTHER_NAME), _io(str(EXT_ID + 1), NAME)]

    result = doorstations_without_function_plan(_doorstations(OTHER_NAME, NAME), ios, [NAME], [])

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


def _update(hint: DoorstationFunctionPlanHint, *, names: tuple[str, ...] = (NAME,), import_ios: bool = True) -> None:
    # Each Doorstation gets its own extension id, a repeated name included (as _doorstations numbers them).
    ios = [_io(str(EXT_ID + index), name) for index, name in enumerate(names)]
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
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)

    with caplog.at_level(logging.WARNING):
        _update(hint)
        _update(hint)
        _update(hint, names=(NAME, OTHER_NAME))

    # Written again each poll: a repair removed behind our back (not one the user ignored) comes back.
    assert raised.call_count == 3
    assert raised.call_args.kwargs["translation_placeholders"] == {"server_id": SERVER, "extensions": "BELL, DOOR"}
    assert [r.levelno for r in caplog.records].count(logging.WARNING) == 2


def test_an_extension_name_reaches_the_repair_as_literal_markdown_and_the_log_as_it_is(
    raised: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)
    crafted = "[click](https://evil.example)"

    with caplog.at_level(logging.WARNING):
        _update(hint, names=(NAME, crafted))

    # Each name escaped on its own, the separator left as it is.
    placeholder = raised.call_args.kwargs["translation_placeholders"]["extensions"]
    assert placeholder == r"DOOR, \[click\]\(https\://evil\.example\)"
    assert crafted in caplog.text


def test_the_repair_is_cleared_when_no_doorstation_is_left_or_the_io_import_is_off(
    raised: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)
    _update(hint)

    with caplog.at_level(logging.INFO):
        _update(hint, import_ios=False)

    assert raised.call_count == 1  # nothing written with the import off
    assert hint_module.ir.async_delete_issue.call_args.args[2] == f"doorstation_not_in_function_plan_{SERVER}"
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

    monkeypatch.setattr(hint_module, "doorstations_without_function_plan", broken)
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)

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
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)
    _update(hint)

    def broken(*_: Any) -> list[str]:
        raise ValueError("broken")

    monkeypatch.setattr(hint_module, "doorstations_without_function_plan", broken)
    with caplog.at_level(logging.ERROR):
        _update(hint)

    assert f"Repair left as of the last check: {NAME}" in caplog.text


def test_a_check_that_fails_before_any_worked_touches_no_repair(
    raised: MagicMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # After a reload: a Repair raised before it may still stand, a broken first check must neither clear nor raise it.
    def broken(*_: Any) -> list[str]:
        raise ValueError("broken")

    monkeypatch.setattr(hint_module, "doorstations_without_function_plan", broken)
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)
    with caplog.at_level(logging.ERROR):
        _update(hint)

    raised.assert_not_called()
    hint_module.ir.async_delete_issue.assert_not_called()
    assert "Repair left as of the last check: none recorded in this run" in caplog.text


def test_a_check_that_works_again_lets_the_same_error_class_log_its_traceback_again(
    raised: MagicMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = hint_module.doorstations_without_function_plan

    def broken(*_: Any) -> list[str]:
        raise ValueError("broken")

    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)
    with caplog.at_level(logging.ERROR):
        monkeypatch.setattr(hint_module, "doorstations_without_function_plan", broken)
        _update(hint)
        monkeypatch.setattr(hint_module, "doorstations_without_function_plan", real)
        _update(hint)
        monkeypatch.setattr(hint_module, "doorstations_without_function_plan", broken)
        _update(hint)

    assert [r.levelno for r in caplog.records].count(logging.ERROR) == 2


def test_a_failing_delete_does_not_report_the_repair_as_cleared(
    raised: MagicMock, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)
    _update(hint)
    failing_registry = MagicMock()
    failing_registry.async_delete_issue.side_effect = RuntimeError("registry gone")
    monkeypatch.setattr(hint_module, "ir", failing_registry)

    with caplog.at_level(logging.INFO):
        _update(hint, import_ios=False)

    assert "Repair cleared" not in caplog.text
    assert f"Repair left as of the last check: {NAME}" in caplog.text


def test_a_doorstation_that_comes_back_after_the_repair_was_cleared_warns_again(
    raised: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    hint = DoorstationFunctionPlanHint(MagicMock(), SERVER, ENTRY_ID)

    with caplog.at_level(logging.WARNING):
        _update(hint)
        _update(hint, import_ios=False)
        _update(hint)

    assert raised.call_count == 2
    assert [r.levelno for r in caplog.records].count(logging.WARNING) == 2


def _coordinator(tracker: DoorstationTracker) -> SimpleNamespace:
    return SimpleNamespace(
        server_id=SERVER,
        doorstations=tracker,
        doorstation_function_plan_hint=MagicMock(),
        os_update_hint=MagicMock(),
        config_entry=SimpleNamespace(data={}, options={}),
        offline_extensions=set(),
        _doorstation_function_plan_hint_poll_start=float("-inf"),
    )


def test_the_coordinator_leaves_the_hint_alone_until_a_doorstation_read_answered() -> None:
    # After a reload the tracker is empty: a failed first read must not clear a Repair that still holds.
    tracker = DoorstationTracker()
    coordinator = _coordinator(tracker)
    options = coordinator.config_entry.options

    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options, 1.0, scraped=True)
    coordinator.doorstation_function_plan_hint.update.assert_not_called()

    tracker.update({EXT_ID: Doorstation(ext_id=EXT_ID, camera_id=1, name=NAME)})
    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options, 1.0, scraped=True)
    coordinator.doorstation_function_plan_hint.update.assert_called_once()


def test_an_older_poll_that_ends_after_a_newer_one_leaves_the_hint_alone() -> None:
    # A direct async_refresh() can overlap the scheduled poll: the older IO list must not undo the newer result.
    tracker = DoorstationTracker()
    tracker.update({EXT_ID: Doorstation(ext_id=EXT_ID, camera_id=1, name=NAME)})
    coordinator = _coordinator(tracker)
    options = coordinator.config_entry.options
    newer_ios = [_io(str(EXT_ID), NAME)]

    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, newer_ios, options, 20.0, scraped=True)
    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options, 10.0, scraped=True)

    coordinator.doorstation_function_plan_hint.update.assert_called_once()
    assert coordinator.doorstation_function_plan_hint.update.call_args.kwargs["ios"] is newer_ios

    # A poll that started later still goes through.
    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options, 30.0, scraped=True)
    assert coordinator.doorstation_function_plan_hint.update.call_count == 2


def test_a_poll_that_read_no_config_page_leaves_the_hint_alone() -> None:
    # A non-200 on the config page leaves an empty IO list: no Doorstation would have a bell and the Repair would go,
    # to come back with its warning at the next poll.
    tracker = DoorstationTracker()
    tracker.update({EXT_ID: Doorstation(ext_id=EXT_ID, camera_id=1, name=NAME)})
    coordinator = _coordinator(tracker)
    options = coordinator.config_entry.options

    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options, 20.0, scraped=False)

    coordinator.doorstation_function_plan_hint.update.assert_not_called()
    # It sets no start either: a poll that started earlier and did read the page still updates the hint.
    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options, 10.0, scraped=True)
    coordinator.doorstation_function_plan_hint.update.assert_called_once()


def test_the_coordinator_leaves_the_hint_alone_when_the_options_changed_during_the_poll() -> None:
    # The poll's IO list was built with the old options: an IO import switched on meanwhile would clear the Repair.
    tracker = DoorstationTracker()
    tracker.update({EXT_ID: Doorstation(ext_id=EXT_ID, camera_id=1, name=NAME)})
    coordinator = _coordinator(tracker)
    options_at_poll = {"import_ios": False}
    coordinator.config_entry.options = {"import_ios": True}

    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options_at_poll, 20.0, scraped=True)

    coordinator.doorstation_function_plan_hint.update.assert_not_called()
    # A skipped poll leaves the start alone: an earlier poll with the current options still updates the hint.
    ComexioCoordinator._update_doorstation_function_plan_hint(
        coordinator, [], coordinator.config_entry.options, 10.0, scraped=True
    )
    coordinator.doorstation_function_plan_hint.update.assert_called_once()


@pytest.mark.parametrize("scraped", [True, False])
def test_a_poll_hands_the_hint_the_options_and_the_start_it_had_before_the_fetch(
    monkeypatch: pytest.MonkeyPatch, scraped: bool
) -> None:
    # Taken before the fetch: options saved while it runs must reach the hint as a change, not as the poll's own,
    # and a start stamped after the fetch would let an older poll that ends later win over a newer one.
    original = {"import_ios": False}
    saved_meanwhile = {"import_ios": True}
    clock = [100.0]
    # Only the coordinator module's name: asyncio keeps the real clock.
    monkeypatch.setattr(coordinator_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def other_poll_reads_its_page() -> None:
        coordinator_module._note_poll_scraped(coordinator, not scraped)

    async def fetch() -> dict[str, Any]:
        coordinator.config_entry.options = saved_meanwhile
        clock[0] += 5.0
        coordinator_module._note_poll_scraped(coordinator, scraped)
        # The audit's awaits after the read: a poll in another task reads its own page meanwhile.
        await asyncio.create_task(other_poll_reads_its_page())
        assert coordinator._last_poll_scraped is not scraped
        return {"io": []}

    async def overlapping_poll_fetches() -> None:
        # Another poll's fetch changes the flag during this poll's awaits; the hint keeps this poll's.
        coordinator._last_poll_scraped = not scraped

    coordinator = SimpleNamespace(
        server_id=SERVER,
        config_entry=SimpleNamespace(data={}, options=original),
        api=SimpleNamespace(
            certificate_mismatch_count=0, certificate_mismatch=None, session_is_gone=False, comexio_version="11.1.6"
        ),
        onewire_status=None,
        in_sync=False,
        _full_poll_running=False,
        _scraped_config=None,
        _last_poll_scraped=False,
        _polled_plan_ids=None,
        _async_fetch_and_audit=fetch,
        _async_refresh_system_info_storage=AsyncMock(),
        _async_refresh_onewire_status=AsyncMock(),
        _async_refresh_doorstations=overlapping_poll_fetches,
        _update_doorstation_function_plan_hint=MagicMock(),
        os_update_hint=MagicMock(),
        # The rest of a poll that reads the flag (as the overlapping poll left it) after the hint.
        _note_comexio_reachable=MagicMock(),
        _clear_certificate_changed=MagicMock(),
        _async_settle_legacy_webhook_id=AsyncMock(),
        _async_save_config_or_keep_onewire_status=AsyncMock(),
        _track_plan_list_read=MagicMock(),
        _schedule_full_setup=MagicMock(),
        _merge_onewire_values=MagicMock(),
    )

    asyncio.run(ComexioCoordinator._async_run_update(coordinator))

    coordinator.os_update_hint.installed_version_changed.assert_called_once_with("11.1.6", scraped=scraped)
    hint_call = coordinator._update_doorstation_function_plan_hint.call_args
    assert hint_call.args[1] is original
    assert hint_call.args[2] == 100.0
    assert hint_call.kwargs == {"scraped": scraped}


def test_the_coordinator_reads_the_selection_and_the_import_from_the_options_of_the_poll() -> None:
    tracker = DoorstationTracker()
    tracker.update({EXT_ID: Doorstation(ext_id=EXT_ID, camera_id=1, name=NAME)})
    coordinator = _coordinator(tracker)
    options = {"import_ios": False, "logikplan_io_extensions": [NAME]}
    coordinator.config_entry.options = options

    ComexioCoordinator._update_doorstation_function_plan_hint(coordinator, [], options, 1.0, scraped=True)

    kwargs = coordinator.doorstation_function_plan_hint.update.call_args.kwargs
    assert (kwargs["selected_extensions"], kwargs["import_ios"]) == ([NAME], False)
