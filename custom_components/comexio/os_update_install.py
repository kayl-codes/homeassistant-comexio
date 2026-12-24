"""Install the offered Comexio OS release from the update entity and follow it to the end.

Only the user's install of the entity starts it. The sync lock is held throughout, so no sync, cleanup, restore,
plan restart or Web-IO rewrite reaches Comexio while it installs; an unload does not wait for it. The start and
the following run in a task of their own, so closing the dialog cancels neither.

The progress is not stored. After a reload or restart of Home Assistant, the next check adopts an installation
Comexio still runs (async_adopt_running_os_update), without sending anything.

The entity shows the progress: 25 % once Comexio took the job, 50 % while Comexio does not answer (it restarts).
Done is only what Comexio proves: it answers again with the offered version (or a newer one). Then the entity is up
to date and a notification says so.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass
import functools
import logging
import re
from typing import TYPE_CHECKING, Any

from aiocomexio import (
    ComexioAuthenticationError,
    ComexioCertificateMismatchError,
    ComexioConnectionError,
    ComexioError,
    ComexioRequestRejectedError,
    is_newer_version,
)
from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant

from .config_backup import configured_directory, configured_max_count
from .const import (
    CONFIG_BACKUP_WRITE_TIMEOUT_SEC,
    LOGIN_ERROR_CERTIFICATE,
    LOGIN_ERROR_REJECTED,
    OS_UPDATE_FOLLOW_INTERVAL_SEC,
    OS_UPDATE_IDLE_GIVE_UP_SEC,
    OS_UPDATE_INFO_LOG_MAX,
    OS_UPDATE_PROGRESS_REACHABLE,
    OS_UPDATE_PROGRESS_RESTARTING,
    OS_UPDATE_PROGRESS_STARTED,
    OS_UPDATE_TIMEOUT_SEC,
    one_line,
    os_update_message_progress,
)

if TYPE_CHECKING:
    from .api import ComexioAPI
    from .coordinator import ComexioCoordinator

_LOGGER = logging.getLogger(__name__)

# How the start went.
START_SENT = "os_update_started"
START_UNCONFIRMED = "os_update_unconfirmed"  # sent, the answer got lost: followed like a started one
START_ALREADY_RUNNING = "os_update_running"  # Comexio is installing already: followed, nothing sent
START_NOT_OFFERED = "os_update_not_offered"
START_NOT_SENT = "os_update_not_sent"
START_REFUSED = "os_update_refused"
START_BUSY = "sync_running"
START_CHANGED = "os_update_changed"  # another version than the one the dialog showed
START_CANCELLED = "os_update_cancelled"  # the entry unloaded before the start ran
START_BACKUP_FAILED = "os_update_backup_failed"  # the backup the user asked for failed: nothing was started
_FOLLOWED = frozenset({START_SENT, START_UNCONFIRMED, START_ALREADY_RUNNING})
# What the install of the entity answers when the start did not go (the others are followed).
START_FAILURES = {
    START_NOT_OFFERED: "Comexio offers no OS update.",
    START_NOT_SENT: "The OS update was not started: Comexio could not be reached or did not take the login.",
    START_REFUSED: "Comexio refused the OS update.",
    START_BUSY: "The OS update was not started: a sync, restore or other job of the integration is running.",
    START_CHANGED: "The OS update was not started: Comexio offers another version than the one chosen.",
    START_CANCELLED: "The OS update was not started: the integration was unloading.",
    START_BACKUP_FAILED: "The OS update was not started: the configuration backup failed, see the Home Assistant log.",
}

# How following it ended.
END_DONE = "done"
END_NOT_INSTALLED = "not_installed"
END_TIMEOUT = "timeout"
END_CERTIFICATE = "certificate"
END_LOGIN_REFUSED = "login_refused"
END_GONE = "gone"  # the entry unloads or Home Assistant stops
END_ERROR = "error"
END_VERSION_UNREADABLE = "version_unreadable"

_FAILURES = {
    END_NOT_INSTALLED: "Comexio answers with the old version and installs nothing.",
    END_TIMEOUT: f"The new version did not show up within {OS_UPDATE_TIMEOUT_SEC // 60} minutes.",
    END_CERTIFICATE: (
        "Comexio presents another certificate than the pinned one, so it is not known whether the update worked."
        " Check the version in Comexio and, if a certificate repair is open, decide on it in Settings > Repairs."
    ),
    END_LOGIN_REFUSED: "Comexio refuses the login, so the update cannot be followed.",
    END_ERROR: "Following the update failed, see the Home Assistant log.",
    END_VERSION_UNREADABLE: (
        "Comexio installs nothing, but its version cannot be read, so whether the update worked is not known."
    ),
}
# Why a new login did not work, where that is no restart (api.last_login_error).
_LOGIN_ENDS = {LOGIN_ERROR_REJECTED: END_LOGIN_REFUSED}
# A dotted version of its own, never a part of a date such as 15.12.2026 or 2026.12.15.
_VERSION_RE = re.compile(r"(?<!\d)(?<!\d\.)\d{1,3}(?:\.\d{1,3}){1,3}(?!\.?\d)")


async def async_start_os_update(
    hass: HomeAssistant, coordinator: ComexioCoordinator, shown: str | None, *, backup: bool = False
) -> str:
    """Start the installation of the release the user chose and follow it; returns how the start went.

    backup: save Comexio's configuration first (config_backup.py); when that fails nothing is started.
    """
    if (reason := _start_blocker(coordinator, shown)) is not None:
        return reason
    started: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    if not await _async_claim(coordinator):
        return START_BUSY
    # A task of its own: a cancelled request never cancels the start or the following.
    task = _run_in_background(hass, coordinator, _async_install(hass, coordinator, shown, started, backup))
    task.add_done_callback(functools.partial(_release_unstarted, coordinator, started))
    return await started


async def _async_claim(coordinator: ComexioCoordinator) -> bool:
    """Take the installation for this entry: the flag at once, then the sync lock. False when the entry unloaded.

    The flag comes first and without an await after the check of `_start_blocker`: a lock that was just released
    can still make `acquire` wait behind a sync that was woken, and a second choice must not pass meanwhile.
    """
    hint = coordinator.os_update_hint
    hint.begin_install()
    try:
        await coordinator._sync_lock.acquire()
    except BaseException:
        hint.end_install(keep_offer=True)
        raise
    if coordinator.unloading:
        coordinator._sync_lock.release()
        hint.end_install(keep_offer=False)
        return False
    return True


def _release_unstarted(
    coordinator: ComexioCoordinator, started: asyncio.Future[str], _task: asyncio.Task[None]
) -> None:
    """A task cancelled before its first step never reaches its `finally`: free the lock and answer the caller."""
    if started.done():
        return
    coordinator._sync_lock.release()
    started.set_result(START_CANCELLED)
    coordinator.os_update_hint.end_install(keep_offer=not coordinator.unloading)


async def async_adopt_running_os_update(hass: HomeAssistant, coordinator: ComexioCoordinator) -> bool:
    """Follow an installation of the offered release that runs already; never sends a start.

    Covers one this run did not start: from before a reload or restart of Home Assistant, or started in
    Comexio's web interface. False when that could not be decided (state unreadable, integration busy).
    """
    hint = coordinator.os_update_hint
    if (target := hint.offered) is None or hint.installing:
        return True
    try:
        if not (await coordinator.api.os_update_status()).running:
            return True
    except ComexioError as err:
        _LOGGER.warning(
            "[%s] Whether Comexio installs an OS update is not known (%s: %s)",
            coordinator.server_id,
            type(err).__name__,
            one_line(str(err)[:200]),
        )
        return False
    if hint.installing:  # started from the entity while the state was read
        return True
    if _start_blocker(coordinator, target) is not None:
        _LOGGER.warning(
            "[%s] Comexio installs an OS update while the integration is busy; not followed yet",
            coordinator.server_id,
        )
        return False
    if not await _async_claim(coordinator):
        return True  # the entry unloads: nothing to follow
    _LOGGER.info("[%s] Following the Comexio OS update that runs already", coordinator.server_id)
    _run_in_background(hass, coordinator, _async_follow(hass, coordinator, target))
    return True


def _run_in_background(
    hass: HomeAssistant, coordinator: ComexioCoordinator, job: Coroutine[Any, Any, None]
) -> asyncio.Task[None]:
    return coordinator.config_entry.async_create_background_task(
        hass, job, name=f"comexio_{coordinator.server_id}_os_update"
    )


def _start_blocker(coordinator: ComexioCoordinator, shown: str | None) -> str | None:
    if coordinator.os_update_hint.installing:
        return START_ALREADY_RUNNING
    if (offered := coordinator.os_update_hint.offered) is None:
        return START_NOT_OFFERED
    if offered != shown:
        return START_CHANGED
    if (
        coordinator.unloading
        or coordinator.in_sync
        or coordinator._sync_lock.locked()
        or coordinator._restore_lock.locked()
        or coordinator._watchdog_lock.locked()  # a bus-load restart or an emergency reboot
        or coordinator.plan_edits_running
    ):
        return START_BUSY
    return None


async def _async_install(
    hass: HomeAssistant,
    coordinator: ComexioCoordinator,
    target: str,
    started: asyncio.Future[str],
    backup: bool,
) -> None:
    """Send the start, report how that went to the caller, then follow the installation."""
    outcome = START_UNCONFIRMED  # of a task cancelled during the send: Comexio may have taken the job
    followed = False
    attempt = _Attempt()
    try:
        outcome = await _async_send(coordinator, backup, attempt)
        followed = outcome in _FOLLOWED
    except asyncio.CancelledError:
        if attempt.sent:
            _LOGGER.warning(
                "[%s] The Comexio OS update start was cut off; it may have been sent and is not followed",
                coordinator.server_id,
            )
        else:
            outcome = START_NOT_SENT  # cut off before the start (login, state read or backup): nothing was sent
            _LOGGER.warning(
                "[%s] The Comexio OS update was cut off before its start; nothing was sent", coordinator.server_id
            )
        raise
    finally:
        # The lock and the answer first: neither may depend on the state being shown.
        if not followed:
            coordinator._sync_lock.release()
        if not started.done():
            started.set_result(outcome)
        if not followed:
            coordinator.os_update_hint.end_install(keep_offer=not coordinator.unloading)
    if followed:
        await _async_follow(hass, coordinator, target)


@dataclass
class _Attempt:
    """Whether the start request is on its way: a cancellation before that sent nothing."""

    sent: bool = False


async def _async_send(coordinator: ComexioCoordinator, backup: bool, attempt: _Attempt) -> str:
    """Send the start once, unless Comexio installs already; never a second time.

    With `backup` the configuration is saved first; a failed backup ends here, before anything is sent.

    Never raises (a cancellation excepted): once the start is on its way it has to be followed.
    """
    api = coordinator.api
    try:
        if not await api.login():
            return START_NOT_SENT
        if (await api.os_update_status()).running:
            return START_ALREADY_RUNNING
    except ComexioError as err:
        _LOGGER.warning(
            "[%s] OS update not started, its state cannot be read (%s: %s)",
            coordinator.server_id,
            type(err).__name__,
            one_line(str(err)[:200]),
        )
        return START_NOT_SENT
    except Exception:
        _LOGGER.exception("[%s] OS update not started", coordinator.server_id)
        return START_NOT_SENT
    if backup and not await _async_back_up(coordinator):
        return START_BACKUP_FAILED
    _LOGGER.info("[%s] Starting the Comexio OS update, chosen on the update entity", coordinator.server_id)
    attempt.sent = True
    try:
        await api.start_os_update()
    except ComexioRequestRejectedError as err:
        _LOGGER.warning("[%s] Comexio refused the OS update (%s)", coordinator.server_id, one_line(str(err)[:200]))
        return START_REFUSED
    except (ComexioAuthenticationError, ComexioCertificateMismatchError) as err:
        _LOGGER.warning("[%s] OS update not started (%s)", coordinator.server_id, type(err).__name__)
        return START_NOT_SENT
    except ComexioError as err:
        _LOGGER.warning(
            "[%s] No clear answer to the OS update start (%s: %s); following it without a second start",
            coordinator.server_id,
            type(err).__name__,
            one_line(str(err)[:200]),
        )
        return START_UNCONFIRMED
    except Exception:
        _LOGGER.exception(
            "[%s] The OS update start failed unexpectedly; following it without a second start",
            coordinator.server_id,
        )
        return START_UNCONFIRMED
    return START_SENT


async def _async_back_up(coordinator: ComexioCoordinator) -> bool:
    """Save Comexio's configuration to the backup directory; False when that failed (the log says why).

    The file holds the installation's passwords: only its size and name are ever logged, never its content.
    """
    hass = coordinator.hass
    conf = {**coordinator.config_entry.data, **coordinator.config_entry.options}
    try:
        data = await coordinator.api.download_configuration()
        async with asyncio.timeout(CONFIG_BACKUP_WRITE_TIMEOUT_SEC):  # a TimeoutError is an OSError: handled below
            await coordinator.config_backup.async_take(
                data,
                directory=configured_directory(hass, conf),
                max_count=configured_max_count(conf),
                version=coordinator.os_update_hint.installed,
            )
    except OSError as err:
        # The class and the system's reason only: an OSError's text names the file, i.e. the backup path.
        _LOGGER.warning(
            "[%s] Configuration backup failed, the OS update is not started (%s: %s)%s",
            coordinator.server_id,
            type(err).__name__,
            one_line(err.strerror or "no reason given"),
            "; the file may still be written" if isinstance(err, TimeoutError) else "",
        )
        return False
    except Exception as err:  # the text may hold a path or a part of the answer: the class only, never a traceback
        _LOGGER.warning(
            "[%s] Configuration backup failed, the OS update is not started (%s)",
            coordinator.server_id,
            type(err).__name__,
        )
        return False
    return True


async def _async_follow(hass: HomeAssistant, coordinator: ComexioCoordinator, target: str) -> None:
    """Follow a running installation, then release the sync lock and report the end."""
    end = END_GONE
    try:
        coordinator.os_update_hint.show_progress(OS_UPDATE_PROGRESS_STARTED)
        end = await _OsUpdateFollower(coordinator, target).async_wait()
    except asyncio.CancelledError:
        _LOGGER.warning(
            "[%s] The Comexio OS update to %s is no longer followed; it goes on in Comexio",
            coordinator.server_id,
            target,
        )
        raise
    except Exception:
        end = END_ERROR
        _LOGGER.exception("[%s] Following the Comexio OS update failed", coordinator.server_id)
    finally:
        coordinator._sync_lock.release()
        coordinator.os_update_hint.end_install(keep_offer=end not in (END_DONE, END_GONE), done=end == END_DONE)
    if end == END_GONE:
        _LOGGER.warning(
            "[%s] The Comexio OS update to %s is no longer followed; it goes on in Comexio",
            coordinator.server_id,
            target,
        )
        return
    _notify(hass, coordinator.server_id, target, end)
    await coordinator.async_request_refresh()


def _notify(hass: HomeAssistant, server_id: str, target: str, end: str) -> None:
    if end == END_DONE:
        title = f"Comexio {server_id}: firmware update finished"
        message = f"100 % - Comexio now runs version {target}."
        _LOGGER.info("[%s] Comexio OS update to %s finished", server_id, target)
    else:
        title = f"Comexio {server_id}: firmware update not confirmed"
        message = (
            f"{_FAILURES[end]} Check the Comexio web interface (dashboard, Firmware update) before starting it again."
        )
        _LOGGER.error("[%s] Comexio OS update to %s not confirmed: %s", server_id, target, _FAILURES[end])
    persistent_notification.async_create(hass, message, title=title, notification_id=f"comexio_os_update_{server_id}")


class _OsUpdateFollower:
    """Reads the progress of one installation until it ends."""

    def __init__(self, coordinator: ComexioCoordinator, target: str) -> None:
        self._coordinator = coordinator
        self._api: ComexioAPI = coordinator.api
        self._target = target
        self._restarting = False
        self._idle_since: float | None = None
        self._unreadable_version_logged = False
        self._version_unreadable = False  # of the last answer
        self._last_error: ComexioError | None = None
        self._noted_errors: set[type[ComexioError]] = set()
        # Comexio answers with a certificate other than the pinned one: what a finished update usually brings.
        self._certificate_pending = False
        self._last_info = ""  # Comexio's progress text as last shown
        self._info_changes = 0

    async def async_wait(self) -> str:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + OS_UPDATE_TIMEOUT_SEC
        while loop.time() < deadline:
            await asyncio.sleep(OS_UPDATE_FOLLOW_INTERVAL_SEC)
            if self._gone():
                return END_GONE
            if (end := await self._async_step(loop.time())) is not None:
                return end
        if self._last_error is not None:
            _LOGGER.warning(
                "[%s] Last answer of Comexio during the OS update: %s: %s",
                self._coordinator.server_id,
                type(self._last_error).__name__,
                one_line(str(self._last_error)[:200]),
            )
        if self._gone():  # the reload of an accepted certificate may land in the last step
            return END_GONE
        return END_CERTIFICATE if self._certificate_pending else END_TIMEOUT

    def _gone(self) -> bool:
        return self._coordinator.unloading or self._api.session_is_gone

    async def _async_step(self, now: float) -> str | None:
        """One reading of version and state: how it ended, None while it goes on."""
        try:
            version = await self._api.os_server_version()
            status = await self._api.os_update_status()
        except ComexioCertificateMismatchError:
            self._wait_for_certificate()
            return None
        except ComexioError as err:
            return self._unanswered(err)
        except RuntimeError as err:
            if self._api.met_the_closed_session(err):
                return END_GONE
            raise
        self._last_error = None
        self._certificate_pending = False
        self._noted_errors.clear()  # the next outage is logged again
        if status.running:  # a text of an idle or finished answer is no progress of this installation
            self._note_info(status.info)
        # A version alone is not the end while the installation still runs and no restart was seen.
        done = self._reached(version) and (self._restarting or not status.running)
        if self._restarting:  # Comexio answers again after an outage: reachable, whether it runs on or not
            self._coordinator.os_update_hint.show_progress(OS_UPDATE_PROGRESS_REACHABLE)
        if done:
            return END_DONE
        if status.running:
            self._idle_since = None
            self._restarting = False  # after a drop: a short outage, not the restart; the bar does not go back
            return None
        if self._idle_since is None:
            self._idle_since = now
        if now - self._idle_since < OS_UPDATE_IDLE_GIVE_UP_SEC:
            return None
        return END_VERSION_UNREADABLE if self._version_unreadable else END_NOT_INSTALLED

    def _unanswered(self, err: ComexioError) -> str | None:
        """A reading without an answer: how it ends the following, None while Comexio just restarts."""
        if self._gone():
            return END_GONE
        if isinstance(err, ComexioAuthenticationError):
            if self._api.last_login_error == LOGIN_ERROR_CERTIFICATE:
                self._wait_for_certificate()
                return None
            if end := _LOGIN_ENDS.get(self._api.last_login_error):
                return end
        self._last_error = err
        self._note_restarting(err)
        return None

    def _note_info(self, info: str) -> None:
        """Show and log Comexio's progress text when it changes; an empty one keeps the last."""
        if not (text := one_line(info)) or text == self._last_info:
            return
        self._last_info = text
        self._info_changes += 1
        _LOGGER.log(
            logging.INFO if self._info_changes <= OS_UPDATE_INFO_LOG_MAX else logging.DEBUG,
            "[%s] Comexio reports during the OS update: %s",
            self._coordinator.server_id,
            text,
        )
        self._coordinator.os_update_hint.show_message(text, os_update_message_progress(self._info_changes))

    def _wait_for_certificate(self) -> None:
        """Comexio is up again with another certificate: no end, the pin is replaced meanwhile.

        A finished installation usually brings a new certificate. The rule of certificate_auto_accept.py pins it a
        minute later (the entry reloads and the following ends quietly, the entity then reads the new version) or
        the user decides in the repair. Until then Comexio cannot be read, so the version is not known. When the time
        is up and the certificate is still not accepted, the end is END_CERTIFICATE, not a timeout.
        """
        self._idle_since = None
        if not self._certificate_pending:
            self._certificate_pending = True
            _LOGGER.info(
                "[%s] Comexio presents another certificate than the pinned one during the OS update; "
                "waiting for it to be accepted",
                self._coordinator.server_id,
            )

    def _note_restarting(self, err: ComexioError) -> None:
        self._idle_since = None
        self._certificate_pending = False  # Comexio answers otherwise now: a restart, not a waiting for a pin
        if type(err) not in self._noted_errors:
            self._noted_errors.add(type(err))
            # A lost connection is what a restart looks like; any other error is worth a look, though it may be one too.
            _LOGGER.log(
                logging.INFO if isinstance(err, ComexioConnectionError) else logging.WARNING,
                "[%s] Comexio does not answer during the OS update (%s: %s)",
                self._coordinator.server_id,
                type(err).__name__,
                one_line(str(err)[:200]),
            )
        if not self._restarting:
            self._restarting = True
            self._coordinator.os_update_hint.show_progress(OS_UPDATE_PROGRESS_RESTARTING)

    def _reached(self, version: str) -> bool:
        """Whether the version Comexio reports is the offered one or newer."""
        found = _VERSION_RE.search(version)
        self._version_unreadable = found is None
        if found is None:
            if not self._unreadable_version_logged:
                self._unreadable_version_logged = True
                _LOGGER.warning(
                    "[%s] Comexio reports an unreadable version: %s",
                    self._coordinator.server_id,
                    one_line(version[:100]),
                )
            return False
        return not is_newer_version(self._target, found[0])
