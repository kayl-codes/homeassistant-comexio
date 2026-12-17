"""The Web-IO repair while its entry is not loaded.

The audit raises the sync repair during the entry's first refresh, before setup stores the coordinator in
``hass.data`` and long before the button platform registers ``press_action``, and the repair outlives a reload or
a failed setup. A click on it in that window used to press the sync button and then fail on
``hass.data[DOMAIN][entry_id]`` with a KeyError (or on the missing service), logged as "Repair Fehler" and shown as
"sync failed". It now says the entry is not loaded and presses nothing.
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

from homeassistant.config_entries import ConfigEntryState
import pytest

from custom_components.comexio import repairs as repairs_module
from custom_components.comexio.const import CONF_SERVER_ID, DOMAIN
from custom_components.comexio.repairs import ComexioRepairFlow

ENTRY_ID = "e1"
SYNC_BUTTON = "button.cx1_sync"


def _coordinator(in_sync: bool = False, **busy: Any) -> SimpleNamespace:
    """A coordinator whose sync button would take a press, unless `busy` sets one of the refusals."""
    return SimpleNamespace(
        in_sync=in_sync,
        async_refresh=AsyncMock(),
        _sync_lock=busy.get("sync_lock", MagicMock(locked=MagicMock(return_value=False))),
        _restore_lock=busy.get("restore_lock", MagicMock(locked=MagicMock(return_value=False))),
        plan_edits_running=busy.get("plan_edits_running", False),
        unloading=busy.get("unloading", False),
        first_poll_pending=False,
    )


def _flow(
    coordinators: dict[str, Any],
    state: ConfigEntryState = ConfigEntryState.LOADED,
    data: dict[str, Any] | None = None,
    language: str = "en",
) -> tuple[ComexioRepairFlow, SimpleNamespace]:
    flow = ComexioRepairFlow("sync_mismatch_cx1", {"entry_id": ENTRY_ID, "counts": {"missing": 2}})
    entry = SimpleNamespace(
        entry_id=ENTRY_ID, data={CONF_SERVER_ID: "cx1"} if data is None else data, options={}, state=state
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(language=language),
        data={DOMAIN: coordinators},
        config_entries=SimpleNamespace(async_get_entry=MagicMock(return_value=entry), async_update_entry=MagicMock()),
        services=SimpleNamespace(async_call=AsyncMock()),
        # The sync button is enabled: it has a state.
        states=SimpleNamespace(get=MagicMock(return_value=SimpleNamespace(state="unknown"))),
    )
    flow.hass = hass  # type: ignore[assignment]
    flow.async_abort = MagicMock(side_effect=lambda **kw: {"type": "abort", **kw})  # type: ignore[method-assign]
    flow.async_create_entry = MagicMock(side_effect=lambda **kw: {"type": "create_entry", **kw})  # type: ignore[method-assign]
    return flow, hass


def _submit(
    flow: ComexioRepairFlow, action: str, button: str | None = SYNC_BUTTON, sleep: AsyncMock | None = None
) -> dict[str, Any]:
    registry = SimpleNamespace(async_get_entity_id=MagicMock(return_value=button))
    with (
        patch.object(repairs_module.er, "async_get", return_value=registry),
        patch.object(repairs_module.ir, "async_delete_issue") as delete_issue,
        patch.object(repairs_module.asyncio, "sleep", AsyncMock() if sleep is None else sleep),
    ):
        result = asyncio.run(flow.async_step_select_action({"action": action}))
    result["deleted_issue"] = delete_issue.called
    result["button_lookups"] = registry.async_get_entity_id.call_args_list
    return result


@pytest.mark.parametrize("action", ["full_sync", "create_missing"])
def test_a_sync_action_before_setup_stored_the_coordinator_says_so_and_presses_nothing(action: str) -> None:
    flow, hass = _flow({}, ConfigEntryState.SETUP_IN_PROGRESS)

    result = _submit(flow, action)

    assert (result["type"], result["reason"]) == ("abort", "entry_loading")
    hass.services.async_call.assert_not_awaited()
    assert not result["deleted_issue"]


@pytest.mark.parametrize(
    "state",
    [
        ConfigEntryState.SETUP_IN_PROGRESS,  # coordinator stored, button platform (press_action) not yet set up
        ConfigEntryState.UNLOAD_IN_PROGRESS,  # coordinator still stored, platforms going away
        ConfigEntryState.SETUP_RETRY,
    ],
)
def test_a_stored_coordinator_of_an_entry_that_is_not_loaded_presses_nothing(
    state: ConfigEntryState, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = _coordinator()
    flow, hass = _flow({ENTRY_ID: coordinator}, state)

    with caplog.at_level(logging.INFO):
        result = _submit(flow, "full_sync")

    assert (result["type"], result["reason"]) == ("abort", "entry_loading")
    hass.services.async_call.assert_not_awaited()
    coordinator.async_refresh.assert_not_awaited()
    # A wait, not a fault: the dialog tells the user, the log only notes it.
    assert [r.levelno for r in caplog.records if "not loaded" in r.getMessage()] == [logging.INFO]


def test_a_loaded_entry_without_a_stored_coordinator_is_refused_and_logged_as_a_fault(
    caplog: pytest.LogCaptureFixture,
) -> None:
    flow, hass = _flow({}, ConfigEntryState.LOADED)

    with caplog.at_level(logging.INFO):
        result = _submit(flow, "full_sync")

    assert (result["type"], result["reason"]) == ("abort", "entry_loading")
    hass.services.async_call.assert_not_awaited()
    assert [r.levelno for r in caplog.records if "not loaded" in r.getMessage()] == [logging.WARNING]


@pytest.mark.parametrize(
    "busy",
    [
        {"sync_lock": MagicMock(locked=MagicMock(return_value=True))},  # range check or reload holds it
        {"restore_lock": MagicMock(locked=MagicMock(return_value=True))},
        {"plan_edits_running": True},
        {"unloading": True},
    ],
)
def test_a_press_the_sync_button_would_turn_away_is_refused_before_it_is_sent(busy: dict[str, Any]) -> None:
    # Sent non-blocking, it would be reported as started and the repair removed although nothing ran.
    coordinator = _coordinator(**busy)
    flow, hass = _flow({ENTRY_ID: coordinator})

    result = _submit(flow, "full_sync")

    assert (result["type"], result["reason"]) == ("abort", "sync_blocked")
    hass.services.async_call.assert_not_awaited()
    assert not result["deleted_issue"]


@pytest.mark.parametrize("registered", [False, True])
def test_a_missing_or_disabled_sync_button_is_refused(registered: bool, caplog: pytest.LogCaptureFixture) -> None:
    # A disabled button is registered but has no state; neither takes a press. An unregistered button keeps a
    # state here, so a guessed entity_id (the former fallback) would be pressed and fail the test.
    flow, hass = _flow({ENTRY_ID: _coordinator()})
    if registered:
        hass.states.get.return_value = None

    with caplog.at_level(logging.WARNING):
        result = _submit(flow, "full_sync", button=SYNC_BUTTON if registered else None)

    assert (result["type"], result["reason"]) == ("abort", "sync_button_unavailable")
    hass.services.async_call.assert_not_awaited()
    assert not result["deleted_issue"]
    assert any("missing or disabled" in r.getMessage() for r in caplog.records)


def test_ignoring_the_repair_needs_no_loaded_entry() -> None:
    """Switching the audit warnings off only writes the entry's options."""
    flow, hass = _flow({}, ConfigEntryState.SETUP_RETRY)

    result = _submit(flow, "ignore")

    assert result["type"] == "create_entry"
    options = hass.config_entries.async_update_entry.call_args.kwargs["options"]
    assert options["audit_ignored"] is True
    assert result["deleted_issue"]
    hass.services.async_call.assert_not_awaited()


