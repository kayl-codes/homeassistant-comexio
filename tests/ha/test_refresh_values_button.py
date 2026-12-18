"""The "Update values" button reads the live values of markers, KNX objects and IOs once, without the full poll."""

import asyncio
import logging
import re
from unittest.mock import patch

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.const import (
    CERTIFICATE_CHANGED_MSG,
    DOMAIN,
    LOGBOOK_ENTRY_EVENT,
    LOGIN_ERROR_CERTIFICATE,
    LOGIN_ERROR_CONNECTION,
    LOGIN_ERROR_REJECTED,
    LOGIN_REJECTED_MSG,
    VALUES_REFRESH_BLOCKED_MSG,
    VALUES_REFRESH_FAILED_MSG,
    VALUES_REFRESH_UNREACHABLE_MSG,
)
from custom_components.comexio.coordinator import ComexioCoordinator
from tests.ha.conftest import SERVER_ID

BUTTON = f"button.{SERVER_ID}_refresh_values_btn"
MARKER_SWITCH = f"switch.{SERVER_ID}_m1"


async def _loaded(
    hass: HomeAssistant, entry: MockConfigEntry, api_returns: dict, marker_value: str = "1"
) -> ComexioCoordinator:
    api_returns["get_live_states"] = ({"1": marker_value}, {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return hass.data[DOMAIN][entry.entry_id]


async def _press(hass: HomeAssistant) -> None:
    await hass.services.async_call(BUTTON_DOMAIN, SERVICE_PRESS, {"entity_id": BUTTON}, blocking=True)


async def test_the_button_takes_the_values_comexio_has_now(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    assert hass.states.get(MARKER_SWITCH).state == "on"
    polls = api.get_raw_config.await_count

    api.get_live_states.return_value = ({"1": "0"}, {})
    await _press(hass)

    assert hass.states.get(MARKER_SWITCH).state == "off"
    assert api.get_raw_config.await_count == polls  # no scrape of the config, only the values
    api.get_io_live_states.assert_awaited()


async def test_the_button_is_unavailable_while_it_reads_and_the_activity_log_gets_the_end(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    seen: list[str] = []
    entries: list[dict] = []
    hass.bus.async_listen(LOGBOOK_ENTRY_EVENT, lambda event: entries.append(dict(event.data)))

    async def _read(*_args: object) -> tuple[dict, dict]:
        seen.append(hass.states.get(BUTTON).state)  # the state while the read is under way
        return {"1": "1"}, {}

    api.get_live_states.side_effect = _read
    await _press(hass)
    await hass.async_block_till_done()

    assert seen == [STATE_UNAVAILABLE]
    assert hass.states.get(BUTTON).state != STATE_UNAVAILABLE
    assert len(entries) == 1
    assert entries[0]["entity_id"] == BUTTON
    assert entries[0]["message"].startswith("Values updated in ")


async def test_a_failed_read_ends_available_with_an_entry_in_the_activity_log(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    mock_comexio_api[-1].get_live_states.return_value = (None, None)
    entries: list[dict] = []
    hass.bus.async_listen(LOGBOOK_ENTRY_EVENT, lambda event: entries.append(dict(event.data)))

    with pytest.raises(HomeAssistantError):
        await _press(hass)
    await hass.async_block_till_done()

    assert hass.states.get(BUTTON).state != STATE_UNAVAILABLE
    assert [entry["message"] for entry in entries] == [f"Update values failed: {VALUES_REFRESH_FAILED_MSG}"]


async def test_a_marker_comexio_gives_no_value_for_keeps_its_last_one(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    mock_comexio_api[-1].get_live_states.return_value = ({}, {})

    await _press(hass)

    assert hass.states.get(MARKER_SWITCH).state == "on"


async def test_a_refresh_comexio_does_not_answer_fails_and_keeps_the_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    mock_comexio_api[-1].get_live_states.return_value = (None, None)

    with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_FAILED_MSG)):
        await _press(hass)

    assert hass.states.get(MARKER_SWITCH).state == "on"
    assert "Comexio gave no values for some or all items" in caplog.text
    assert "the marker/KNX read gave nothing" in caplog.text


async def test_a_read_without_an_answer_does_not_undo_a_failed_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    mock_comexio_api[-1].get_live_states.return_value = (None, None)
    coordinator.last_update_success = False

    # Called directly: the button itself is unavailable after a failed poll.
    with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_FAILED_MSG)):
        await coordinator.async_refresh_live_values()

    assert not coordinator.last_update_success


async def test_a_complete_read_undoes_a_failed_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    coordinator.last_update_success = False

    await coordinator.async_refresh_live_values()

    assert coordinator.last_update_success


@pytest.mark.parametrize("busy", ["sync", "restore"])
async def test_nothing_is_read_while_a_sync_or_restore_runs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    busy: str,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.reset_mock()
    lock = coordinator._sync_lock if busy == "sync" else coordinator._restore_lock

    async with lock:
        with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_BLOCKED_MSG)):
            await _press(hass)

    api.get_live_states.assert_not_awaited()


async def test_a_second_press_while_one_is_reading_reads_nothing_more(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.reset_mock()

    async with coordinator._values_refresh_lock:
        with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_BLOCKED_MSG)):
            await _press(hass)

    api.get_live_states.assert_not_awaited()


