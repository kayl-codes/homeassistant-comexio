"""Repair for a newer Comexio OS release: when it is raised, what it says, when it goes, and its schedule."""

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
import functools
from functools import partial
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiocomexio import ComexioAuthenticationError, ComexioClient, ComexioConnectionError, OsUpdate
import pytest

from custom_components.comexio import coordinator as coordinator_module, os_update_hint as hint_module
from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.const import (
    DOMAIN,
    OS_UPDATE_CHECK_HOURS,
    OS_UPDATE_CHECK_LAST_WEEKDAY,
    OS_UPDATE_RETRY_DELAY_SEC,
    OS_UPDATE_RETRY_MAX,
    os_update_signal,
)
from custom_components.comexio.coordinator import ComexioCoordinator
from custom_components.comexio.os_update_hint import NO_UPDATE_INFOS, OsUpdateHint, release_notes_markdown
from custom_components.comexio.unsupported_ios import markdown_text


def _sync[**P](test: Callable[P, Coroutine[Any, Any, None]]) -> Callable[P, None]:
    """Run an async test to its end (the unit tests have no asyncio plugin)."""

    @functools.wraps(test)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(test(*args, **kwargs))

    return wrapper


SERVER = "iosrv1"
MONDAY = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)
SATURDAY = datetime(2026, 12, 19, 8, 0, tzinfo=UTC)


@pytest.fixture
def signals() -> Any:
    """The dispatcher call the hint tells its entity with, replaced."""
    with patch.object(hint_module, "async_dispatcher_send") as send:
        yield send


def _hint() -> OsUpdateHint:
    return OsUpdateHint(MagicMock(), SERVER)


def _notes(*items: str) -> AsyncMock:
    return AsyncMock(return_value=tuple(items))


@_sync
async def test_a_newer_offer_is_kept_with_the_notes_and_the_entity_is_told(signals: Any) -> None:
    hint = _hint()

    assert await hint.async_update("11.1.6", "11.1.5", _notes("#3398: fix", "#3400: more")) is True

    assert hint.offered == "11.1.6"
    assert hint.installed == "11.1.5"
    assert hint.checked is True
    assert hint.release_notes == f"- {markdown_text('#3398: fix')}\n- {markdown_text('#3400: more')}"
    signals.assert_called_with(hint._hass, os_update_signal(SERVER))


@pytest.mark.parametrize(("offered", "installed"), [("11.1.5", "11.1.5"), ("11.1.4", "11.1.5"), ("11.1", "11.1.0")])
@_sync
async def test_an_offer_that_is_not_newer_is_no_offer_but_a_known_state(
    signals: Any, offered: str, installed: str
) -> None:
    fetch = _notes("never read")
    hint = _hint()

    await hint.async_update(offered, installed, fetch)

    fetch.assert_not_called()
    assert hint.offered is None
    assert hint.release_notes is None
    assert hint.checked is True  # "no offer" now means "up to date"
    signals.assert_called_once()


@_sync
async def test_a_page_without_notes_says_no_update_infos(signals: Any) -> None:
    hint = _hint()

    await hint.async_update("11.1.6", "11.1.5", _notes())

    assert hint.release_notes == NO_UPDATE_INFOS


@_sync
async def test_notes_that_cannot_be_read_still_offer_the_release(
    signals: Any, caplog: pytest.LogCaptureFixture
) -> None:
    fetch = AsyncMock(side_effect=ComexioConnectionError("page down"))
    hint = _hint()

    with caplog.at_level(logging.WARNING):
        await hint.async_update("11.1.6", "11.1.5", fetch)

    assert hint.offered == "11.1.6"
    assert hint.release_notes == NO_UPDATE_INFOS
    assert "not read" in caplog.text


@pytest.mark.parametrize("installed", [None, "not a version", ""])
@_sync
async def test_an_installed_version_that_cannot_be_compared_changes_nothing(
    signals: Any, caplog: pytest.LogCaptureFixture, installed: str | None
) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    signals.reset_mock()

    with caplog.at_level(logging.WARNING):
        await hint.async_update("11.1.6", installed, _notes())
        await hint.async_update("11.1.6", installed, _notes())

    signals.assert_not_called()
    assert hint.offered == "11.1.6"
    assert hint.installed == "11.1.5"
    assert caplog.text.count("cannot compare") == 1


