"""State of the Comexio OS update: the release on offer, its notes and the progress of its installation.

Comexio asks its update server for the offered version (``ComexioAPI.check_os_update``, about 8 s, so it runs on a
schedule of its own, never in a poll). When the release channel offers a version above the installed one, the
``update`` entity "Comexio OS" (update.py) shows both with the release notes of the manufacturer's download page;
where those cannot be read it says "No Update Infos". The beta channel and older versions are ignored. The offer
goes once the installed version has caught up.

The entity can install the release (os_update_install.py). While that runs, it shows the progress and no check or
poll changes the offer.

The release notes are text from a web page outside this installation: ``markdown_text`` keeps each entry literal
(no link, no formatting) and ``aiocomexio.fetch_release_notes`` has already cut them down to plain, counted text.

This class holds the state and tells the entity of every change (``os_update_signal``); it raises nothing in
Home Assistant itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging

from aiocomexio import ComexioError, is_newer_version, version_tuple
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN, ISSUE_OS_UPDATE_AVAILABLE, one_line, os_update_signal
from .unsupported_ios import markdown_text

_LOGGER = logging.getLogger(__name__)

NO_UPDATE_INFOS = "No Update Infos"

type NotesFetcher = Callable[[str], Awaitable[tuple[str, ...]]]


def release_notes_markdown(notes: tuple[str, ...]) -> str:
    """The release notes as a Markdown list of literal text, NO_UPDATE_INFOS without any."""
    if not notes:
        return NO_UPDATE_INFOS
    return "\n".join(f"- {markdown_text(note)}" for note in notes)


class OsUpdateHint:
    """Per-entry state of the OS update: the offered release, the installed one and the installation's progress."""

    def __init__(self, hass: HomeAssistant, server_id: str) -> None:
        self._hass = hass
        self._server_id = server_id
        self._offered: str | None = None
        self._installed: str | None = None
        self._checked = False  # a check has compared the offer with the installed version
        self._installing = False
        self._percentage: int | None = None
        self._message: str | None = None
        # The unreadable installed version already warned about, boxed so that None (no version at all) counts too.
        self._warned_installed: tuple[str | None] | None = None
        self._logged_errors: set[str] = set()
        # The release notes shown, with their version: a failed read keeps those already read.
        self._notes: tuple[str, str] | None = None
        self._notes_error: tuple[str, str] | None = None  # release and error class of the last failed read

    @property
    def offered(self) -> str | None:
        """The release on offer (newer than the installed one), None while there is none."""
        return self._offered

    @property
    def installed(self) -> str | None:
        """The installed version, as the last poll or check read it."""
        return self._installed

    @property
    def checked(self) -> bool:
        """Whether a check has told what is on offer, so that "no offer" means "up to date"."""
        return self._checked

    @property
    def installing(self) -> bool:
        """Whether the offered release is being installed."""
        return self._installing

    @property
    def percentage(self) -> int | None:
        """The progress of the installation in percent, None before Comexio took the job."""
        return self._percentage

    @property
    def message(self) -> str | None:
        """Comexio's own progress text of the installation, None before it said anything."""
        return self._message

    @property
    def release_notes(self) -> str | None:
        """The Markdown release notes of the offered release, None without an offer."""
        if self._offered is None or self._notes is None or self._notes[0] != self._offered:
            return None
        return self._notes[1]

    def remove_legacy_repair(self) -> None:
        """Delete the Repair an earlier build raised for the offer (a no-op without it)."""
        ir.async_delete_issue(self._hass, DOMAIN, f"{ISSUE_OS_UPDATE_AVAILABLE}_{self._server_id}")

    def begin_install(self) -> None:
        self._installing = True
        self._percentage = None
        self._message = None
        self._changed()

    def show_message(self, message: str, progress: int | None = None) -> None:
        """Show Comexio's progress text (on one line), and with it the progress it stands for if that is further.

        Never raises, like show_progress. One state write for both.
        """
        moved = self._raise_progress(progress) if progress is not None else False
        if message != self._message:
            self._message = message
            moved = True
        if moved:
            self._changed()

    def show_progress(self, percentage: int) -> None:
        """Show how far the installation is. Never raises: a state that cannot be shown must not end the following.

        The bar only moves on within one installation: a lower value (a short outage after the restart was shown, a
        text that comes late) is ignored.
        """
        if self._raise_progress(percentage):
            self._changed()

    def _raise_progress(self, percentage: int) -> bool:
        if self._percentage is not None and percentage <= self._percentage:
            return False
        self._percentage = percentage
        return True

    def end_install(self, *, keep_offer: bool, done: bool = False) -> None:
        """The installation is over: the offer stays (it failed), or goes (done, or the entry goes)."""
        self._installing = False
        self._percentage = None
        self._message = None
        if done and self._offered is not None:
            # Comexio answered with the new version: shown at once, the next poll reads the real one.
            self._installed = self._offered
        if not keep_offer or done:
            self._clear()
        self._changed()

    async def async_update(self, offered: str, installed: str | None, fetch_notes: NotesFetcher) -> bool:
        """Take the version Comexio offers; never raises (a cancellation excepted).

        False when the offer could not be compared with the installed version or its state could not be updated.
        """
        try:
            compared = await self._async_update(offered, installed, fetch_notes)
        except Exception as err:
            # Once per error class until a check works again, with the traceback.
            if (cause := type(err).__name__) not in self._logged_errors:
                self._logged_errors.add(cause)
                _LOGGER.exception("[%s] OS update state could not be updated; left as it was", self._server_id)
            else:
                _LOGGER.debug("[%s] OS update state failed again: %s", self._server_id, cause)
            return False
        self._logged_errors.clear()
        return compared

    def installed_version_changed(self, installed: str | None, *, scraped: bool = True) -> None:
        """Take the installed version after a poll; the offer goes once the installed version has reached it.

        A poll without a scrape read no version: the one the API holds is from an earlier poll and may be older
        than what an installation just reported.
        """
        if not scraped or self._installing or installed is None or installed == self._installed:
            return
        if version_tuple(installed) is None:
            return  # unreadable: neither "up to date" nor "outdated", as in the check (_async_update warns)
        self._installed = installed
        if self._offered is not None and not is_newer_version(self._offered, installed):
            self._clear()
        self._changed()

    async def _async_update(self, offered: str, installed: str | None, fetch_notes: NotesFetcher) -> bool:
        if installed is None or version_tuple(installed) is None:
            # Nothing to compare with: never read as "up to date" and never as "outdated"; the state stays as it is.
            if self._warned_installed != (installed,):
                _LOGGER.warning(
                    "[%s] OS update check cannot compare with the installed version %s; nothing offered or cleared",
                    self._server_id,
                    one_line(installed),
                )
                self._warned_installed = (installed,)
            return False
        self._warned_installed = None
        if self._installing:
            return True
        self._installed = installed
        if not is_newer_version(offered, installed):
            self._checked = True
            self._clear()
            self._changed()
            return True
        if (notes := await self._async_notes(offered, fetch_notes)) is not None:
            self._notes = (offered, release_notes_markdown(notes))
        elif self._notes is None or self._notes[0] != offered:
            self._notes = (offered, release_notes_markdown(()))
        # The installation can start while the notes are read, so the check above does not cover this one.
        if self._installing:  # NOSONAR S2583: changed during the await
            return True
        if offered != self._offered:
            _LOGGER.info("[%s] Comexio OS update available: %s (installed %s)", self._server_id, offered, installed)
        self._offered = offered
        self._checked = True
        self._changed()
        return True

    def _changed(self) -> None:
        """Tell the entity; a failing listener must not end a check or the following of an installation."""
        try:
            async_dispatcher_send(self._hass, os_update_signal(self._server_id))
        except Exception:
            _LOGGER.exception("[%s] The OS update state could not be passed on", self._server_id)

    async def _async_notes(self, offered: str, fetch_notes: NotesFetcher) -> tuple[str, ...] | None:
        """The notes of the offered release, None when they could not be read."""
        try:
            notes = await fetch_notes(offered)
        except Exception as err:
            # The offer is worth more without notes than not at all. Once per release and error class until a read
            # works, repeats at debug.
            cause = type(err).__name__
            if (offered, cause) == self._notes_error:
                _LOGGER.debug("[%s] Release notes of Comexio OS %s not read again: %s", self._server_id, offered, cause)
            else:
                self._notes_error = (offered, cause)
                _LOGGER.warning(
                    "[%s] Release notes of Comexio OS %s not read: %s: %s",
                    self._server_id,
                    offered,
                    cause,
                    one_line(str(err)[:200]),
                    exc_info=not isinstance(err, ComexioError),
                )
            return None
        self._notes_error = None
        return notes

    def _clear(self) -> None:
        if self._offered is not None:
            _LOGGER.info("[%s] OS update offer cleared (%s)", self._server_id, self._offered)
        self._offered = None
