"""Installing the offered Comexio OS release from the update entity: the start, the progress and every end."""

import ast
import asyncio
from collections.abc import Callable, Coroutine
import functools
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiocomexio import (
    ComexioAuthenticationError,
    ComexioCertificateMismatchError,
    ComexioConnectionError,
    ComexioDataError,
    ComexioRequestRejectedError,
    OsUpdateStatus,
)
import pytest

from custom_components import comexio as comexio_integration
from custom_components.comexio import button, os_update_hint as hint_module, os_update_install as install
from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.const import (
    CONF_CONFIG_BACKUP_DIRECTORY,
    CONF_ENABLE_NOTIFICATIONS,
    CONFIG_BACKUP_MAX_COUNT_DEFAULT,
    LOGIN_ERROR_CERTIFICATE,
    LOGIN_ERROR_REJECTED,
    OS_UPDATE_INFO_LOG_MAX,
    OS_UPDATE_PROGRESS_MESSAGES_CEILING,
    OS_UPDATE_PROGRESS_REACHABLE,
    OS_UPDATE_PROGRESS_RESTARTING,
    OS_UPDATE_PROGRESS_STARTED,
    os_update_message_progress,
)
from custom_components.comexio.coordinator import ComexioCoordinator
from custom_components.comexio.os_update_hint import OsUpdateHint


def _sync[**P](test: Callable[P, Coroutine[Any, Any, None]]) -> Callable[P, None]:
    """Run an async test to its end (the unit tests have no asyncio plugin)."""

    @functools.wraps(test)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(test(*args, **kwargs))

    return wrapper


SERVER = "iosrv1"
OLD = "11.1.5"
NEW = "11.1.6"
HASS = MagicMock()


@pytest.fixture(autouse=True)
def fast_follower(monkeypatch: pytest.MonkeyPatch) -> None:
    """No waiting between two readings; an idle Comexio is given up on only where a test says so."""
    monkeypatch.setattr(install, "OS_UPDATE_FOLLOW_INTERVAL_SEC", 0)
    monkeypatch.setattr(install, "OS_UPDATE_TIMEOUT_SEC", 5)
    monkeypatch.setattr(install, "OS_UPDATE_IDLE_GIVE_UP_SEC", 60)


@pytest.fixture
def states() -> Any:
    """What the entity is told: the installing flag, the progress and the offer at every change."""
    with patch.object(hint_module, "async_dispatcher_send") as send:
        yield SimpleNamespace(send=send, seen=[])


@pytest.fixture
def notification() -> Any:
    with patch.object(install.persistent_notification, "async_create") as create:
        yield create


class _Comexio:
    """The API of one Comexio: the follower reads `readings` in turn, the last one repeats.

    A reading is (version, installation running), an error to raise, or a callable returning one of the two.
    """

    def __init__(self, *readings: Any) -> None:
        self.readings = list(readings) or [(OLD, True)]
        self.reads = 0
        self.running = False  # what the check before the start sees
        self.info = ""  # Comexio's progress text
        self.session_is_gone = False
        self.last_login_error: str | None = None
        self.login = AsyncMock(return_value=True)
        self.start_os_update = AsyncMock()

    async def os_server_version(self) -> str:
        reading = self.readings[min(self.reads, len(self.readings) - 1)]
        self.reads += 1
        if callable(reading):
            reading = reading()
        if isinstance(reading, Exception):
            raise reading
        version, self.running = reading
        return version

    async def os_update_status(self) -> OsUpdateStatus:
        return OsUpdateStatus(running=self.running, info=self.info)

    def met_the_closed_session(self, err: RuntimeError) -> bool:
        return str(err) == "Session is closed"


async def _coordinator(api: _Comexio, states: Any) -> Any:
    """A coordinator with an offer, holding what the installation uses."""
    hint = OsUpdateHint(HASS, SERVER)
    await hint.async_update(NEW, OLD, AsyncMock(return_value=()))
    states.seen.clear()
    states.send.side_effect = lambda *_args: states.seen.append((hint.installing, hint.percentage, hint.offered))
    tasks: list[asyncio.Task[None]] = []

    def background(_hass: Any, coroutine: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        task = asyncio.create_task(coroutine, name=name)
        tasks.append(task)
        return task

    return SimpleNamespace(
        os_update_hint=hint,
        api=api,
        server_id=SERVER,
        unloading=False,
        in_sync=False,
        plan_edits_running=False,
        _sync_lock=asyncio.Lock(),
        _restore_lock=asyncio.Lock(),
        _watchdog_lock=asyncio.Lock(),
        config_entry=SimpleNamespace(async_create_background_task=background),
        async_request_refresh=AsyncMock(),
        tasks=tasks,
    )


async def _install(coordinator: Any) -> str:
    """Choose "install" on the entity and wait until the installation is followed to its end."""
    reason = await install.async_start_os_update(HASS, coordinator, NEW)
    await asyncio.gather(*coordinator.tasks)
    return reason


def _shown(states: Any) -> list[int]:
    """The progress the entity showed, in the order it was shown."""
    return [percentage for installing, percentage, _offered in states.seen if installing and percentage is not None]


def _assert_released(coordinator: Any) -> None:
    assert not coordinator._sync_lock.locked()
    assert not coordinator.os_update_hint.installing


@_sync
async def test_the_progress_goes_from_started_over_restarting_and_reachable_to_done(
    states: Any, notification: Any
) -> None:
    lost = ComexioConnectionError("restarting")
    api = _Comexio((OLD, True), lost, lost, (NEW, False))
    coordinator = await _coordinator(api, states)

    reason = await _install(coordinator)

    assert reason == install.START_SENT
    api.start_os_update.assert_awaited_once_with()
    assert _shown(states) == [
        OS_UPDATE_PROGRESS_STARTED,
        OS_UPDATE_PROGRESS_RESTARTING,
        OS_UPDATE_PROGRESS_REACHABLE,
    ]
    hint = coordinator.os_update_hint
    # Done: the new version is shown at once, with no offer left.
    assert (hint.installed, hint.offered, hint.percentage) == (NEW, None, None)
    assert states.seen[-1] == (False, None, None)
    assert "finished" in notification.call_args.kwargs["title"]
    assert NEW in notification.call_args.args[1]
    coordinator.async_request_refresh.assert_awaited_once_with()
    _assert_released(coordinator)


@_sync
async def test_the_sync_lock_is_held_while_comexio_installs(states: Any, notification: Any) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)
    held: list[bool] = []

    def done() -> tuple[str, bool]:
        held.append(coordinator._sync_lock.locked())
        return NEW, False

    api.readings = [done]

    await _install(coordinator)

    assert held == [True]


