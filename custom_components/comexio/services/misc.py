# Version: 0.7.6
"""Remaining service handlers: Web-IO export/upload, set_value, debug session, search.

Split out of the former monolithic services.py (Sourcery: "too large, multi-purpose") —
these handlers don't share enough with the other thematic groups (connect/plan_actions/
backup) to justify their own module each, so they're bundled here.
"""

import logging
import math
import re
import time
from typing import Any

from aiocomexio.function_plan import element_search_id, resolve_element_label
from homeassistant.components import persistent_notification
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from ..const import (
    CERTIFICATE_CHANGED_MSG,
    DOMAIN,
    MarkerKind,
    function_plans,
    one_line,
    unreadable_plan_keys,
    webio_class_name,
)
from ..coordinator import ComexioCoordinator
from ..plan_preview import PreviewStoppedError, async_render_opened_preview, preview_selection_available
from ..webhook_security import redact_webhook_ids
from ._context import _INSTANCE_NOT_FOUND_LOG, _async_get_service_context, _resolve_coordinator, service_flag

_LOGGER = logging.getLogger(__name__)

_TITLE_SET_VALUE_ERR = "Set Value — Error"
_TITLE_DEBUG_SESSION_ERR = "Function Plan Debug Session — Error"
_TITLE_PREVIEW_EXTEND_ERR = "Function Plan Preview Extend — Error"
_TITLE_PREVIEW_START_ERR = "Function Plan Preview Start — Error"
_TITLE_PREVIEW_STOP_ERR = "Function Plan Preview Stop — Error"
_TITLE_SEARCH_ERR = "Function Plan Search — Error"
_INSTANCE_NOT_RESOLVED_ERR = "Comexio instance not resolved."

# Command syntax accepted by the set_value service (and the plan card's debug input):
# "M107" (marker) or "IOX2#Q3" (extension#identifier). An extension name may hold spaces
# ("IO-Extension A2#AO4", #259); blanks around the name and the "#" are dropped.
_SET_VALUE_MARKER_RX = re.compile(r"^[mM](\d+)$")
_SET_VALUE_IO_RX = re.compile(r"^\s*([^#\s](?:[^#]*[^#\s])?)\s*#\s*([^#\s]+)\s*$")


def _build_label_matcher(query: str):
    """Compile the preview card's search syntax into a label predicate.

    Same rules as comexio-plan-card-utils.js matchesPattern, so the dashboard search box and
    this service accept identical input. Wildcards are TOKEN-ANCHORED: '?' = exactly one
    non-space character, '*' = any run of non-space characters (also empty), and the
    match must cover a whole token — 'M4?' hits M40–M49 but not M4/M400, 'M4*' hits
    M4/M40/M400…. A query without wildcards is a case-insensitive substring test with
    token guards — an alphanumeric start must not be preceded by a letter/digit and a
    trailing digit must not be followed by another digit, so 'M4' hits M4 but not
    M40/M400/PWM4 (use '*' for loose matching).
    """
    if any(ch in query for ch in "?*"):
        # Collapse "**"/"***" to a single "*" first — semantically identical, but adjacent
        # \S* \S* quantifiers on the same character class are super-linear on backtracking
        # for a non-matching input. Mirrored in comexio-plan-card-utils.js matchesPattern.
        query = re.sub(r"\*+", "*", query)
        body = "".join(
            "\\S" if tok == "?" else r"\S*" if tok == "*" else re.escape(tok) for tok in re.split(r"([?*])", query)
        )
        try:
            # [^\W_] = letter/digit (like JS [\p{L}\p{N}]) — both guards keep the
            # match from bleeding into neighbouring id characters (M4? vs. M400).
            pattern = re.compile(r"(?<![^\W_])" + body + r"(?![^\W_])", re.IGNORECASE)
        except re.error:
            return lambda _label: False
        return lambda label: bool(pattern.search(label))
    before = r"(?<![^\W_])" if query[0].isalnum() else ""  # [^\W_] = letter/digit, like JS [\p{L}\p{N}]
    after = r"(?!\d)" if query[-1].isdigit() else ""
    pattern = re.compile(before + re.escape(query) + after, re.IGNORECASE)
    return lambda label: bool(pattern.search(label))


def _is_text_query(query: str) -> bool:
    """True for a quoted full-label text query (comexio-plan-card-utils.js isTextQuery)."""
    return len(query) >= 2 and query.startswith('"') and query.endswith('"')