def test_a_running_sync_is_reported_before_anything_else() -> None:
    coordinator = _coordinator(in_sync=True)
    flow, hass = _flow({ENTRY_ID: coordinator})

    result = _submit(flow, "full_sync")

    assert (result["type"], result["reason"]) == ("abort", "already_in_sync")
    hass.services.async_call.assert_not_awaited()


@pytest.mark.parametrize(
    ("language", "title"), [("en", "Action 'full_sync' started"), ("de", "Aktion 'full_sync' gestartet")]
)
def test_a_sync_action_on_a_loaded_entry_presses_the_button_then_refreshes_its_coordinator(
    language: str, title: str
) -> None:
    coordinator = _coordinator()
    flow, hass = _flow({ENTRY_ID: coordinator}, language=language)
    order = Mock()
    order.attach_mock(hass.services.async_call, "press")
    order.attach_mock(coordinator.async_refresh, "refresh")
    sleep = AsyncMock()
    order.attach_mock(sleep, "sleep")

    result = _submit(flow, "full_sync", sleep=sleep)

    assert (result["type"], result["title"]) == ("create_entry", title)
    # The pause gives the non-blocking press time to take the sync lock, so the refresh skips the audit (in_sync).
    assert [name for name, *_ in order.mock_calls] == ["press", "sleep", "refresh"]
    sleep.assert_awaited_once_with(0.5)
    # Awaited, not only called: an un-awaited coroutine would be recorded in the order all the same.
    hass.services.async_call.assert_awaited_once_with(
        DOMAIN, "press_action", {"entity_id": SYNC_BUTTON, "action": "full_sync"}, blocking=False
    )
    coordinator.async_refresh.assert_awaited_once_with()
    # The fake registry answers any lookup: pin that the flow asks for this entry's sync button.
    assert result["button_lookups"] == [call("button", DOMAIN, "comexio_cx1_webio_sync_start_btn")]