@_sync
async def test_a_short_outage_does_not_take_the_progress_back(states: Any, notification: Any) -> None:
    api = _Comexio((OLD, True), ComexioConnectionError("busy"), (OLD, True), (NEW, False))
    coordinator = await _coordinator(api, states)

    await _install(coordinator)

    # Comexio answers again and installs on: reachable (99 %), the version still to be checked. No step back.
    assert _shown(states) == [
        OS_UPDATE_PROGRESS_STARTED,
        OS_UPDATE_PROGRESS_RESTARTING,
        OS_UPDATE_PROGRESS_REACHABLE,
    ]


@pytest.mark.parametrize(
    "readings",
    [
        pytest.param([(NEW, True), (NEW, False)], id="new version while still installing, no restart seen"),
        pytest.param([ComexioConnectionError("restarting"), (NEW, True)], id="new version after the restart"),
        pytest.param([(OLD, False), ("11.2.0", False)], id="a newer version than the offered one"),
    ],
)
@_sync
async def test_when_the_installation_counts_as_done(states: Any, notification: Any, readings: list[Any]) -> None:
    api = _Comexio(*readings)
    coordinator = await _coordinator(api, states)

    await _install(coordinator)

    assert api.reads == 2
    assert "finished" in notification.call_args.kwargs["title"]


def _assert_offered_again(coordinator: Any, states: Any, notification: Any, cause: str) -> None:
    hint = coordinator.os_update_hint
    assert (hint.offered, hint.installed, hint.installing) == (NEW, OLD, False)
    assert states.seen[-1] == (False, None, NEW)
    assert "not confirmed" in notification.call_args.kwargs["title"]
    assert cause in notification.call_args.args[1]
    coordinator.async_request_refresh.assert_awaited_once_with()
    _assert_released(coordinator)


def _bug() -> Exception:
    return ValueError("bug")


@pytest.mark.parametrize(
    ("reading", "end"),
    [
        pytest.param((OLD, False), install.END_NOT_INSTALLED, id="installs nothing"),
        pytest.param(_bug(), install.END_ERROR, id="unexpected error"),
        pytest.param(RuntimeError("something else"), install.END_ERROR, id="another RuntimeError"),
    ],
)
@_sync
async def test_an_unconfirmed_installation_offers_the_release_again(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch, reading: Any, end: str
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_IDLE_GIVE_UP_SEC", 0)
    coordinator = await _coordinator(_Comexio(reading), states)

    await _install(coordinator)

    _assert_offered_again(coordinator, states, notification, install._FAILURES[end])


@_sync
async def test_following_ends_after_the_time_limit(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_TIMEOUT_SEC", 0)
    coordinator = await _coordinator(_Comexio(), states)

    await _install(coordinator)

    _assert_offered_again(coordinator, states, notification, install._FAILURES[install.END_TIMEOUT])


@_sync
async def test_an_idle_comexio_is_waited_for_before_it_is_given_up_on(states: Any, notification: Any) -> None:
    api = _Comexio((OLD, False), (OLD, False), (NEW, False))
    coordinator = await _coordinator(api, states)

    await _install(coordinator)

    assert api.reads == 3
    assert "finished" in notification.call_args.kwargs["title"]


@_sync
async def test_an_unreadable_version_is_no_end_and_is_warned_about_once(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_IDLE_GIVE_UP_SEC", 0)
    coordinator = await _coordinator(_Comexio(("n/a", True), ("n/a", False)), states)

    with caplog.at_level(logging.WARNING, logger=install.__name__):
        await _install(coordinator)

    assert caplog.text.count("unreadable version") == 1
    _assert_offered_again(coordinator, states, notification, install._FAILURES[install.END_VERSION_UNREADABLE])


def _unload(coordinator: Any, _api: _Comexio) -> Exception:
    coordinator.unloading = True
    return ComexioConnectionError("closed")


def _stop(_coordinator: Any, api: _Comexio) -> Exception:
    api.session_is_gone = True
    return ComexioConnectionError("closed")


def _closed_session(_coordinator: Any, _api: _Comexio) -> Exception:
    return RuntimeError("Session is closed")


@pytest.mark.parametrize("leave", [_unload, _stop, _closed_session])
@_sync
async def test_an_entry_that_goes_ends_quietly(
    states: Any, notification: Any, leave: Callable[[Any, _Comexio], Exception]
) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)
    api.readings = [functools.partial(leave, coordinator, api)]

    await _install(coordinator)

    notification.assert_not_called()
    coordinator.async_request_refresh.assert_not_awaited()
    assert coordinator.os_update_hint.offered is None  # the entry goes, so does its offer
    assert _shown(states) == [OS_UPDATE_PROGRESS_STARTED]
    _assert_released(coordinator)


@_sync
async def test_a_cancelled_follow_releases_the_lock(states: Any, notification: Any) -> None:
    coordinator = await _coordinator(_Comexio(), states)
    await install.async_start_os_update(HASS, coordinator, NEW)
    await asyncio.sleep(0)  # the follower runs

    coordinator.tasks[0].cancel()
    await asyncio.gather(*coordinator.tasks, return_exceptions=True)

    notification.assert_not_called()
    _assert_released(coordinator)


@_sync
async def test_no_second_start_while_one_is_followed(states: Any, notification: Any) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)
    await install.async_start_os_update(HASS, coordinator, NEW)

    again = await install.async_start_os_update(HASS, coordinator, NEW)

    assert again == install.START_ALREADY_RUNNING
    api.start_os_update.assert_awaited_once_with()
    assert len(coordinator.tasks) == 1
    assert coordinator._sync_lock.locked()
    coordinator.tasks[0].cancel()
    await asyncio.gather(*coordinator.tasks, return_exceptions=True)


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("unloading", True),
        ("in_sync", True),
        ("plan_edits_running", True),
        ("_sync_lock", None),
        ("_restore_lock", None),
        ("_watchdog_lock", None),
    ],
)
@_sync
async def test_a_busy_entry_sends_nothing(states: Any, attribute: str, value: bool | None) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)
    if value is None:
        await getattr(coordinator, attribute).acquire()
    else:
        setattr(coordinator, attribute, value)

    reason = await install.async_start_os_update(HASS, coordinator, NEW)

    assert reason == install.START_BUSY
    api.login.assert_not_awaited()
    api.start_os_update.assert_not_awaited()
    assert not coordinator.os_update_hint.installing


@_sync
async def test_without_an_offer_nothing_is_sent(states: Any) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)
    coordinator.os_update_hint.installed_version_changed(NEW)

    reason = await install.async_start_os_update(HASS, coordinator, NEW)

    assert reason == install.START_NOT_OFFERED
    api.login.assert_not_awaited()


def _no_login(api: _Comexio) -> None:
    api.login.return_value = False


def _no_state(api: _Comexio) -> None:
    api.os_update_status = AsyncMock(side_effect=ComexioConnectionError("down"))


def _refused(api: _Comexio) -> None:
    api.start_os_update.side_effect = ComexioRequestRejectedError("no")


def _logged_out(api: _Comexio) -> None:
    api.start_os_update.side_effect = ComexioAuthenticationError("login")