def _build_element_matcher(query: str):
    """Compile a function_plan_search query into an element predicate (label, search_id) -> bool.

    Same rules as comexio-plan-card-utils.js matchesElement: a query wrapped in double
    quotes searches the full element label (description text included); anything else
    matches only the element's own object id (element_search_id: "M416", "K54",
    "IOX3#AI5", …), so "M416" no longer also hits every Web-IO command or bridge label that
    merely mentions M416. Spaces around "#" are dropped in id mode ("IOX3 #*" == "IOX3#*").
    """
    if _is_text_query(query):
        inner = query[1:-1].strip()
        if not inner:
            return lambda _label, _search_id: False
        matches_label = _build_label_matcher(inner)
        return lambda label, _search_id: matches_label(label)
    matches_id = _build_label_matcher("#".join(part.strip() for part in query.split("#")))
    return lambda _label, search_id: bool(search_id) and matches_id(search_id)


async def _async_set_plan_selector(hass: HomeAssistant, coordinator: ComexioCoordinator, fub_id: int) -> bool:
    """Point the 'Plan' select entity at the given plan (True when it was set).

    Used by the search service on an unambiguous hit, so a follow-up action without
    fub_id (visualize/sort/…) targets the plan just found. Goes through the regular
    select_option service so the entity's own persistence logic runs. The option is looked
    up by its "(ID <n>)" suffix among the entity's current options — options are
    "<name> (ID <n>)" labels, optionally "⏸ "-prefixed (select.py _plan_option_label), so
    the bare plan name is never a valid option.
    """
    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"comexio_{coordinator.server_id}_logikplan_plan_selector"
    )
    state = hass.states.get(entity_id) if entity_id else None
    if state is None or state.state == STATE_UNAVAILABLE:
        _LOGGER.warning("Function Plan Search: plan selector %s is missing or unavailable", entity_id)
        return False
    suffix = f"(ID {fub_id})"
    option = next((opt for opt in state.attributes.get("options", []) if opt.endswith(suffix)), None)
    if option is None:
        _LOGGER.warning("Function Plan Search: plan selector has no option for fub_id %s", fub_id)
        return False
    try:
        await hass.services.async_call(
            "select", "select_option", {"entity_id": entity_id, "option": option}, blocking=True
        )
    except HomeAssistantError as err:
        _LOGGER.warning("Function Plan Search: could not set plan selector to '%s': %s", option, err)
        return False
    return True


def _resolve_set_value_marker_target(marker_id: str, value: float, data: dict) -> tuple[dict | None, str]:
    """Marker half of _resolve_set_value_target (kept separate to stay under the complexity budget)."""
    marker = next((mk for mk in data.get("markers", []) if str(mk.get("id")) == marker_id), None)
    if marker is None:
        return None, f"Unknown marker 'M{marker_id}' — not in the current Comexio configuration."
    if marker.get("kind") == MarkerKind.READ_ONLY:
        return None, f"Marker 'M{marker_id}' is read-only (title ends with [RO]) — writes are rejected."
    if marker.get("kind") == MarkerKind.TRIGGER and value != 1:
        return None, f"Trigger marker 'M{marker_id}' only accepts value 1 (press) — writes are rejected."
    if marker.get("type") == "digital" and value not in (0, 1):
        return None, f"Digital marker 'M{marker_id}' only accepts 0 or 1 (got {value})."
    # Sent again after a dropped connection (api.set_value) only for a plain marker, which takes the value as a state:
    # a trigger marker's plan input toggles on every edge, and a KNX bridge marker may carry a relative DPT3 move step.
    return {"target_type": "marker", "target_id": marker_id, "repeat": marker.get("kind") == MarkerKind.NORMAL}, ""


def _resolve_set_value_io_target(
    target: str, ext: str, ident: str, value: float, data: dict
) -> tuple[dict | None, str]:
    """IO half of _resolve_set_value_target (kept separate to stay under the complexity budget)."""
    for io in data.get("io", []):
        if io.get("ext_name", "").lower() != ext or io.get("identifier", "").lower() != ident:
            continue
        if io.get("is_input"):
            # Physical inputs (I/AI/…) are read-only for the Comexio API — a write
            # would silently do nothing, so reject it with a clear message instead.
            return None, f"IO '{target}' is an input (read-only) — the Comexio API cannot write inputs."
        if io.get("is_binary") and value not in (0, 1):
            return None, f"IO '{target}' is digital — only 0 or 1 accepted (got {value})."
        io_id = io.get("id")
        if io_id is None:
            return None, f"IO '{target}' has no id in the current configuration — cannot address it."
        return {
            "target_type": "io",
            "target_id": io_id,
            "ext": io.get("ext_name"),
            "identifier": io.get("identifier"),
            "repeat": True,  # an output takes the value as a state: sending it again sets the same state
        }, ""
    return None, f"Unknown IO '{target}' — not in the current Comexio configuration (or inactive)."


