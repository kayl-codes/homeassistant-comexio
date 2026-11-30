"""Repair: a Doorstation whose extension is not in the IO function plan, so its bell never pushes.

Comexio pushes a value only for an IO wired into a managed IO function plan, and the extensions that get one are
the selection of the option ``logikplan_io_extensions``. A Doorstation extension left out of that selection keeps
its doorbell event silent, and nothing else tells the user. The Repair names those extensions. It goes once they
are selected, the IO import is switched off, or the Doorstation no longer has a bell or is offline.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, ISSUE_DOORSTATION_NOT_IN_FUNCTION_PLAN, one_line
from .doorstation import doorbell_ios, doorstation_ext_name
from .issue_owner import async_create_entry_issue
from .unsupported_ios import markdown_text

if TYPE_CHECKING:
    from aiocomexio.doorstation import Doorstation

_LOGGER = logging.getLogger(__name__)


def doorstation_function_plan_issue_id(server_id: str) -> str:
    """The Repair's issue id of one server."""
    return f"{ISSUE_DOORSTATION_NOT_IN_FUNCTION_PLAN}_{server_id}"


def doorstations_without_function_plan(
    doorstations: Mapping[int, Doorstation],
    ios: Iterable[Mapping[str, Any]],
    selected_extensions: Iterable[str],
    offline_extensions: Iterable[str],
) -> list[str]:
    """The extension names of the known Doorstations that have a bell but are not in the function plan, sorted.

    A Doorstation counts only with bell buttons among the IOs, with an extension name (None: skipped), when that
    name is not selected for the IO function plan and the extension is not offline (its hardware is not there).
    """
    selected = set(selected_extensions)
    offline = set(offline_extensions)
    ios = list(ios)
    missing: set[str] = set()
    for doorstation in doorstations.values():
        if not doorbell_ios(ios, [doorstation.ext_id]):
            continue
        name = doorstation_ext_name(doorstation, ios)
        # A blank name (an empty data-extname of the page) names nothing the user could select.
        if name and name.strip() and name not in selected and name not in offline:
            missing.add(name)
    return sorted(missing)


class DoorstationFunctionPlanHint:
    """Per-entry state: the Repair for Doorstations outside the IO function plan and the names it reports."""

    def __init__(self, hass: HomeAssistant, server_id: str, entry_id: str) -> None:
        self._hass = hass
        self._server_id = server_id
        self._entry_id = entry_id
        self._reported: tuple[str, ...] = ()
        self._logged_errors: set[str] = set()

    @property
    def issue_id(self) -> str:
        return doorstation_function_plan_issue_id(self._server_id)

    def update(
        self,
        *,
        doorstations: Mapping[int, Doorstation],
        ios: Iterable[Mapping[str, Any]],
        selected_extensions: Iterable[str],
        offline_extensions: Iterable[str],
        import_ios: bool,
    ) -> None:
        """Raise, refresh or clear the Repair after a poll; never raises into the poll."""
        try:
            self._update(doorstations, ios, selected_extensions, offline_extensions, import_ios)
        except Exception as err:
            # Once per error class until a check works again, with the traceback (never keyed by the message: it
            # may name an IO and change per poll; a set, so two classes taking turns do not log every poll).
            if (cause := type(err).__name__) not in self._logged_errors:
                self._logged_errors.add(cause)
                _LOGGER.exception(
                    "[%s] Doorstation function plan check failed; Repair left as of the last check: %s",
                    self._server_id,
                    one_line(", ".join(self._reported)) or "none recorded in this run",
                )
            else:
                _LOGGER.debug(
                    "[%s] Check for Doorstations outside the function plan failed again: %s", self._server_id, cause
                )
        else:
            self._logged_errors.clear()

    def _update(
        self,
        doorstations: Mapping[int, Doorstation],
        ios: Iterable[Mapping[str, Any]],
        selected_extensions: Iterable[str],
        offline_extensions: Iterable[str],
        import_ios: bool,
    ) -> None:
        # Without the IO import no IO reaches the bell check, and a bell that is not imported cannot ring anyway.
        names = (
            tuple(doorstations_without_function_plan(doorstations, ios, selected_extensions, offline_extensions))
            if import_ios
            else ()
        )
        if not names:
            # Unconditional (a no-op without an issue): an issue raised before an entry reload must be cleared too.
            ir.async_delete_issue(self._hass, DOMAIN, self.issue_id)
            if self._reported:
                _LOGGER.info(
                    "[%s] Repair cleared: every Doorstation with a bell is in the function plan", self._server_id
                )
            self._reported = ()
            return
        names_text = one_line(", ".join(names))
        # The Repair renders Markdown: an extension name set in Comexio must stay text, never become a link.
        names_markdown = ", ".join(markdown_text(name) for name in names)
        # Re-created on every poll, like the unsupported-IO repair: async_create_issue updates the issue in place,
        # so one removed behind our back (or by a reload) comes back while the cause stays; one the user ignored
        # stays ignored (Home Assistant keeps its dismissed_version).
        async_create_entry_issue(
            self._hass,
            self._entry_id,
            self.issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_DOORSTATION_NOT_IN_FUNCTION_PLAN,
            translation_placeholders={"server_id": self._server_id, "extensions": names_markdown},
        )
        if names != self._reported:
            _LOGGER.warning(
                "[%s] Doorstation extension(s) not in the IO function plan, their bell does not ring (see Repairs): %s",
                self._server_id,
                names_text,
            )
        self._reported = names