def _other_certificate(api: _Comexio) -> None:
    api.start_os_update.side_effect = ComexioCertificateMismatchError("other", expected="a", actual="b")


@pytest.mark.parametrize(
    ("fail", "reason", "posts"),
    [
        (_no_login, install.START_NOT_SENT, 0),
        (_no_state, install.START_NOT_SENT, 0),
        (_refused, install.START_REFUSED, 1),
        (_logged_out, install.START_NOT_SENT, 1),
        (_other_certificate, install.START_NOT_SENT, 1),
    ],
)
@_sync
async def test_a_start_that_fails_keeps_the_offer_and_releases_the_lock(
    states: Any, fail: Callable[[_Comexio], None], reason: str, posts: int
) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)
    fail(api)

    assert await install.async_start_os_update(HASS, coordinator, NEW) == reason

    await asyncio.gather(*coordinator.tasks)

    assert api.start_os_update.await_count == posts
    assert api.reads == 0  # nothing to follow
    assert not _shown(states)
    assert coordinator.os_update_hint.offered == NEW
    _assert_released(coordinator)


def _with_backup(coordinator: Any, *, data: bytes = b"password=hunter2") -> Any:
    """Give the coordinator what a backup uses: the option values, the API call and the record keeper."""
    coordinator.hass = HASS
    coordinator.config_entry.data = {}
    coordinator.config_entry.options = {CONF_CONFIG_BACKUP_DIRECTORY: "/config/comexio_backups"}
    coordinator.api.download_configuration = AsyncMock(return_value=data)
    coordinator.config_backup = SimpleNamespace(async_take=AsyncMock())
    return coordinator