@_sync
async def test_text_from_the_page_stays_literal_in_the_notes(signals: Any) -> None:
    hint = _hint()

    await hint.async_update("11.1.6", "11.1.5", _notes("[click](https://evil.example) **bold**"))

    assert hint.release_notes == f"- {markdown_text('[click](https://evil.example) **bold**')}"
    assert "[click](https://evil.example)" not in (hint.release_notes or "")


def test_release_notes_markdown_without_items_is_no_update_infos() -> None:
    assert release_notes_markdown(()) == NO_UPDATE_INFOS


@_sync
async def test_the_offer_goes_once_a_poll_shows_the_new_version(signals: Any) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    signals.reset_mock()

    hint.installed_version_changed("11.1.5")
    signals.assert_not_called()
    hint.installed_version_changed("11.1.6")

    signals.assert_called_once()
    assert hint.offered is None
    assert hint.installed == "11.1.6"


@_sync
async def test_an_unreadable_installed_version_of_a_poll_keeps_the_offer(signals: Any) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    signals.reset_mock()

    hint.installed_version_changed("11.1.6-beta")

    signals.assert_not_called()
    assert hint.offered == "11.1.6"
    assert hint.installed == "11.1.5"


@_sync
async def test_a_check_while_comexio_installs_changes_nothing(signals: Any) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    hint.begin_install()
    signals.reset_mock()
    fetch = _notes()

    assert await hint.async_update("11.1.7", "11.1.5", fetch) is True

    fetch.assert_not_awaited()
    signals.assert_not_called()
    assert hint.offered == "11.1.6"


@_sync
async def test_a_poll_without_a_scrape_does_not_take_the_old_version_back(signals: Any) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    hint.begin_install()
    hint.end_install(keep_offer=False, done=True)  # Comexio answered with the new version
    signals.reset_mock()

    hint.installed_version_changed("11.1.5", scraped=False)

    signals.assert_not_called()
    assert hint.installed == "11.1.6"


def test_a_poll_without_an_offer_only_takes_the_installed_version(signals: Any) -> None:
    hint = _hint()

    hint.installed_version_changed("11.1.6")

    assert hint.installed == "11.1.6"
    assert hint.offered is None
    assert hint.checked is False  # a poll alone does not say what is on offer


@_sync
async def test_an_unexpected_error_leaves_the_state_and_is_logged_once(
    signals: Any, caplog: pytest.LogCaptureFixture
) -> None:
    hint = _hint()

    with caplog.at_level(logging.DEBUG), patch.object(hint_module, "is_newer_version", side_effect=ValueError("boom")):
        assert await hint.async_update("11.1.6", "11.1.5", _notes()) is False
        await hint.async_update("11.1.6", "11.1.5", _notes())

    assert caplog.text.count("could not be updated") == 1
    assert hint.offered is None


@_sync
async def test_a_check_that_works_again_logs_a_new_failure_afresh(
    signals: Any, caplog: pytest.LogCaptureFixture
) -> None:
    hint = _hint()
    with caplog.at_level(logging.ERROR), patch.object(hint_module, "is_newer_version", side_effect=ValueError("x")):
        await hint.async_update("11.1.6", "11.1.5", _notes())
    await hint.async_update("11.1.6", "11.1.5", _notes())
    with caplog.at_level(logging.ERROR), patch.object(hint_module, "is_newer_version", side_effect=ValueError("x")):
        await hint.async_update("11.1.7", "11.1.5", _notes())

    assert caplog.text.count("could not be updated") == 2


# --- the schedule and the check itself ---------------------------------------------------------------------


def _coordinator(update: OsUpdate | None, *, installed: str | None = "11.1.5") -> Any:
    return SimpleNamespace(
        hass=MagicMock(),
        api=SimpleNamespace(
            session_is_gone=False,
            comexio_version=installed,
            check_os_update=AsyncMock(return_value=update),
        ),
        server_id=SERVER,
        os_update_hint=SimpleNamespace(async_update=AsyncMock(return_value=True), installing=False, offered=None),
        _os_update_check_running=False,
        _async_fetch_os_release_notes=AsyncMock(),
    )