@pytest.mark.parametrize("replacement", [None, "new coordinator", "unloading"])
def test_a_coordinator_an_unload_or_reload_took_during_the_press_is_not_refreshed(replacement: Any) -> None:
    coordinator = _coordinator()
    flow, hass = _flow({ENTRY_ID: coordinator})
    entry = hass.config_entries.async_get_entry.return_value

    def _unload_meanwhile(*_args: Any, **_kwargs: Any) -> None:
        if replacement is None:
            del hass.data[DOMAIN][ENTRY_ID]
        elif replacement == "unloading":
            # async_unload_entry pops the coordinator only after the platforms are unloaded.
            entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
        else:
            hass.data[DOMAIN][ENTRY_ID] = replacement

    hass.services.async_call.side_effect = _unload_meanwhile

    result = _submit(flow, "full_sync")

    assert result["type"] == "create_entry"
    hass.services.async_call.assert_awaited_once()
    coordinator.async_refresh.assert_not_awaited()


def test_an_entry_without_server_id_presses_nothing() -> None:
    coordinator = _coordinator()
    flow, hass = _flow({ENTRY_ID: coordinator}, data={})

    result = _submit(flow, "full_sync")

    assert (result["type"], result["reason"]) == ("abort", "missing_server_id")
    hass.services.async_call.assert_not_awaited()
    coordinator.async_refresh.assert_not_awaited()


def test_a_failing_press_is_reported_as_failed_and_keeps_the_repair() -> None:
    coordinator = _coordinator()
    flow, hass = _flow({ENTRY_ID: coordinator})
    hass.services.async_call.side_effect = RuntimeError("boom")

    result = _submit(flow, "full_sync")

    assert (result["type"], result["reason"]) == ("abort", "sync_failed")
    assert not result["deleted_issue"]
    coordinator.async_refresh.assert_not_awaited()


def test_a_refresh_that_fails_after_the_press_still_reports_the_action_started(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The press is out and the action runs: "sync failed" would make the user retry a running action.
    coordinator = _coordinator()
    coordinator.async_refresh.side_effect = RuntimeError("boom")
    flow, hass = _flow({ENTRY_ID: coordinator})

    with caplog.at_level(logging.ERROR, logger=repairs_module.__name__):
        result = _submit(flow, "full_sync")

    assert (result["type"], result["title"]) == ("create_entry", "Action 'full_sync' started")
    hass.services.async_call.assert_awaited_once()
    coordinator.async_refresh.assert_awaited_once_with()
    logged = [r for r in caplog.records if "refresh after it failed" in r.getMessage()]
    assert [r.exc_info is not None for r in logged] == [True]
    # No second line that reads like the action itself failed.
    assert "Repair action full_sync failed" not in caplog.text