def _resolve_set_value_target(target: str, value: float, data: dict) -> tuple[dict | None, str]:
    """Map a set_value target token onto api.set_value kwargs.

    Accepts 'M<id>' (marker) or '<Extension>#<IO>' (case-insensitive). Only targets that
    exist in the current coordinator data are accepted — unknown ids never reach the
    Comexio API. Digital targets only accept 0/1 — value is checked against the target's
    known type so a stray '2' or '0.7' is rejected here, not silently forwarded. Returns
    (kwargs, "") on success or (None, error_message).
    """
    if m := _SET_VALUE_MARKER_RX.match(target):
        return _resolve_set_value_marker_target(m.group(1), value, data)
    if m := _SET_VALUE_IO_RX.match(target):
        return _resolve_set_value_io_target(target, m.group(1).lower(), m.group(2).lower(), value, data)
    return None, f"Invalid target '{target}' — expected 'M<id>' or '<Extension>#<IO>' (e.g. M107 or IOX2#Q3)."


def _preview_part(class_name: str, web_io_json: str) -> str:
    """One class of the preview notification, which every HA user can read: no command's own webhook id in it."""
    shown = redact_webhook_ids(web_io_json)
    note = (
        "\n_The webhook ids of the commands are hidden; each one is the secret of its command._"
        if shown != web_io_json
        else ""
    )
    return f"**{class_name}**\n```json\n{shown}\n```{note}"


async def _upload_webio_class(api: Any, server_id: str, class_name: str, web_io_json: str) -> str:
    """Clean-reinstall one Web-IO class for handle_generate_web_io; returns its result line.

    Split out of handle_generate_web_io to keep its cognitive complexity within SonarQube
    S3776's limit.
    """
    try:
        base_info = await api.get_webio_base_info(class_name)
    except RuntimeError as err:
        # A failed lookup must not fall through to upload_web_io below — that would create a
        # duplicate class next to one that may well still exist.
        _LOGGER.warning("Web-IO class lookup for '%s' failed, skipping upload: %s", class_name, err)
        return f"{class_name}: skipped — Web-IO class lookup failed: {err}"
    if base_info:
        base_id, deletable = base_info
        if not deletable:
            return f"{class_name}: skipped — in use by Comexio logic, use the Smart-Sync button instead"
        _LOGGER.info("Base class '%s' is deletable, performing clean reinstall.", class_name)
        if not await api.delete_webio_base(base_id):
            # Same duplicate-class risk as a failed lookup above.
            return f"{class_name}: skipped — deleting the old class failed"

    success, result_val = await api.upload_web_io(server_id, class_name, web_io_json)
    return f"{class_name}: Base-ID {result_val}" if success else f"{class_name}: Upload failed: {result_val}"


async def _upload_class_under_sync_lock(coordinator: Any, class_name: str, webio_class: str) -> str:
    """Build and upload one class while holding the sync lock; returns its result line.

    Like every sync step and every command the webhook migration rewrites, a class is replaced under the sync lock:
    the migration must not write to the commands of a class that is deleted meanwhile. The JSON is built after the
    wait (a sync that held the lock may have changed what it describes), and so is the target: the commands carry
    the protocol HA is reached with (#165), resolved after the wait and right before the build, not before it. An
    entry that unloaded meanwhile has no session to upload through. A failing build or upload costs this line only,
    the others are still reported; a failure before the old class is touched (target, build) says that nothing changed.
    """
    if coordinator.os_update_hint.installing:
        # The install holds the sync lock for many minutes: say why instead of hanging on it.
        return f"{class_name}: skipped — a Comexio OS update is being installed, try again after it"
    async with coordinator._sync_lock:
        if coordinator.first_poll_pending:
            return f"{class_name}: skipped — Comexio is still being read after the start, try again in a minute"
        if coordinator.unloading:
            return f"{class_name}: skipped — the integration is unloading"
        if coordinator._restore_lock.locked():
            # A restore refuses to start while the sync lock is held, so one that already runs has to be waited for:
            # the class is not replaced beside it (the sync button refuses the same way).
            _LOGGER.warning(
                "[%s] Web-IO class '%s' not uploaded: a function plan restore is running",
                coordinator.server_id,
                class_name,
            )
            return f"{class_name}: skipped — a function plan restore is running, try again after it"
        try:
            await coordinator.async_webhook_target()
            web_io_json = coordinator.api.generate_webio_json(
                coordinator.server_id,
                class_name,
                coordinator.webio_source_data(),
                webio_class=webio_class,
                ignored_marker_ids=coordinator.ignored_marker_ids,
                ignored_knx_ids=coordinator.ignored_knx_ids,
            )
        except Exception as err:
            _LOGGER.exception("[%s] Building the Web-IO class '%s' failed", coordinator.server_id, class_name)
            return (
                f"{class_name}: failed ({type(err).__name__}) before the upload, nothing changed on Comexio: "
                "see the log"
            )
        try:
            return await _upload_webio_class(coordinator.api, coordinator.server_id, class_name, web_io_json)
        except Exception as err:
            _LOGGER.exception("[%s] Uploading the Web-IO class '%s' failed", coordinator.server_id, class_name)
            # The old class may already be deleted: say so, the sync button recreates it.
            return f"{class_name}: failed ({type(err).__name__}), the class may be missing on Comexio: see the log"