def test_the_schedule_is_four_times_a_day_on_working_days() -> None:
    assert OS_UPDATE_CHECK_HOURS == (8, 12, 16, 20)
    assert OS_UPDATE_CHECK_LAST_WEEKDAY == 4  # Friday


@pytest.mark.parametrize(("now", "runs"), [(MONDAY, True), (SATURDAY, False)])
@_sync
async def test_the_scheduled_tick_runs_on_working_days_only(now: datetime, runs: bool) -> None:
    coordinator = SimpleNamespace(_async_check_os_update=AsyncMock())

    await ComexioCoordinator._async_os_update_check_tick(coordinator, now)

    assert coordinator._async_check_os_update.await_count == int(runs)


@_sync
async def test_the_first_check_after_the_start_runs_on_any_day() -> None:
    coordinator = _first_check(state_unknown=False)

    with patch.object(coordinator_module, "async_call_later") as later:
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    coordinator._async_check_os_update.assert_awaited_once()
    later.assert_not_called()


def _first_check(*, state_unknown: bool, retries: int = 0, unloading: bool = False) -> SimpleNamespace:
    coordinator = SimpleNamespace(
        hass=MagicMock(),
        server_id=SERVER,
        unloading=unloading,
        _os_update_state_unknown=state_unknown,
        _os_update_retries=retries,
        _os_update_retry=None,
        _os_update_cancelled=False,
        _async_check_os_update=AsyncMock(),
        _async_os_update_first_check=MagicMock(),
        _os_update_check_running=False,
        os_update_hint=SimpleNamespace(installing=False),
    )
    coordinator._retry_os_update_check = partial(ComexioCoordinator._retry_os_update_check, coordinator)
    return coordinator


@pytest.mark.parametrize(
    ("retries", "unloading", "again"),
    [
        pytest.param(0, False, True, id="first try"),
        pytest.param(OS_UPDATE_RETRY_MAX - 1, False, True, id="last try"),
        pytest.param(OS_UPDATE_RETRY_MAX, False, False, id="given up"),
        pytest.param(0, True, False, id="unloading"),
    ],
)
@_sync
async def test_the_first_check_is_tried_again_while_the_state_is_unknown(
    retries: int, unloading: bool, again: bool
) -> None:
    coordinator = _first_check(state_unknown=True, retries=retries, unloading=unloading)

    with patch.object(coordinator_module, "async_call_later") as later:
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    assert later.call_count == int(again)
    if again:
        assert later.call_args.args[1:] == (OS_UPDATE_RETRY_DELAY_SEC, coordinator._async_os_update_first_check)
        assert coordinator._os_update_retry is later.return_value
        assert coordinator._os_update_retries == retries + 1


@pytest.mark.parametrize(
    ("offer", "compared", "adopted", "unknown"),
    [
        pytest.param(None, True, True, True, id="no answer"),
        pytest.param(OsUpdate(release_version="11.1.6"), True, False, True, id="state unreadable or busy"),
        pytest.param(OsUpdate(release_version="11.1.6"), False, True, True, id="not compared"),
        pytest.param(OsUpdate(release_version="11.1.6"), True, True, False, id="settled"),
    ],
)
@_sync
async def test_the_check_says_whether_it_could_tell_if_comexio_installs(
    offer: OsUpdate | None, compared: bool, adopted: bool, unknown: bool
) -> None:
    coordinator = _coordinator(offer)
    coordinator.os_update_hint.async_update.return_value = compared

    with patch.object(coordinator_module, "async_adopt_running_os_update", AsyncMock(return_value=adopted)) as adopt:
        await ComexioCoordinator._async_check_os_update(coordinator)

    assert coordinator._os_update_state_unknown is unknown
    assert adopt.await_count == int(offer is not None)  # also when the versions could not be compared


@_sync
async def test_the_check_hands_the_offer_and_the_installed_version_to_the_hint() -> None:
    coordinator = _coordinator(OsUpdate(release_version="11.1.6"))

    await ComexioCoordinator._async_check_os_update(coordinator)

    coordinator.os_update_hint.async_update.assert_awaited_once_with(
        "11.1.6", "11.1.5", coordinator._async_fetch_os_release_notes
    )
    assert coordinator._os_update_check_running is False