async def test_a_poll_waits_for_a_read_that_is_under_way(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    reading = asyncio.Event()
    release = asyncio.Event()

    async def _slow_read(*_args: object) -> tuple[dict, dict]:
        reading.set()
        await release.wait()
        return {"1": "0"}, {}

    api.get_live_states.side_effect = _slow_read
    polls = api.get_raw_config.await_count
    press = hass.async_create_task(_press(hass))
    await reading.wait()

    poll = hass.async_create_task(coordinator.async_refresh())
    for _ in range(10):
        await asyncio.sleep(0)
    assert api.get_raw_config.await_count == polls  # the poll has not started its fetch beside the read

    release.set()
    await press
    await poll
    await hass.async_block_till_done()

    assert api.get_raw_config.await_count == polls + 1  # it ran after the read


async def test_a_lapsed_admin_session_is_logged_in_again_and_the_read_repeated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.login.reset_mock()
    api.get_live_states.reset_mock()
    api.get_live_states.side_effect = [(None, None), ({"1": "0"}, {})]

    await _press(hass)

    api.login.assert_awaited_once()
    assert api.get_live_states.await_count == 2
    assert hass.states.get(MARKER_SWITCH).state == "off"


async def test_no_second_read_when_the_login_does_not_work_either(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.reset_mock()
    api.get_live_states.return_value = (None, None)
    api.login.return_value = False

    with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_FAILED_MSG)):
        await _press(hass)

    api.get_live_states.assert_awaited_once()


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        (LOGIN_ERROR_REJECTED, LOGIN_REJECTED_MSG),
        (LOGIN_ERROR_CERTIFICATE, CERTIFICATE_CHANGED_MSG),
        (LOGIN_ERROR_CONNECTION, VALUES_REFRESH_UNREACHABLE_MSG),
    ],
    ids=["rejected", "certificate", "unreachable"],
)
async def test_a_login_that_does_not_work_says_why(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    reason: str,
    message: str,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.return_value = (None, None)
    api.login.return_value = False
    api.last_login_error = reason

    with pytest.raises(HomeAssistantError, match=re.escape(message)):
        await _press(hass)


async def test_no_second_read_when_a_sync_starts_during_the_login(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.reset_mock()
    api.get_live_states.return_value = (None, None)

    async def _login_while_a_sync_starts() -> bool:
        await coordinator._sync_lock.acquire()
        return True

    api.login.side_effect = _login_while_a_sync_starts
    try:
        with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_BLOCKED_MSG)):
            await _press(hass)
    finally:
        coordinator._sync_lock.release()

    api.get_live_states.assert_awaited_once()


async def test_nothing_is_read_when_a_sync_starts_while_the_press_waits_for_the_read_lock(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.reset_mock()
    # Free at the first look, taken by the second: what the look inside the lock is there for.
    looks = iter([False, True])

    with (
        patch.object(coordinator, "_values_refresh_blocked", lambda: next(looks)),
        pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_BLOCKED_MSG)),
    ):
        await _press(hass)

    api.get_live_states.assert_not_awaited()


async def test_what_comexio_did_answer_is_applied_when_the_rest_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.return_value = ({"1": "0"}, {})  # the markers answer ...
    api.get_io_live_states.return_value = None  # ... the IOs do not

    with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_FAILED_MSG)):
        await _press(hass)

    assert hass.states.get(MARKER_SWITCH).state == "off"


async def test_a_push_during_the_read_wins_over_its_older_answer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns, marker_value="0")
    api = mock_comexio_api[-1]

    async def _read_while_pushed(*_args: object) -> tuple[dict, dict]:
        coordinator.update_marker("1", "1")  # Comexio pushes "on" while it answers with the older "off"
        return {"1": "0"}, {}

    api.get_live_states.side_effect = _read_while_pushed
    await _press(hass)

    assert hass.states.get(MARKER_SWITCH).state == "on"


@pytest.mark.logged_exception
async def test_an_unexpected_error_ends_available_with_an_entry_in_the_activity_log(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _loaded(hass, mock_config_entry, api_returns)
    mock_comexio_api[-1].get_live_states.side_effect = RuntimeError("secret detail")
    caplog.set_level(logging.ERROR, logger="custom_components.comexio")
    entries: list[dict] = []
    hass.bus.async_listen(LOGBOOK_ENTRY_EVENT, lambda event: entries.append(dict(event.data)))

    with pytest.raises(HomeAssistantError, match="RuntimeError") as raised:
        await _press(hass)
    await hass.async_block_till_done()

    assert "secret detail" not in str(raised.value)  # the class only, never the error text
    assert hass.states.get(BUTTON).state != STATE_UNAVAILABLE
    assert [entry["message"] for entry in entries] == ["Update values failed: RuntimeError"]
    # "see the log" must be true: the traceback is there.
    (logged,) = [r for r in caplog.records if "Updating the values failed" in r.getMessage()]
    assert logged.exc_info is not None
    assert logged.exc_info[0] is RuntimeError


async def test_nothing_is_read_while_the_setup_runs_from_the_saved_config_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    api = mock_comexio_api[-1]
    api.get_live_states.reset_mock()
    coordinator.started_from_saved_config = True  # another certificate than the pinned one (#250)

    with pytest.raises(HomeAssistantError, match=re.escape(VALUES_REFRESH_BLOCKED_MSG)):
        await _press(hass)

    api.get_live_states.assert_not_awaited()


async def test_the_values_can_be_read_while_the_first_full_poll_is_still_to_come(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    coordinator = await _loaded(hass, mock_config_entry, api_returns)
    mock_comexio_api[-1].get_live_states.return_value = ({"1": "0"}, {})
    coordinator.first_poll_pending = True  # the second stage has not started its poll yet

    await _press(hass)

    assert hass.states.get(MARKER_SWITCH).state == "off"