async def handle_generate_web_io(hass: HomeAssistant, call: ServiceCall) -> None:
    """Service to preview or upload the Web-IO configuration."""
    entry_id = call.data.get("config_entry")

    if entry_id not in hass.data[DOMAIN]:
        _LOGGER.error(_INSTANCE_NOT_FOUND_LOG, entry_id)
        return

    coordinator = hass.data[DOMAIN][entry_id]
    api = coordinator.api
    server_id = coordinator.server_id
    do_upload = call.data.get("upload", False)

    try:
        conf = {**coordinator.config_entry.data, **coordinator.config_entry.options}
        webio_name = conf.get("webio_name", "HomeAssistant")

        # Only classes the user opted into — an opted-out category (e.g. KNX, default off) has
        # no HA entities, so uploading its (empty) Web-IO base would just leave an orphan class
        # on the Comexio server. The same for the Quickbus class while the server has no Quickbus IO.
        sync_classes = coordinator.required_webio_classes

        if not do_upload:
            # The commands carry the protocol HA is reached with (#165): resolve the target now, a poll may not have
            # run since the address changed (or since the start). An upload resolves it per class, under the lock.
            await coordinator.async_webhook_target()
            preview_parts = []
            for cls in sync_classes:
                class_name = webio_class_name(webio_name, cls)
                web_io_json = api.generate_webio_json(
                    server_id,
                    class_name,
                    coordinator.webio_source_data(),
                    webio_class=cls,
                    ignored_marker_ids=coordinator.ignored_marker_ids,
                    ignored_knx_ids=coordinator.ignored_knx_ids,
                )
                preview_parts.append(_preview_part(class_name, web_io_json))
            persistent_notification.async_create(
                hass, "\n\n".join(preview_parts), title=f"Comexio Preview ({server_id})"
            )
            return

        results: list[str] = []
        for cls in sync_classes:
            class_name = webio_class_name(webio_name, cls)
            results.append(await _upload_class_under_sync_lock(coordinator, class_name, cls))

        persistent_notification.async_create(
            hass, "\n".join(results) or "Nothing to do.", title=f"Comexio Sync ({server_id})"
        )

    except Exception as e:
        _LOGGER.exception("Error in Comexio service: %s", e)