@_sync
async def test_a_check_without_an_answer_leaves_the_repair_alone() -> None:
    coordinator = _coordinator(None)

    await ComexioCoordinator._async_check_os_update(coordinator)

    coordinator.os_update_hint.async_update.assert_not_called()
    assert coordinator._os_update_check_running is False


@_sync
async def test_a_check_does_not_start_while_another_is_running() -> None:
    coordinator = _coordinator(OsUpdate(release_version="11.1.6"))
    coordinator._os_update_check_running = True

    await ComexioCoordinator._async_check_os_update(coordinator)

    coordinator.api.check_os_update.assert_not_called()


@_sync
async def test_a_failed_request_releases_the_running_flag() -> None:
    coordinator = _coordinator(None)
    coordinator.api.check_os_update.side_effect = ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await ComexioCoordinator._async_check_os_update(coordinator)

    assert coordinator._os_update_check_running is False


@_sync
async def test_the_check_sends_nothing_after_the_connections_closed() -> None:
    coordinator = _coordinator(OsUpdate(release_version="11.1.6"))
    coordinator.api.session_is_gone = True

    await ComexioCoordinator._async_check_os_update(coordinator)

    coordinator.api.check_os_update.assert_not_called()


@_sync
async def test_the_release_notes_are_read_over_home_assistants_session_not_comexios() -> None:
    hass = MagicMock()
    coordinator = SimpleNamespace(hass=hass, api=SimpleNamespace(session=object()))
    home_assistant_session = object()
    with (
        patch.object(coordinator_module, "async_get_clientsession", return_value=home_assistant_session) as get,
        patch.object(coordinator_module, "fetch_release_notes", new=AsyncMock(return_value=("a",))) as fetch,
    ):
        result = await ComexioCoordinator._async_fetch_os_release_notes(coordinator, "11.1.6")

    get.assert_called_once_with(hass)
    fetch.assert_awaited_once_with(home_assistant_session, "11.1.6")
    assert result == ("a",)


@_sync
async def test_the_state_is_left_alone_while_comexio_installs(signals: Any) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    hint.begin_install()
    signals.reset_mock()
    notes = _notes()

    await hint.async_update("11.1.5", "11.1.5", notes)
    hint.installed_version_changed("11.1.6")

    signals.assert_not_called()
    notes.assert_not_awaited()
    assert hint.offered == "11.1.6"
    assert hint.installed == "11.1.5"


@_sync
async def test_an_installation_started_while_the_notes_are_read_is_not_overwritten(signals: Any) -> None:
    hint = _hint()

    async def notes(_version: str) -> tuple[str, ...]:
        hint.begin_install()
        return ()

    await hint.async_update("11.1.6", "11.1.5", notes)

    assert hint.offered is None
    assert hint.installing is True


@_sync
async def test_an_unexpected_error_of_the_notes_still_offers_the_release(
    signals: Any, caplog: pytest.LogCaptureFixture
) -> None:
    hint = _hint()

    with caplog.at_level(logging.WARNING):
        await hint.async_update("11.1.6", "11.1.5", AsyncMock(side_effect=ValueError("boom")))
        await hint.async_update("11.1.6", "11.1.5", AsyncMock(side_effect=ValueError("boom")))

    assert hint.offered == "11.1.6"
    assert caplog.text.count("Release notes of Comexio OS 11.1.6 not read: ValueError: boom") == 1
    assert "Traceback" in caplog.text  # not one of the library's own errors


@pytest.mark.parametrize(
    ("offered", "kept"),
    [pytest.param("11.1.6", True, id="same release"), pytest.param("11.1.7", False, id="newer release")],
)
@_sync
async def test_a_failed_read_keeps_the_notes_of_the_same_release_only(signals: Any, offered: str, kept: bool) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes("#3398: fix"))

    await hint.async_update(offered, "11.1.5", AsyncMock(side_effect=ComexioConnectionError("down")))

    assert hint.release_notes == release_notes_markdown(("#3398: fix",) if kept else ())