@_sync
async def test_a_backup_is_taken_before_the_start(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    coordinator = _with_backup(await _coordinator(api, states))
    order: list[str] = []
    coordinator.api.download_configuration.side_effect = lambda: order.append("download") or b"x"
    coordinator.config_backup.async_take.side_effect = lambda *_a, **_k: order.append("write")
    api.start_os_update.side_effect = lambda: order.append("start")

    reason = await install.async_start_os_update(HASS, coordinator, NEW, backup=True)
    await asyncio.gather(*coordinator.tasks)

    assert reason == install.START_SENT
    assert order == ["download", "write", "start"]
    kwargs = coordinator.config_backup.async_take.call_args.kwargs
    assert kwargs["directory"] == "/config/comexio_backups"
    assert kwargs["max_count"] == CONFIG_BACKUP_MAX_COUNT_DEFAULT
    assert kwargs["version"] == OLD  # the version that is installed now, not the offered one


@_sync
async def test_without_the_choice_no_backup_is_taken(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    coordinator = _with_backup(await _coordinator(api, states))

    assert await _install(coordinator) == install.START_SENT

    coordinator.api.download_configuration.assert_not_awaited()
    coordinator.config_backup.async_take.assert_not_awaited()


@pytest.mark.parametrize(
    "failure",
    [
        ComexioConnectionError("down"),
        ComexioDataError("too big"),
        PermissionError("backup_directory_not_allowed"),
        OSError("disk full"),
        ValueError("bug"),
    ],
)
@_sync
async def test_a_failed_backup_means_no_start_and_a_free_lock(
    states: Any, failure: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    api = _Comexio()
    coordinator = _with_backup(await _coordinator(api, states), data=b"password=hunter2")
    coordinator.api.download_configuration.side_effect = failure
    coordinator.config_backup.async_take.side_effect = failure

    with caplog.at_level(logging.DEBUG):
        reason = await install.async_start_os_update(HASS, coordinator, NEW, backup=True)
    await asyncio.gather(*coordinator.tasks)

    assert reason == install.START_BACKUP_FAILED
    api.start_os_update.assert_not_awaited()
    assert api.reads == 0  # nothing to follow
    assert coordinator.os_update_hint.offered == NEW
    assert "hunter2" not in caplog.text
    _assert_released(coordinator)


@pytest.mark.parametrize(
    ("failure", "expected", "absent"),
    [
        (PermissionError(13, "Permission denied", "/secret/place/x.tmp"), "PermissionError: Permission denied", None),
        (ValueError("/secret/place/x.tmp password=hunter2"), "ValueError", "hunter2"),
        (ComexioDataError("/secret/place/x.tmp"), "ComexioDataError", None),
    ],
)
@_sync
async def test_the_log_of_a_failed_backup_names_no_path(
    states: Any, failure: Exception, expected: str, absent: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = _with_backup(await _coordinator(_Comexio(), states))
    coordinator.config_backup.async_take.side_effect = failure

    with caplog.at_level(logging.DEBUG):
        reason = await install.async_start_os_update(HASS, coordinator, NEW, backup=True)
    await asyncio.gather(*coordinator.tasks)

    assert reason == install.START_BACKUP_FAILED
    assert expected in caplog.text
    assert "secret/place" not in caplog.text
    assert "hunter2" not in caplog.text
    _assert_released(coordinator)


@_sync
async def test_a_write_that_hangs_is_given_up_on_and_nothing_is_started(
    states: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    api = _Comexio()
    coordinator = _with_backup(await _coordinator(api, states))

    async def hangs(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.Event().wait()

    coordinator.config_backup.async_take.side_effect = hangs
    monkeypatch.setattr(install, "CONFIG_BACKUP_WRITE_TIMEOUT_SEC", 0.01)

    with caplog.at_level(logging.WARNING, logger=install.__name__):
        async with asyncio.timeout(5):  # without the limit this would hang instead of failing
            reason = await install.async_start_os_update(HASS, coordinator, NEW, backup=True)
            await asyncio.gather(*coordinator.tasks)

    assert reason == install.START_BACKUP_FAILED
    api.start_os_update.assert_not_awaited()
    assert "TimeoutError" in caplog.text
    assert "may still be written" in caplog.text
    _assert_released(coordinator)


@_sync
async def test_a_task_cut_off_during_the_backup_says_that_nothing_was_sent(
    states: Any, caplog: pytest.LogCaptureFixture
) -> None:
    api = _Comexio()
    coordinator = _with_backup(await _coordinator(api, states))
    reached = asyncio.Event()

    async def hangs(*_args: Any, **_kwargs: Any) -> None:
        reached.set()
        await asyncio.Event().wait()

    coordinator.config_backup.async_take.side_effect = hangs
    dialog = asyncio.create_task(install.async_start_os_update(HASS, coordinator, NEW, backup=True))
    await reached.wait()

    with caplog.at_level(logging.WARNING, logger=install.__name__):
        coordinator.tasks[0].cancel()
        await asyncio.gather(*coordinator.tasks, return_exceptions=True)

    assert await dialog == install.START_NOT_SENT
    assert "before its start; nothing was sent" in caplog.text
    assert "may have been sent" not in caplog.text
    api.start_os_update.assert_not_awaited()
    _assert_released(coordinator)


@_sync
async def test_a_failed_write_after_the_download_means_no_start(states: Any) -> None:
    api = _Comexio()
    coordinator = _with_backup(await _coordinator(api, states))
    coordinator.config_backup.async_take.side_effect = OSError("disk full")

    assert await install.async_start_os_update(HASS, coordinator, NEW, backup=True) == install.START_BACKUP_FAILED

    api.start_os_update.assert_not_awaited()
    _assert_released(coordinator)


def test_a_failed_backup_has_an_error_text() -> None:
    assert install.START_BACKUP_FAILED in install.START_FAILURES


@_sync
async def test_an_unexpected_error_of_the_start_is_followed(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    api.start_os_update.side_effect = ValueError("bug")
    coordinator = await _coordinator(api, states)

    assert await _install(coordinator) == install.START_UNCONFIRMED

    api.start_os_update.assert_awaited_once_with()
    assert "finished" in notification.call_args.kwargs["title"]
    _assert_released(coordinator)


@_sync
async def test_an_unexpected_error_before_the_start_sends_nothing(states: Any) -> None:
    api = _Comexio()
    api.login.side_effect = ValueError("bug")
    coordinator = await _coordinator(api, states)

    assert await install.async_start_os_update(HASS, coordinator, NEW) == install.START_NOT_SENT

    api.start_os_update.assert_not_awaited()
    _assert_released(coordinator)


@_sync
async def test_a_lost_answer_is_followed_without_a_second_start(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    api.start_os_update.side_effect = ComexioConnectionError("dropped")
    coordinator = await _coordinator(api, states)

    assert await _install(coordinator) == install.START_UNCONFIRMED

    api.start_os_update.assert_awaited_once_with()
    assert "finished" in notification.call_args.kwargs["title"]


@_sync
async def test_an_installation_already_running_is_followed_without_a_start(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    api.running = True
    coordinator = await _coordinator(api, states)

    assert await _install(coordinator) == install.START_ALREADY_RUNNING

    api.start_os_update.assert_not_awaited()
    assert "finished" in notification.call_args.kwargs["title"]


def test_a_start_returns_only_start_constants() -> None:
    """The entity turns what these functions return into an error by START_FAILURES: only START_* reasons."""
    tree = ast.parse(Path(install.__file__).read_text(encoding="utf-8"))
    starting = {"async_start_os_update", "_start_blocker", "_async_send"}
    returned = [
        ast.unparse(node.value)
        for function in tree.body
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef) and function.name in starting
        for node in ast.walk(function)
        if isinstance(node, ast.Return) and node.value is not None
    ]

    others = {value for value in returned if not value.startswith("START_")}
    assert others == {"None", "reason", "await started"}


@pytest.mark.parametrize(("installing", "must_wait"), [(False, True), (True, False)])
@_sync
async def test_an_unload_does_not_wait_for_an_installation(installing: bool, must_wait: bool) -> None:
    coordinator = SimpleNamespace(
        _sync_lock=asyncio.Lock(),
        _restore_lock=asyncio.Lock(),
        os_update_hint=SimpleNamespace(installing=installing),
        in_sync=False,
        _restores_held_for_reload=False,
    )
    await coordinator._sync_lock.acquire()

    assert ComexioCoordinator._unload_must_wait(coordinator) is must_wait


@_sync
async def test_a_read_logs_in_once_when_the_session_lapsed(
    comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    login = AsyncMock(return_value=True)
    monkeypatch.setattr(comexio_api, "_full_login", login)
    read = AsyncMock(side_effect=[ComexioAuthenticationError("lapsed"), NEW])

    assert await comexio_api._read_logged_in(read) == NEW

    login.assert_awaited_once()
    assert read.await_count == 2


@_sync
async def test_a_read_fails_when_the_new_login_fails(comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(comexio_api, "_full_login", AsyncMock(return_value=False))
    read = AsyncMock(side_effect=ComexioAuthenticationError("lapsed"))

    with pytest.raises(ComexioAuthenticationError):
        await comexio_api._read_logged_in(read)

    read.assert_awaited_once()


@_sync
async def test_another_version_than_the_one_shown_is_not_started(states: Any) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)

    assert await install.async_start_os_update(HASS, coordinator, "11.1.4") == install.START_CHANGED

    api.login.assert_not_awaited()
    api.start_os_update.assert_not_awaited()
    _assert_released(coordinator)


def _held_start(api: _Comexio) -> tuple[asyncio.Event, asyncio.Event]:
    """A start that stays under way until the second event is set; the first says it was reached."""
    reached, answer = asyncio.Event(), asyncio.Event()

    async def start() -> None:
        reached.set()
        await answer.wait()

    api.start_os_update.side_effect = start
    return reached, answer


@_sync
async def test_closing_the_dialog_cancels_neither_the_start_nor_the_following(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    reached, answer = _held_start(api)
    coordinator = await _coordinator(api, states)
    dialog = asyncio.create_task(install.async_start_os_update(HASS, coordinator, NEW))
    await reached.wait()

    dialog.cancel()
    await asyncio.gather(dialog, return_exceptions=True)
    assert coordinator._sync_lock.locked()
    answer.set()
    await asyncio.gather(*coordinator.tasks)

    api.start_os_update.assert_awaited_once_with()
    assert "finished" in notification.call_args.kwargs["title"]
    _assert_released(coordinator)


@_sync
async def test_a_second_choice_during_the_send_sends_nothing(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    reached, answer = _held_start(api)
    coordinator = await _coordinator(api, states)
    first = asyncio.create_task(install.async_start_os_update(HASS, coordinator, NEW))
    await reached.wait()

    second = await install.async_start_os_update(HASS, coordinator, NEW)
    answer.set()

    assert (await first, second) == (install.START_SENT, install.START_ALREADY_RUNNING)
    await asyncio.gather(*coordinator.tasks)
    api.start_os_update.assert_awaited_once_with()


class _LateLock(asyncio.Lock):
    """A lock that reads free but makes `acquire` wait, as one just released with a woken waiter behind it."""

    def __init__(self, before_grant: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.before_grant = before_grant

    async def acquire(self) -> bool:
        await asyncio.sleep(0)
        if self.before_grant is not None:
            self.before_grant()
        return await super().acquire()


@_sync
async def test_a_second_choice_while_the_lock_is_awaited_sends_nothing(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    coordinator = await _coordinator(api, states)
    coordinator._sync_lock = _LateLock()
    first = asyncio.create_task(install.async_start_os_update(HASS, coordinator, NEW))
    await asyncio.sleep(0)  # the first choice waits for the lock

    second = await install.async_start_os_update(HASS, coordinator, NEW)

    assert (await first, second) == (install.START_SENT, install.START_ALREADY_RUNNING)
    await asyncio.gather(*coordinator.tasks)
    api.start_os_update.assert_awaited_once_with()
    _assert_released(coordinator)


@_sync
async def test_an_entry_that_unloads_while_the_lock_is_awaited_starts_nothing(states: Any) -> None:
    api = _Comexio((NEW, False))
    coordinator = await _coordinator(api, states)

    def unload() -> None:
        coordinator.unloading = True

    coordinator._sync_lock = _LateLock(unload)

    assert await install.async_start_os_update(HASS, coordinator, NEW) == install.START_BUSY

    assert not coordinator.tasks
    api.login.assert_not_awaited()
    _assert_released(coordinator)


@_sync
async def test_a_request_cancelled_while_the_lock_is_awaited_leaves_the_offer_and_no_flag(states: Any) -> None:
    api = _Comexio((NEW, False))
    coordinator = await _coordinator(api, states)
    coordinator._sync_lock = _LateLock()
    request = asyncio.create_task(install.async_start_os_update(HASS, coordinator, NEW))
    await asyncio.sleep(0)

    request.cancel()
    await asyncio.gather(request, return_exceptions=True)

    assert coordinator.os_update_hint.offered == NEW
    assert not coordinator.tasks
    _assert_released(coordinator)


@_sync
async def test_a_task_cancelled_before_its_first_step_frees_the_lock_and_answers(states: Any) -> None:
    api = _Comexio((NEW, False))
    coordinator = await _coordinator(api, states)
    created = coordinator.config_entry.async_create_background_task

    def cancelled_at_once(hass: Any, coroutine: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        task = created(hass, coroutine, name)
        task.cancel()  # the unload of the entry in the tick of the choice
        return task

    coordinator.config_entry.async_create_background_task = cancelled_at_once

    reason = await install.async_start_os_update(HASS, coordinator, NEW)
    await asyncio.gather(*coordinator.tasks, return_exceptions=True)

    assert reason == install.START_CANCELLED
    api.login.assert_not_awaited()
    _assert_released(coordinator)


@_sync
async def test_an_entry_that_unloads_while_the_lock_is_awaited_adopts_nothing(states: Any) -> None:
    api = _Comexio((NEW, False))
    api.running = True
    coordinator = await _coordinator(api, states)

    def unload() -> None:
        coordinator.unloading = True

    coordinator._sync_lock = _LateLock(unload)

    assert await install.async_adopt_running_os_update(HASS, coordinator) is True

    assert not coordinator.tasks
    _assert_released(coordinator)


@_sync
async def test_a_running_installation_is_adopted_without_a_start(states: Any, notification: Any) -> None:
    api = _Comexio((NEW, False))
    api.running = True
    coordinator = await _coordinator(api, states)

    await install.async_adopt_running_os_update(HASS, coordinator)
    await asyncio.gather(*coordinator.tasks)

    api.start_os_update.assert_not_awaited()
    api.login.assert_not_awaited()
    assert _shown(states) == [OS_UPDATE_PROGRESS_STARTED]
    assert "finished" in notification.call_args.kwargs["title"]
    _assert_released(coordinator)


@_sync
async def test_an_adopted_installation_shows_25_then_the_first_text_progress(states: Any, notification: Any) -> None:
    api = _Comexio((OLD, True), (NEW, False))
    api.running = True
    api.info = "Installing"
    coordinator = await _coordinator(api, states)

    await install.async_adopt_running_os_update(HASS, coordinator)
    await asyncio.gather(*coordinator.tasks)

    api.start_os_update.assert_not_awaited()
    # The adopted installation starts at the first step like one this run started, then its text moves the bar on.
    assert _shown(states) == [OS_UPDATE_PROGRESS_STARTED, os_update_message_progress(1)]
    notification.assert_called_once()
    assert "finished" in notification.call_args.kwargs["title"]
    _assert_released(coordinator)


@pytest.mark.parametrize(
    "status",
    [
        pytest.param(AsyncMock(return_value=OsUpdateStatus(running=False, info="")), id="nothing runs"),
        pytest.param(AsyncMock(side_effect=ComexioConnectionError("down")), id="state unreadable"),
    ],
)
@_sync
async def test_without_a_running_installation_nothing_is_adopted(states: Any, status: AsyncMock) -> None:
    api = _Comexio()
    api.os_update_status = status
    coordinator = await _coordinator(api, states)

    decided = await install.async_adopt_running_os_update(HASS, coordinator)

    assert decided is isinstance(status.return_value, OsUpdateStatus)  # an unreadable state decides nothing
    assert not coordinator.tasks
    assert not _shown(states)
    _assert_released(coordinator)


@_sync
async def test_a_busy_entry_does_not_adopt_and_says_so(states: Any, caplog: pytest.LogCaptureFixture) -> None:
    api = _Comexio()
    api.running = True
    coordinator = await _coordinator(api, states)
    await coordinator._sync_lock.acquire()

    with caplog.at_level(logging.WARNING, logger=install.__name__):
        assert await install.async_adopt_running_os_update(HASS, coordinator) is False

    assert not coordinator.tasks
    assert not coordinator.os_update_hint.installing
    assert "integration is busy" in caplog.text


@_sync
async def test_without_an_offer_the_state_is_not_asked(states: Any) -> None:
    api = _Comexio()
    api.os_update_status = AsyncMock()
    coordinator = await _coordinator(api, states)
    coordinator.os_update_hint.installed_version_changed(NEW)

    assert await install.async_adopt_running_os_update(HASS, coordinator) is True  # nothing to retry

    api.os_update_status.assert_not_awaited()


@_sync
async def test_a_refused_login_ends_the_following(states: Any, notification: Any) -> None:
    api = _Comexio(ComexioAuthenticationError("lapsed"))
    api.last_login_error = LOGIN_ERROR_REJECTED
    coordinator = await _coordinator(api, states)

    await _install(coordinator)

    assert api.reads == 1
    _assert_offered_again(coordinator, states, notification, install._FAILURES[install.END_LOGIN_REFUSED])


def _other_certificate_reading() -> Exception:
    return ComexioCertificateMismatchError("other", expected="a", actual="b")


def _other_certificate_at_login(api: _Comexio) -> Exception:
    api.last_login_error = LOGIN_ERROR_CERTIFICATE
    return ComexioAuthenticationError("lapsed")


@pytest.mark.parametrize("at_login", [False, True], ids=["on a reading", "at the login"])
@_sync
async def test_another_certificate_after_the_restart_does_not_end_the_following(
    states: Any, notification: Any, caplog: pytest.LogCaptureFixture, at_login: bool
) -> None:
    # A finished installation usually brings a new certificate: the follower waits until it is accepted.
    api = _Comexio()
    refused = functools.partial(_other_certificate_at_login, api) if at_login else _other_certificate_reading
    api.readings = [ComexioConnectionError("restarting"), refused, refused, refused, (NEW, False)]
    coordinator = await _coordinator(api, states)

    with caplog.at_level(logging.INFO, logger=install.__name__):
        await _install(coordinator)

    assert api.reads == 5
    assert caplog.text.count("waiting for it to be accepted") == 1
    assert "finished" in notification.call_args.kwargs["title"]
    _assert_released(coordinator)


@_sync
async def test_the_certificate_that_is_accepted_by_a_reload_ends_the_following_quietly(
    states: Any, notification: Any
) -> None:
    # The rule of certificate_auto_accept.py pins the certificate and reloads the entry: the following is over.
    api = _Comexio()
    coordinator = await _coordinator(api, states)

    def reload() -> Exception:
        coordinator.unloading = True
        return _other_certificate_reading()

    api.readings = [ComexioConnectionError("restarting"), _other_certificate_reading, reload]

    await _install(coordinator)

    notification.assert_not_called()
    coordinator.async_request_refresh.assert_not_awaited()
    _assert_released(coordinator)


@_sync
async def test_a_certificate_that_is_never_accepted_ends_as_that_when_the_time_is_up(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_TIMEOUT_SEC", 0.05)
    api = _Comexio(_other_certificate_reading)
    coordinator = await _coordinator(api, states)

    await _install(coordinator)

    assert api.reads > 1  # it kept reading until the time was up
    _assert_offered_again(coordinator, states, notification, install._FAILURES[install.END_CERTIFICATE])
    assert "Settings > Repairs" in notification.call_args.args[1]


@_sync
async def test_another_outage_after_the_certificate_ends_as_a_timeout(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_TIMEOUT_SEC", 0.05)
    coordinator = await _coordinator(_Comexio(_other_certificate_reading, ComexioConnectionError("restarting")), states)

    await _install(coordinator)

    _assert_offered_again(coordinator, states, notification, install._FAILURES[install.END_TIMEOUT])


@_sync
async def test_a_certificate_that_was_accepted_again_is_no_longer_waited_for(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The mismatch is over after one good reading; an installation that then runs out of time ends as a timeout.
    monkeypatch.setattr(install, "OS_UPDATE_TIMEOUT_SEC", 0.05)
    coordinator = await _coordinator(_Comexio(_other_certificate_reading, (OLD, True)), states)

    await _install(coordinator)

    _assert_offered_again(coordinator, states, notification, install._FAILURES[install.END_TIMEOUT])


@_sync
async def test_a_lapsed_session_without_a_known_cause_counts_as_the_restart(states: Any, notification: Any) -> None:
    api = _Comexio(ComexioAuthenticationError("lapsed"), (NEW, False))
    coordinator = await _coordinator(api, states)

    await _install(coordinator)

    assert OS_UPDATE_PROGRESS_RESTARTING in _shown(states)
    assert "finished" in notification.call_args.kwargs["title"]


@_sync
async def test_the_time_limit_names_the_last_error(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_TIMEOUT_SEC", 0.05)
    coordinator = await _coordinator(_Comexio(ComexioConnectionError("still down")), states)

    with caplog.at_level(logging.WARNING, logger=install.__name__):
        await _install(coordinator)

    assert "Last answer of Comexio during the OS update: ComexioConnectionError: still down" in caplog.text


@pytest.mark.parametrize("interruption", [(OLD, True), ComexioConnectionError("restarting")])
@_sync
async def test_the_idle_wait_starts_over_after_a_sign_of_life(states: Any, interruption: Any) -> None:
    api = _Comexio((OLD, False), interruption, (OLD, False), (OLD, False))
    follower = install._OsUpdateFollower(await _coordinator(api, states), NEW)
    wait = install.OS_UPDATE_IDLE_GIVE_UP_SEC

    assert await follower._async_step(0) is None
    assert await follower._async_step(wait) is None
    assert await follower._async_step(2 * wait) is None  # idle again, counted from here
    assert await follower._async_step(3 * wait) == install.END_NOT_INSTALLED


@pytest.mark.parametrize("version", ["15.12.2026", "2026.12.15", "time=2026.12.15-12:09:17"])
@_sync
async def test_a_date_is_not_read_as_a_version(
    states: Any, notification: Any, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_IDLE_GIVE_UP_SEC", 0)
    coordinator = await _coordinator(_Comexio((version, False)), states)

    await _install(coordinator)

    _assert_offered_again(coordinator, states, notification, install._FAILURES[install.END_VERSION_UNREADABLE])


@pytest.mark.parametrize("error", [ComexioAuthenticationError("login"), ComexioConnectionError("dropped")])
@_sync
async def test_the_api_sends_the_start_once(
    comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    start = AsyncMock(side_effect=error)
    login = AsyncMock(return_value=True)
    monkeypatch.setattr(comexio_api.client, "start_os_update", start)
    monkeypatch.setattr(comexio_api, "_full_login", login)

    with pytest.raises(type(error)):
        await comexio_api.start_os_update()

    start.assert_awaited_once_with()
    login.assert_not_awaited()


@_sync
async def test_a_start_cut_off_during_the_send_releases_the_lock_and_says_so(
    states: Any, caplog: pytest.LogCaptureFixture
) -> None:
    api = _Comexio()
    reached, _answer = _held_start(api)
    coordinator = await _coordinator(api, states)
    dialog = asyncio.create_task(install.async_start_os_update(HASS, coordinator, NEW))
    await reached.wait()

    with caplog.at_level(logging.WARNING, logger=install.__name__):
        coordinator.tasks[0].cancel()
        await asyncio.gather(*coordinator.tasks, return_exceptions=True)

    assert await dialog == install.START_UNCONFIRMED
    assert "was cut off; it may have been sent" in caplog.text
    _assert_released(coordinator)


@_sync
async def test_a_start_that_fails_while_the_entry_unloads_offers_nothing_again(states: Any) -> None:
    api = _Comexio()
    coordinator = await _coordinator(api, states)

    async def refuse() -> None:
        coordinator.unloading = True
        raise ComexioRequestRejectedError("no")

    api.start_os_update.side_effect = refuse

    assert await _install(coordinator) == install.START_REFUSED

    assert not _shown(states)
    assert coordinator.os_update_hint.offered is None  # the entry unloads: nothing is offered again
    _assert_released(coordinator)


@_sync
async def test_an_entity_that_cannot_be_told_does_not_end_the_following(
    states: Any, notification: Any, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = await _coordinator(_Comexio((NEW, False)), states)
    states.send.side_effect = ValueError("listener")

    assert await _install(coordinator) == install.START_SENT

    assert "finished" in notification.call_args.kwargs["title"]
    assert "could not be passed on" in caplog.text
    _assert_released(coordinator)


@_sync
async def test_the_version_is_found_inside_the_text_comexio_words_around_it(states: Any, notification: Any) -> None:
    coordinator = await _coordinator(_Comexio((f"version={NEW} time=2026.12.15-12:09:17", False)), states)

    await _install(coordinator)

    assert "finished" in notification.call_args.kwargs["title"]


@pytest.mark.parametrize(
    ("error", "level"),
    [(ComexioConnectionError("dropped"), logging.INFO), (ComexioDataError("not json"), logging.WARNING)],
)
@_sync
async def test_an_unanswered_reading_names_its_error(
    states: Any, caplog: pytest.LogCaptureFixture, error: Exception, level: int
) -> None:
    follower = install._OsUpdateFollower(await _coordinator(_Comexio(error), states), NEW)

    with caplog.at_level(logging.INFO, logger=install.__name__):
        assert await follower._async_step(0) is None

    [record] = [r for r in caplog.records if "does not answer" in r.getMessage()]
    assert record.levelno == level
    assert f"{type(error).__name__}: {error}" in record.getMessage()


@pytest.mark.parametrize("gone", [False, True])
@_sync
async def test_a_read_logs_in_again_only_while_the_session_is_there(
    comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch, gone: bool
) -> None:
    lapsed, fresh = SimpleNamespace(), SimpleNamespace()

    async def login(_generation: int) -> bool:
        comexio_api._client = fresh  # a login may rebuild the client
        return True

    relogin = AsyncMock(side_effect=login)
    read = AsyncMock(side_effect=[ComexioAuthenticationError("lapsed"), "answer"])
    comexio_api._client, comexio_api._client_credentials = lapsed, comexio_api._credentials()
    monkeypatch.setattr(comexio_api, "_full_login", relogin)
    monkeypatch.setattr(ComexioAPI, "session_is_gone", property(lambda _self: gone))

    if gone:
        with pytest.raises(ComexioAuthenticationError):
            await comexio_api._read_logged_in(read)
        relogin.assert_not_awaited()
    else:
        assert await comexio_api._read_logged_in(read) == "answer"
        assert [call.args[0] for call in read.await_args_list] == [lapsed, fresh]


def test_the_entry_setup_starts_the_os_update_check_and_cancels_it_on_unload() -> None:
    entry, coordinator = MagicMock(), MagicMock()

    comexio_integration._start_comexio_checks(MagicMock(), entry, coordinator)

    coordinator.async_start_os_update_check.assert_called_once_with()
    entry.async_on_unload.assert_any_call(coordinator.async_start_os_update_check.return_value)


@pytest.mark.parametrize(
    ("installing", "said"),
    [(True, "skipped: a Comexio OS update is being installed"), (False, "returned no data")],
)
@_sync
async def test_the_firmware_check_button_says_why_it_did_not_run(
    monkeypatch: pytest.MonkeyPatch, installing: bool, said: str
) -> None:
    create = MagicMock()
    monkeypatch.setattr(button.persistent_notification, "async_create", create)
    coordinator = SimpleNamespace(
        async_force_firmware_check=AsyncMock(return_value=False),
        config_entry=SimpleNamespace(data={}, options={CONF_ENABLE_NOTIFICATIONS: True}),
        os_update_hint=SimpleNamespace(installing=installing),
        extension_firmware={},
    )

    await button.ComexioFirmwareCheckButton.async_press(
        SimpleNamespace(hass=HASS, coordinator=coordinator, server_id=SERVER)
    )

    assert said in str(create.call_args)


@_sync
async def test_a_refused_start_is_answered_and_released_before_the_state_is_shown(
    states: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = _Comexio()
    api.start_os_update.side_effect = ComexioRequestRejectedError("no")
    coordinator = await _coordinator(api, states)
    monkeypatch.setattr(coordinator.os_update_hint, "end_install", MagicMock(side_effect=ValueError("state")))

    assert await install.async_start_os_update(HASS, coordinator, NEW) == install.START_REFUSED
    await asyncio.gather(*coordinator.tasks, return_exceptions=True)

    assert not coordinator._sync_lock.locked()


@_sync
async def test_a_readable_answer_takes_the_unreadable_version_back(states: Any) -> None:
    follower = install._OsUpdateFollower(await _coordinator(_Comexio(("n/a", False), (OLD, False)), states), NEW)

    assert await follower._async_step(0) is None
    assert await follower._async_step(install.OS_UPDATE_IDLE_GIVE_UP_SEC) == install.END_NOT_INSTALLED


@_sync
async def test_each_kind_of_error_of_an_outage_is_logged_once_on_one_short_line(
    states: Any, caplog: pytest.LogCaptureFixture
) -> None:
    long = "line one\nline two " + "x" * 500
    api = _Comexio(
        ComexioConnectionError(long),
        ComexioConnectionError(long),
        ComexioDataError("not json"),
        (OLD, True),
        ComexioConnectionError("again"),
    )
    follower = install._OsUpdateFollower(await _coordinator(api, states), NEW)

    with caplog.at_level(logging.INFO, logger=install.__name__):
        for now in range(5):
            assert await follower._async_step(now) is None

    lines = [r.getMessage() for r in caplog.records if "does not answer" in r.getMessage()]
    assert len(lines) == 3  # the third one is a new outage
    assert "\n" not in lines[0]
    assert len(lines[0]) < 320
    assert "ComexioDataError" in lines[1]


@_sync
async def test_comexios_progress_text_is_shown_and_logged_once_per_change(
    states: Any, caplog: pytest.LogCaptureFixture
) -> None:
    api = _Comexio((OLD, True))
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    follower = install._OsUpdateFollower(coordinator, NEW)

    with caplog.at_level(logging.INFO, logger=install.__name__):
        api.info = "Unpacking  the\nimage"
        assert await follower._async_step(0) is None
        assert await follower._async_step(1) is None  # the same text again: nothing to tell
        api.info = ""
        assert await follower._async_step(2) is None  # no text: the last one stays
        assert hint.message == "Unpacking the image"
        api.info = "Installing"
        assert await follower._async_step(3) is None

    assert hint.message == "Installing"
    assert [r.getMessage() for r in caplog.records if "reports during" in r.getMessage()] == [
        f"[{SERVER}] Comexio reports during the OS update: Unpacking the image",
        f"[{SERVER}] Comexio reports during the OS update: Installing",
    ]


@_sync
async def test_the_progress_text_is_logged_at_info_only_for_the_first_changes(
    states: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install, "OS_UPDATE_INFO_LOG_MAX", 2)
    api = _Comexio((OLD, True))
    follower = install._OsUpdateFollower(await _coordinator(api, states), NEW)

    with caplog.at_level(logging.DEBUG, logger=install.__name__):
        for step in range(4):
            api.info = f"Step {step}"
            await follower._async_step(step)

    levels = [r.levelno for r in caplog.records if "reports during" in r.getMessage()]
    assert levels == [logging.INFO, logging.INFO, logging.DEBUG, logging.DEBUG]


@_sync
async def test_the_progress_text_switches_to_debug_after_the_real_log_limit(
    states: Any, caplog: pytest.LogCaptureFixture
) -> None:
    api = _Comexio((OLD, True))
    follower = install._OsUpdateFollower(await _coordinator(api, states), NEW)

    with caplog.at_level(logging.DEBUG, logger=install.__name__):
        for step in range(OS_UPDATE_INFO_LOG_MAX + 1):
            api.info = f"Step {step}"
            await follower._async_step(step)

    levels = [r.levelno for r in caplog.records if "reports during" in r.getMessage()]
    assert levels == [logging.INFO] * OS_UPDATE_INFO_LOG_MAX + [logging.DEBUG]


@_sync
async def test_the_progress_text_goes_with_the_installation(states: Any, notification: Any) -> None:
    api = _Comexio((OLD, True), (NEW, False))
    api.info = "Installing"
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint

    await _install(coordinator)

    assert hint.message is None  # the end clears it, so the next installation starts without the old text


@pytest.mark.parametrize(("changes", "expected"), [(0, 25), (1, 39), (2, 49), (3, 57), (10, 72), (20, 73)])
def test_the_progress_of_comexios_texts_starts_at_started_with_ever_smaller_steps(changes: int, expected: int) -> None:
    assert os_update_message_progress(changes) == expected


def test_the_progress_of_comexios_texts_never_reaches_the_restart() -> None:
    values = [os_update_message_progress(changes) for changes in range(200)]

    assert values == sorted(values)
    assert values[0] == OS_UPDATE_PROGRESS_STARTED
    assert max(values) <= OS_UPDATE_PROGRESS_MESSAGES_CEILING < OS_UPDATE_PROGRESS_RESTARTING
    assert os_update_message_progress(-3) == OS_UPDATE_PROGRESS_STARTED


@_sync
async def test_every_new_text_of_comexio_moves_the_progress_on(states: Any) -> None:
    api = _Comexio((OLD, True))
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    hint.show_progress(OS_UPDATE_PROGRESS_STARTED)
    follower = install._OsUpdateFollower(coordinator, NEW)
    seen: list[int | None] = []

    for step, text in enumerate(["Unpacking", "Unpacking", "", "Installing", "Cleaning up"]):
        api.info = text
        await follower._async_step(step)
        seen.append(hint.percentage)

    # Literal values, not the function again: the same text and an empty one change nothing, each new text is a step.
    assert seen == [39, 39, 39, 49, 57]
    assert seen[-1] < OS_UPDATE_PROGRESS_RESTARTING


@_sync
async def test_a_text_after_the_restart_does_not_take_the_progress_back(states: Any) -> None:
    lost = ComexioConnectionError("restarting")
    api = _Comexio(lost, (OLD, True))
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    await follower._async_step(0)
    assert hint.percentage == OS_UPDATE_PROGRESS_RESTARTING
    api.info = "Still installing"
    await follower._async_step(1)

    # Comexio answers and still installs: reachable (99 %), and the text does not lower the bar.
    assert hint.percentage == OS_UPDATE_PROGRESS_REACHABLE
    assert hint.message == "Still installing"


@_sync
async def test_comexio_answering_again_without_the_new_version_shows_reachable(states: Any) -> None:
    lost = ComexioConnectionError("restarting")
    api = _Comexio(lost, (OLD, False))
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    await follower._async_step(0)
    assert await follower._async_step(1) is None

    assert hint.percentage == OS_UPDATE_PROGRESS_REACHABLE


@_sync
async def test_the_new_version_after_the_restart_shows_reachable_even_while_comexio_still_says_running(
    states: Any,
) -> None:
    api = _Comexio(ComexioConnectionError("restarting"), (NEW, True))
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    await follower._async_step(0)
    end = await follower._async_step(1)

    # Done only because the restart was seen; the bar showed 99 % on the way.
    assert (end, hint.percentage) == (install.END_DONE, OS_UPDATE_PROGRESS_REACHABLE)


@_sync
async def test_another_certificate_after_the_restart_keeps_the_restart_progress(states: Any) -> None:
    api = _Comexio(ComexioConnectionError("restarting"), _other_certificate_reading)
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    await follower._async_step(0)
    await follower._async_step(1)

    # Comexio is up, but its version cannot be read: neither 99 % nor a step back.
    assert hint.percentage == OS_UPDATE_PROGRESS_RESTARTING


@_sync
async def test_an_end_without_a_seen_outage_goes_from_started_straight_to_done(states: Any, notification: Any) -> None:
    coordinator = await _coordinator(_Comexio((OLD, True), (NEW, False)), states)

    await _install(coordinator)

    assert _shown(states) == [OS_UPDATE_PROGRESS_STARTED]  # no restart seen, so no 75 % and no 99 %


@_sync
async def test_comexio_answering_again_while_it_still_runs_shows_reachable(states: Any) -> None:
    api = _Comexio(ComexioConnectionError("restarting"), (OLD, True))
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    await follower._async_step(0)
    assert await follower._async_step(1) is None

    assert hint.percentage == OS_UPDATE_PROGRESS_REACHABLE


@pytest.mark.parametrize("reading", [(OLD, False), (NEW, False)], ids=["idle", "finished"])
@_sync
async def test_an_answer_that_is_not_running_shows_no_text(states: Any, notification: Any, reading: Any) -> None:
    api = _Comexio(reading)
    api.info = "Installing"
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    await follower._async_step(0)

    # A stale text of an answer that is not running is no progress of this installation.
    assert hint.message is None
    assert hint.percentage is None


@_sync
async def test_a_second_outage_after_a_running_answer_does_not_take_the_progress_back(states: Any) -> None:
    lost = ComexioConnectionError("restarting")
    api = _Comexio(lost, (OLD, True), lost, (OLD, True))
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    for step in range(4):
        await follower._async_step(step)

    assert hint.percentage == OS_UPDATE_PROGRESS_REACHABLE
    assert _shown(states) == [OS_UPDATE_PROGRESS_RESTARTING, OS_UPDATE_PROGRESS_REACHABLE]


@_sync
async def test_a_second_outage_after_reachable_does_not_take_the_progress_back(states: Any) -> None:
    lost = ComexioConnectionError("restarting")
    api = _Comexio(lost, (OLD, False), lost)
    coordinator = await _coordinator(api, states)
    hint = coordinator.os_update_hint
    hint.begin_install()
    follower = install._OsUpdateFollower(coordinator, NEW)

    for step in range(3):
        await follower._async_step(step)

    assert hint.percentage == OS_UPDATE_PROGRESS_REACHABLE
    assert _shown(states) == [OS_UPDATE_PROGRESS_RESTARTING, OS_UPDATE_PROGRESS_REACHABLE]


@_sync
async def test_the_same_text_again_is_no_state_write(states: Any) -> None:
    lost = ComexioConnectionError("restarting")
    api = _Comexio(lost, (OLD, True))
    coordinator = await _coordinator(api, states)
    follower = install._OsUpdateFollower(coordinator, NEW)
    coordinator.os_update_hint.begin_install()

    await follower._async_step(0)
    api.info = "Still installing"
    await follower._async_step(1)  # the first text and reachable (99 %)
    writes = len(states.seen)
    await follower._async_step(2)  # the same text again: nothing changes, nothing is written

    assert len(states.seen) == writes