async def _handle_function_plan_debug_session(hass: HomeAssistant, call: ServiceCall) -> None:
    """Switch the live plan preview's Stufe-2 connection-value poll cadence.

    Called by the plan card on debug-box open/close (no fub_id/entity targeting — it
    always addresses whichever plan is currently armed for live preview, same as
    set_value's single-instance resolution). Silent by design: this fires on every
    debug-box toggle, so a notification per call would flood the tray for no benefit —
    only ambiguous multi-instance setups get a message, via _async_get_service_context.
    """
    ctx = await _async_get_service_context(hass, call, _TITLE_DEBUG_SESSION_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return
    coordinator, _api, _fub_id = ctx
    active = service_flag(call, "open", False)
    _LOGGER.debug("Function Plan Debug Session: open=%s", active)
    coordinator.set_debug_session_active(active)


_PREVIEW_EXTEND_MIN_MINUTES = 1
_PREVIEW_EXTEND_MAX_MINUTES = 1440  # 24h — the longest window a user asked to watch for


def _whole_minutes(raw: Any) -> int | None:
    """The minutes of an `/extend` call as a whole number, or None when the value is not one.

    `int()` alone turns 1.9 into 1 and True into 1. A number is therefore taken only when it has no fraction and is
    not a bool; a string is read with `int()` as before, so "15" works and "1.9" does not.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            return None
    return None


async def _handle_function_plan_preview_extend(hass: HomeAssistant, call: ServiceCall) -> dict:
    """Extend the currently armed preview's Stufe-2 auto-stop window (debug box `/extend <n>`).

    In-memory only, for this arm alone — see coordinator.set_preview_auto_stop_extension.
    No fub_id/entity targeting, same single-instance resolution as function_plan_debug_session.
    """
    ctx = await _async_get_service_context(hass, call, _TITLE_PREVIEW_EXTEND_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return {"success": False, "error": _INSTANCE_NOT_RESOLVED_ERR}
    coordinator, _api, _fub_id = ctx

    # Untyped service input: anything that is not a whole number (a missing value included) is turned away below.
    raw_minutes: Any = call.data.get("minutes")
    minutes = _whole_minutes(raw_minutes)
    if minutes is None:
        error = f"Invalid minutes value '{raw_minutes}' — expected a whole number."
        _LOGGER.info("Function Plan Preview Extend: minutes='%s' error='%s'", raw_minutes, error)
        return {"success": False, "error": error}
    if not _PREVIEW_EXTEND_MIN_MINUTES <= minutes <= _PREVIEW_EXTEND_MAX_MINUTES:
        error = f"minutes must be between {_PREVIEW_EXTEND_MIN_MINUTES} and {_PREVIEW_EXTEND_MAX_MINUTES}."
        _LOGGER.info("Function Plan Preview Extend: minutes=%s error='%s'", minutes, error)
        return {"success": False, "error": error}

    extended = coordinator.set_preview_auto_stop_extension(minutes)
    _LOGGER.info("Function Plan Preview Extend: minutes=%s extended=%s", minutes, extended)
    if not extended:
        return {"success": False, "error": "No live plan preview is currently armed."}
    return {"success": True, "minutes": minutes}


# Response key of function_plan_preview_start (start and keepalive): the answering coordinator's
# preview_instance_id. The plan card compares it across keepalives — a changed id means the config
# entry was reloaded and nothing is armed any more, so the card re-sends its opening start.
_PREVIEW_INSTANCE_KEY = "instance"
# Keepalive answer key, only when true: see coordinator.start_preview_following.
_PREVIEW_REARM_KEY = "rearm"


def _preview_card_id(call: ServiceCall) -> str | None:
    """The calling plan card's own id (start, keepalive, stop) — None from an older card or a script."""
    return str(call.data.get("card_id") or "") or None


async def _handle_function_plan_preview_start(hass: HomeAssistant, call: ServiceCall) -> dict:
    """Arm the live plan preview when the plan card is opened — the counterpart of preview_stop.

    Opening the card renders the current selection (live plan, chosen backup snapshot or the
    orphaned-plans view, see plan_preview) and so arms the wire-value poll. Until preview_stop (at most
    for the auto-stop window while nothing is armed, see coordinator.preview_following),
    the 'Plan' and 'Backup' selects keep the preview on their selection (plan_preview.async_follow_selection),
    also while nothing is selected yet or a frozen orphaned-plan render leaves the poll off.
    No render while a preview is already armed (a second card, a reattach).
    With keepalive, the open card only renews that window (no render, no Comexio request), so its
    selection changes keep following however long it stays open.
    Every answer from a resolved instance carries the coordinator's preview_instance_id, also "not
    armed" (see _PREVIEW_INSTANCE_KEY): the card then retries on that instance only after a pause.
    """
    if call.data.get("keepalive"):
        return _preview_keepalive(hass, call)
    _LOGGER.info("Function Plan Preview Start: called (config_entry=%s)", call.data.get("config_entry"))
    started = time.monotonic()
    ctx = await _async_get_service_context(hass, call, _TITLE_PREVIEW_START_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return {"success": False, "error": _INSTANCE_NOT_RESOLVED_ERR}
    coordinator, _api, _fub_id = ctx

    instance = coordinator.preview_instance_id
    coordinator.start_preview_following(_preview_card_id(call))
    if coordinator.preview_armed:
        _LOGGER.debug(
            "Function Plan Preview Start: a plan preview is already armed (Duration: %.3fs)",
            time.monotonic() - started,
        )
        return {"success": True, "already_armed": True, _PREVIEW_INSTANCE_KEY: instance}
    if not preview_selection_available(coordinator):
        _LOGGER.debug("Function Plan Preview Start: no plan is selected (Duration: %.3fs)", time.monotonic() - started)
        return {"success": False, "error": "No plan is selected for the preview.", _PREVIEW_INSTANCE_KEY: instance}
    try:
        rendered = await async_render_opened_preview(coordinator)
    except PreviewStoppedError as err:
        _LOGGER.debug(
            "Function Plan Preview Start: the card closed while it rendered (Duration: %.1fs)",
            time.monotonic() - started,
        )
        return {"success": False, "error": str(err), _PREVIEW_INSTANCE_KEY: instance}
    except HomeAssistantError as err:
        _LOGGER.warning(
            "Function Plan Preview Start: preview not armed (Duration: %.1fs): %s", time.monotonic() - started, err
        )
        return {"success": False, "error": str(err), _PREVIEW_INSTANCE_KEY: instance}
    if not rendered:
        _LOGGER.debug(
            "Function Plan Preview Start: armed meanwhile by another start or a follow (Duration: %.3fs)",
            time.monotonic() - started,
        )
        return {"success": True, "already_armed": True, _PREVIEW_INSTANCE_KEY: instance}
    _LOGGER.info("Function Plan Preview Start: preview armed (Duration: %.1fs)", time.monotonic() - started)
    return {"success": True, "already_armed": False, _PREVIEW_INSTANCE_KEY: instance}


def _preview_keepalive(hass: HomeAssistant, call: ServiceCall) -> dict:
    """preview_start's keepalive: renew the open card's follow window — no render, no Comexio request.

    Repeats every 30 s per open card, so it logs at debug level and stays quiet (no
    notification) while no instance is loaded, e.g. with Comexio offline at startup.
    """
    started = time.monotonic()
    coordinator = _resolve_coordinator(hass, call, _TITLE_PREVIEW_START_ERR, quiet=True)
    if coordinator is None:
        return {"success": False, "error": _INSTANCE_NOT_RESOLVED_ERR}
    rearm = coordinator.start_preview_following(_preview_card_id(call))
    _LOGGER.debug(
        "Function Plan Preview Start: keepalive (config_entry=%s, rearm=%s, Duration: %.3fs)",
        call.data.get("config_entry"),
        rearm,
        time.monotonic() - started,
    )
    answer = {"success": True, "keepalive": True, _PREVIEW_INSTANCE_KEY: coordinator.preview_instance_id}
    if rearm:
        # Dropped as gone while another card's stop disarmed: the card re-sends its start.
        answer[_PREVIEW_REARM_KEY] = True
    return answer


async def _handle_function_plan_preview_stop(hass: HomeAssistant, call: ServiceCall) -> dict:
    """Immediately disarm the currently armed live plan preview (#75) — unless another plan card is open.

    Called by the plan card's disconnectedCallback when it leaves the DOM, so the Stufe-2
    poll stops right away instead of continuing until the auto-stop window elapses — see
    coordinator.stop_preview. With the card's card_id, a second card still open on the same
    instance keeps its live values (coordinator.end_preview_following). No fub_id/entity
    targeting, same single-instance resolution as function_plan_debug_session.
    """
    ctx = await _async_get_service_context(hass, call, _TITLE_PREVIEW_STOP_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return {"success": False, "error": _INSTANCE_NOT_RESOLVED_ERR}
    coordinator, _api, _fub_id = ctx

    if not coordinator.end_preview_following(_preview_card_id(call)):
        _LOGGER.debug("Function Plan Preview Stop: another plan card is still open, the preview keeps running")
        return {"success": True, "stopped": False}
    stopped = coordinator.stop_preview_for_closed_cards()
    if not stopped:
        # Expected/frequent: the card's disconnectedCallback grace timer fires after the preview
        # was already stopped some other way (auto-stop, a second card's disconnect) — not worth
        # an info-level log line on every such no-op.
        _LOGGER.debug("Function Plan Preview Stop: no live plan preview is currently armed")
        return {"success": False, "error": "No live plan preview is currently armed."}
    _LOGGER.info("Function Plan Preview Stop: stopped live plan preview")
    return {"success": True}


async def _search_plan_labels(
    coordinator: ComexioCoordinator,
    api: Any,
    fid: int,
    fub: dict,
    catalog: dict,
    markers_by_id: dict,
    webio_by_id: dict,
    ios_by_id: dict,
    source_maps: dict[str, dict],
    matches_element: Any,
    login_state: dict[str, bool | None],
) -> tuple[list[str] | None, str | None]:
    """Search one plan's element labels for function_plan_search (extracted to stay under
    the complexity budget — mutable login_state carries the lazy, at-most-once login
    across the caller's loop). Returns (hits, None) or (None, failure_description).

    source_maps: the KNX and 1-Wire maps as resolve_element_label's keyword arguments (knx_by_id, onewire_by_id).
    """
    # Prefer the bulk snapshot the backup cycle already loads in the background
    # (see coordinator._async_function_plan_backup_cycle) — a live reload of all plans
    # takes ~11s against the embedded Comexio server, which processes requests
    # serially regardless of client-side concurrency. Only plans missing from the
    # snapshot (e.g. right after startup) are fetched live.
    plan_data = coordinator.function_plan_plans.get(fid)
    if plan_data is None:
        if login_state["ok"] is None:
            login_state["ok"] = await api.login()
        plan_data = await api.function_plan_load_elements(fid) if login_state["ok"] else None
    if not plan_data:
        return None, f"{one_line(fub.get('Name', '?'))} (fub {fid})"
    hits: set[str] = set()
    for elem in plan_data.get("elements", {}).values():
        # Comments carry multi-line text — flatten like the text visualization does.
        label = " ".join(
            resolve_element_label(elem, catalog, markers_by_id, webio_by_id, ios_by_id, **source_maps).split()
        )
        if matches_element(label, element_search_id(elem, ios_by_id, source_maps["onewire_by_id"])):
            hits.add(label)
    return sorted(hits), None


def _build_search_notification_lines(
    query: str, results: list[dict], failed: list[str], plan_count: int, selector_set: bool, duration: float
) -> list[str]:
    """Build the function_plan_search notification body (extracted to stay under the
    complexity budget)."""
    max_shown = 15  # a broad wildcard can match hundreds of labels — keep the notification readable
    lines: list[str] = []
    for res in results:
        lines.append(f"**{one_line(res['plan_name'])}** (fub {res['fub_id']}) — {len(res['matches'])} match(es):")
        lines += [f"- {label}" for label in res["matches"][:max_shown]]
        if len(res["matches"]) > max_shown:
            lines.append(f"- … and {len(res['matches']) - max_shown} more (full list in the service response)")
    if not results:
        lines.append(f"No element matching '{query}' found in any of the {plan_count} plans.")
        if not _is_text_query(query):
            lines.append(
                "Plain queries match object IDs only (M…/K…/T…/C…/EXT#IO/1-Wire address) — "
                'wrap the query in double quotes ("…") to search the label text.'
            )
    if failed:
        lines.append(f"\n**{len(failed)} plan(s) could not be loaded:** {', '.join(failed)}")
    if selector_set:
        lines.append(f"\nSingle plan hit — the 'Plan' selector was set to **{one_line(results[0]['plan_name'])}**.")
    elif len(results) == 1:
        lines.append("\nSingle plan hit, but the 'Plan' selector could not be updated — pass fub_id explicitly.")
    lines.append(f"\nDuration: {duration:.1f}s")
    return lines


async def _handle_function_plan_search(hass: HomeAssistant, call: ServiceCall) -> dict | None:
    """Find which function plans contain elements matching a text/wildcard query.

    Searches EVERY element of EVERY live plan using the preview card's search syntax (see
    _build_element_matcher): a plain query matches object ids only (M/K/T/C/IO), a quoted
    one the resolved human-readable labels (markers, IOs, WebIOs, blocks, time modules,
    constants, comments) — the same labels the SVG preview shows. Answers "which plan is
    Mxx in?" without opening plans one by one.
    """
    query = str(call.data.get("query", "")).strip()
    if not query:
        persistent_notification.async_create(hass, "Empty 'query' — nothing to search for.", title=_TITLE_SEARCH_ERR)
        return None
    t_start = time.monotonic()
    # No upfront login: the cache-hit path below reads only in-memory/storage data.
    # Only the live fallback fetch needs the admin session — logged in lazily there.
    ctx = await _async_get_service_context(hass, call, _TITLE_SEARCH_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return None
    coordinator, api, _fub_id = ctx

    matches_element = _build_element_matcher(query)
    markers_by_id, webio_by_id, ios_by_id = coordinator.function_plan_label_maps()
    source_maps = coordinator.function_plan_source_label_maps()
    catalog = await coordinator.function_plan_catalog.async_get_catalog()

    plans = sorted(function_plans(api.fub_data), key=lambda kv: kv[0])
    results: list[dict] = []
    # A plan list entry the search cannot read is not searched: report it, never a complete search.
    failed: list[str] = [f"unreadable plan list entry '{one_line(key)}'" for key in unreadable_plan_keys(api.fub_data)]
    total_hits = 0
    login_state: dict[str, bool | None] = {"ok": None}  # lazy, at most one login attempt
    for fid, fub in plans:
        hits, failure = await _search_plan_labels(
            coordinator,
            api,
            fid,
            fub,
            catalog,
            markers_by_id,
            webio_by_id,
            ios_by_id,
            source_maps,
            matches_element,
            login_state,
        )
        if failure:
            failed.append(failure)
            continue
        if hits:
            total_hits += len(hits)
            results.append({"fub_id": fid, "plan_name": fub.get("Name", "?"), "matches": hits})

    duration = time.monotonic() - t_start
    # An unambiguous hit selects the plan right away (user wish): the next call
    # without fub_id (visualize/sort/…) then targets the plan just found.
    selector_set = len(results) == 1 and await _async_set_plan_selector(hass, coordinator, results[0]["fub_id"])
    _LOGGER.info(
        "Function Plan Search: query='%s' → %d match(es) in %d of %d plans, selector_set=%s (%.1fs)",
        query,
        total_hits,
        len(results),
        len(plans),
        selector_set,
        duration,
    )
    lines = _build_search_notification_lines(query, results, failed, len(plans), selector_set, duration)
    persistent_notification.async_create(
        hass,
        "\n".join(lines),
        title=f"Function Plan Search — '{query}': {total_hits} match(es) in {len(results)} plan(s)",
    )
    return {
        "query": query,
        "plan_count": len(results),
        "match_count": total_hits,
        "selector_set": selector_set,
        "results": results,
        "duration": round(duration, 1),
    }


async def _handle_set_value(hass: HomeAssistant, call: ServiceCall) -> dict | None:
    """Write a raw value to a Comexio marker or IO (ComexioAPI.set_value: Basic-Auth API, AO* over the admin session).

    Backend of the plan card's debug command input ('M107=1' / 'IOX2#Q3=0') — target
    tokens match the labels the preview shows. Success is reported via the service
    response (the card logs it); only failures post a persistent notification, so
    rapid-fire debug commands don't flood the notification tray.
    """
    ctx = await _async_get_service_context(hass, call, _TITLE_SET_VALUE_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return {"success": False, "error": _INSTANCE_NOT_RESOLVED_ERR}
    coordinator, api, _fub_id = ctx

    target = str(call.data.get("target", "")).strip()
    raw_value = str(call.data.get("value", "")).strip().replace(",", ".")
    try:
        value: float | int = float(raw_value)
        if not math.isfinite(value):
            raise ValueError(raw_value)
    except ValueError:
        error = f"Invalid value '{raw_value}' — expected a finite number."
        kwargs = None
    else:
        if isinstance(value, float) and value.is_integer():
            value = int(value)  # send '1', not '1.0', for digital targets
        kwargs, error = _resolve_set_value_target(target, value, coordinator.data or {})

    _LOGGER.info("Set Value: target='%s' value='%s'%s", target, raw_value, f" error='{error}'" if error else "")
    if kwargs is None:
        persistent_notification.async_create(hass, error, title=_TITLE_SET_VALUE_ERR)
        return {"success": False, "error": error}

    t_start = time.monotonic()
    # kwargs carries repeat (_resolve_set_value_marker_target / _io_target): False for a write that may not be a state.
    # A target that does not say is sent once: a repeated toggle would undo itself.
    kwargs.setdefault("repeat", False)
    success = await api.set_value(**kwargs, value=value)
    duration = time.monotonic() - t_start
    if not success:
        cause = f" {CERTIFICATE_CHANGED_MSG}" if api.last_write_met_another_certificate else ""
        if diagnosis := api.last_write_diagnosis:
            cause += f" {diagnosis}."
        persistent_notification.async_create(
            hass,
            f"Write failed: {target} = {value}.{cause}\nDuration: {duration:.1f}s",
            title=_TITLE_SET_VALUE_ERR,
        )
    return {"success": success, "target": target, "value": value, "duration": round(duration, 2)}