@_sync
async def test_a_failed_api_check_is_a_warning_and_no_offer(
    comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    check = AsyncMock(side_effect=ComexioConnectionError("down\nsecond line"))
    monkeypatch.setattr(ComexioClient, "check_os_update", check)

    with caplog.at_level(logging.WARNING):
        assert await comexio_api.check_os_update() is None

    # The text comes from Comexio's answer: one line, with the class named.
    assert "OS update check failed (ComexioConnectionError: down second line)" in caplog.text


@_sync
async def test_no_check_while_comexio_installs() -> None:
    coordinator = _coordinator(OsUpdate(release_version="11.1.6"))
    coordinator.os_update_hint.installing = True

    await ComexioCoordinator._async_check_os_update(coordinator)

    coordinator.api.check_os_update.assert_not_called()


@_sync
async def test_a_check_looks_for_an_installation_that_runs_already() -> None:
    coordinator = _coordinator(OsUpdate(release_version="11.1.6"))
    with patch.object(coordinator_module, "async_adopt_running_os_update", AsyncMock()) as adopt:
        coordinator.hass = MagicMock()
        await ComexioCoordinator._async_check_os_update(coordinator)

    adopt.assert_awaited_once_with(coordinator.hass, coordinator)


def test_the_check_registers_both_times_and_cancels_both() -> None:
    coordinator = SimpleNamespace(
        hass=MagicMock(),
        os_update_hint=MagicMock(),
        _async_os_update_check_tick=MagicMock(),
        _async_os_update_first_check=MagicMock(),
        _os_update_retry=None,
    )
    cancel_time, cancel_first = MagicMock(), MagicMock()
    with (
        patch.object(coordinator_module, "async_track_time_change", return_value=cancel_time) as timed,
        patch.object(coordinator_module, "async_call_later", return_value=cancel_first) as first,
    ):
        cancel = ComexioCoordinator.async_start_os_update_check(coordinator)
        coordinator._os_update_retry = retry = MagicMock()  # a retry of the first check is waiting
        cancel()

    assert timed.call_args.kwargs == {"hour": OS_UPDATE_CHECK_HOURS, "minute": 0, "second": 0}
    assert first.call_args.args[1] == coordinator_module.OS_UPDATE_FIRST_CHECK_DELAY_SEC
    cancel_time.assert_called_once_with()
    cancel_first.assert_called_once_with()
    retry.assert_called_once_with()
    # The Repair of an earlier build goes with the first start of the check.
    coordinator.os_update_hint.remove_legacy_repair.assert_called_once_with()


@_sync
async def test_the_api_check_logs_in_again_after_a_lapsed_session(
    comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer = OsUpdate(release_version="11.1.6")
    check = AsyncMock(side_effect=[ComexioAuthenticationError("lapsed"), offer])
    monkeypatch.setattr(ComexioClient, "check_os_update", check)
    monkeypatch.setattr(comexio_api, "_full_login", AsyncMock(return_value=True))

    assert await comexio_api.check_os_update() == offer
    assert check.await_count == 2


@pytest.mark.parametrize("force", [False, True])
@_sync
async def test_no_extension_firmware_check_while_comexio_installs(force: bool) -> None:
    coordinator = SimpleNamespace(
        os_update_hint=SimpleNamespace(installing=True), api=SimpleNamespace(session_is_gone=False)
    )

    assert await ComexioCoordinator._async_firmware_check_tick(coordinator, force=force) is False


@_sync
async def test_the_bus_load_watchdog_does_nothing_while_comexio_installs() -> None:
    coordinator = SimpleNamespace(
        bus_workload=99.0,
        _watchdog_started_at=datetime(2026, 12, 1, tzinfo=UTC),
        _watchdog_lock=asyncio.Lock(),
        os_update_hint=SimpleNamespace(installing=True),
    )

    # Anything past the guard would fail: this stand-in has nothing else the watchdog reads.
    ComexioCoordinator._evaluate_bus_load_watchdog(coordinator, MONDAY)


@pytest.mark.parametrize(
    ("installed", "offered", "compared"),
    [("11.1.5", "11.1.6", True), ("11.1.6", "11.1.6", True), (None, "11.1.6", False), ("?", "11.1.6", False)],
)
@_sync
async def test_the_update_says_whether_it_could_compare(
    signals: Any, installed: str | None, offered: str, compared: bool
) -> None:
    assert await _hint().async_update(offered, installed, _notes()) is compared


@_sync
async def test_an_entity_that_cannot_be_told_does_not_end_the_check(
    signals: Any, caplog: pytest.LogCaptureFixture
) -> None:
    signals.side_effect = ValueError("listener")
    hint = _hint()

    with caplog.at_level(logging.ERROR):
        assert await hint.async_update("11.1.6", "11.1.5", _notes()) is True

    assert hint.offered == "11.1.6"
    assert "could not be passed on" in caplog.text


@_sync
async def test_the_first_check_says_when_it_gives_up(caplog: pytest.LogCaptureFixture) -> None:
    coordinator = _first_check(state_unknown=True, retries=OS_UPDATE_RETRY_MAX)

    with caplog.at_level(logging.WARNING), patch.object(coordinator_module, "async_call_later"):
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    assert "not followed before the next scheduled check" in caplog.text


@_sync
async def test_a_check_that_breaks_off_leaves_the_state_unknown() -> None:
    coordinator = _coordinator(None)
    coordinator._os_update_state_unknown = False
    coordinator.api.check_os_update.side_effect = ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await ComexioCoordinator._async_check_os_update(coordinator)

    assert coordinator._os_update_state_unknown is True


@_sync
async def test_the_notes_warn_again_after_a_success_and_for_another_error_or_release(
    signals: Any, caplog: pytest.LogCaptureFixture
) -> None:
    hint = _hint()
    down = AsyncMock(side_effect=ComexioConnectionError("down"))
    steps = [
        ("11.1.6", down),
        ("11.1.6", down),  # the repeat
        ("11.1.6", _notes("#1: a")),
        ("11.1.6", down),
        ("11.1.7", down),
        ("11.1.7", AsyncMock(side_effect=ValueError("boom"))),
    ]

    with caplog.at_level(logging.WARNING):
        for offered, fetch in steps:
            await hint.async_update(offered, "11.1.5", fetch)

    assert sum("not read" in record.getMessage() for record in caplog.records) == 4


@pytest.mark.parametrize("state_unknown", [True, False])
@pytest.mark.parametrize(("installing", "unloading"), [(True, False), (False, True)])
@_sync
async def test_the_first_check_does_not_give_up_on_a_followed_or_unloading_one(
    caplog: pytest.LogCaptureFixture, state_unknown: bool, installing: bool, unloading: bool
) -> None:
    coordinator = _first_check(state_unknown=state_unknown, retries=OS_UPDATE_RETRY_MAX, unloading=unloading)
    coordinator.os_update_hint.installing = installing

    with caplog.at_level(logging.WARNING), patch.object(coordinator_module, "async_call_later") as later:
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    assert "not followed" not in caplog.text
    later.assert_not_called()


@_sync
async def test_a_first_check_that_breaks_off_is_tried_again(caplog: pytest.LogCaptureFixture) -> None:
    coordinator = _first_check(state_unknown=True)
    coordinator._async_check_os_update.side_effect = ValueError("boom")

    with patch.object(coordinator_module, "async_call_later") as later:
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    later.assert_called_once()
    assert "OS update check failed" in caplog.text


@_sync
async def test_a_retry_during_a_running_check_is_not_counted() -> None:
    coordinator = _first_check(state_unknown=True, retries=OS_UPDATE_RETRY_MAX)
    coordinator._os_update_check_running = True

    with patch.object(coordinator_module, "async_call_later") as later:
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    later.assert_called_once()
    coordinator._async_check_os_update.assert_not_awaited()
    assert coordinator._os_update_retries == OS_UPDATE_RETRY_MAX


@_sync
async def test_a_retry_is_not_set_once_the_check_was_cancelled() -> None:
    coordinator = _first_check(state_unknown=True)
    coordinator._os_update_cancelled = True  # the entry unloaded while the check was at it

    with patch.object(coordinator_module, "async_call_later") as later:
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    later.assert_not_called()
    assert coordinator._os_update_retry is None


@_sync
async def test_a_retry_that_finds_the_state_settled_checks_nothing() -> None:
    coordinator = _first_check(state_unknown=False, retries=1)  # a scheduled check settled it meanwhile

    with patch.object(coordinator_module, "async_call_later") as later:
        await ComexioCoordinator._async_os_update_first_check(coordinator, SATURDAY)

    later.assert_not_called()
    coordinator._async_check_os_update.assert_not_awaited()


@_sync
async def test_the_update_counts_as_compared_while_installing(signals: Any) -> None:
    hint = _hint()
    hint.begin_install()
    assert await hint.async_update("11.1.6", "11.1.5", _notes()) is True

    hint = _hint()

    async def fetch(_version: str) -> tuple[str, ...]:
        hint.begin_install()  # started from the entity while the notes were read
        return ()

    assert await hint.async_update("11.1.6", "11.1.5", fetch) is True


# --- the installation's progress and the old Repair --------------------------------------------------------


@_sync
async def test_the_progress_is_shown_while_installing_and_the_entity_is_told(signals: Any) -> None:
    hint = _hint()

    hint.begin_install()
    assert (hint.installing, hint.percentage) == (True, None)
    hint.show_progress(25)

    assert hint.percentage == 25
    assert signals.call_count == 2


@_sync
async def test_the_progress_only_moves_on_within_one_installation(signals: Any) -> None:
    hint = _hint()
    hint.begin_install()
    hint.show_progress(75)
    calls = signals.call_count

    hint.show_progress(25)
    hint.show_progress(75)

    assert (hint.percentage, signals.call_count) == (75, calls)  # nothing lower or equal: no write either
    hint.begin_install()
    hint.show_progress(25)
    assert hint.percentage == 25  # a new installation starts over


@_sync
async def test_ending_an_installation_lets_the_next_one_start_at_its_own_progress(signals: Any) -> None:
    hint = _hint()
    hint.begin_install()
    hint.show_progress(99)

    hint.end_install(keep_offer=True)

    assert hint.percentage is None  # the end clears the bar, so the next installation is not held back by 99 %
    hint.begin_install()
    hint.show_progress(25)
    assert hint.percentage == 25


@_sync
async def test_a_text_and_its_progress_are_one_state_write(signals: Any) -> None:
    hint = _hint()
    hint.begin_install()
    calls = signals.call_count

    hint.show_message("Unpacking", 40)

    assert (hint.message, hint.percentage, signals.call_count) == ("Unpacking", 40, calls + 1)
    hint.show_message("Unpacking", 30)  # the same text, a lower progress: nothing to show
    assert (hint.percentage, signals.call_count) == (40, calls + 1)
    hint.show_message("Unpacking", 45)  # the same text, a higher progress: one write
    assert (hint.percentage, signals.call_count) == (45, calls + 2)
    hint.show_message("Installing", 20)  # a new text, a lower progress: the text only, the bar stays
    assert (hint.message, hint.percentage, signals.call_count) == ("Installing", 45, calls + 3)


@pytest.mark.parametrize("done", [True, False])
@_sync
async def test_a_finished_installation_shows_the_new_version_and_a_failed_one_keeps_the_offer(
    signals: Any, done: bool
) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    hint.begin_install()
    hint.show_progress(50)

    hint.end_install(keep_offer=not done, done=done)

    assert (hint.installing, hint.percentage) == (False, None)
    assert hint.offered == (None if done else "11.1.6")
    assert hint.installed == ("11.1.6" if done else "11.1.5")


@_sync
async def test_an_installation_that_ends_with_the_entry_drops_the_offer(signals: Any) -> None:
    hint = _hint()
    await hint.async_update("11.1.6", "11.1.5", _notes())
    hint.begin_install()

    hint.end_install(keep_offer=False)

    assert hint.offered is None
    assert hint.installed == "11.1.5"


def test_the_repair_of_an_earlier_build_is_deleted() -> None:
    hint = _hint()

    with patch.object(hint_module.ir, "async_delete_issue") as delete:
        hint.remove_legacy_repair()

    delete.assert_called_once_with(hint._hass, DOMAIN, "os_update_available_iosrv1")


def test_the_notes_belong_to_the_offered_release_only() -> None:
    hint = _hint()
    hint._notes = ("11.1.6", "- text")

    assert hint.release_notes is None  # no offer
    hint._offered = "11.1.7"
    assert hint.release_notes is None  # notes of another release
    hint._offered = "11.1.6"
    assert hint.release_notes == "- text"
