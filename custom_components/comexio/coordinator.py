# Version: 0.8.2
import asyncio
from collections import Counter, deque
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Iterator,
    Mapping,
    Set as AbstractSet,
)
import contextlib
from contextvars import ContextVar
import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import functools
import html
from itertools import chain
import logging
import math
import pathlib
import re
import time
from typing import Any, Concatenate, NamedTuple
import uuid

from aiocomexio import (
    ComexioAuthenticationError,
    ComexioCertificateMismatchError,
    ComexioConnectionError,
    ComexioDataError,
    ComexioError,
    fetch_release_notes,
)
from aiocomexio.config import clean_value
from aiocomexio.function_plan import build_source_id_translation, plan_hash, render_plan_svg, snapshot_label_maps
from aiocomexio.onewire import OneWireStatus
from aiocomexio.webio import WEBIO_PROTOCOL_HTTPS, quickbus_command_name
import aiohttp
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_change, async_track_time_interval
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.json import json_loads

from .api import SYSTEM_INFO_CERTIFICATE_CHANGED, ComexioAPI, SystemInfoReading
from .certificate import async_clear_certificate_changed
from .certificate_auto_accept import async_certificate_changed
from .cleanup_scope import (
    CLEANUP_SCOPE_FULL,
    CLEANUP_SCOPE_KNX,
    SKIPPED_KNX_BRIDGE_MARKERS,
    TRIGGER_PLAN_DELETE,
    TRIGGER_PLAN_KEEP,
    TRIGGER_PLAN_REMOVE_PAIRS,
    count_placeholder,
    has_knx_artifacts,
    import_disabled_counts,
    plans_in_scope,
    scope_counts,
    scope_includes_knx,
    scope_trigger_ref_type,
    trigger_plan_action,
    trigger_sources_by_category,
    webio_classes_in_scope,
)
from .config_backup import ConfigBackup
from .const import (
    BUS_LOAD_FAIL_STREAK_THRESHOLD,
    BUS_LOAD_POLL_INTERVAL_SEC,
    BUS_LOAD_RISE_THRESHOLD_PCT,
    BUS_LOAD_RISE_WINDOW_SEC,
    BUS_LOAD_SMOOTHING_SAMPLES,
    BUS_LOAD_STARTUP_GRACE_SEC,
    CASCADE_COOLDOWN_SEC,
    CASCADE_POST_RESTART_SETTLE_SEC,
    CASCADE_POST_STOP_WAIT_SEC,
    CASCADE_RECOVERY_DROP_PCT,
    CERTIFICATE_CHANGED_MSG,
    CONF_API_PASSWORD,
    CONF_API_USERNAME,
    CONF_BUS_WATCHDOG_AUTO_REBOOT,
    CONF_BUS_WATCHDOG_ENABLED,
    CONF_CERTIFICATE_FINGERPRINT,
    CONF_COVER_KEYWORDS,
    CONF_ENABLE_NOTIFICATIONS,
    CONF_ENTITY_ID_MIGRATION_IGNORED,
    CONF_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS,
    CONF_FUNCTION_PLAN_FUB_ID,
    CONF_FUNCTION_PLAN_IO_EXTENSIONS,
    CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN,
    CONF_FUNCTION_PLAN_PLAN_MAP,
    CONF_FUNCTION_PLAN_PLAN_PREFIX,
    CONF_FUNCTION_PLAN_WATCHDOG_NOTIFY,
    CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS,
    CONF_HOST,
    CONF_IMPORT_DISABLED_IGNORED,
    CONF_INCLUDE_OFFLINE_EXTENSIONS,
    CONF_KNX_DPT_SUFFIX_IGNORED,
    CONF_KNX_PRERELEASE_CLEANUP_PENDING,
    CONF_PASSWORD,
    CONF_SERVER_ID,
    CONF_STATISTICS_CLEANUP_IGNORED,
    CONF_USERNAME,
    CONF_WEBHOOK_ADDRESS_MODE,
    CONF_WEBHOOK_URL,
    CONF_WEBIO_NAME,
    DEFAULT_BUS_WATCHDOG_AUTO_REBOOT,
    DEFAULT_BUS_WATCHDOG_ENABLED,
    DEFAULT_COVER_KEYWORDS,
    DEFAULT_ENABLE_NOTIFICATIONS,
    DEFAULT_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS,
    DEFAULT_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN,
    DEFAULT_FUNCTION_PLAN_PLAN_PREFIX,
    DEFAULT_WEBIO_NAME,
    DOMAIN,
    EMERGENCY_REBOOT_COOLDOWN_SEC,
    EMERGENCY_REBOOT_THRESHOLD_PCT,
    EMERGENCY_REBOOT_WINDOW_SEC,
    EVENT_PLAN_VALUE,
    FIRMWARE_CHECK_HOUR,
    FIRMWARE_CHECK_MINUTE,
    FIRST_POLL_RETRY_MAX_SEC,
    FIRST_POLL_RETRY_SEC,
    FULL_SETUP_ENTRIES,
    FUNCTION_PLAN_BACKUP_CYCLE_TIMEOUT_SEC,
    FUNCTION_PLAN_BULK_LOAD_FAIL_NOTIFY_THRESHOLD,
    FUNCTION_PLAN_CHECK_BULK_LOAD_MIN_MISSES,
    FUNCTION_PLAN_FUB_ID_AUTO,
    FUNCTION_PLAN_KNX_CLUSTER_SIZE,
    FUNCTION_PLAN_LAYOUT_COMMENT_Y,
    FUNCTION_PLAN_LAYOUT_Y_START,
    FUNCTION_PLAN_LAYOUT_Y_STEP,
    FUNCTION_PLAN_LIST_UNREAD_THRESHOLD,
    FUNCTION_PLAN_MANAGED_PLAN_COMMENT,
    FUNCTION_PLAN_OMITTED_NOTIFY_THRESHOLD,
    FUNCTION_PLAN_ORPHANED_VIEW_OPTION,
    FUNCTION_PLAN_REF_TYPE_WEBIO,
    FUNCTION_PLAN_RENAME_CHECK_ATTEMPTS,
    FUNCTION_PLAN_RESTORE_ERROR_DETAIL_MAX,
    FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD,
    FUNCTION_PLAN_RUN_STATE_POLL_INTERVAL_SEC,
    FUNCTION_PLAN_RUN_STATE_PREVIEW_DEBUG_INTERVAL_SEC,
    FUNCTION_PLAN_RUN_STATE_PREVIEW_INTERVAL_SEC,
    FUNCTION_PLAN_TRIGGER_PLAN_NAME,
    FUNCTION_PLAN_UNLOAD_POLL_SEC,
    FUNCTION_PLAN_UNLOAD_WAIT_SEC,
    FUNCTION_PLAN_VANISHED_RESTORE_WAIT_SEC,
    FUNCTION_PLAN_WATCHDOG_BOOT_GRACE_SEC,
    FUNCTION_PLAN_WATCHDOG_EXISTENCE_CHECK_MAX_SEC,
    FUNCTION_PLAN_WATCHDOG_HA_STOP_GRACE_SEC,
    ICON_ADD,
    ICON_DELETE,
    ICON_FIX,
    ICON_LINK,
    ICON_NETWORK,
    ICON_RENAME,
    ICON_WARNING,
    IGNORED_TYPE_IO_DATA_KEY,
    IO_PLAN_KIND_IO,
    IO_PLAN_KIND_QUICKBUS,
    IO_PLAN_KINDS,
    ISSUE_IMPORT_DISABLED,
    ISSUE_KNX_PRERELEASE_CLEANUP,
    ISSUE_WEBHOOK_COMMANDS_STUCK,
    ISSUE_WEBHOOK_RESTART,
    KNX_DPT_AUTOTAG_MAX_RETRIES,
    LOGIN_ERROR_CERTIFICATE,
    LOGIN_ERROR_CONNECTION,
    LOGIN_ERROR_REJECTED,
    LOGIN_REJECTED_MSG,
    MARKER_READ_ONLY_SUFFIX,
    ONEWIRE_DATA_KEY,
    ONEWIRE_PENDING_VALUES_MAX,
    ONEWIRE_SAVED_CONFIG_UNREADABLE_LOG_MSG,
    OS_UPDATE_CHECK_HOURS,
    OS_UPDATE_CHECK_LAST_WEEKDAY,
    OS_UPDATE_FIRST_CHECK_DELAY_SEC,
    OS_UPDATE_RETRY_DELAY_SEC,
    OS_UPDATE_RETRY_MAX,
    PLAN_FAILURE_AFTER_GONE_MEMBER,
    PLAN_FAILURE_NOT_RESOLVED,
    PLAN_FAILURE_OFF_CANVAS,
    PLAN_FAILURE_UNREADABLE_PLAN_LIST,
    PLAN_PREVIEW_SAVE_DELAY_SEC,
    PLAN_TRANSITION_STARTING,
    PREVIEW_CARD_ALIVE_SEC,
    QUICKBUS_IO_DATA_KEY,
    RANGE_CHECK_CHECKED,
    RANGE_CHECK_CORRECTION_FAILED,
    RANGE_CHECK_EXCLUDED,
    RANGE_CHECK_FAILED,
    RANGE_CHECK_FIXED,
    RANGE_CHECK_SKIPPED,
    SOURCE_CATEGORIES,
    SYNC_DURATION_FUNCTION_PLAN_ELEMENT,
    SYNC_DURATION_FUNCTION_PLAN_FINALIZE,
    SYSTEM_INFO_FAIL_STREAK_THRESHOLD,
    UNINSTALL_CLEANUP_PROGRESS_EVERY,
    UPTIME_POLL_INTERVAL_SEC,
    VALUES_REFRESH_BLOCKED_MSG,
    VALUES_REFRESH_FAILED_MSG,
    VALUES_REFRESH_UNREACHABLE_MSG,
    WATCHDOG_HISTORY_MAX_ENTRIES,
    WEBHOOK_ADDRESS_AUTO,
    WEBHOOK_EARLY_ONEWIRE_LOG_MSG,
    WEBHOOK_FORMER_IO_LOG_MSG,
    WEBHOOK_IGNORED_TYPE_IO_LOG_MSG,
    WEBHOOK_MIGRATION_BUDGET_SEC,
    WEBHOOK_MIGRATION_DONE,
    WEBHOOK_MIGRATION_FAILED,
    WEBHOOK_MIGRATION_HOUR,
    WEBHOOK_MIGRATION_MINUTE,
    WEBHOOK_MIGRATION_NEEDS_RESTART,
    WEBHOOK_MIGRATION_PENDING,
    WEBHOOK_MIGRATION_SAVE_EVERY,
    WEBHOOK_MIGRATION_SKIPPED,
    WEBHOOK_RESTORE_ATTEMPTS,
    WEBHOOK_STUCK_LISTED,
    WEBHOOK_UNKNOWN_IO_CAP_LOG_MSG,
    WEBHOOK_UNKNOWN_IO_KEY_MAX_LEN,
    WEBHOOK_UNKNOWN_IO_LOG_MSG,
    WEBHOOK_UNKNOWN_IO_WARNED_MAX,
    WEBHOOK_UNKNOWN_ONEWIRE_DROPPED_LOG_MSG,
    WEBHOOK_UNKNOWN_ONEWIRE_LOG_MSG,
    WEBHOOK_UNKNOWN_QUICKBUS_IO_LOG_MSG,
    WEBHOOK_VALUE_LOG_MSG,
    WEBHOOK_VERIFY_BUDGET_SEC,
    WEBIO_CLASS_IO,
    WEBIO_CLASS_KNX,
    WEBIO_CLASS_NAME_KNX_LOOPBACK,
    WEBIO_CLASS_QUICKBUS,
    WEBIO_CLASSES,
    WEBIO_COMMAND_DUPLICATES_KEY,
    WEBIO_DEVICE_NAME_KNX_LOOPBACK,
    WEBIO_RANGE_CHECK_HOUR,
    WEBIO_RANGE_CHECK_MINUTE,
    IoPlanKind,
    MarkerKind,
    SourceCategory,
    WebioClass,
    active_webio_classes,
    bus_load_signal,
    canvas_columns,
    category_by_fub_module_type,
    classify_audit_key,
    entity_id_migration_target,
    extension_device_name,
    format_ignored_ids,
    function_plan_id,
    function_plan_ids,
    function_plan_info,
    function_plans,
    fw_update_signal,
    ignored_id_in_ranges,
    ignored_io_types,
    import_disabled_issue_id,
    invalid_ignored_tokens,
    io_audit_key,
    io_command_name,
    io_plan_columns,
    io_plan_gap_item,
    io_plan_item_member,
    io_plan_kind_of,
    io_plan_label,
    io_plan_member_origins,
    io_plan_overflow,
    io_plan_shifted,
    io_push_signal,
    io_type,
    one_line,
    onewire_entity_name,
    parse_ignored_ids,
    parse_keyword_list,
    parse_watchdog_user_plan_pick,
    plan_watch_signal,
    quickbus_device_id,
    quickbus_device_label,
    repointed_watchdog_user_plan_picks,
    required_webio_classes,
    selected_quickbus_devices,
    snap_to_grid,
    source_audit_key,
    source_category,
    split_ignored_ids,
    system_info_signal,
    trigger_pair_categories,
    unreadable_plan_keys,
    watchdog_user_plan_pick,
    webhook_restart_notification_id,
    webio_class_label,
    webio_class_name,
    webio_quickbus_ios,
)
from .doorstation import DoorstationTracker
from .doorstation_function_plan_hint import DoorstationFunctionPlanHint
from .function_plan_backup import (
    FunctionPlanBackupManager,
    PlanBackupsNotMovedError,
    build_orphaned_backup_options,
    retention_cutoff,
    snapshot_paper_format,
)
from .function_plan_block_settings import expand_autohide_blocks, snapshot_block_settings
from .function_plan_catalog import FunctionPlanCatalogManager
from .ha_address import (
    HaAddressResolver,
    WebhookTarget,
    host_of,
    is_loopback_address,
    webio_device_hints,
)
from .issue_owner import async_create_entry_issue
from .orphaned_backups import async_audit_orphaned_backups
from .orphaned_statistics import (
    find_orphaned_statistic_ids,
    legacy_statistic_prefixes,
    stable_statistic_id_pattern,
)
from .os_update_hint import OsUpdateHint
from .os_update_install import async_adopt_running_os_update
from .plan_watchdog import (
    ACTION_RESTORE,
    ACTION_START,
    ManagedPlanWatchdog,
    parse_plan_action,
    unnamed_plan_label,
    vanished_plan_token,
)
from .reference_monitor import ReferenceCatalogMonitor
from .system_info import PART_SYSTEM_INFO, PART_UPTIME, SystemInfoState
from .unsupported_ios import IoTypeTableSnapshot, UnsupportedIoMonitor, io_has_entity
from .webhook_security import (
    WebhookSecurity,
    command_deviation,
    command_key,
    derive_webhook_id,
    protocol_deviation,
    protocol_unproven,
)

_LOGGER = logging.getLogger(__name__)

# Whether the poll running in this task read the config page (None: no fetch of its own yet, read as not scraped).
# _last_poll_scraped is shared: a poll that overlaps this one (a direct async_refresh() beside the scheduled one)
# runs in a task of its own and rewrites it during this poll's awaits, but not this task's value.
_POLL_SCRAPED: ContextVar[bool | None] = ContextVar("comexio_poll_scraped", default=None)


def _note_poll_scraped(coordinator: Any, scraped: bool) -> None:
    """Record whether a poll read the config page: shared for every reader, task-local for the poll itself."""
    coordinator._last_poll_scraped = scraped
    _POLL_SCRAPED.set(scraped)


_IMPORT_IOS_KEY = "import_ios"
_IMPORT_QUICKBUS_KEY = "import_quickbus"

# Errors that mean Comexio could not be reached at all (not: answered with an error or odd data).
UNREACHABLE_ERRORS = (ComexioConnectionError, aiohttp.ClientError, TimeoutError)
# Cause of a free storage and time server reading that is dropped because its config poll failed.
CONFIG_POLL_FAILED_CAUSE = "config poll failed"


class _PollMetAnotherCertificate(UpdateFailed):
    """A request of the poll met another certificate than the pinned one; nothing more went out to that server."""


# Matches the "(ID <n>)" suffix format.format_plan_label() appends to a plan select-option
# label, letting get_active_function_plan_fub_id() resolve the fub_id directly instead of
# matching by (non-unique) plan name.
_PLAN_LABEL_ID_SUFFIX_RE = re.compile(r"\(ID (\d+)\)\s*$")

# Managed cluster plans are always created as A3 — big enough for a full marker cluster or
# two/three extension columns, while still printable.
_MANAGED_PLAN_PAPER = "A3"
_ORIENT_LANDSCAPE = "landscape"
_ORIENT_PORTRAIT = "portrait"
_PAPER_NAME_BY_ID = {"2": "A3", "3": "A4", "4": "A5"}

# Marks a function_plan_plans[fub_id] entry seeded by _create_managed_plan (verified-empty at
# creation time) rather than loaded from a real function_plan_load_all_plans()/loadelements()
# response. _relevant_plans_loaded()-style "is this fub_id known at all" checks treat a seeded
# entry the same as real data (accurate, since it genuinely was empty at seed time) — but
# _load_function_plan_check_data() must NOT: its contract is "cache miss -> live fetch", and a
# seeded entry can already be stale by the time it's consulted (real wiring written afterward,
# e.g. by function_plan_add_source_pairs, never gets mirrored back into this cache). For the same
# reason _function_plan_snapshot_complete() counts a seeded entry as a missing plan.
_SEEDED_EMPTY_PLAN_MARKER = "_seeded_empty"
# Audit buckets and mismatch keys derived from the function plans (see _carry_over_plan_audit).
_PLAN_AUDIT_BUCKETS = (
    "function_plan_missing",
    "function_plan_dangling",
    "function_plan_trigger_missing",
    "function_plan_trigger_orphan",
    "knx_bridge_missing",
    "knx_bridge_loopback_missing",
)
_PLAN_AUDIT_KEY_PREFIXES = ("function_plan_", "knx_bridge_")

_UNINSTALL_CLEANUP_LOG = "[%s] Uninstall cleanup: %s"

# Debounce for live plan-preview refreshes: webhook bursts (e.g. a dimmer ramp) collapse
# into one re-render at most every ~0.5 s; single value pushes still show up promptly.
_PREVIEW_LIVE_REFRESH_DELAY = 0.5

# Stufe-2 connection-value poll (see async_generate_plan_preview / _async_poll_connection_values):
# background cadence while a live plan preview is armed but no debug session is open, and the
# faster cadence matching the plan card's debug box (comexio_plan_event fires promptly, so the
# wire colors should keep up while someone is actually watching the log).
_CONNECTION_POLL_INTERVAL_NORMAL = timedelta(seconds=2)
_CONNECTION_POLL_INTERVAL_FAST = timedelta(seconds=0.5)
_CONNECTION_POLL_MAX_FAILURES = 5

# Stufe-2 poll auto-stop: a live plan preview left open (e.g. a forgotten browser tab)
# would otherwise poll forever — disarm it after this many minutes by default. The plan
# card's debug box can extend this once per arm, in memory only (function_plan_preview_extend),
# for someone deliberately watching a phenomenon over a longer window.
_PREVIEW_AUTO_STOP_DEFAULT_MINUTES = 15

# Calendar-function (type 3) Freq -> sun.sun attribute providing HA's own next-occurrence
# time for that astro event (computed by HA's sun integration from the configured location,
# no need to reimplement astral math here). WEEKLY has no astro time and is intentionally
# absent.
_SUN_ATTR_BY_FREQ = {
    "SUN_RISE": "next_rising",
    "SUN_SET": "next_setting",
    "DAWN": "next_dawn",
    "DUSK": "next_dusk",
}


def _skip_when_connections_closed[C: ComexioCoordinator, **P](
    tick: Callable[Concatenate[C, P], Awaitable[None]],
) -> Callable[Concatenate[C, P], Coroutine[Any, Any, None]]:
    """A periodic read of Comexio that does nothing once the main session is gone (unload, HA stopping).

    Home Assistant's CLOSE event closes the connector of every session while the entry is still loaded and its
    timers still fire; aiohttp then refuses the request with RuntimeError("Session is closed"), which nobody
    catches and Home Assistant logs as "Task exception was never retrieved" (#289, open point eh). A tick that
    starts on a closed session, or whose request meets the close, ends quietly; any other RuntimeError is a bug
    and goes on.
    """

    @functools.wraps(tick)
    async def wrapper(self: C, *args: P.args, **kwargs: P.kwargs) -> None:
        if self.api.session_is_gone:
            return
        try:
            await tick(self, *args, **kwargs)
        except RuntimeError as err:
            if not self.api.met_the_closed_session(err):
                raise
            _LOGGER.debug("[%s] %s met the closed session: %s", self.server_id, tick.__name__, err)

    return wrapper


def _unknown_run_state(_fub_id: int) -> None:
    """A watchdog run-state reader for a check without a fresh read: every plan's state is unknown."""


def _build_sun_times(hass: HomeAssistant) -> dict[str, str]:
    """Pre-format sun.sun's next-occurrence attributes for the plan-preview tooltip.

    Formatting (not just parsing) happens here rather than in aiocomexio.function_plan.render, which is
    deliberately HA-free (see its module docstring) — the renderer only ever sees a plain
    {Freq: "DD.MM. HH:MM"} string dict.
    """
    sun_state = hass.states.get("sun.sun")
    if sun_state is None:
        return {}
    sun_times: dict[str, str] = {}
    for freq, attr in _SUN_ATTR_BY_FREQ.items():
        raw = sun_state.attributes.get(attr)
        parsed = dt_util.parse_datetime(raw) if raw else None
        if parsed is not None:
            sun_times[freq] = dt_util.as_local(parsed).strftime("%d.%m. %H:%M")
    return sun_times


# Title suffix of a preview rendered from a deleted plan's backup (German, like "[aktiv]").
_ORPHANED_PREVIEW_TITLE_SUFFIX = "[verwaist]"


# The root tag only: at the start, after an optional XML declaration (a comment or DOCTYPE before it
# is not expected from render_plan_svg and leaves the SVG unstamped instead of stamping a wrong tag).
_SVG_ROOT_TAG_RE = re.compile(r"\A\s*(?:<\?xml[^>]*\?>\s*)?<svg(?=[\s/>])")


def stamp_preview_identity(svg_content: str, source: str, captured_at: str | None) -> str:
    """The SVG with its render's source (and snapshot capture time) on the root element.

    comexio-plan-card.js trusts the identity the image entity reports only for an image naming the
    same render: the image URL always serves the newest render, which can land before the entity
    state announcing it. Returned unchanged when the root tag is not found.
    """
    attributes = f' data-comexio-source="{html.escape(source)}"'
    if captured_at:
        attributes += f' data-comexio-captured-at="{html.escape(captured_at)}"'
    return _SVG_ROOT_TAG_RE.sub(lambda match: match.group(0) + attributes, svg_content, count=1)


def plan_preview_store(hass: HomeAssistant, entry_id: str) -> Store:
    """The store of the last rendered plan preview (its SVG and what it shows), kept for a restart.

    In .storage, never in config/www: HA serves that folder under /local/ without authentication, and a
    preview names the user's markers, IOs and wiring with their live values. Only the image entity serves it,
    through HA's authenticated image proxy. Keyed by the entry id, like saved_config_store.
    """
    return Store(hass, 1, f"{DOMAIN}_plan_preview_{entry_id}")


def legacy_plan_preview_path(hass: HomeAssistant, server_id: str) -> pathlib.Path:
    """Where older releases wrote the preview: config/www, which anyone reaching HA could read under /local/."""
    return pathlib.Path(hass.config.path("www", f"comexio_{server_id}_plan_preview.svg"))


def _is_timestamp(value: Any) -> bool:
    """True for a string dt_util parses; a well-formed but impossible date (month 13) raises there instead of None."""
    if not isinstance(value, str):
        return False
    try:
        return dt_util.parse_datetime(value) is not None
    except ValueError:
        return False


def stored_plan_preview(stored: Any) -> tuple[str, dict[str, Any]] | None:
    """(svg, last_plan_preview) from the plan preview store's data; None when it holds no usable preview.

    generated_at must parse: it is the image's image_last_updated, the stamp the plan card fetches by.
    """
    if not isinstance(stored, dict):
        return None
    svg, preview = stored.get("svg"), stored.get("preview")
    if not isinstance(svg, str) or not isinstance(preview, dict) or not _is_timestamp(preview.get("generated_at")):
        return None
    return svg, preview


def _remove_legacy_preview_file(path: pathlib.Path) -> bool:
    """Blocking delete — always run via hass.async_add_executor_job. True when there was a file to remove."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


async def async_remove_legacy_plan_preview(hass: HomeAssistant, server_id: str) -> None:
    """Delete the preview older releases wrote to config/www; it is never read back, the store keeps it now.

    First at every setup (async_setup_entry), before any step that can fail: an entry whose setup keeps
    failing (Comexio unreachable) must not leave the public copy in place.
    """
    legacy_path = legacy_plan_preview_path(hass, server_id)
    try:
        removed = await hass.async_add_executor_job(_remove_legacy_preview_file, legacy_path)
    except OSError as err:
        _LOGGER.warning(
            "[%s] Could not delete the old plan preview %s, which HA serves without authentication under "
            "/local/ — please delete it by hand: %s",
            server_id,
            legacy_path,
            err,
        )
        return
    if removed:
        _LOGGER.info("[%s] Deleted the old plan preview %s (now kept in .storage)", server_id, legacy_path)


def _parse_snapshot_source(source: str) -> tuple[str, int]:
    """Split async_generate_plan_preview's 'snapshot:<kind>:<slot>' source back into its parts."""
    _prefix, kind, slot = source.split(":", 2)
    return kind, int(slot)


# The preview cache key of each element reference type _fire_plan_event gates on: "<kind>_ids" of its kind.
# KNX "11" is a blind guess at its $FubModules key; a 1-Wire element (12) refers to the sensor's config id.
_PLAN_EVENT_REF_KEYS = {"2": "marker_ids", "1": "io_ids", "11": "knx_ids", "12": "onewire_ids"}


def _plan_ref_ids(elements: dict[str, Any]) -> dict[str, set[str]]:
    """The ref_ids a plan's elements refer to, by preview cache key (marker_ids, io_ids, knx_ids, onewire_ids).

    Drives _fire_plan_event's gating of the comexio_plan_event bus events (the plan card's
    debug box) — only a value push belonging to the currently-displayed plan is published.
    """
    ref_ids: dict[str, set[str]] = {key: set() for key in _PLAN_EVENT_REF_KEYS.values()}
    for elem in elements.values():
        ref = elem.get("reference") or {}
        # Comexio encodes reference.type as int or string depending on the response shape —
        # normalize like every other ref.type check in this codebase (_function_plan_existing_refs
        # et al.); a bare int compare would silently drop string-typed refs.
        if key := _PLAN_EVENT_REF_KEYS.get(str(ref.get("type"))):
            ref_ids[key].add(str(ref.get("ref_id")))
    return ref_ids


def _plan_source_ref_counts(plan_data: dict[str, Any], source_type: str) -> Counter[str]:
    """How many elements of each ref_id the plan holds, for the `source_type` (marker "2" / IO "1" / KNX "11")."""
    counts: Counter[str] = Counter()
    for elem in (plan_data.get("elements") or {}).values():
        ref = elem.get("reference") or {}
        if str(ref.get("type")) == source_type:
            counts[str(ref.get("ref_id"))] += 1
    return counts


# The class suffixes of our Web-IO devices (" [m]", " [io]", ...), as `_is_own_web_device_name` compares them.
_OWN_WEB_DEVICE_SUFFIXES = tuple(webio_class_name("", cls).casefold() for cls in WEBIO_CLASSES)


def _is_own_web_device_name(name: str, webio_name: str) -> bool:
    """Whether a Web-IO device of that name is one this integration creates (`<webio_name> [M]`, ... or `<webio_name>`).

    Compared without surrounding blanks and case, and a class suffix counts under any base name: a device is
    taken for ours when in doubt, as that only keeps the old webhook id on, the safe side. An entry created anew
    under another `webio_name` therefore still sees the devices of the earlier one.
    """
    normalized = name.strip().casefold()
    return normalized == webio_name.strip().casefold() or normalized.endswith(_OWN_WEB_DEVICE_SUFFIXES)


def count_own_web_devices(raw_config: Mapping[str, Any], webio_name: str) -> int | None:
    """The number of this entry's Web-IO devices in $WebDevices, or None when it was not read (missing or undecodable).

    Only devices this integration creates count (`_is_own_web_device_name`): a device the user made for something
    else holds no command that pushes to a webhook id of ours. That is the `<webio_name> [M]` / `[IO]` / `[KNX]` /
    `[QB]` / `[1Wire]` class devices and the pre-split device named exactly `<webio_name>` (its commands may still
    point to the old id). The device that carries the KNX write-path loopback commands
    (`WEBIO_DEVICE_NAME_KNX_LOOPBACK`) writes to the Comexio API, not to Home Assistant, so it does not count.
    A device the user renamed in Comexio no longer shows as ours (the integration does not manage it either).

    An empty group arrives as `{}` (aiocomexio turns PHP's `[]` into an id mapping), so 0 is a read, empty list; None
    proves nothing about Web-IO devices and must never be taken for 0 — that goes for an entry without a readable
    `Name` as well (a partial scrape): the devices are then not known, so nothing is counted.
    """
    web_devices = raw_config.get("WebDevices")
    if not isinstance(web_devices, Mapping) or not isinstance(webio_name, str):
        return None
    names = [device.get("Name") if isinstance(device, Mapping) else None for device in web_devices.values()]
    own_names = [name for name in names if isinstance(name, str)]
    if len(own_names) != len(names):
        return None
    return sum(_is_own_web_device_name(name, webio_name) for name in own_names)


def _count_by_ref(by_ref: dict[int, list[int]]) -> int:
    """Total id count across all source categories of a per-ref_type trigger-audit map."""
    return sum(len(ids) for ids in by_ref.values())


def _format_by_ref(by_ref: dict[int, list[int]]) -> str:
    """Join a per-ref_type trigger-audit map to 'M<id>, K<id>, …' using each category's audit prefix."""
    return ", ".join(
        f"{category_by_fub_module_type(ref_type).audit_key_prefix}{mid}"
        for ref_type, ids in by_ref.items()
        for mid in ids
    )


def _io_label(io: Mapping[str, Any]) -> str:
    """An IO as the user knows it from Comexio: "<extension> <identifier>" (e.g. "BASE AI1").

    A Quickbus IO's identifier repeats on every device of its extension, so it names its device: "QB3 MT1 G1".
    Every part is set in Comexio, so each is put on one line (quickbus_device_label does so itself): it is only logged.
    """
    if quickbus := io.get("quickbus"):
        return f"{quickbus_device_label(quickbus_device_id(io), quickbus.get('name'))} {one_line(io['identifier'])}"
    return f"{one_line(io['ext_name'])} {one_line(io['identifier'])}"


def _io_labels(ios_by_id: Mapping[str, Mapping[str, Any]], io_ids: Iterable[str]) -> str:
    """Sorted, comma-separated labels of io_ids for a log line."""
    return ", ".join(sorted(_io_label(ios_by_id[io_id]) for io_id in io_ids))


def _io_live_requests(ios: Iterable[Mapping[str, Any]]) -> list[tuple[int, str]]:
    """(extension id, IO id) of every IO whose live value to ask for.

    Only IOs on online extensions: an offline extension cannot answer, its IOs keep their last
    known value. parse_config already leaves out extensions with a malformed id and IO ids that
    repeat, so every pair is one aiocomexio accepts.
    """
    return [(int(io["ext_id"]), io["id"]) for io in ios if not io.get("offline")]


def _live_io_number(raw: Any) -> float | None:
    """A live IO value as float (German decimal comma accepted), None unless it is a finite number.

    Not clean_value: that turns "" or an error text into 0.0, which would show as a real reading.
    """
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
        return None
    try:
        number = float(str(raw).strip().replace(",", "."))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _io_identity(io: Mapping[str, Any]) -> tuple[Any, ...]:
    """What makes an IO the same one across scrapes: its id alone does not, Comexio may hand it to another IO.

    Left out on purpose: the extension name (a renamed extension keeps its IOs' values) and its serial
    (empty while the extension is offline, whose IOs keep their last known value).
    """
    quickbus = io.get("quickbus") or {}
    return io.get("ext_id"), str(io.get("identifier", "")).upper(), quickbus.get("device_id"), io.get("type_id_raw")


def _apply_io_live_values(
    ios: Iterable[dict[str, Any]], live_values: Mapping[str, Any] | None, known_values: Mapping[str, Any]
) -> set[str]:
    """Set each IO's value from its live value, else its last known one (#175); return the ids that got either.

    The config page carries no live IO value: parse_config's value is a placeholder (0 on a live
    install), so an IO with no real value yet gets None ("unknown") — never the placeholder, a
    false 0 must not reach the recorder. known_values holds real values only (live answers and
    webhook pushes). live_values None means the whole fetch failed — every IO keeps its last
    known value. The returned ids hold a real value; every other IO is None.
    """
    real_ids: set[str] = set()
    for io in ios:
        io_id = io["id"]
        live = _live_io_number(live_values.get(io_id)) if live_values is not None else None
        if live is not None:
            io["value"] = live
        elif io_id in known_values:
            io["value"] = known_values[io_id]
        else:
            io["value"] = None
            continue
        real_ids.add(io_id)
    return real_ids


def _readable_plan_ids(raw_config: Mapping[str, Any]) -> set[int] | None:
    """Plan ids of a config page's plan list ($Fubs), None when it was not read or holds an unreadable entry.

    aiocomexio decodes each page variable on its own, so $FubModules alone does not prove $Fubs
    was read; an empty plan list still decodes to a dict. A list with an entry function_plans
    skips counts as unread too: the skipped entry may be a plan, which must not read as deleted.
    """
    if not isinstance(fubs := raw_config.get("Fubs"), dict):
        return None
    if bad_keys := unreadable_plan_keys(fubs):
        _LOGGER.debug("$Fubs entries %r are no readable plan — plan list counts as unread", bad_keys)
        return None
    return function_plan_ids(fubs)


def _source_max_ids(raw_config: dict[str, Any]) -> tuple[int, int]:
    """Highest marker id and highest KNX object id in a raw config (0 if there are none)."""
    marker_data = raw_config.get("FubModules", {}).get("2", {})
    max_id = max(int(m.get("Id", 0)) for m in marker_data.values()) if marker_data else 0
    # KNX groups are frequently small and gap-free (e.g. K1-K10), which is exactly the
    # shape Comexio serializes as a JSON array instead of an object (see
    # aiocomexio parse_config docstring) — handle both shapes, unlike marker_data
    # above, which has never been observed as an array in practice.
    knx_group = raw_config.get("FubModules", {}).get("11", {})
    knx_items = knx_group.values() if isinstance(knx_group, dict) else (knx_group or [])
    # Same per-item guard as aiocomexio parse_config, which parses this exact group:
    # a malformed entry (non-dict, or Id missing/None) must be skipped here too, or a
    # single bad KNX record raises out of this comprehension and fails the entire poll.
    knx_max_id = max(
        (int(k["Id"]) for k in knx_items if isinstance(k, dict) and k.get("Id") is not None),
        default=0,
    )
    return max_id, knx_max_id


def _leftovers_unknown(webio_class: WebioClass, trigger_sources: dict[int, Any] | None) -> bool:
    """Whether part of what a switched-off category left on the server is not known yet.

    trigger_sources None: the trigger plan's snapshot is not loaded (categories with trigger pairs).
    """
    return trigger_sources is None and SOURCE_CATEGORIES[webio_class].supports_trigger_pairs


def _imported_data(parsed_data: dict[str, Any], conf: dict[str, Any]) -> dict[str, Any]:
    """The parsed config narrowed to the categories the user imports (import_* options)."""
    import_markers = conf.get("import_markers", True)
    import_ios = conf.get(_IMPORT_IOS_KEY, True)
    import_knx = conf.get("import_knx", False)
    import_quickbus = conf.get(_IMPORT_QUICKBUS_KEY, True)
    onewire_cat = SOURCE_CATEGORIES[WebioClass.ONEWIRE]
    import_onewire = conf.get(onewire_cat.import_conf_key, onewire_cat.import_default)
    io_all = parsed_data.get("io_all", [])
    if not import_ios:
        # io_all labels plan elements: imported Quickbus IOs keep theirs without the physical IOs.
        io_all = [io for io in io_all if import_quickbus and io.get("quickbus")]
    # An IO of an ignored type is as good as not there: no entity, no command (the ones Comexio has are orphans
    # the sync removes), no wiring. io_all keeps it: the plan preview still names it in a plan of the user's own.
    excluded_types = ignored_io_types(conf)
    ios = parsed_data["io"] if import_ios else []
    return {
        "markers": parsed_data["markers"] if import_markers else [],
        "io": [io for io in ios if io_type(io) not in excluded_types],
        # Kept apart for the extension list: a module of left-out IOs only still has its device and firmware.
        IGNORED_TYPE_IO_DATA_KEY: [io for io in ios if io_type(io) in excluded_types],
        "io_all": io_all,
        "knx": parsed_data.get("knx", []) if import_knx else [],
        QUICKBUS_IO_DATA_KEY: parsed_data.get(QUICKBUS_IO_DATA_KEY, []) if import_quickbus else [],
        ONEWIRE_DATA_KEY: parsed_data.get(ONEWIRE_DATA_KEY, []) if import_onewire else [],
        "webio_commands": parsed_data.get("webio_commands", {}),
        WEBIO_COMMAND_DUPLICATES_KEY: parsed_data.get(WEBIO_COMMAND_DUPLICATES_KEY, []),
        "webio_names": parsed_data.get("webio_names", {}),
        "webio_devices": parsed_data.get("webio_devices", {}),
        "extensions": parsed_data.get("extensions", {}),
    }


# The parse_config keys _imported_data reads, as saved for a start while another certificate answers (#250): each
# list with the item keys the setup reads without a default — an item without them would fail its whole platform.
_SAVED_SOURCE_ITEM_KEYS = frozenset({"id", "type", "name", "ha_name"})
_SAVED_IO_ITEM_KEYS = frozenset({"id", "ext_name", "identifier", "name", "ha_name"})
_SAVED_CONFIG_ITEM_KEYS: dict[str, frozenset[str]] = {
    "markers": _SAVED_SOURCE_ITEM_KEYS,
    "io": _SAVED_IO_ITEM_KEYS,
    "io_all": _SAVED_IO_ITEM_KEYS,
    "knx": _SAVED_SOURCE_ITEM_KEYS,
    QUICKBUS_IO_DATA_KEY: _SAVED_IO_ITEM_KEYS | {"quickbus"},
    WEBIO_COMMAND_DUPLICATES_KEY: frozenset({"name"}),
    ONEWIRE_DATA_KEY: frozenset({"id", "address", "name", "type"}),
}
_SAVED_CONFIG_LIST_KEYS = tuple(_SAVED_CONFIG_ITEM_KEYS)
# Lists a store saved before they existed lacks: such a store still sets up, without these items.
_SAVED_CONFIG_OPTIONAL_LIST_KEYS = frozenset({ONEWIRE_DATA_KEY})
_SAVED_CONFIG_DICT_KEYS = ("webio_commands", "webio_names", "webio_devices", "extensions")
_SAVED_QUICKBUS_DEVICE_KEYS = frozenset({"device_id", "name"})


# Key of Comexio's firmware version in the saved config (see coordinator.known_firmware), and of the host it was
# read from: after a reconfigure to another Comexio it says nothing about that one.
SAVED_FIRMWARE_KEY = "comexio_version"
SAVED_FIRMWARE_HOST_KEY = "comexio_version_host"


# The parts of the imported data the entities and devices are built from.
_ENTITY_SOURCE_KEYS = (
    "markers",
    "io",
    IGNORED_TYPE_IO_DATA_KEY,
    "knx",
    QUICKBUS_IO_DATA_KEY,
    ONEWIRE_DATA_KEY,
    "extensions",
)


def _entity_sources(config: dict[str, Any], conf: dict[str, Any]) -> dict[str, Any]:
    """A saved config narrowed to what the entities are built from, in the shape a store gives back."""
    data = _imported_data(config, conf)
    return {key: json_loads(json_dumps(data[key])) for key in _ENTITY_SOURCE_KEYS}


def saved_config_store(hass: HomeAssistant, entry_id: str) -> Store:
    """The store of the config the last scraped poll saved for this entry (#250).

    Keyed by the entry id, not the server ID: HA makes it unique and keeps it free of path separators, so no two
    entries share the file and none lands outside .storage; an entry added again for the same server gets a new one
    and cannot set up from what the removed entry saved.
    """
    return Store(hass, 1, f"{DOMAIN}_saved_config_{entry_id}")


def saved_config(parsed_data: Mapping[str, Any]) -> dict[str, Any]:
    """parse_config's result as saved for a start while another certificate answers (#250), without live values.

    Unfiltered: the import_* options in force at that start decide what becomes an entity. A value is left out
    because it may be long outdated by then — an entity rather shows unknown until Comexio pushes a new one.
    """
    saved: dict[str, Any] = {
        key: [{**item, "value": None} if "value" in item else item for item in parsed_data.get(key, [])]
        for key in _SAVED_CONFIG_LIST_KEYS
    } | {key: parsed_data.get(key, {}) for key in _SAVED_CONFIG_DICT_KEYS}
    # A copy: the store writes it later, while polls and pushes keep changing the parsed data.
    return copy.deepcopy(saved)


def _is_saved_item(key: str, item: Any) -> bool:
    """Whether `item` of the saved list `key` carries what the setup reads from it."""
    if not isinstance(item, dict) or _SAVED_CONFIG_ITEM_KEYS[key] - item.keys():
        return False
    # A Quickbus IO (in io and io_all as well) is read for its device's id and name; only other IOs have none.
    if (quickbus := item.get("quickbus")) is None:
        return key != QUICKBUS_IO_DATA_KEY
    return isinstance(quickbus, dict) and quickbus.keys() >= _SAVED_QUICKBUS_DEVICE_KEYS


def is_saved_config(stored: Any) -> bool:
    """Whether `stored` has the layout saved_config writes (a damaged or foreign store file has not)."""
    return (
        isinstance(stored, dict)
        and all(
            isinstance(stored.get(key), list) and all(_is_saved_item(key, item) for item in stored[key])
            for key in _SAVED_CONFIG_LIST_KEYS
            if key in stored or key not in _SAVED_CONFIG_OPTIONAL_LIST_KEYS
        )
        and all(isinstance(stored.get(key), dict) for key in _SAVED_CONFIG_DICT_KEYS)
    )


def _ignore_list_prefix_chars(category: SourceCategory) -> str:
    """The letter prefixes an ID in the category's ignore-list may carry, e.g. "Mm"."""
    return category.audit_key_prefix + category.audit_key_prefix.lower()


# Plan element types of the wired sources the audit checks: the IOs' column plans and the id-range cluster plans.
_REF_TYPE_IO = SOURCE_CATEGORIES[WebioClass.IO].fub_module_type
_RANGE_CATEGORIES = tuple(cat for cat in SOURCE_CATEGORIES.values() if cat.range_clustered)
# Mismatch key of a command that is not wired in the function plan: this prefix + the audit key ("M220").
_PLAN_GAP_MISMATCH_PREFIX = "function_plan_missing_"
_RANGE_REF_TYPES = tuple(cat.fub_module_type for cat in _RANGE_CATEGORIES)
# One element type's (wired (ref_id, webIoId) pairs, ref_ids with any connection), see _audit_wired_pairs.
type WiredSources = tuple[set[tuple[str, str]] | None, set[str] | None]


def _range_category_of_key(key: str) -> SourceCategory | None:
    """The id-range category an audit key belongs to ("M5", "K12", "1W3"), None for an IO or Quickbus key."""
    return next((cat for cat in _RANGE_CATEGORIES if key.startswith(cat.audit_key_prefix)), None)


def _is_range_key(word: str, category: SourceCategory) -> bool:
    """Whether a command name's second word is an audit key of this id-range category: its prefix, then the id.

    Not "1Wire" of a 1-Wire command "HA 1Wire <address>": that name carries the address, not the config id, and
    read as a key it would put every 1-Wire command without a current sensor under one key.
    """
    prefix = category.audit_key_prefix
    return category.range_clustered and word.startswith(prefix) and word[len(prefix) :].isdecimal()


def _fallback_audit_key(full_name: str) -> str:
    """Best-effort audit key of a Web-IO command with no current HA counterpart, for grouping only.

    Registry-driven: any range_clustered category ("HA <prefix><ID> <Name>", e.g. Marker/KNX)
    is identified by its audit_key_prefix and id, so a further range_clustered category needs no new
    branch here; a 1-Wire command is named by its address and keeps its whole name. IOs via
    "HA IO <Ext> <Ident>" may misparse if <Ext> itself contains spaces; a
    stale name of a known IO is matched before, by _stale_io_command_keys.
    """
    parts = full_name.split(" ")
    if len(parts) < 3:
        return full_name
    if any(_is_range_key(parts[1], cat) for cat in SOURCE_CATEGORIES.values()):
        return parts[1]
    if parts[1] == "IO" and len(parts) >= 4:
        return io_audit_key(parts[2], parts[3])
    return full_name


def _io_gap_key(io: Mapping[str, Any]) -> str:
    """Audit key of an IO as the audit map keys it (a Quickbus IO by its id, any other by extension + identifier)."""
    if io.get("quickbus"):
        return source_audit_key(SOURCE_CATEGORIES[WebioClass.QUICKBUS], io["id"])
    return io_audit_key(io["ext_name"], io["identifier"])


def _closed_by_rewiring(key: str, fub_ids: Collection[int], wiring_gap_keys: Collection[str]) -> bool:
    """Whether the one unconnected element of a source with a wiring gap is left to the wiring, not cleaned up.

    A source with more than one unconnected element (in several plans or twice in one) has a duplicate: that is
    debris, whatever the gap.
    """
    return key in wiring_gap_keys and len(fub_ids) == 1


def _serves_sources(
    name: str, info: dict[str, Any], category: SourceCategory, match: tuple[set[str], set[str], set[str]]
) -> bool:
    """Whether a Web-IO command serves the sources, by name — see ComexioCoordinator._source_commands.

    match: (the sources' command names, names another source of the category carries, the sources' audit keys).
    """
    names, taken, keys = match
    if info.get("webioClass") != category.key or name in taken:
        return False
    return name in names or _fallback_audit_key(name) in keys


def _quickbus_command_ref(full_name: str) -> tuple[str, str] | None:
    """("QB<device id>", identifier) of a Quickbus command name "HA QB<device id> <device name> <identifier>".

    The device name in the middle may contain spaces and may have been renamed in Comexio; the
    device id and the identifier (G1, TL1, ...) at both ends still pin the IO.
    """
    parts = full_name.split(" ")
    if (
        len(parts) < 4
        or parts[0] != "HA"
        or not parts[1].startswith(SOURCE_CATEGORIES[WebioClass.QUICKBUS].audit_key_prefix)
    ):
        return None
    return parts[1], parts[-1]


def _stale_io_command_keys(full_name: str, io_name_to_key: Mapping[str, str]) -> list[str]:
    """Audit keys of the IOs an IO command "HA IO <ext> <identifier> <more>" may serve (an old description).

    Matched against the IOs' whole current command names, so an extension name with spaces still
    pins the IO where _fallback_audit_key's positional split would not. More than one key: the name
    fits two IOs (extensions "EXT1" and "EXT1 I1") and tells neither.
    """
    return [key for command, key in io_name_to_key.items() if full_name.startswith(f"{command} ")]


def _inexact_command_key(
    full_name: str, quickbus_ref_to_key: Mapping[tuple[str, str], str], io_name_to_key: Mapping[str, str]
) -> str | None:
    """Audit key of a command whose name is no current one (see _build_com_audit_map); None if it fits two IOs."""
    ref = _quickbus_command_ref(full_name)
    if ref and (key := quickbus_ref_to_key.get(ref)):
        return key
    stale_keys = _stale_io_command_keys(full_name, io_name_to_key)
    if len(stale_keys) > 1:
        return None
    return stale_keys[0] if stale_keys else _fallback_audit_key(full_name)


def _build_com_audit_map(
    com_commands: dict[str, Any],
    ha_map: dict[str, dict[str, Any]],
    duplicates: Iterable[Mapping[str, Any]] = (),
) -> dict[str, list[dict[str, Any]]]:
    """The Comexio side of the audit: Web-IO commands grouped by the audit key they serve.

    duplicates are the commands whose name an earlier one already has (webio_commands holds only
    the first): they join the same key after it, so the audit keeps the first and reports them
    as orphans instead of a sync deleting one layer of them per run (#251).

    Exact reverse lookup first: ha_map's "name" values are built from the same extension names
    that may contain spaces, so a positional full_name.split(" ") would misparse
    "HA IO <Ext With Space> <Ident>" (parts[2] wouldn't be the whole extension name). A name
    that extends exactly one known IO's command name (an old description appended) goes to that IO;
    one that extends two stays out of the audit, so neither a rename hands one IO's command and its
    wiring to the other nor a sync deletes it as an orphan. Only commands with no current HA
    counterpart (renamed/deleted markers or extensions) fall back to the positional heuristic,
    purely for grouping.
    """
    name_to_key = {info["name"]: key for key, info in ha_map.items()}
    # A renamed Quickbus device changes its command names but not the device id + identifier:
    # grouped under the IO's key, the audit reports a rename that keeps the command (and the
    # user's wiring of its webIoId) instead of an orphan to delete plus a new command.
    quickbus_ref_to_key = {ref: key for key, info in ha_map.items() if (ref := _quickbus_command_ref(info["name"]))}
    io_name_to_key = {info["name"]: key for key, info in ha_map.items() if classify_audit_key(key) is WebioClass.IO}
    com_map: dict[str, list[dict[str, Any]]] = {}
    named_commands = chain(com_commands.items(), ((dup["name"], dup) for dup in duplicates))
    for full_name, info in named_commands:
        key = name_to_key.get(full_name) or _inexact_command_key(full_name, quickbus_ref_to_key, io_name_to_key)
        if key is None:
            _LOGGER.debug("Web-IO audit: command '%s' fits several IOs, left as it is", one_line(full_name))
            continue
        com_map.setdefault(key, []).append(
            {
                "name": full_name,
                # Mapping Web-IO Command TypeId: 1 = Digital, 2 = Analog
                "type": "analog" if int(info.get("typeId", 1)) == 2 else "digital",
                "id": info.get("cmdId"),
                "webio_class": info.get("webioClass"),
                "webIoId": info.get("webIoId"),
            }
        )
    return com_map


def _split_disabled_commands(
    com_commands: dict[str, Any], active_classes: Iterable[WebioClass]
) -> tuple[dict[str, Any], dict[WebioClass, int]]:
    """(commands of imported classes, command count per class whose import is switched off).

    A switched-off category has no HA source, so its commands would all count as orphans —
    and deleting orphans would remove what the user may still want (see the import_disabled
    repair). A command without a known class stays in the audit, as before.
    """
    active = set(active_classes)
    kept: dict[str, Any] = {}
    disabled: dict[WebioClass, int] = {}
    for name, info in com_commands.items():
        cls = _command_class(info)
        if cls is None or cls in active:
            kept[name] = info
        else:
            disabled[cls] = disabled.get(cls, 0) + 1
    return kept, disabled


def _stored_commands(data: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """(name, info) of every stored Web-IO command: webio_commands, then the same-named duplicates."""
    yield from data.get("webio_commands", {}).items()
    for dup in data.get(WEBIO_COMMAND_DUPLICATES_KEY, []):
        yield dup["name"], dup


def _webhook_warn_key(kind: str, *parts: str) -> tuple[str, ...]:
    """An unknown IO's key in the warned set: the request-supplied parts cut to a bounded length.

    The hash of the full parts keeps two ids apart that share their cut prefix.
    """
    return (kind, *(part[:WEBHOOK_UNKNOWN_IO_KEY_MAX_LEN] for part in parts), str(hash(parts)))


def _source_shared(source_elem_id: str, webio_id: int, plan_data: dict) -> bool:
    """Whether a source element wired to webio_id's WebIO element feeds anything else too.

    Anything else: another command's WebIO element, plan logic, or wiring that cannot be read — see
    ComexioAPI._source_element_wiring. Unwiring webio_id then removes its WebIO element only.
    """
    webio, other = ComexioAPI._source_element_wiring(source_elem_id, plan_data)
    return other or any(fed_webio_id != webio_id for _elem_id, fed_webio_id in webio)


def _command_class(info: Mapping[str, Any]) -> WebioClass | None:
    """The Web-IO class of a parsed command, None if it names no known class."""
    name = info.get("webioClass")
    if not isinstance(name, str):
        return None
    try:
        return WebioClass(name)
    except ValueError:
        return None


def _audited_duplicates(
    duplicates: Iterable[Mapping[str, Any]], active_classes: Iterable[WebioClass]
) -> tuple[list[Mapping[str, Any]], dict[WebioClass, int]]:
    """(name duplicates the audit sees, count per switched-off class of the others): as _split_disabled_commands."""
    kept, disabled = _split_disabled_commands({str(pos): dup for pos, dup in enumerate(duplicates)}, active_classes)
    return list(kept.values()), disabled


def _flag_contested_renames(renames: Iterable[dict[str, Any]]) -> None:
    """Mark the renames of one sync that give up a name another of them takes, or take one another gives up.

    Two commands swapping names, or A to B together with B to C, are such an exchange: the ledger writes of one sync
    run one after the other, so the first rename would move or retire the state of a name before the other has read
    it (see WebhookSecurity.mark_written, contested). A name an orphan or a plain create wants is no exchange.
    """
    renames = list(renames)
    old_names = {item["previous_name"] for item in renames}
    new_names = {item["name"] for item in renames}
    for item in renames:
        item["rename_contested"] = item["name"] in old_names or item["previous_name"] in new_names


def _add_audit_orphan(orphans: list[dict[str, Any]], mismatches: set[str], com: dict[str, Any]) -> None:
    """Record a Web-IO command no HA source needs (a duplicate, or one whose source is gone)."""
    orphans.append(
        {
            "id": com["id"],
            "name": com["name"],
            "webio_class": com.get("webio_class"),
            "webIoId": com.get("webIoId"),
        }
    )
    mismatches.add(f"orphan_{com['id']}")


def _log_audit_items(icon: str, label: str, items: list[dict[str, Any]]) -> None:
    """One audit summary category: its count, then one line per item."""
    _LOGGER.info("%s %s (%d):", icon, label, len(items))
    for item in items:
        _LOGGER.info("   -> %s", one_line(item["name"]))


async def _device_ip_mismatch(
    resolver: HaAddressResolver, ha_address: str, com_ip: str | None, com_dev_id: str | None
) -> bool:
    """Whether a Web-IO device's recorded IP/port has drifted from this HA instance's current address.

    Never for a loopback ha_address (the resolver's last resort, already warned about): the sync
    would refuse to write it, so the repair could only offer a fix that cannot work.
    """
    if not com_dev_id or not com_ip or com_ip == ha_address or is_loopback_address(ha_address):
        return False
    try:
        ha_port = ha_address.rsplit(":", 1)[1]
        com_port = com_ip.rsplit(":", 1)[1]
    except IndexError:
        return True  # no port: unexpected format
    if ha_port != com_port:
        return True
    # Same port: the same host when the two share an address (IPv4 or IPv6); a host that does not
    # resolve (no valid hostname, no such name, no answer) only matches itself. The lookups are the
    # resolver's (shared, bounded), so a stored name without answer differs from ha_address only when
    # the resolver confirmed another address — then that one is the right one to write.
    ha_host, com_host = host_of(ha_address) or "", host_of(com_ip) or ""
    ha_ips, com_ips = await asyncio.gather(resolver.async_addresses(ha_host), resolver.async_addresses(com_host))
    if ha_ips and com_ips:
        return not ha_ips & com_ips
    return ha_host.lower() != com_host.lower()


BRIDGE_MARKERS_WAIT_FOR_TRIGGER_PLAN = "trigger plan still holds KNX pairs — bridge markers left for the re-run"


@dataclass
class _BridgeMarkerResult:
    """Outcome of the KNX cleanup's bridge marker phase (ids per outcome; error: phase not run)."""

    reset: list[int] = field(default_factory=list)  # unused: title blanked
    normalized: list[int] = field(default_factory=list)  # in use: kind suffixes stripped
    failed: list[int] = field(default_factory=list)
    error: str | None = None


def _marker_reset_progress(report: Callable[[str], None], step: str) -> Callable[[int, int], None]:
    """Progress callback for the bridge-marker reset: a status line every
    UNINSTALL_CLEANUP_PROGRESS_EVERY markers (and on the last), with an ETA from the rate so far."""
    t0 = time.monotonic()

    def _cb(done: int, total: int) -> None:
        if done != total and done % UNINSTALL_CLEANUP_PROGRESS_EVERY:
            return
        remaining = (time.monotonic() - t0) / done * (total - done)
        report(f"{step}: resetting KNX bridge markers {done}/{total} (about {int(remaining)} s left)")

    return _cb


EMPTY_PLAN_HASH = plan_hash({})


def plan_has_elements(plan_data: Mapping[str, Any] | None) -> bool:
    """Whether a loaded plan holds any element: empty plans all hash the same, so they prove no rename."""
    return bool(plan_data and plan_data.get("elements"))


async def webio_still_present(lookup: Callable[[str], Awaitable[Any]], name: str) -> str | None:
    """None once lookup(name) finds no Web-IO device/class of that name, else why a delete is unconfirmed."""
    try:
        found = await lookup(name)
    except RuntimeError as err:
        return f"could not be verified ({err})"
    return None if found is None else "still present after the delete request"


# Details of a plan-cleanup step that did not complete, as (plan name, detail) in the
# "failures" lists of unwire_webio_commands / delete_dangling_plan_elements.
PLAN_LOAD_FAILED = "could not be loaded, cleanup skipped"
PLAN_ENTRY_UNREADABLE = "plan list entry unreadable, cleanup skipped"
PLAN_DELETE_FAILED = "element deletion failed"
PLAN_CMD_NOT_FOUND = "Web-IO command not found, not deleted"
# A plan's WebIO element without a readable webIoId may stand for any command: none is deleted.
PLAN_WEBIO_ID_UNREADABLE = "holds an element without a readable reference or webIoId, no Web-IO command deleted"
# A Web-IO command of an ignored source without a readable webIoId, or an unwired one the last poll
# does not list: it cannot be checked against the plans.
COMMAND_NOT_CHECKED = "could not be checked against the plans, not deleted"
# A Web-IO command the delta sync would delete as an orphan, but a plan still holds a WebIO element of
# after the unwiring: a user's own plan, or a managed plan the unwiring could not clean up.
COMMAND_IN_PLAN = (
    "a function plan still holds its WebIO element, not deleted"
    " — if the next sync keeps it too, remove the element in that plan"
)
# Comexio's plan list could not be read: a plan holding a command may be missing from the cache.
PLAN_LIST_NAME = "plan list"
PLAN_LIST_NOT_READ = "could not be read, no Web-IO command deleted"


class SourceCommandCheck(NamedTuple):
    """Which Web-IO commands of cleaned-up sources go (see ComexioCoordinator.deletable_source_command_ids)."""

    deletable: list[Any]  # cmdIds no plan holds a WebIO element of
    plan_failures: list[tuple[str, str]]  # (name, detail) of each plan that could not be checked
    unchecked: list[str]  # names of commands that could not be checked, left in place
    in_use: list[str]  # names of commands a plan still holds a WebIO element of, left in place


def plan_cleanup_outcome(
    result: dict, fub_id: int
) -> tuple[tuple[str, int] | None, tuple[str, int] | None, tuple[str, str] | None]:
    """Classify one api._delete_plan_elements_and_restart result for the cleanup callers.

    Returns (stopped_plan, stop_failure, failure): the first two as (name, fub_id), the
    last as (name, PLAN_DELETE_FAILED) when the element deletion itself failed.
    """
    name = result.get("plan_name", "?")
    if result.get("stop_failed"):
        return None, (name, fub_id), None
    stopped_plan = None
    if result.get("plan_stopped") and result.get("fub_id") is not None:
        stopped_plan = (name, result["fub_id"])
    failure = (name, PLAN_DELETE_FAILED) if result.get("delete_failed") else None
    return stopped_plan, None, failure


def _append_cleanup_outcome(outcome: dict[str, Any], result: dict, fub_id: int) -> None:
    """Add one plan's delete-and-restart result to an aggregated cleanup outcome dict."""
    if result.get("deleted_elem_count", 0) > 0:
        outcome["deleted_elem_count"] += result["deleted_elem_count"]
        outcome["touched_fub_ids"].append(fub_id)
        if result.get("was_running") is False:
            outcome["inactive_fub_ids"].append(fub_id)
    stopped_plan, stop_failure, failure = plan_cleanup_outcome(result, fub_id)
    for key, value in (("stopped_plans", stopped_plan), ("stop_failures", stop_failure), ("failures", failure)):
        if value:
            outcome[key].append(value)


def _outdated_push_outcome(name: str, *, stopped: bool, current: bool) -> str:
    """What becomes of a push sent before the update whose ID's plan is watched (logged with the ignored action)."""
    if not stopped:
        return f"{one_line(name)} runs, so it is taken off the phone"
    if current:
        return f"it is replaced by one for {one_line(name)}"
    return f"{one_line(name)} was renamed since the last check, which pushes its alarm next"


def _previous_vanished_name(previous: set[tuple[int, str]], fub_id: int) -> str:
    """The name the last check gave a bare-ID pick's deleted plan; unnamed_plan_label unless just one."""
    names = {name for vanished_id, name in previous if vanished_id == fub_id}
    return next(iter(names)) if len(names) == 1 else unnamed_plan_label(fub_id)


def mark_full_setup(hass: HomeAssistant, entry_id: str) -> None:
    """Have the next setup of this entry run its full poll up front instead of in the background.

    For every reload of the integration's own: what it reloads for has to be in the entities when it is done. A
    reload without this mark is one by the user and sets up in two stages.
    """
    hass.data.setdefault(FULL_SETUP_ENTRIES, set()).add(entry_id)


class ComexioCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to manage data fetching and state updates with Type-Audit."""

    # HA types it ConfigEntry | None; this coordinator always gets its entry in __init__.
    config_entry: ConfigEntry

    # First stage of a start with Home Assistant: the data is the saved config plus the live values, and the
    # first scraped poll is still to come (see async_start_from_saved_states).
    first_poll_pending: bool = False

    # Plans the ignored-source audit of this poll loaded live, so the KNX audit reuses what the
    # marker audit fetched instead of a second bulk request. None outside that audit block; only
    # the read-only audit passes it on (memo=), a cleanup or unwire meanwhile loads live.
    _audit_plan_memo: dict[int, dict] | None = None

    def __init__(self, hass: HomeAssistant, api: ComexioAPI, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            update_interval=None,
            config_entry=entry,
        )
        self.api: ComexioAPI = api
        self.api.config_entry = entry
        self.api.on_certificate_mismatch = self._report_certificate_changed
        self.api.cached_value = self.cached_value
        self.server_id: str = entry.data[CONF_SERVER_ID]
        self.function_plan_catalog = FunctionPlanCatalogManager(hass, self.server_id)
        self.reference_monitor = ReferenceCatalogMonitor(
            hass, api, self.server_id, entry.entry_id, listed_plans=self.live_plan_list
        )
        self.unsupported_ios = UnsupportedIoMonitor(hass, api, self.server_id, entry.entry_id)
        self.doorstation_function_plan_hint = DoorstationFunctionPlanHint(hass, self.server_id, entry.entry_id)
        # Start (monotonic) of the poll whose result the hint holds: an older poll that ends later must not undo it.
        self._doorstation_function_plan_hint_poll_start = float("-inf")
        self.os_update_hint = OsUpdateHint(hass, self.server_id)
        self.config_backup = ConfigBackup(hass, entry.entry_id, self.server_id)
        self._os_update_check_running = False
        self._os_update_state_unknown = False  # the last check could not tell whether Comexio installs right now
        self._os_update_retries = 0
        self._os_update_retry: CALLBACK_TYPE | None = None
        self._os_update_cancelled = False  # the check was cancelled: no retry may be set any more
        self.function_plan_backup = FunctionPlanBackupManager(hass, self.server_id, self.function_plan_catalog)
        # Webhook target address of this HA instance; caches the slow homeassistant.<domain> search
        # so the audit on every poll and the sync button don't repeat it.
        conf = {**entry.data, **entry.options}
        self.ha_address = HaAddressResolver(
            hass, conf.get(CONF_WEBHOOK_ADDRESS_MODE, WEBHOOK_ADDRESS_AUTO), conf.get(CONF_WEBHOOK_URL)
        )
        self._function_plan_backup_lock: asyncio.Lock = asyncio.Lock()
        self.last_changed_plans: list[dict[str, Any]] = []
        # Backup cycles in a row whose bulk load failed (see _track_bulk_load_result).
        self._bulk_load_fail_streak = 0
        # A bulk load is running: a cycle timeout that cancels it counts as a failed load.
        self._bulk_load_pending = False
        # Working bulk loads in a row that left out each still-listed plan, and the plans the
        # notification names now, as rendered there ("" for none; see _track_omitted_plans).
        self._plan_omit_streaks: dict[int, int] = {}
        self._omitted_plans_reported = ""
        # Restores running now, and a counter bumped by each one: the auto backup holds back
        # while one runs or ran during its cycle (see pause_auto_backup).
        self._auto_backup_pauses = 0
        # Plan-editing service calls (sort, stop, activate, connect, marker delete) and bus-load
        # cascades running right now — a restore refuses to start meanwhile (see plan_edit); set
        # while none runs, so a reload can wait for the last one (see async_wait_for_plan_edits).
        self._plan_edits_running = 0
        self._plan_edits_done = asyncio.Event()
        self._plan_edits_done.set()
        # Set while async_reload_entry holds the restores off (restores_held_off): its unload must not wait again.
        self._restores_held_for_reload = False
        # Set once the entry unloads (async_wait_before_unload): no restore, plan edit or plan start begins
        # any more, as the API session closes under it. Reset by async_unload_entry if the unload fails.
        self.unloading = False
        # (fub_id, name) of the vanished plans whose Restore runs or waits now (async_restore_vanished_plan).
        self._vanished_restores: set[tuple[int, str]] = set()
        # One vanished-plan Restore at a time: each reads the outcome its own restore noted (_restored_as_new).
        self._vanished_restore_lock = asyncio.Lock()
        # (old fub_id, plan name) → new fub_id of each restore-as-new that built its plan (note_plan_restored_as_new).
        self._restored_as_new: dict[tuple[int, str], tuple[int, bool]] = {}
        # (old fub_id, plan name) of a vanished-plan Restore the restore action refused: the plan is back.
        self._vanished_plans_back: set[tuple[int, str]] = set()
        self._auto_backup_pause_generation = 0
        # Set once the watchdog logged that it waits for the first full plan list (see async_watch_managed_plans).
        self._plan_watch_deferred = False
        # (fub_id, vanished name, ID holder) the watchdog compared by content and found no rename: not loaded again.
        self._rename_checked: set[tuple[int, str, str]] = set()
        # (fub_id, old name, new name, what failed) of a rename follow-up: its traceback is logged once.
        self._rename_follow_failed: set[tuple[int, str, str, str]] = set()
        # (fub_id, vanished name, ID holder) whose rename comparison failed: warned once, then logged at debug.
        self._rename_compare_warned: set[tuple[int, str, str]] = set()
        # (fub_id, vanished name, ID holder) whose rename check raised unexpectedly: its traceback is logged once.
        self._rename_check_error_logged: set[tuple[int, str, str]] = set()
        # (fub_id, old name) of a followed rename whose backups did not move yet -> the name its pick took. The
        # backup cycle moves them on (_rename_sources). In memory only: after a restart only content unchanged
        # since the rename finds them again, else they stay listed as orphaned backups.
        self._rename_move_pending: dict[tuple[int, str], str] = {}
        # One watchdog check at a time: an older one resuming after a newer one would sync stale vanished plans.
        self._plan_watch_check_lock = asyncio.Lock()
        # Set while the watchdog cannot load the backups: their load error is logged once per outage.
        self._plan_watch_backups_unloadable = False
        # fub_id → (plan_scrape_generation, time.monotonic()) when a watched plan first read as stopped:
        # judged only once a plan list read after that tells a stopped plan from a deleted one.
        self._plan_stop_unverified: dict[int, tuple[int, float]] = {}
        # Bulk snapshot of every live plan's elements/connections, refreshed each backup
        # cycle — lets function_plan_search answer instantly instead of a fresh ~11s
        # live fetch per plan (Comexio serializes requests server-side regardless of
        # client-side concurrency, so per-call fetching doesn't parallelize away).
        self.function_plan_plans: dict[int, dict] = {}
        # Set once a bulk load filled the snapshot above; before that it holds only the plans HA
        # created or looked up one by one (see _function_plan_snapshot_complete).
        self._function_plan_snapshot_from_bulk = False
        # Set when the audit's wiring check was skipped because the bulk snapshot above
        # wasn't loaded yet — re-run once the backup cycle has loaded it (see _audit_wired_pairs
        # / _async_function_plan_backup_cycle).
        self._lp_missing_recheck_pending: bool = False
        # fub_ids present in function_plan_plans as of the last backup cycle — lets the cycle
        # tell "a relevant plan just landed" apart from "nothing changed, but a plan the bulk
        # endpoint never delivers is still missing" (e.g. a persistently malformed entry skipped
        # by function_plan_load_all_plans). Without this, a recheck that can never succeed would
        # retrigger async_request_refresh() on every single backup cycle forever. None until the
        # first loaded snapshot, so a first one confirmed empty still counts as a change.
        self._last_bulk_snapshot_fub_ids: frozenset[int] | None = None
        # Marker IDs (type-2 element ref_ids) referenced in a plan as of the last parse_config
        # call — an unnamed marker still needs a real entity/value if it's wired somewhere (see
        # aiocomexio parse_config). Tracked here so a change triggers an immediate extra refresh
        # instead of waiting for the next scheduled poll (which could be hours away with a long
        # scan_interval).
        self._last_referenced_marker_ids: set[str] = set()
        # False while those came from the stored backup fallback instead of a loaded plan snapshot.
        self._last_referenced_markers_from_snapshot = False
        self.marker_states: dict[str, Any] = {}
        self.io_states: dict[str, Any] = {}
        # IO ids whose io_states value is a real reading — a live answer or a webhook push — and not
        # parse_config's placeholder (#175): only those count as "last known" when a live answer is
        # missing; an IO without one shows "unknown" (None), never parse_config's placeholder.
        self._io_real_value_ids: set[str] = set()
        # The ids that got a real value in this poll's _async_apply_io_live_states, committed by
        # _merge_polled_states once their value lands in io_states.
        self._polled_io_real_ids: set[str] = set()
        # Requested IOs without a usable live answer, and whether the last IO live fetch failed as a
        # whole, as of the last poll — logged on change only.
        self._unanswered_io_ids: set[str] = set()
        self._io_live_fetch_failing = False
        # _io_identity per IO id as of its last poll: an id that names another IO since loses its value.
        self._io_identities: dict[str, tuple[Any, ...]] = {}
        self.knx_states: dict[str, Any] = {}
        # O(1) lookup index for webhook updates: (ext_name_lower, identifier_lower) -> io dict
        self._io_index: dict[tuple[str, str], dict[str, Any]] = {}
        # Quickbus IOs repeat their identifier per device, so the webhook addresses them by IO Id
        self._quickbus_index: dict[str, dict[str, Any]] = {}
        # Pushed 1-Wire readings by sensor address: the config poll parses the sensors without a value. None: a
        # configured sensor's push made its reading unknown (_set_onewire_value).
        self._onewire_values: dict[str, float | None] = {}
        # 1-Wire read status by address, fetched with the config poll (never a value source); None while unknown.
        self.onewire_status: dict[str, OneWireStatus] | None = None
        self._onewire_status_warned = False
        # The Doorstations of the IO home page and the cameras offered for them (see doorstation.py).
        self.doorstations = DoorstationTracker()
        self._doorstations_warned = False
        self.audit_ignored: bool = False
        self.last_audit_failed: bool = False
        self.last_summary_hash: str | None = None
        self._last_logged_mismatches: frozenset[str] = frozenset()
        self.in_sync: bool = False
        # Whether the most recent _async_update_data run actually scraped the server: a poll
        # skipped for in_sync, or one whose get_raw_config came back empty ({} on a non-200),
        # still "succeeds" with old or empty data. Destructive callers check this instead of
        # last_update_success alone.
        self._last_poll_scraped: bool = False
        # Ids of the titled KNX bridge markers in the last scraped config — taken from the
        # unfiltered parse, since data["markers"] is empty when marker import is off.
        self._knx_bridge_marker_ids: set[int] = set()
        self.sync_error: bool = False
        # Web-IO writes the last sync reported as failed — non-empty means it finished only partially.
        self.sync_failed_writes: list[str] = []
        self.sync_progress_text: str = "Idle"
        self.sync_progress_pct: int | None = None
        self.sync_current_step: str | None = None
        self.last_audit_results: dict[str, Any] = {}
        # The last plan-derived audit findings of a readable plan list (buckets None: none yet), kept
        # while the plan list is unreadable. Own attributes: a reload or a missing class empties
        # last_audit_results.
        self._plan_audit_buckets: dict[str, Any] | None = None
        self._plan_audit_mismatches: set[str] = set()
        # (webio_class value, source id) tuples — markers and KNX objects share a numeric id
        # namespace, so the category tag keeps the cleanup button routing them apart.
        self._cleanup_entity_ids: list[tuple[str, int]] = []
        self._cleanup_function_plan_count: int = 0
        # Per category: ignored source id -> plans the last audit found it wired to a WebIO in. A plan
        # a later poll cannot load keeps these links (see _audit_ignored_sources).
        self._ignored_plan_links: dict[WebioClass, dict[int, set[int]]] = {}
        # fub_ids a _verify_new_plan_is_empty() check rejected as contaminated/unverifiable
        # AND couldn't fully un-register (delete_fup failed). A plain cache pop isn't durable
        # here — the very next parse_config() (every poll, and the reload every sync ends
        # with) repopulates fub_data wholesale from Comexio's still-live $Fubs listing, which
        # would let _resolve_single_cluster_plan's by-name scan silently re-adopt the same
        # poisoned plan. Session-local only (cleared on HA restart, same as every other
        # in-memory coordinator field) — a human still needs to clean it up in Comexio Studio.
        self._distrusted_fub_ids: set[int] = set()
        self.cancel_sync: bool = False
        self.entity_id_mismatches: list[dict[str, str]] = []
        # entity_ids whose migration target is taken: logged once, not on every poll.
        self._entity_id_target_taken_logged: set[str] = set()
        self.orphaned_statistics: list[str] = []
        # None until async_setup_entry has computed it (after the first refresh) — orphan detection
        # is skipped until then, so offline-extension statistics are never flagged unprotected.
        self.offline_entity_statistic_ids: set[str] | None = None
        self.offline_extensions: set[str] | None = None
        self._extension_offline_issue_active: bool = False
        # Per-category item counts from the last successful poll, unfiltered by import_*
        # opt-in (unlike final_data) but still subject to parse_config()'s own filtering
        # (e.g. unnamed markers, offline IOs) — {} before the first poll. Lets options_flow
        # show/hide an opt-in toggle (e.g. import_knx) based on whether the Comexio server
        # currently has that category's objects at all, without options_flow itself needing
        # to know about parse_config().
        self.available_source_counts: dict[WebioClass, int] = {}
        self.cover_keywords: list[str] = []
        # R4: Lock to prevent concurrent sync runs
        self._sync_lock: asyncio.Lock = asyncio.Lock()
        # Lock to prevent two function_plan_restore calls racing on the same (or a different)
        # plan — a second restore reading live state mid-first-restore would act on a
        # half-applied snapshot. No per-plan granularity: only one restore anywhere, anytime.
        self._restore_lock: asyncio.Lock = asyncio.Lock()
        # R2: Suppress update_listener reload when an internal write (sync, ignored-marker
        # cleanup, plan_map persist, ...) triggers a reload of its own. Stores the exact
        # options snapshot just written rather than a bare bool, so a listener run only skips
        # if entry.options still matches what this coordinator wrote — an unrelated write
        # (e.g. a concurrent user options-flow save) landing in between is detected and
        # reloads anyway instead of being silently swallowed. See
        # request_options_update_without_reload().
        self._skip_next_listener_reload_options: dict[str, Any] | None = None
        # Per-id consecutive-failure count for _auto_suffix_unambiguous_knx's rename attempts.
        # A transient error (momentary HTTP hiccup) gets a few retries across the next few
        # polls; only once an id reaches KNX_DPT_AUTOTAG_MAX_RETRIES is it treated as
        # permanently stuck (stale admin session, name collision, ...) and skipped for the
        # rest of this coordinator's lifetime — reset by an integration reload/restart, which
        # is also how the user is expected to recover after fixing the underlying cause.
        self._knx_dpt_autotag_fail_counts: dict[int, int] = {}
        # Debounce handle for _schedule_knx_dpt_reload (Any: same async_call_later() cancel
        # callable type as _preview_refresh_cancel below) — at most one pending reload timer
        # no matter how many KNX objects get auto-tagged within the same poll or across
        # consecutive polls before the first timer fires.
        self._knx_dpt_reload_cancel: Any = None
        # R1: Track which markers/IOs/KNX objects received a webhook update during the last
        # API fetch — see the R1 merge in _async_update_data. KNX gained a real per-object
        # live-value query (get_live_states) 2026-09-20; before that it had no authoritative
        # freshly-parsed value to race against, so this set is a recent addition for KNX.
        self._webhook_updated_markers: set[str] = set()
        self._webhook_updated_io_ids: set[str] = set()
        self._webhook_updated_knx_ids: set[str] = set()
        # Webhook pushes per IO id: a write compares the count before and after, so it never replaces a push that
        # arrived while it was in flight, even one carrying the value cached before the write (#259).
        self._io_push_counts: dict[str, int] = {}
        # Unknown IOs a webhook push was already warned about: a stale command pushes on every value
        # change, so only its first push warns (#251). Cleared with the coordinator on every reload.
        self._warned_unknown_webhook_ios: set[tuple[str, ...]] = set()
        self._warned_unknown_webhook_cap = False
        self.last_plan_preview: dict[str, Any] | None = None
        # The last rendered preview SVG, served by the image entity (image.py). Kept with last_plan_preview in
        # _plan_preview_store for a restart (async_load_plan_preview), so both always name the same render.
        self.last_plan_preview_svg: str | None = None
        self._plan_preview_store: Store = plan_preview_store(hass, entry.entry_id)
        self._plan_preview_rendered = False  # since this coordinator started: its shutdown saves once more
        self._plan_preview_store_closed = False
        # Live-value preview refresh (Stufe 1): plan structure of the last LIVE preview is
        # cached so webhook pushes can re-render it with fresh values without re-fetching
        # the plan from Comexio; a shown snapshot clears the cache (it must not be
        # overwritten by live refreshes). Structural plan edits need a new button press.
        # INVARIANT: only ever reassigned wholesale (to a fresh dict literal or None), never
        # mutated in place. _async_poll_connection_values' stale-request guard compares object
        # identity (self._preview_plan_cache is not cache) to notice a mid-await arm/disarm/
        # switch; an in-place self._preview_plan_cache[...] = ... would keep the identity and
        # silently defeat that guard. Re-arming the same plan still allocates a new dict.
        self._preview_plan_cache: dict[str, Any] | None = None
        # Bumped every time the cache above is cleared (explicit stop, auto-stop, poll-failure
        # disarm, or coordinator shutdown) OR re-armed for a different render
        # (_update_live_preview_cache / _update_snapshot_preview_cache). async_generate_plan_preview
        # captures this at entry and skips its cache-committing tail if it changed while the render
        # was awaiting I/O — otherwise a stale render finishing after stop_preview() would resurrect
        # a preview that was already told to stop, or a slow render could clobber a newer,
        # concurrently-armed one for a different plan (#77).
        self._preview_cache_generation: int = 0
        # 'Plan'/'Backup' selection follows (plan_preview.async_follow_selection) render one at a
        # time, and a follow superseded by a newer selection while it waited is skipped: one
        # background task per selection would otherwise let an older, slower render publish last.
        # The armed preview's re-renders (webhook, connection-value poll) take it too.
        self.preview_follow_lock = asyncio.Lock()
        self.preview_follow_generation: int = 0
        # time.monotonic() until which an opened plan card follows the selection without an armed preview
        # (see preview_following); 0.0 while no card is open.
        self._preview_following_until: float = 0.0
        # Open plan cards by card_id -> time.monotonic() of their last start/keepalive. One card's
        # preview_stop disarms only once no other card is alive (see end_preview_following).
        self._preview_cards: dict[str, float] = {}
        # Cards dropped as gone (keepalive away too long) -> time.monotonic() of the drop: one that turns
        # out alive (a frozen background tab) is told to re-send its start (start_preview_following).
        self._preview_cards_dropped: dict[str, float] = {}
        # _preview_cache_generation right after the last card's stop disarmed the preview; any arm or
        # other disarm since (auto-stop, poll breaker) bumps the generation, and no dropped card re-arms.
        self._preview_cards_disarm_generation: int | None = None
        # While another card held the preview past a stop: disarms once the last of them goes silent.
        self._preview_card_sweep_cancel: Any = None
        # Counts the times the preview's following ended (last card closed, auto-stop): a start whose
        # render overlapped one must not report an armed preview (see plan_preview.async_render_opened_preview).
        self.preview_stop_generation: int = 0
        self._preview_refresh_cancel: Any = None
        # Stufe 2: last fetched {connection_id: value} for the armed live plan (see
        # _async_poll_connection_values) and the timer driving that poll. Cleared/stopped
        # whenever the live cache above is cleared or points at a different plan.
        self._connection_values: dict[str, Any] = {}
        self._connection_poll_cancel: Any = None
        self._connection_poll_fast_requested: bool = False
        # Consecutive fetch failures for the poll above (e.g. transient ServerDisconnectedError).
        # Disarms the preview after _CONNECTION_POLL_MAX_FAILURES instead of retrying forever at
        # full cadence with no backoff — a past incident hammered Comexio's serialized endpoint
        # hard enough to starve the main coordinator poll and the Function-Plan auto-backup cycle.
        self._connection_poll_fail_count: int = 0
        # Auto-stop timer for the armed preview (see _PREVIEW_AUTO_STOP_DEFAULT_MINUTES) and
        # the in-memory-only extension requested via the debug box, reset to the default on
        # every new arm (a fresh plan view never inherits a previous session's extension).
        self._preview_auto_stop_cancel: Any = None
        self._preview_auto_stop_minutes: int = _PREVIEW_AUTO_STOP_DEFAULT_MINUTES
        # Identifies this coordinator to an open plan card (function_plan_preview_start returns it
        # with every start and keepalive). A config-entry reload creates a new coordinator that has
        # nothing armed; the card notices the changed id and re-sends the opening start, so its live
        # values resume. A preview auto-stopped on the SAME coordinator keeps the id, so the
        # keepalive never re-arms it (the auto-stop stays in force for a forgotten tab).
        self.preview_instance_id: str = uuid.uuid4().hex
        # Extension firmware check: {name -> raw entry} from the last successful
        # checkextension_fwupdate call (see async_start_firmware_update_check). Empty until
        # the first check actually runs, which only happens once per comexio_version change.
        # Persisted (see async_load_extension_firmware) so a restart doesn't reset update.*
        # entities to Unknown and doesn't re-arm the version gate for no reason — the check
        # itself is too risky to repeat just because the process restarted.
        self.extension_firmware: dict[str, dict[str, Any]] = {}
        self._last_checked_fw_version: str | None = None
        self._firmware_store: Store = Store(hass, 1, f"{DOMAIN}_extension_firmware_{self.server_id}")
        # Extension identity registry: {serial -> {"name": ext_name}}. Lets a Comexio-side
        # extension rename be detected (same stable serial, different name) and migrated in
        # place instead of being treated as a deleted+recreated extension. See
        # async_detect_and_migrate_extension_renames.
        self.extension_registry: dict[str, dict[str, str]] = {}
        self._extension_registry_store: Store = Store(hass, 1, f"{DOMAIN}_extension_registry_{self.server_id}")
        # Bus workload monitoring: latest reading from the independent fast poll
        # (see async_start_bus_load_poll / _async_bus_load_tick). None until the first tick.
        self.bus_workload: int | None = None
        self.bus_sd_card: bool | None = None
        self._bus_load_fail_streak = 0
        # Free storage, time server settings, boot time (see async_start_system_info_poll).
        self.system_info = SystemInfoState()
        # Set by the entry setup once the webhooks are registered; the migration calls it after the old id is off.
        self.sync_webhooks: Callable[[], None] = lambda: None
        self._system_info_task: asyncio.Task[None] | None = None
        # Function plan run states (see async_start_plan_run_state_poll): the fetched states go
        # into api.fub_data's Active flags; the api reports the changes HA itself causes
        # (run_fup / stop_fup) through the listener, so the plan selector and the run-state
        # sensors follow right away instead of on the next poll.
        self.api.run_state_listener = self.async_update_listeners
        # Watchdog of the HA-managed plans, judged after every run-state fetch (async_watch_managed_plans).
        self.plan_watchdog = ManagedPlanWatchdog(
            hass,
            entry_id=entry.entry_id,
            server_id=self.server_id,
            start_plan=self._async_watchdog_auto_start_plan,
            notify_targets=self._plan_watchdog_notify_targets,
        )
        # fub_id → PLAN_TRANSITION_* while HA itself starts/stops the plan (async_plan_transition).
        self._plan_transitions: dict[int, str] = {}
        # Watchdog picks Comexio no longer has under their name, already warned about.
        self._unresolved_watch_picks: frozenset[tuple[int, str]] = frozenset()
        # Set when Comexio could not be reached; the first successful read after it starts the
        # watchdog's boot grace (time.monotonic() deadline, FUNCTION_PLAN_WATCHDOG_BOOT_GRACE_SEC).
        self._comexio_unreachable = False
        self._plan_watch_grace_until: float | None = None
        # Two counters: the fail streak tracks the run-state endpoint itself (logging, reset only
        # by a working fetch); the stale count tracks failures since the last fresh state (sensor
        # availability, also reset by a full poll, whose $Fubs brings every Active flag).
        self._plan_run_state_fail_streak = 0
        self._plan_run_state_stale_count = 0
        # Per plan: fetches in a row that answered for other plans but not this one (aiocomexio
        # leaves out a plan whose answer it cannot classify) — a working fetch for the others
        # must not keep its old state alive. Unlike the stale count, a full poll does not reset it:
        # a plan left out of every answer would flap between available and unavailable then.
        self._plan_run_state_missed: dict[int, int] = {}
        # Full polls in a row that read the config page but no plan list ($Fubs); api.parse_config
        # keeps the cached plans then (see FUNCTION_PLAN_LIST_UNREAD_THRESHOLD).
        self._plan_list_unread_polls = 0
        self._reported_unreadable_plan_keys: list[str] = []
        self._plan_run_state_last_fetch: float = 0.0
        # Set while a run-state fetch is in flight: a slow answer must not overlap the next preview
        # tick or timer tick, whose newer answer an older one finishing last would overwrite.
        self._plan_run_state_fetching = False
        # Set when the run-state poll's own re-login was refused; the full poll owns reauth then.
        self._plan_run_state_relogin_refused = False
        # The plan ids of the last full poll that really read $Fubs, and a counter bumped with
        # each such poll: only those prove a plan is gone (see binary_sensor's plan sensor sync).
        self.scraped_plan_ids: set[int] | None = None
        self.plan_scrape_generation = 0
        self._polled_plan_ids: set[int] | None = None
        # Set while _async_update_data runs: its $Fubs read brings the run states anyway, and
        # Comexio serializes requests, so the run-state poll stays out of its way.
        self._full_poll_running = False
        # Held while the "Update values" button reads the live values; a second press meanwhile reads nothing.
        self._values_refresh_lock = asyncio.Lock()
        # Number of _async_update_data runs under way, their awaits after the fetch included (settling the old webhook
        # id, saving the config): until the last one returns, the scrape flags already describe data that `self.data`
        # does not hold yet. A count, not a flag: a direct async_refresh() can overlap the scheduled poll.
        self._polls_open = 0
        # True once a poll started while another was under way, until a poll starts alone: the flags then come from
        # the poll that fetched last, `self.data` from the one that returned last, and the two need not be the same.
        self._poll_overlap = False
        # Set while polls keep the last data because another certificate answers; the warning goes out once.
        self._reading_through_certificate_change = False
        # The config of the last scraped poll, saved for a setup that meets another certificate (#250), and whether
        # this setup started from it (read only: no checks beside the poll, no entity cleanup, until the pin answers
        # again; then _full_setup_due asks for the reload that sets the entry up in full).
        self._saved_config_store = saved_config_store(hass, entry.entry_id)
        self._saved_config: dict[str, Any] | None = None
        self._scraped_config: Mapping[str, Any] | None = None
        # Comexio's firmware version as the saved config holds it, for a setup that meets another certificate
        # before any poll (see known_firmware).
        self._saved_firmware: str | None = None
        self.started_from_saved_config = False
        self._full_setup_due = False
        # True from the seed of a setup that found no saved config at all (an entry that never had a scraped poll)
        # until a poll decided about the old webhook id (see _async_settle_legacy_webhook_id).
        self._never_polled = False
        # True once the migration's repairs were raised again after the start (see
        # _restore_webhook_migration_notices): they are not persistent, so a restart of Home Assistant drops them.
        self._webhook_notices_restored = False
        self._webhook_restore_failures = 0
        # A run of the webhook migration (nightly or forced) is going on; a second one is skipped.
        self._webhook_migration_running = False
        # Number of this entry's own Web-IO devices in the last poll's $WebDevices; None while it was not read.
        self._own_web_device_count: int | None = None

        # Bus-Load-Watchdog: rolling sample buffer feeding rise/emergency detection (see
        # _evaluate_bus_load_watchdog), trimmed to the longer of the two detection windows.
        # The lock also blocks a concurrent cascade and emergency reboot from overlapping.
        self._bus_load_samples: deque[tuple[datetime, int]] = deque()
        self._watchdog_lock: asyncio.Lock = asyncio.Lock()
        self._watchdog_cooldown_until: datetime | None = None
        self._watchdog_started_at: datetime = dt_util.utcnow()
        self.watchdog_history: list[dict[str, Any]] = []
        self._watchdog_history_store: Store = Store(hass, 1, f"{DOMAIN}_watchdog_history_{self.server_id}")
        # KNX DPT catalog: persisted so a fresh ComexioAPI instance (created on every restart
        # AND every config-entry reload, not just a full HA restart) still has a fallback
        # catalog if its very first live fetch fails — without this, api.get_knx_dpt_catalog's
        # own in-process stale-cache fallback can't help yet (nothing has been fetched in this
        # process), so a transient failure right after a reload would return {} and silently
        # drop knx_composite tagging for that poll (Sourcery finding, review 2026-09-21; see
        # async_load_knx_dpt_catalog).
        self._knx_dpt_catalog_store: Store = Store(hass, 1, f"{DOMAIN}_knx_dpt_catalog_{self.server_id}")
        self._last_persisted_knx_dpt_catalog_version: str | None = None

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch configuration and perform smart audit including Type-Checks."""
        await self._async_wait_for_values_refresh()
        self._poll_overlap = bool(self._polls_open)
        self._polls_open += 1
        try:
            return await self._async_run_update()
        except RuntimeError as err:
            # Home Assistant closed the connectors while this refresh was in flight: keep what is there instead of
            # an "Unexpected error fetching" line at shutdown. Without data (first refresh) the error stays.
            if self.data is None or not self.api.met_the_closed_session(err):
                raise
            _LOGGER.debug("[%s] The refresh met the closed session: %s", self.server_id, err)
            return self.data
        finally:
            # No await between this and Home Assistant storing the returned data in `self.data`.
            self._polls_open -= 1

    async def _async_wait_for_values_refresh(self) -> None:
        """Wait until an "Update values" read has ended, so a poll never runs beside it.

        Both clear the webhook dirty sets (R1) and write the live values of the same data. The lock is let go again
        at once: the poll's own start follows without an await, and the button refuses while a poll runs, so no
        second read slips in between. Two polls still overlap as before (they do not take the lock).
        """
        await self._values_refresh_lock.acquire()
        self._values_refresh_lock.release()

    async def _async_run_update(self) -> dict[str, Any]:
        """Body of _async_update_data, run while _polls_open counts it."""
        self._full_poll_running = True
        # Only this poll's config may be saved, never one a failed poll left behind.
        self._scraped_config = None
        mismatches_before = self.api.certificate_mismatch_count
        onewire_status_before = self.onewire_status
        fetched = False
        # Taken before the fetch: the poll builds its IO list from these options (or newer ones, which then differ).
        options_at_poll = self.config_entry.options
        poll_start = time.monotonic()
        _POLL_SCRAPED.set(None)
        try:
            data = await self._async_fetch_and_audit()
            fetched = True
            # This poll's own read (_note_poll_scraped), not the shared flag an overlapping poll may have rewritten
            # during the fetch's awaits or may rewrite during the ones below.
            scraped = bool(_POLL_SCRAPED.get())
            # Free storage and time server ride the config poll. Still inside the full-poll block, so a
            # run-state tick waits for it (the IO-Server answers the requests in order). Not during a sync:
            # then the poll skipped the audit and fetched nothing. A sync started while this request is in
            # flight overlaps it: the sync lock does not wait for the poll, and the audit overlaps a new sync
            # the same way. Accepted: one dashboard request per config poll.
            if not self.in_sync:
                await self._async_refresh_system_info_storage()
                await self._async_refresh_onewire_status(data.get(ONEWIRE_DATA_KEY, []))
                await self._async_refresh_doorstations()
                self._update_doorstation_function_plan_hint(
                    data.get("io", []), options_at_poll, poll_start, scraped=scraped
                )
                self.os_update_hint.installed_version_changed(self.api.comexio_version, scraped=scraped)
        except _PollMetAnotherCertificate as err:
            return self._keep_data_through_certificate_change(err)
        except UNREACHABLE_ERRORS as err:
            self.note_comexio_unreachable()
            # A foreign certificate on a host name with several addresses arrives as a connection error.
            if (actual := await self.api.fetch_replaced_fingerprint()) is None:
                raise
            self._report_certificate_changed(actual)
            return self._keep_data_through_certificate_change(err)
        finally:
            self._full_poll_running = False
            if not fetched and not self.api.session_is_gone:
                # A poll that failed fetched no storage either: it counts as a failed storage fetch. Not one that
                # ended with the session (unload, Home Assistant stopping): that says nothing about Comexio.
                self._note_system_info_dropped(
                    self.system_info.apply_storage(None),
                    SystemInfoReading(None, None, CONFIG_POLL_FAILED_CAUSE),
                )
        # The shared flag on purpose, not this poll's `scraped`: the save and the steps below use _scraped_config,
        # which is shared too, so both name the latest scrape. An overlapping poll may skip them here; the next
        # poll catches up.
        if self._last_poll_scraped:
            self._note_comexio_reachable()
            # A request of this poll (or one alongside it) that met another certificate keeps its repair,
            # also when a login or config fetch alongside it cleared certificate_mismatch since.
            if self.api.certificate_mismatch is None and self.api.certificate_mismatch_count == mismatches_before:
                self._clear_certificate_changed()
            await self._async_settle_legacy_webhook_id()
            await self._async_save_config_or_keep_onewire_status(onewire_status_before)
            # After the steps above: a poll that failed in one of them leaves the first poll still to come.
            self.first_poll_pending = False
        # _polled_plan_ids is set only once $Fubs was read, and a failing poll raises before this,
        # so it does not depend on _last_poll_scraped ($FubModules, which the audit needs).
        if self._polled_plan_ids is not None:
            # $Fubs just delivered every plan's Active flag first hand.
            self._plan_run_state_stale_count = 0
            self._plan_run_state_missed = {
                fub_id: count
                for fub_id, count in self._plan_run_state_missed.items()
                if fub_id in self._polled_plan_ids
            }
            self._plan_run_state_relogin_refused = False
            self.scraped_plan_ids = self._polled_plan_ids
            self.plan_scrape_generation += 1
        self._track_plan_list_read()
        self._schedule_full_setup()
        # The 1-Wire readings come by push only: merged last, with no await before the return (HA publishes data
        # right after it), so a push during any of the awaits above is not lost on the fresh items.
        self._merge_onewire_values(data.get(ONEWIRE_DATA_KEY, []))
        return data

    def _track_plan_list_read(self) -> None:
        """Count full polls that read the config page but not its plan list; log the outage and the recovery once."""
        if self._polled_plan_ids is not None:
            if self._plan_list_unread_polls:
                _LOGGER.info(
                    "[%s] Plan list ($Fubs) readable again after %s polls", self.server_id, self._plan_list_unread_polls
                )
            self._plan_list_unread_polls = 0
            self._reported_unreadable_plan_keys = []
            return
        # A skipped poll (sync running) or a failed page fetch read nothing at all — no plan list to miss.
        if not self._last_poll_scraped:
            return
        self._plan_list_unread_polls += 1
        # Warned whenever the unreadable entries change, also after the list was already unread for another reason.
        if bad_keys := unreadable_plan_keys(self.api.fub_data):
            if bad_keys == self._reported_unreadable_plan_keys:
                return
            self._reported_unreadable_plan_keys = bad_keys
            _LOGGER.warning(
                "[%s] Plan list ($Fubs) has entries %r that are no readable plan, so it counts as unread until "
                "they are fixed in Comexio: deleted plans are not judged, the function plan watchdog pauses "
                "(no auto-start), the Web-IO/KNX wiring audit pauses, ignored-source leftovers in HA's plans "
                "behind those entries are reported but not cleaned up, no managed plan is created, those entries "
                "get no backup, and the run-state sensors turn unavailable after %s such polls",
                self.server_id,
                bad_keys,
                FUNCTION_PLAN_LIST_UNREAD_THRESHOLD,
            )
        elif self._plan_list_unread_polls == 1:
            _LOGGER.warning(
                "[%s] Config poll brought no readable plan list ($Fubs); keeping the last known plans. Plans "
                "created or deleted in Comexio are not picked up meanwhile, and the run-state sensors turn "
                "unavailable after %s such polls (debug logging for aiocomexio shows the page variable)",
                self.server_id,
                FUNCTION_PLAN_LIST_UNREAD_THRESHOLD,
            )

    async def _async_fetch_and_audit(self) -> dict[str, Any]:
        """Fetch and audit part of _async_run_update, run while _full_poll_running is set."""
        _note_poll_scraped(self, False)
        self._polled_plan_ids = None
        if self.in_sync:
            _LOGGER.debug("[%s] Periodic audit skipped: Manual sync or repair is currently in progress", self.server_id)
            return self.data

        _LOGGER.debug("[%s] Starting periodic configuration audit to detect mismatches", self.server_id)

        # R1: Clear dirty sets before async fetches so any webhooks arriving during
        # the HTTP round-trips are tracked and win over the (older) API snapshot.
        self._webhook_updated_markers.clear()
        self._webhook_updated_io_ids.clear()
        self._webhook_updated_knx_ids.clear()

        try:
            return await self._async_poll_and_audit()
        except (UpdateFailed, ConfigEntryAuthFailed):
            raise  # No fault of the poll: a changed certificate or refused re-login was reported where it was found.
        except Exception as e:
            _LOGGER.exception("[%s] Data fetch failed: %s", self.server_id, e)
            raise

    async def _async_poll_and_audit(self) -> dict[str, Any]:
        """Fetch and merge the config, then audit it against Comexio's Web-IO side."""
        # Taken with conf: the ignore-list audit detects any options save after this point by identity.
        options_at_poll = self.config_entry.options
        conf = {**self.config_entry.data, **options_at_poll}

        # Precompute cover keywords once per update
        self.cover_keywords = parse_keyword_list(conf.get(CONF_COVER_KEYWORDS, DEFAULT_COVER_KEYWORDS))

        raw_config, parsed_data, knx_live_states, io_type_tables = await self._async_fetch_parsed_config(conf)
        self._scraped_config = parsed_data if self._last_poll_scraped else None
        # Unfiltered per-category counts — parsed_data carries every category regardless of
        # import_* opt-in, unlike final_data below. See available_source_counts docstring.
        # Held locally and only published to self.available_source_counts right before the
        # final `return final_data` below — this dict is built early in the poll, well
        # before the rest of this method (audits, IP checks, Function Plan sync) has had a
        # chance to fail, and the attribute's contract is "last *successful* poll". Writing
        # it here directly would leak counts from a poll that ends up raising further down.
        source_counts = {cat.key: len(parsed_data.get(cat.data_key, [])) for cat in SOURCE_CATEGORIES.values()}
        # Kept from the last readable scrape: an empty one ({} on a transient HTTP failure) would
        # otherwise lift the bridge markers' protection from the ignore-lists until the next poll.
        if self._last_poll_scraped:
            self._knx_bridge_marker_ids = {
                int(m["id"]) for m in parsed_data.get("markers", []) if m.get("kind") == MarkerKind.KNX_BRIDGE
            }

        # async_update_from_raw_config never raises (own contract, enforced internally) —
        # no local guard needed here.
        await self.function_plan_catalog.async_update_from_raw_config(raw_config, self.api.comexio_version)
        # Resolves this server's block-type ids (e.g. the Flanke) before any plan write below.
        await self.reference_monitor.async_check(raw_config)
        # The audits below read the plan snapshot of the last backup cycle; plans deleted since
        # must not keep their wiring in them until the next cycle prunes it.
        self._prune_deleted_plans_from_snapshot()

        final_data = _imported_data(parsed_data, conf)
        await self.unsupported_ios.async_update(raw_config, final_data["io"], tables=io_type_tables)
        self._merge_polled_states(final_data)
        self._merge_polled_knx_states(final_data["knx"], knx_live_states)

        self._prune_vanished_states(raw_config, parsed_data)

        self._index_ios(final_data)
        self._update_entity_id_mismatch_issue(conf)

        # --- ORPHANED STATISTICS DETECTION ---
        await self.async_check_orphaned_statistics(conf)

        # --- IGNORED SOURCES AUDIT (markers=2/KNX=11, registry-driven) ---
        # Reset the shared cleanup accumulator once per cycle; each wrapper below extends it
        # rather than overwriting, so neither category's contribution clobbers the other's.
        self._cleanup_entity_ids = []
        self._cleanup_function_plan_count = 0
        await self._async_audit_ignored_categories(conf, final_data, options_at_poll)

        # A missing Web-IO class ends the audit early: no plan checks, and the counts stay unpublished.
        if await self._async_audit_webio(conf, final_data, parsed_data):
            self._check_duplicate_plan_names()
            self._spawn_function_plan_backup_cycle()
            # Publish only now that the whole poll succeeded — see source_counts comment above.
            self.available_source_counts = source_counts
        return final_data

    def _fail_poll_on_certificate_mismatch(self, mismatches_before: int) -> None:
        """Raise UpdateFailed when a request of this poll met another certificate than the pinned one.

        mismatches_before: api.certificate_mismatch_count right before the config fetch. A mismatch counted since
        then fails the poll also when a login alongside cleared api.certificate_mismatch meanwhile.
        """
        mismatch = self.api.certificate_mismatch
        if self.api.certificate_mismatch_count != mismatches_before:
            mismatch = self.api.last_certificate_mismatch
        if mismatch is not None:
            # Nothing more goes out to a server that is not the pinned one; the repair asks the user.
            self._report_certificate_changed(mismatch.actual)
            raise _PollMetAnotherCertificate(
                f"Comexio presents another certificate than the pinned one — see Repairs: {mismatch}"
            )

    def _keep_data_through_certificate_change(self, err: Exception) -> dict[str, Any]:
        """The last data for a poll that met another certificate than the pinned one (#250).

        Reading goes on: webhook pushes keep updating the entities, which stay available instead of turning
        unavailable at every poll. Writes stay refused until the user accepts the certificate (repair or push).
        Raises _PollMetAnotherCertificate when there is no data yet: the first refresh after setup has nothing to
        keep, the setup starts from the saved config instead (see last_poll_met_another_certificate).
        """
        # The poll may have read the config page before it met the certificate: what it read is not the data it
        # keeps, so it must not pass as a scraped poll (uninstall/ignore-list cleanups, plan bookkeeping).
        _note_poll_scraped(self, False)
        self._polled_plan_ids = None
        if self.data is None:
            if isinstance(err, _PollMetAnotherCertificate):
                raise err
            raise _PollMetAnotherCertificate(
                f"Comexio presents another certificate than the pinned one: {err}"
            ) from err
        _LOGGER.debug("[%s] Poll keeps its last data, it met another certificate: %s", self.server_id, err)
        if not self._reading_through_certificate_change:
            self._reading_through_certificate_change = True
            _LOGGER.warning(
                "[%s] Comexio presents another certificate than the pinned one (see Repairs): the entities keep "
                "their last values and take webhook pushes, polls bring nothing new and nothing is written until "
                "the certificate is accepted",
                self.server_id,
            )
        return self.data

    @property
    def last_poll_met_another_certificate(self) -> bool:
        """The last poll failed on a request that met another certificate than the pinned one (#250)."""
        return isinstance(self.last_exception, _PollMetAnotherCertificate)

    async def _async_fetch_parsed_config(
        self, conf: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], IoTypeTableSnapshot]:
        """Fetch the raw config and live states and parse them.

        Returns (raw_config, parsed_data, knx_live_states, io_type_tables): the IO type tables as the
        fetch left them, before a fetch elsewhere (a service, a sync) rebinds the API's during an await.
        """
        import_knx = conf.get("import_knx", False)
        # Fetch current raw configuration from the Comexio API. A plan HA starts or stops
        # while this poll runs keeps that state over the older Active flag in raw_config.
        run_state_mark = self.api.run_state_mark()
        mismatches_before = self.api.certificate_mismatch_count
        self._own_web_device_count = None
        raw_config = await self.api.get_raw_config()
        # Taken before anything yields: the tables of the page raw_config is — or, when a newer fetch failed
        # meanwhile, of the last applied page, as such a fetch applies nothing (see get_raw_config).
        io_type_tables = IoTypeTableSnapshot.of(self.api)
        self._fail_poll_on_certificate_mismatch(mismatches_before)
        _note_poll_scraped(self, bool(raw_config.get("FubModules")))
        self._own_web_device_count = count_own_web_devices(raw_config, conf.get(CONF_WEBIO_NAME, DEFAULT_WEBIO_NAME))
        if self.api.config_relogin_unreachable:
            # The re-login after a lapsed session (e.g. a reboot) got no reply.
            self.note_comexio_unreachable()
        if self.api.config_relogin_rejected or self.api.credentials_refused:
            # Changed credentials: HA starts the reauth flow and stops polling until it updates the entry.
            # credentials_refused also covers a refusal the preview or system info login met first,
            # while the main session still works.
            raise ConfigEntryAuthFailed(f"Comexio at {self.api.host} rejected the stored credentials")
        self._polled_plan_ids = _readable_plan_ids(raw_config)

        live_states, knx_live_states = await self.api.get_live_states(*_source_max_ids(raw_config))
        if live_states is None:
            # Kept values must not pass as fetched ones: the poll ends here and keeps its last data.
            self._fail_poll_on_certificate_mismatch(mismatches_before)
            # Fetch/parse failure this cycle (see get_live_states' docstring) — keep last
            # known values instead of letting parse_config default every item to 0/off.
            _LOGGER.warning("[%s] Live states fetch failed; keeping last known values", self.server_id)
            live_states = self.marker_states
        if knx_live_states is None:
            knx_live_states = self.knx_states
        # Cold start: the bulk plan snapshot isn't loaded yet (it lands after this first
        # cycle, via the backup cycle) — fall back to the last stored auto-backup so an
        # unnamed-but-wired marker still gets an entity on every restart, not just after
        # the first backup cycle has run.
        referenced_markers = self._referenced_marker_ids()
        self._last_referenced_markers_from_snapshot = referenced_markers is not None
        if referenced_markers is None:
            referenced_markers = await self.function_plan_backup.async_referenced_marker_ids()
        self._last_referenced_marker_ids = referenced_markers
        self.api.referenced_markers = referenced_markers
        # Only fetched when KNX import is enabled — an extra HTTP round-trip nobody without
        # KNX objects needs. get_knx_dpt_catalog() never raises (own contract, {} on
        # failure), so an unreachable/failed fetch just leaves every KNX analog item on its
        # generic fallback range rather than failing this whole poll.
        knx_dpt_catalog = None
        if import_knx:
            knx_dpt_catalog = await self.api.get_knx_dpt_catalog()
            # The catalog keeps its last known-good value; nothing more goes out to this server.
            self._fail_poll_on_certificate_mismatch(mismatches_before)
        if import_knx and knx_dpt_catalog:
            await self._maybe_persist_knx_dpt_catalog()
        parsed_data = self.api.parse_config(
            raw_config,
            live_states,
            referenced_markers,
            knx_live_states,
            knx_dpt_catalog,
            run_state_mark=run_state_mark,
        )
        if conf.get(_IMPORT_IOS_KEY, True) or conf.get(_IMPORT_QUICKBUS_KEY, True):
            # Quickbus IOs share io_states with the physical IOs, so their poll value is a placeholder too.
            imported = _imported_data(parsed_data, conf)
            await self._async_apply_io_live_states(
                [*imported["io"], *imported[QUICKBUS_IO_DATA_KEY]], mismatches_before
            )
        else:
            # IO and Quickbus import off: nobody shows these IOs, so no Comexio round-trip and no warnings for them.
            self._reset_io_live_tracking()
        return raw_config, parsed_data, knx_live_states, io_type_tables

    def _reset_io_live_tracking(self) -> None:
        """Forget what the IO live path logged, so a re-enabled IO import reports afresh."""
        self._polled_io_real_ids = set()
        self._unanswered_io_ids = set()
        self._io_live_fetch_failing = False

    async def _async_apply_io_live_states(self, ios: list[dict[str, Any]], mismatches_before: int) -> None:
        """Live IO values from their own dashboard refresh, over parse_config's placeholder (#175).

        mismatches_before: as for _fail_poll_on_certificate_mismatch.
        """
        if not ios:
            # No IO scraped (no IOs at all, or a get_raw_config blip returned {}): nothing to ask
            # for, and the trackers stay as they are — resetting them would repeat their warnings
            # after the blip.
            self._polled_io_real_ids = set()
            return
        requests = _io_live_requests(ios)
        io_live_states = await self.api.get_io_live_states(requests)
        if io_live_states is None:
            # Kept values must not pass as fetched ones: the poll ends here and keeps its last data — and with it
            # the IO identities that data's entities and webhook index stand for.
            self._fail_poll_on_certificate_mismatch(mismatches_before)
        # After the await: a push during it for an IO whose id names another one now is dropped as well.
        self._forget_reassigned_io_values(ios)
        # Read after the await: a webhook push during it is a real value as well (R1 keeps it anyway).
        known = {io_id: value for io_id, value in self.io_states.items() if io_id in self._io_real_value_ids}
        if io_live_states is None:
            self._log_io_live_fetch_failed(ios, known)
        else:
            if self._io_live_fetch_failing:
                _LOGGER.info("[%s] IO live states fetch works again", self.server_id)
                self._io_live_fetch_failing = False
            # Only answers to what was asked count: an offline extension's IO keeps its last known value.
            requested = {io_id for _ext_id, io_id in requests}
            io_live_states = {io_id: value for io_id, value in io_live_states.items() if io_id in requested}
            self._track_unanswered_ios(ios, requested, io_live_states)
        self._polled_io_real_ids = _apply_io_live_values(ios, io_live_states, known)

    def _forget_reassigned_io_values(self, ios: list[dict[str, Any]]) -> None:
        """Drop the last known value of an IO id that names another IO now (deleted and reused between two scrapes).

        That value belongs to the former IO; without a live answer the new one shows unknown, not its reading.
        """
        for io in ios:
            identity = _io_identity(io)
            if self._io_identities.get(io["id"], identity) != identity:
                _LOGGER.debug(
                    "[%s] IO id %s names another IO now; its last known value is dropped", self.server_id, io["id"]
                )
                self.io_states.pop(io["id"], None)
                self._io_real_value_ids.discard(io["id"])
                # A push for the former IO during get_raw_config: R1 must not keep it over this poll's value.
                self._webhook_updated_io_ids.discard(io["id"])
            self._io_identities[io["id"]] = identity

    def _log_io_live_fetch_failed(self, ios: list[dict[str, Any]], known: Mapping[str, Any]) -> None:
        """WARNING with its cause on the first failed IO live fetch, DEBUG while it keeps failing."""
        kept = sum(io["id"] in known for io in ios)
        _LOGGER.log(
            logging.DEBUG if self._io_live_fetch_failing else logging.WARNING,
            "[%s] IO live states fetch failed; %s IOs keep their last known value, %s without one yet show unknown"
            " (cause: %s)",
            self.server_id,
            kept,
            len(ios) - kept,
            self.api.io_live_fetch_error or "unknown",
        )
        self._io_live_fetch_failing = True

    def _track_unanswered_ios(
        self, ios: list[dict[str, Any]], requested: set[str], live_values: Mapping[str, Any]
    ) -> None:
        """Log requested IOs that got no usable live value when new ones appear, and their recovery once.

        An unchanged set stays quiet. An IO that left the request (offline extension, deleted) is
        not reported as recovered.
        """
        ios_by_id = {io["id"]: io for io in ios}
        unanswered = {io_id for io_id in requested if _live_io_number(live_values.get(io_id)) is None}
        if new := unanswered - self._unanswered_io_ids:
            _LOGGER.warning(
                "[%s] Comexio sent no live value for IOs %s; they keep their last known value "
                "(unknown if none is known yet)",
                self.server_id,
                _io_labels(ios_by_id, new),
            )
        if recovered := (self._unanswered_io_ids - unanswered) & requested:
            _LOGGER.info("[%s] Live values back for IOs %s", self.server_id, _io_labels(ios_by_id, recovered))
        self._unanswered_io_ids = unanswered

    def _merge_polled_states(self, final_data: dict[str, Any]) -> None:
        """R1: Merge the API snapshot with any webhook values that arrived during the fetch.

        Webhooks that fired while awaiting get_raw_config / get_live_states / get_io_live_states already updated
        marker_states / io_states — prefer those over the (older) API value.
        """
        for m in final_data["markers"]:
            if m["id"] in self._webhook_updated_markers:
                m["value"] = self.marker_states.get(m["id"], m["value"])
            else:
                self.marker_states[m["id"]] = m["value"]

        for io in (*final_data["io"], *final_data[QUICKBUS_IO_DATA_KEY]):
            if io["id"] in self._webhook_updated_io_ids:
                io["value"] = self.io_states.get(io["id"], io["value"])
                continue
            self.io_states[io["id"]] = io["value"]
            # A placeholder stored here must not count as a reading on the next failed fetch (#175).
            if io["id"] in self._polled_io_real_ids:
                self._io_real_value_ids.add(io["id"])
            else:
                self._io_real_value_ids.discard(io["id"])

    def _prune_vanished_states(self, raw_config: dict[str, Any], parsed_data: dict[str, Any]) -> None:
        """Prune knx_states and io_states down to the ids the server still reports.

        The merge loops only revisit ids currently present in final_data — a value cached for a
        since-deleted KNX object or IO would otherwise linger forever and be inherited by a
        different one that later reuses the same numeric id (for IOs also its real-value mark,
        #175, and its identity; an id that stays but names another IO is _forget_reassigned_io_values' case).
        Keyed off parsed_data (not final_data) so the caches stay correct even while
        import_knx / import_ios / import_quickbus is off, and gated on a non-empty scrape (get_raw_config returns
        {} on a transient HTTP failure — pruning then would wipe every cached value over a blip).
        """
        if not raw_config.get("FubModules"):
            return
        known_knx_ids = {k["id"] for k in parsed_data.get("knx", [])}
        self.knx_states = {kid: v for kid, v in self.knx_states.items() if kid in known_knx_ids}
        # Quickbus IOs (QUICKBUS_IO_DATA_KEY) keep their values in io_states as well.
        known_io_ids = {io["id"] for io in (*parsed_data.get("io", []), *parsed_data.get(QUICKBUS_IO_DATA_KEY, []))}
        self.io_states = {io_id: v for io_id, v in self.io_states.items() if io_id in known_io_ids}
        self._io_real_value_ids &= known_io_ids
        self._io_identities = {io_id: v for io_id, v in self._io_identities.items() if io_id in known_io_ids}

    def _merge_polled_knx_states(self, knx_items: list[dict[str, Any]], knx_live_states: dict[str, Any]) -> None:
        """The R1 merge of _merge_polled_states for KNX objects.

        get_live_states() gained a real per-object KNX query 2026-09-20 (live-tested against a
        real KNX-equipped Comexio instance, see project_knx_write_path_design memory) — a
        webhook that fired during the get_raw_config/get_live_states round-trip wins over this
        poll's (older) snapshot; otherwise the fresh, authoritative poll value wins and is cached.

        knx_live_states membership is checked explicitly (not just "value differs from cache")
        because aiocomexio.config._build_source_item defaults a KNX id absent from the dashboard
        response to 0 — an HTTP 200 that simply omits one requested key (partial refresh,
        unsupported/stale K-element) would otherwise overwrite a real cached value with that 0
        and make the entity report off/0 until the object reappears in a response (Sourcery
        finding, review 2026-09-21).
        """
        for k in knx_items:
            if k["id"] not in self._webhook_updated_knx_ids and k["id"] in knx_live_states:
                self.knx_states[k["id"]] = k["value"]
            else:
                k["value"] = self.knx_states.get(k["id"], k["value"])

    def _index_ios(self, final_data: dict[str, Any]) -> None:
        """Rebuild the O(1) lookups of the webhook IO updates and track the offline extensions."""
        self._io_index = {(io["ext_name"].lower(), io["identifier"].lower()): io for io in final_data["io"]}
        self._quickbus_index = {str(io["id"]): io for io in final_data[QUICKBUS_IO_DATA_KEY]}
        # Quickbus IOs carry their host extension's offline flag — an extension with only Quickbus IOs
        # (or import_ios off) must still be tracked, or its Quickbus entities stay available. The same for a
        # module whose IOs are all of a left-out type (#317): its offline flag is still read from them.
        self._track_offline_extensions(
            [*final_data["io"], *final_data[IGNORED_TYPE_IO_DATA_KEY], *final_data[QUICKBUS_IO_DATA_KEY]]
        )

    def _track_offline_extensions(self, io_items: list[dict[str, Any]]) -> None:
        """Track offline extensions and log transitions."""
        new_offline = {io["ext_name"] for io in io_items if io.get("offline")}
        if self.offline_extensions is None or self.first_poll_pending:
            # Startup: initialize silently — modules may be intentionally decommissioned.
            if new_offline:
                _LOGGER.info("[%s] Extensions already offline at startup: %s", self.server_id, new_offline)
            self.offline_extensions = new_offline
        elif new_offline != self.offline_extensions:
            self._handle_offline_extension_transitions(new_offline)

    def _update_entity_id_mismatch_issue(self, conf: dict[str, Any]) -> None:
        """ENTITY-ID MISMATCH DETECTION: runs every poll so the migration button reflects the real state.

        The ignore flag only suppresses the repair issue, never the button.
        """
        mismatches = self.detect_entity_id_mismatches()
        if mismatches and not conf.get(CONF_ENTITY_ID_MIGRATION_IGNORED, False):
            async_create_entry_issue(
                self.hass,
                self.config_entry.entry_id,
                f"entity_id_mismatch_{self.server_id}",
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="entity_id_mismatch",
                translation_placeholders={"server_id": self.server_id, "count": str(len(mismatches))},
                data={"entry_id": self.config_entry.entry_id, "count": len(mismatches)},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, f"entity_id_mismatch_{self.server_id}")

    async def _async_audit_webio(
        self, conf: dict[str, Any], final_data: dict[str, Any], parsed_data: dict[str, Any]
    ) -> bool:
        """SMART AUDIT: compare HA's sources with Comexio's Web-IO commands into last_audit_results.

        False if a Web-IO class is missing on the server: the audit then only raises that
        repair issue (see _report_missing_webio_classes) and the poll ends early.
        """
        webio_devices = parsed_data.get("webio_devices", {})
        # The address a device already stores is kept while it still points to this host (#177),
        # so a fresh resolver after a restart needs at most one lookup instead of a search.
        # Resolved before anything can end the audit early: it also sets the protocol every command builder
        # follows (#165), which a poll that stops at a missing class must not leave on an old value.
        ha_address = (await self.async_webhook_target(webio_devices)).address
        # Taken with the address: a later resolution (button, sync) rewrites the resolver's reason.
        address_fallback = self.ha_address.fallback_reason

        ha_map, io_meta_by_key, com_map, disabled_commands = self._build_audit_maps(conf, final_data)

        marker_titles = {int(m["id"]): m.get("title", "") for m in parsed_data.get("markers", [])}
        self._update_import_disabled_issues(conf, disabled_commands, webio_devices, marker_titles)
        if self._report_missing_webio_classes(conf, webio_devices, final_data):
            return False

        # Reset internal failure flag when the audit is successful
        self.last_audit_failed = False

        # Prepare payload map for future delta updates via button/repairs
        payload_map = {
            cmd["Name"]: cmd
            for cmd in self.api.build_webio_commands(
                self.server_id, self.webio_source_data(final_data), None, self.ignored_marker_ids, self.ignored_knx_ids
            )
        }

        webio_device_audit = await self._async_audit_webio_devices(webio_devices, ha_address)
        ip_mismatch = any(v["ip_mismatch"] for v in webio_device_audit.values())

        # Check whether a function plan is actively selected (guards against false positives).
        # At startup the select entity is not yet in the state machine; fall back to the
        # fub_id persisted in options by async_select_option.
        has_active_plan = self._has_active_function_plan()

        # Wiring truth comes from the plan bulk snapshot (loadelements): the server-side
        # WebCommandIoId survives plan deletion and is not maintained by add_element
        # wiring, so it cannot be trusted. While the snapshot is still empty (first poll
        # after startup/reload) the check is skipped and re-run once the backup cycle
        # has loaded the plans.
        # Offline extensions are exempt from the wiring check: their hardware is not
        # present, so wiring their IOs is pointless. Once the extension comes back
        # online the next poll flags any remaining gaps again.
        managed_io_groups = self.managed_io_groups(final_data)
        # Whether this audit's plan checks waited for unloaded plans. The flag spans cycles (only the
        # backup cycle clears it), so it is cleared just around these synchronous checks and restored.
        recheck_pending = self._lp_missing_recheck_pending
        self._lp_missing_recheck_pending = False
        try:
            wired = self._audit_wired_pairs(has_active_plan, managed_io_groups)
            wired_knx_webio_pairs = wired[SOURCE_CATEGORIES[WebioClass.KNX].fub_module_type][0]

            mismatches: set[str] = {"ip_address"} if ip_mismatch else set()
            found = self._compare_audit_maps(
                ha_map, com_map, payload_map, wired, io_meta_by_key, managed_io_groups, mismatches
            )
            dangling_items = self._function_plan_dangling_items(
                final_data,
                wired,
                has_active_plan,
                managed_io_groups,
                mismatches,
                wiring_gap_keys={
                    mismatch.removeprefix(_PLAN_GAP_MISMATCH_PREFIX)
                    for mismatch in mismatches
                    if mismatch.startswith(_PLAN_GAP_MISMATCH_PREFIX)
                },
            )
            trigger_missing_by_ref, trigger_orphan_by_ref = self._audit_trigger_constructs(final_data, mismatches)

            # KNX write path (Entwurf A "Merker-Brücke") audit, incl. Phase 7's API-Loopback
            # fan-out check — see _audit_knx_bridge_items's own docstring for the full rationale.
            knx_bridge_missing_items, knx_bridge_loopback_missing_items = self._audit_knx_bridge_items(
                has_active_plan, final_data["knx"], ha_map, wired_knx_webio_pairs, mismatches
            )
            plan_checks_deferred = self._lp_missing_recheck_pending
        finally:
            self._lp_missing_recheck_pending = recheck_pending or self._lp_missing_recheck_pending

        # DPT1.x classification for digital KNX objects with no [RO]/[TRIG]/[K<id>] suffix
        # yet (real ETS imports never carry Comexio's own naming convention) — see
        # _auto_suffix_unambiguous_knx / _audit_knx_dpt_ambiguous docstrings.
        if conf.get("import_knx", False):
            await self._auto_suffix_unambiguous_knx(final_data["knx"])
            self._audit_knx_dpt_ambiguous(final_data["knx"])

        results = {
            "type": found["type"],
            "missing": found["missing"],
            "rename": found["rename"],
            "orphan": found["orphan"],
            "ip_mismatch": ip_mismatch,
            "ha_address": ha_address,
            "address_fallback": address_fallback,
            "webio_devices": webio_device_audit,
            "cleanup_entities": self._cleanup_entity_ids,
            "cleanup_function_plan_count": self._cleanup_function_plan_count,
            "function_plan_missing": found["function_plan_missing"],
            "function_plan_dangling": dangling_items,
            "function_plan_trigger_missing": trigger_missing_by_ref,
            "function_plan_trigger_orphan": trigger_orphan_by_ref,
            "knx_bridge_missing": knx_bridge_missing_items,
            "knx_bridge_loopback_missing": knx_bridge_loopback_missing_items,
        }
        plan_audit_known = self._carry_over_plan_audit(results, mismatches, plan_checks_deferred)
        self.last_audit_results = results

        # Include pending entity cleanups (ignored markers/KNX with remaining HA entities) in mismatches
        for cls_val, mid in self._cleanup_entity_ids:
            mismatches.add(f"cleanup_entity_{cls_val}_{mid}")

        if plan_audit_known or mismatches:
            self._log_audit_summary(mismatches, plan_audit_known=plan_audit_known)
        # Unknown plan findings: the open repair keeps its own (see _update_sync_mismatch_issue).
        self._update_sync_mismatch_issue(mismatches, ha_map, com_map, io_meta_by_key, plan_audit_known=plan_audit_known)
        return True

    def _carry_over_plan_audit(self, results: dict[str, Any], mismatches: set[str], plan_checks_deferred: bool) -> bool:
        """Keep the last plan-derived findings while the plan list has unreadable entries.

        The plan-derived checks are deferred then (unknown, not "in sync"): their fresh empty result
        would clear an open repair and log the installation as in sync. False when the plan findings
        are unknown: the list is unreadable and no readable one was fully audited since setup.
        """
        if not unreadable_plan_keys(self.api.fub_data):
            # A check waiting for unloaded plans judged nothing: keep what is known.
            if not plan_checks_deferred:
                self._plan_audit_buckets = {bucket: results[bucket] for bucket in _PLAN_AUDIT_BUCKETS}
                self._plan_audit_mismatches = {key for key in mismatches if key.startswith(_PLAN_AUDIT_KEY_PREFIXES)}
            return True
        mismatches.difference_update({key for key in mismatches if key.startswith(_PLAN_AUDIT_KEY_PREFIXES)})
        if self._plan_audit_buckets is None:
            return False
        results |= self._plan_audit_buckets
        mismatches.update(self._plan_audit_mismatches)
        return True

    def _open_plan_findings(self) -> tuple[dict[str, Any], Any]:
        """The plan-derived counts and missing-wiring detail of the open sync_mismatch repair ({} / None: none)."""
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, f"sync_mismatch_{self.server_id}")
        if issue is None or issue.translation_key != "sync_mismatch":
            return {}, None
        data: Mapping[str, Any] = issue.data or {}
        counts = data.get("counts", {})
        keys = (
            *_PLAN_AUDIT_BUCKETS,
            "function_plan_missing_eta_sec",
            "function_plan_missing_full_eta_sec",
            "function_plan_waiting_rename",
        )
        return {key: counts[key] for key in keys if key in counts}, data.get("function_plan_missing_detail")

    def _build_ha_audit_map(
        self, final_data: dict[str, Any]
    ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """The HA side of the audit: (audit key → expected Web-IO command, IO audit key → IO item).

        Markers + KNX objects are registry-driven over the range_clustered categories. Ignored
        ids are intentionally excluded from the Web-IO/Function Plan sync (see
        CONF_IGNORED_MARKERS/CONF_IGNORED_KNX) — leaving them in would make the audit report
        them as permanently "missing" and let Full Sync / create_missing actually create and
        wire Web-IO commands for sources the user explicitly opted out of. Auto-created
        write-path bridge Markers (kind == KNX_BRIDGE, title suffix "[K<id>]" — see
        MARKER_KNX_BRIDGE_SUFFIX_RE) are excluded the same way: they are pure internal wiring
        glue with no HA entity and no Web-IO command of their own (see
        project_knx_write_path_design memory) — without this they permanently show up as
        "Fehlend" since no webIO is ever expected to exist for them.
        IOs have their own composite ext_name+identifier key shape; only IOs with an entity are
        expected (webio_source_data), the others are held (_build_com_audit_map_without_held).
        """
        ha_map: dict[str, dict[str, Any]] = {}
        for cat in SOURCE_CATEGORIES.values():
            if not cat.range_clustered:
                continue
            ignored_ids = self.ignored_ids_for(cat.key)
            for item in final_data[cat.data_key]:
                if int(item["id"]) in ignored_ids or item.get("kind") == MarkerKind.KNX_BRIDGE:
                    continue
                ha_map[source_audit_key(cat, item["id"])] = {
                    "name": f"HA {item['name']}",
                    "type": item["type"],  # Trusting the preprocessing of api.py
                }

        io_meta_by_key: dict[str, dict[str, Any]] = {}
        for key, io, name in self._io_audit_entries(self.webio_source_data(final_data)):
            # api.py provides 'is_binary'; the audit type ('digital'/'analog') derives from it.
            ha_map[key] = {"name": name, "type": "digital" if io.get("is_binary") else "analog"}
            io_meta_by_key[key] = io
        return ha_map, io_meta_by_key

    def _io_audit_entries(self, data: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any], str]]:
        """(audit key, IO, Web-IO command name) of data's IOs and of its Quickbus IOs of selected devices.

        Quickbus IOs are keyed by their IO Id (identifiers repeat per device); their io_meta entry
        feeds the wiring check of the managed Quickbus plans (io_plan_kind_of tells them apart).
        """
        for io in data.get("io", []):
            yield io_audit_key(io["ext_name"], io["identifier"]), io, io_command_name(io)
        quickbus_cat = SOURCE_CATEGORIES[WebioClass.QUICKBUS]
        for io in webio_quickbus_ios(self.config_entry.options, data):
            yield source_audit_key(quickbus_cat, io["id"]), io, quickbus_command_name(io)

    def _build_audit_maps(
        self, conf: Mapping[str, Any], final_data: dict[str, Any]
    ) -> tuple[
        dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]], dict[WebioClass, int]
    ]:
        """ha_map, io_meta_by_key, com_map and the per-class count of switched-off commands of an audit."""
        ha_map, io_meta_by_key = self._build_ha_audit_map(final_data)
        active_classes = active_webio_classes(conf)
        audited_commands, disabled_commands = _split_disabled_commands(final_data["webio_commands"], active_classes)
        duplicates, disabled_duplicates = _audited_duplicates(
            final_data.get(WEBIO_COMMAND_DUPLICATES_KEY, []), active_classes
        )
        for cls, count in disabled_duplicates.items():  # still on the server, so in the import_disabled count
            disabled_commands[cls] = disabled_commands.get(cls, 0) + count
        com_map = self._build_com_audit_map_without_held(audited_commands, final_data, ha_map, duplicates)
        return ha_map, io_meta_by_key, com_map, disabled_commands

    def _build_com_audit_map_without_held(
        self,
        com_commands: dict[str, Any],
        final_data: dict[str, Any],
        ha_map: dict[str, dict[str, Any]],
        duplicates: Iterable[Mapping[str, Any]] = (),
    ) -> dict[str, list[dict[str, Any]]]:
        """_build_com_audit_map less the commands of held IOs: imported IOs without an entity.

        Those are an offline extension's IOs while include_offline_extensions is off and IOs of an
        unsupported type (io_has_entity). HA expects no command for them, and the ones Comexio has
        stay as they are: grouped under their IO's key, then dropped, so they are neither checked
        nor reported as orphans a delta sync would delete — with the extension back online or the
        option turned on, the same command serves the IO again, wiring included. A Fast-Track
        recreate uploads no command for them; it runs only once Comexio let the class's device be
        deleted, which it refuses while a command is wired, so only unwired ones go.
        """
        held_map = {key: {"name": name} for key, _io, name in self._io_audit_entries(final_data) if key not in ha_map}
        com_map = _build_com_audit_map(com_commands, ha_map | held_map, duplicates)
        held = [key for key in held_map if key in com_map]
        for key in held:
            del com_map[key]
        if held:
            _LOGGER.debug(
                "[%s] Web-IO audit: %d of %d IOs without an entity keep their existing commands",
                self.server_id,
                len(held),
                len(held_map),
            )
        return com_map

    def _update_import_disabled_issues(
        self,
        conf: dict[str, Any],
        disabled_commands: dict[WebioClass, int],
        webio_devices: dict[str, Any],
        marker_titles: dict[int, str],
    ) -> None:
        """Raise or clear the import_disabled repair issue of every Web-IO class.

        Raised for a class whose import is switched off while its Web-IO commands, managed
        plans, trigger pairs, Web-IO device/class or (KNX) resettable bridge markers still
        exist, unless the user chose to ignore that. Left alone after an unreadable config
        scrape (no commands then would look like "all cleaned up" and drop a still valid
        issue), while no plan list was ever read (a plan deleted in Comexio would still
        count), while a sync or cleanup holds _sync_lock (a cleanup's mid-run refresh would
        raise the issue it is just working off again), and while the import flags differ from
        the poll's conf (the reload of that options save re-polls). Nor cleared while the trigger
        plan's snapshot is not known yet; raised on the known leftovers meanwhile, the unknown
        counts shown as such (count_placeholder). The bridge markers count by their "[K<n>]"
        title alone — the cleanup blanks or normalizes each readable one, placed or not, so their count
        is never unknown. marker_titles ({id: title} of every marker) tells KNX bridge markers
        in the trigger plan from plain markers.
        """
        if not self._last_poll_scraped or self._sync_lock.locked():
            return
        active = set(self.active_webio_classes)
        if active != set(active_webio_classes(conf)):
            # An import switched on or off during this poll: disabled_commands were split by the
            # old flags. The options save reloads the entry; its first poll settles the issues.
            _LOGGER.debug(
                "[%s] Import flags changed during this poll — import_disabled issues left alone", self.server_id
            )
            return
        plan_map = self._existing_managed_plans(conf)
        if plan_map is None:
            return
        trigger_sources = self._cached_trigger_sources(plan_map, marker_titles)
        # Every titled bridge marker: the KNX cleanup blanks or normalizes each one (in use or not).
        bridge_markers = len(self._knx_bridge_marker_ids)
        # Read now, not from the poll's conf: Ignore saves without a reload (R2), so a choice made
        # during this poll would otherwise raise the issue again until the next one.
        ignored = set(self.config_entry.options.get(CONF_IMPORT_DISABLED_IGNORED) or [])
        for cls in WEBIO_CLASSES:
            issue_id = import_disabled_issue_id(cls, self.server_id)
            counts = import_disabled_counts(
                cls,
                disabled_commands.get(cls, 0),
                plan_map,
                webio_devices,
                trigger_sources,
                bridge_markers,
            )
            if cls in active or cls.value in ignored:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                continue
            if not any(counts.values()) and self._settle_empty_import_disabled_issue(
                issue_id, _leftovers_unknown(cls, trigger_sources)
            ):
                continue
            _LOGGER.debug(
                "[%s] %s import is switched off, but the server still has %s", self.server_id, cls.value, counts
            )
            async_create_entry_issue(
                self.hass,
                self.config_entry.entry_id,
                issue_id,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_IMPORT_DISABLED,
                translation_placeholders={
                    "server_id": self.server_id,
                    "category": webio_class_label(cls),
                    **{key: count_placeholder(value) for key, value in counts.items()},
                },
                data={"entry_id": self.config_entry.entry_id, "webio_class": cls.value, "counts": counts},
            )

    def _settle_empty_import_disabled_issue(self, issue_id: str, leftovers_unknown: bool) -> bool:
        """Handle an import_disabled issue with no known leftover; False = update it with the new counts.

        Nothing unknown either: cleared. Unknown trigger pairs may be all that is
        left, so a raised issue stays and is updated (its stale counts would read as current,
        the unknown ones show as UNKNOWN_COUNT); they alone never raise a new one.
        """
        if not leftovers_unknown:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return True
        return ir.async_get(self.hass).async_get_issue(DOMAIN, issue_id) is None

    def _known_plan_ids(self) -> set[int] | None:
        """Ids of every plan in Comexio: this poll's $Fubs read, else the last poll's; None if never read."""
        plan_ids = self._polled_plan_ids
        if plan_ids is None and (live_plans := self.live_plan_list()) is not None:
            plan_ids = function_plan_ids(live_plans)
        return plan_ids

    def _existing_managed_plans(self, conf: dict[str, Any]) -> dict[str, Any] | None:
        """The plan_map entries whose plan still exists in Comexio; None while no plan list is known."""
        if (plan_ids := self._known_plan_ids()) is None:
            return None
        existing = {str(fub_id) for fub_id in plan_ids}
        plan_map = conf.get(CONF_FUNCTION_PLAN_PLAN_MAP) or {}
        return {name: fub_id for name, fub_id in plan_map.items() if str(fub_id) in existing}

    def _cached_trigger_sources(
        self, plan_map: dict[str, Any], marker_titles: dict[int, str]
    ) -> dict[int, list[tuple[int, int]]] | None:
        """The shared trigger plan's sources by owning category, from its cached snapshot.

        Empty when no trigger plan exists (plan_map holds only plans still in Comexio); None
        while it exists but its snapshot is not loaded yet (first poll after a reload, before
        the bulk load) — its pairs are unknown then, not zero.
        """
        if (fub_id := plan_map.get(FUNCTION_PLAN_TRIGGER_PLAN_NAME)) is None:
            return {}
        try:
            snapshot = self.function_plan_plans.get(int(fub_id))
        except (TypeError, ValueError):
            _LOGGER.warning("[%s] Trigger plan id %r in the plan map is not a number", self.server_id, fub_id)
            return {}
        if snapshot is None:
            return None
        return trigger_sources_by_category(
            self.api.function_plan_element_refs(snapshot),
            marker_titles,
            {int(cat.fub_module_type) for cat in trigger_pair_categories()},
        )

    def _report_missing_webio_classes(
        self, conf: dict[str, Any], webio_devices: dict[str, Any], final_data: dict[str, Any]
    ) -> bool:
        """Raise a repair issue if a Web-IO class is entirely missing on the server; True if one is.

        Checked directly against the resolved device_id (not "com_map empty") so a half-missing
        setup (e.g. only the Marker class deleted) is still caught — the normal sync_mismatch
        flow would otherwise try to save_single_command against a dev_id of None for that class.
        Only classes the user has opted into (import_conf_key) count as "missing" — an
        opted-out category (e.g. KNX by default) has no Web-IO device on the server by design,
        and flagging that as missing would wipe last_audit_results on every poll (see
        active_webio_classes docstring), and the Quickbus class only with a Quickbus IO
        (required_webio_classes), and no class without a wanted command (_webio_classes_with_commands).
        """
        without_device = [
            cls for cls in required_webio_classes(conf, final_data) if not webio_devices.get(cls, {}).get("device_id")
        ]
        missing_classes = list(self._webio_classes_with_commands(without_device, final_data))
        if not missing_classes:
            return False
        self.last_audit_results = {}
        if not conf.get("audit_ignored", False) and not self.in_sync:
            async_create_entry_issue(
                self.hass,
                self.config_entry.entry_id,
                f"sync_mismatch_{self.server_id}",
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key="missing_webio_class",
                translation_placeholders={
                    "server_id": self.server_id,
                    "missing_classes": ", ".join(webio_class_label(c) for c in missing_classes),
                },
                data={
                    "entry_id": self.config_entry.entry_id,
                    "missing_classes": missing_classes,
                },
            )
        return True

    async def _async_audit_webio_devices(
        self, webio_devices: dict[str, Any], ha_address: str
    ) -> dict[str, dict[str, Any]]:
        """IP/Port Audit, checked independently per Web-IO class.

        Marker and IO devices can in theory drift out of sync with each other. Only the device
        address is audited (the commands' protocol is not yet, see api.build_webio_commands).
        """
        webio_device_audit: dict[str, dict[str, Any]] = {}
        for cls in WEBIO_CLASSES:
            dev = webio_devices.get(cls, {})
            webio_device_audit[cls] = {
                "device_id": dev.get("device_id"),
                "base_id": dev.get("base_id"),
                "device_ip": dev.get("device_ip"),
                "ip_mismatch": await _device_ip_mismatch(
                    self.ha_address, ha_address, dev.get("device_ip"), dev.get("device_id")
                ),
            }
        return webio_device_audit

    def _compare_audit_maps(
        self,
        ha_map: dict[str, dict[str, Any]],
        com_map: dict[str, list[dict[str, Any]]],
        payload_map: dict[str, Any],
        wired_pairs: Mapping[str, WiredSources],
        io_meta_by_key: dict[str, dict[str, Any]],
        managed_io_groups: set[tuple[str, str]],
        mismatches: set[str],
    ) -> dict[str, list[dict[str, Any]]]:
        """Missing, renamed, type-mismatched, unwired and orphaned Web-IO commands, by audit category."""
        found: dict[str, list[dict[str, Any]]] = {
            "type": [],
            "missing": [],
            "rename": [],
            "orphan": [],
            "function_plan_missing": [],
        }
        for key, ha in ha_map.items():
            if key in com_map:
                self._compare_audit_key(
                    key,
                    ha,
                    com_map[key],
                    payload_map,
                    wired_pairs,
                    io_meta_by_key.get(key),
                    managed_io_groups,
                    found,
                    mismatches,
                )
            else:
                found["missing"].append(
                    {"name": ha["name"], "payload": payload_map.get(ha["name"]), "webio_class": classify_audit_key(key)}
                )
                mismatches.add(f"missing_{key}")

        # Find items in Comexio that no longer exist in HA
        for key, com_list in com_map.items():
            if key not in ha_map:
                for com in com_list:
                    _add_audit_orphan(found["orphan"], mismatches, com)
        _flag_contested_renames(found["rename"])
        return found

    def _compare_audit_key(
        self,
        key: str,
        ha: dict[str, Any],
        com_list: list[dict[str, Any]],
        payload_map: dict[str, Any],
        wired_pairs: Mapping[str, WiredSources],
        io_meta: dict[str, Any] | None,
        managed_io_groups: set[tuple[str, str]],
        found: dict[str, list[dict[str, Any]]],
        mismatches: set[str],
    ) -> None:
        """Compare one HA source with the Web-IO commands serving its audit key."""
        # A perfect name match first; otherwise the first command stands for the source.
        best_match = next((com for com in com_list if com["name"] == ha["name"]), com_list[0])
        item = {
            "id": best_match["id"],
            "name": ha["name"],
            # The name the command has in Comexio now: its ledger state moves to the new name. When the rename
            # changes nothing else (same type) the webhook path and protocol stay, so its write needs no Comexio
            # restart (WebhookSecurity.mark_written). A rename that changes the type too saves a new body, which is
            # not verified to push at once, so it counts as a rewrite (rename_changes_type). A rename that is part of
            # an exchange of names is marked afterwards (rename_contested): it cannot tell the ledger whose state
            # it moves.
            "previous_name": best_match["name"],
            "rename_changes_type": best_match.get("type") is None or ha["type"] != best_match["type"],
            "payload": payload_map.get(ha["name"]),
            "webio_class": best_match.get("webio_class") or classify_audit_key(key),
        }
        renamed = ha["name"] != best_match["name"]
        item["rename_contested"] = False  # _flag_contested_renames settles it once every rename is known
        if renamed:
            found["rename"].append(item)
            mismatches.add(f"rename_{key}")
        elif ha["type"] != best_match.get("type"):
            found["type"].append(item)
            mismatches.add(f"type_{key}")
        # Function Plan gap: command exists but is not wired directly to its marker (M-keys) / IO (IO_-keys of
        # managed extensions). Checked for a command still to be renamed too: the rename keeps its webIoId, and a
        # marker whose type changed lost its connection in Comexio together with the rename the user made — the
        # same sync then closes both. The item says so (pending_rename): its Web-IO command still carries the old
        # name until the rename ran, which only a full sync does.
        if gap_item := self._function_plan_gap_item(
            key, ha["name"], best_match, wired_pairs, io_meta, managed_io_groups
        ):
            found["function_plan_missing"].append({**gap_item, "pending_rename": True} if renamed else gap_item)
            mismatches.add(f"{_PLAN_GAP_MISMATCH_PREFIX}{key}")

        # All other commands pointing to this key are duplicates -> Orphans
        for com in com_list:
            if com != best_match:
                _add_audit_orphan(found["orphan"], mismatches, com)

    def _function_plan_dangling_items(
        self,
        final_data: dict[str, Any],
        wired: Mapping[str, WiredSources],
        has_active_plan: bool,
        managed_io_groups: set[tuple[str, str]],
        mismatches: set[str],
        wiring_gap_keys: Collection[str] = (),
    ) -> list[dict[str, Any]]:
        """Function Plan debris: source elements left in a managed plan without their Web-IO counterpart.

        Marker/KNX/1-Wire/IO elements stay behind after their WebIO counterpart was removed (e.g.
        directly in Comexio Studio) without also removing the wired source element — invisible to
        every Web-IO check since those all pivot on webio_commands/ha_map, never the raw plan
        elements themselves.

        wiring_gap_keys: audit keys ("M220", "QB211", "IO_Ext1_I1") of the sources whose Web-IO command is not
        wired anywhere (the gap check of _compare_audit_key). The element of such a source is no debris while
        it is the only one: it is a wiring gap that the sync closes by reconnecting the element (Comexio cuts
        the connection of a marker whose type changed, and the element would otherwise be deleted and the gap
        found only by the next poll). A source with several unconnected elements (in several plans, or twice in
        one) has a duplicate: that stays debris, the cleanup removes every unconnected element of it and the
        wiring places a fresh one. A source whose pair is wired in one plan keeps its unconnected duplicate in
        another as debris as well.
        """
        items: list[dict[str, Any]] = []
        if has_active_plan:
            for cat in _RANGE_CATEGORIES:
                names_by_id = {str(item["id"]): item["name"] for item in final_data.get(cat.data_key, [])}
                prefix = cat.audit_key_prefix
                dangling = self._dangling_source_ids(cat.fub_module_type, *wired[cat.fub_module_type])
                for rid, fub_ids in dangling.items():
                    if _closed_by_rewiring(f"{prefix}{rid}", fub_ids, wiring_gap_keys):
                        continue
                    items.append(
                        {"name": names_by_id.get(rid, f"{prefix}{rid}"), "ref_id": rid, "webio_class": cat.key}
                    )
                    mismatches.add(f"function_plan_dangling_{prefix}{rid}")
        if managed_io_groups:
            wired_io, connected_io = wired[_REF_TYPE_IO]
            items.extend(
                self._dangling_io_items(
                    final_data, wired_io, connected_io, managed_io_groups, mismatches, wiring_gap_keys
                )
            )
        return items

    def _dangling_io_items(
        self,
        final_data: dict[str, Any],
        wired_io: set[tuple[str, str]] | None,
        connected_io: set[str] | None,
        managed_io_groups: set[tuple[str, str]],
        mismatches: set[str],
        wiring_gap_keys: Collection[str] = (),
    ) -> list[dict[str, Any]]:
        """IO part of _function_plan_dangling_items: debris of every IO plan kind with a managed member."""
        # io_all (not "io"): inactive IOs are excluded from "io" but can still sit as
        # debris in a plan (e.g. the extension was deactivated after the wiring was cut),
        # so resolving against "io" alone silently fell back to a bare "IO#<ref_id>" label.
        io_by_id = {str(io["id"]): io for io in final_data["io_all"]}
        managed_kinds = {label for label, _member in managed_io_groups}
        items: list[dict[str, Any]] = []
        for rid, fub_ids in self._dangling_source_ids("1", wired_io, connected_io).items():
            io = io_by_id.get(rid)
            if io and _closed_by_rewiring(_io_gap_key(io), fub_ids, wiring_gap_keys):
                continue
            kind = self._dangling_io_kind(io, fub_ids)
            if kind.label not in managed_kinds:
                # Its kind has no managed member: no sync pass of its class would remove it.
                _LOGGER.debug(
                    "[%s] Dangling IO%s in plans %s not reported: no %s member is managed",
                    self.server_id,
                    rid,
                    fub_ids,
                    kind.label,
                )
                continue
            name = io_plan_label(io) if io else f"IO#{rid}"
            # The class whose sync pass removes the debris: a Quickbus IO's commands live in the
            # Quickbus class, which may be synced while the IO class is opted out.
            cls = WEBIO_CLASS_QUICKBUS if kind is IO_PLAN_KIND_QUICKBUS else WEBIO_CLASS_IO
            items.append({"name": name, "ref_id": rid, "webio_class": cls})
            mismatches.add(f"function_plan_dangling_IO{rid}")
        return items

    def _dangling_io_kind(self, io: Mapping[str, Any] | None, fub_ids: list[int]) -> IoPlanKind:
        """Kind of a dangling IO element: from the IO itself, else (IO gone) from the plan it sits in."""
        if io:
            return IO_PLAN_KIND_QUICKBUS if io.get("quickbus") else IO_PLAN_KIND_IO
        in_qb_plan = any(
            (plan := self.managed_column_plan(fub_id)) and plan[0] is IO_PLAN_KIND_QUICKBUS for fub_id in fub_ids
        )
        return IO_PLAN_KIND_QUICKBUS if in_qb_plan else IO_PLAN_KIND_IO

    def _audit_trigger_constructs(
        self, final_data: dict[str, Any], mismatches: set[str]
    ) -> tuple[dict[int, list[int]], dict[int, list[int]]]:
        """Trigger markers/KNX objects ([TRIG]/[TP]): (missing, orphaned) self-reset constructs by ref_type.

        Independent of the Web-IO comparison — the source's own Web-IO wiring is audited
        exactly like any other marker/KNX object (missing_items etc.); this only checks the
        separate Marker+Flanke self-reset construct, shared verbatim by KNX triggers.
        """
        trigger_audit_result = self._audit_all_trigger_pairs(self._trigger_ids_by_ref(final_data))
        if trigger_audit_result is None:
            # Trigger plan exists but its data has not landed in the bulk snapshot yet —
            # defer the whole trigger check to the next cycle rather than misread an
            # unloaded plan as "every trigger source unwired" (same partial-snapshot
            # guard #78 added for the generic Web-IO wiring check).
            self._lp_missing_recheck_pending = True
            return {}, {}
        missing_by_ref, orphan_by_ref = trigger_audit_result
        for kind, by_ref in (("missing", missing_by_ref), ("orphan", orphan_by_ref)):
            for ref_type, ids in by_ref.items():
                prefix = category_by_fub_module_type(ref_type).audit_key_prefix
                mismatches.update(f"function_plan_trigger_{kind}_{prefix}{mid}" for mid in ids)
        return missing_by_ref, orphan_by_ref

    def _log_audit_summary(self, mismatches: set[str], *, plan_audit_known: bool = True) -> None:
        """AUDIT SUMMARY LOGGING of last_audit_results — only when the result changed since the last poll."""
        if not mismatches:
            if self.last_summary_hash is not None:
                _LOGGER.info("[%s] Audit successful: All systems are 100%% in sync!", self.server_id)
            self.last_summary_hash = None
            self._last_logged_mismatches = frozenset()
            return

        audit = self.last_audit_results
        # Create a simple string representation to detect changes
        current_summary_content = (
            f"{len(audit['type'])}-{len(audit['missing'])}-{len(audit['rename'])}"
            f"-{len(audit['orphan'])}-{audit['ip_mismatch']}-{len(audit['function_plan_missing'])}"
            f"-{len(audit['function_plan_dangling'])}-{_count_by_ref(audit['function_plan_trigger_missing'])}"
            f"-{_count_by_ref(audit['function_plan_trigger_orphan'])}-{len(audit['knx_bridge_missing'])}"
            f"-{len(audit['knx_bridge_loopback_missing'])}-{len(audit['cleanup_entities'])}"
        )
        # Only log details if the audit result differs from the previous run. The counts alone
        # miss one item replaced by another, so the mismatch keys (item identities) count too.
        mismatch_keys = frozenset(mismatches)
        if self.last_summary_hash == current_summary_content and self._last_logged_mismatches == mismatch_keys:
            return
        self.last_summary_hash = current_summary_content
        self._last_logged_mismatches = mismatch_keys
        self._log_audit_details(len(mismatches))
        if not plan_audit_known:
            _LOGGER.warning(
                "[%s] Function plan findings unknown: the plan list has unreadable entries, so the plan "
                "counts above are not judged",
                self.server_id,
            )

    def _log_audit_details(self, mismatch_count: int) -> None:
        """The consolidated warning plus the per-category audit summary of last_audit_results."""
        audit = self.last_audit_results
        trigger_missing = audit["function_plan_trigger_missing"]
        trigger_orphan = audit["function_plan_trigger_orphan"]
        ip_mismatch = audit["ip_mismatch"]
        mismatched_ips = {cls: v["device_ip"] for cls, v in audit["webio_devices"].items() if v["ip_mismatch"]}

        # Consolidated warning for the Home Assistant log overview — names every category that
        # adds to mismatch_count, so the parts always add up to the total.
        _LOGGER.warning(
            "[%s] Comexio Audit Mismatch: %d issues detected (Type:%d, Missing:%d, "
            "Renames:%d, Orphans:%d, IP:%d, Cleanup:%d, Not wired:%d, Plan debris:%d, Trigger gaps:%d, "
            "Trigger orphans:%d, KNX bridges:%d, KNX loopback:%d)",
            self.server_id,
            mismatch_count,
            len(audit["type"]),
            len(audit["missing"]),
            len(audit["rename"]),
            len(audit["orphan"]),
            1 if ip_mismatch else 0,
            len(audit["cleanup_entities"]),
            len(audit["function_plan_missing"]),
            len(audit["function_plan_dangling"]),
            _count_by_ref(trigger_missing),
            _count_by_ref(trigger_orphan),
            len(audit["knx_bridge_missing"]),
            len(audit["knx_bridge_loopback_missing"]),
        )
        if ip_mismatch:
            _LOGGER.warning(
                "[%s] Server address mismatch: HA=%s, Comexio=%s", self.server_id, audit["ha_address"], mismatched_ips
            )

        # Consolidated audit summary with details for each category; the first four are
        # always listed, the others only when they have items.
        _LOGGER.info("=== %s COMEXIO AUDIT SUMMARY [%s] ===", ICON_WARNING, self.server_id)
        sections = (
            (ICON_FIX, "Type-Mismatches", "type", True),
            (ICON_ADD, "Missing Webhooks", "missing", True),
            (ICON_RENAME, "Renames", "rename", True),
            (ICON_DELETE, "Orphans", "orphan", True),
            (ICON_LINK, "Not wired in Function Plan", "function_plan_missing", False),
            (ICON_DELETE, "Function Plan debris", "function_plan_dangling", False),
            (ICON_LINK, "KNX objects without bridge Marker", "knx_bridge_missing", False),
            (ICON_LINK, "KNX bridges without API-Loopback fan-out", "knx_bridge_loopback_missing", False),
        )
        for icon, label, result_key, always in sections:
            if always or audit[result_key]:
                _log_audit_items(icon, label, audit[result_key])

        if cleanup := audit["cleanup_entities"]:
            _LOGGER.info(
                "%s Ignored sources to clean up (%d): %s",
                ICON_DELETE,
                len(cleanup),
                ", ".join(f"{cls_val}/{source_id}" for cls_val, source_id in sorted(cleanup)),
            )
        if trigger_missing:
            _LOGGER.info(
                "%s Trigger markers not wired (%d): %s",
                ICON_LINK,
                _count_by_ref(trigger_missing),
                _format_by_ref(trigger_missing),
            )
        if trigger_orphan:
            _LOGGER.info(
                "%s Orphaned trigger constructs (%d): %s",
                ICON_DELETE,
                _count_by_ref(trigger_orphan),
                _format_by_ref(trigger_orphan),
            )
        if ip_mismatch:
            _LOGGER.info(
                "%s IP/Port Mismatch: Comexio expects %s, but HA is at %s",
                ICON_NETWORK,
                mismatched_ips,
                audit["ha_address"],
            )
        _LOGGER.info("========================================")

    def _update_sync_mismatch_issue(
        self,
        mismatches: set[str],
        ha_map: dict[str, dict[str, Any]],
        com_map: dict[str, list[dict[str, Any]]],
        io_meta_by_key: dict[str, dict[str, Any]],
        *,
        plan_audit_known: bool = True,
    ) -> None:
        """Manage the sync_mismatch repair issue in the Home Assistant UI from last_audit_results.

        plan_audit_known False: the plan findings are unknown, so the open repair's are kept, not zeroed.
        """
        open_counts, open_detail = ({}, None) if plan_audit_known else self._open_plan_findings()
        if not mismatches and not any(open_counts.get(bucket) for bucket in _PLAN_AUDIT_BUCKETS):
            ir.async_delete_issue(self.hass, DOMAIN, f"sync_mismatch_{self.server_id}")
            return
        audit = self.last_audit_results
        ip_count = 1 if audit["ip_mismatch"] else 0
        # A gap whose command still has to be renamed is closed by the full sync only, together with the rename
        # (button._gap_items_for_action): the repair's "wire" option would find nothing to do for it.
        wiring_gaps = [item for item in audit["function_plan_missing"] if not item.get("pending_rename")]
        issue_data_counts = {
            "type": len(audit["type"]),
            "missing": len(audit["missing"]),
            "rename": len(audit["rename"]),
            "orphan": len(audit["orphan"]),
            "ip_mismatch": ip_count,
            "cleanup_entities": len(self._cleanup_entity_ids),
            "cleanup_function_plan_count": self._cleanup_function_plan_count,
            "function_plan_missing": len(wiring_gaps),
            "function_plan_missing_eta_sec": self._function_plan_missing_eta_sec(wiring_gaps),
            # The full sync wires the gaps waiting for a rename as well: its estimate counts them (repairs.py).
            "function_plan_missing_full_eta_sec": self._function_plan_missing_eta_sec(audit["function_plan_missing"]),
            # How many of those wait for their rename: with one of them the repair offers the full sync even when
            # the rename is its only other action, as the rename alone would leave the command unwired.
            "function_plan_waiting_rename": len(audit["function_plan_missing"]) - len(wiring_gaps),
            "function_plan_dangling": len(audit["function_plan_dangling"]),
            "function_plan_trigger_missing": _count_by_ref(audit["function_plan_trigger_missing"]),
            "function_plan_trigger_orphan": _count_by_ref(audit["function_plan_trigger_orphan"]),
            "knx_bridge_missing": len(audit["knx_bridge_missing"]),
            "knx_bridge_loopback_missing": len(audit["knx_bridge_loopback_missing"]),
            "all": len(mismatches),
        }
        missing_detail: dict[str, Any] | None = self._function_plan_missing_detail(wiring_gaps, ha_map, io_meta_by_key)
        if open_counts:
            issue_data_counts |= open_counts
            missing_detail = open_detail
        async_create_entry_issue(
            self.hass,
            self.config_entry.entry_id,
            f"sync_mismatch_{self.server_id}",
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="sync_mismatch",
            translation_placeholders={
                "ha_count": str(len(ha_map)),
                "com_count": str(len(com_map)),
                "t_count": str(len(audit["type"])),
                "m_count": str(len(audit["missing"])),
                "r_count": str(len(audit["rename"])),
                "o_count": str(len(audit["orphan"])),
                "i_count": str(ip_count),
                "ce_count": str(len(self._cleanup_entity_ids)),
            },
            data={
                "entry_id": self.config_entry.entry_id,
                "counts": issue_data_counts,
                "function_plan_missing_detail": missing_detail,
                # The address "update_ip" writes, and why it is the automatic one although the options name an
                # external/custom URL (a webhook_url_error key; None when the mode's own URL is used).
                "ha_address": audit.get("ha_address"),
                "address_fallback": audit.get("address_fallback"),
            },
        )

    def _spawn_function_plan_backup_cycle(self) -> None:
        """Load all plan wirings + rotate auto backups in the background.

        Entry-scoped task (cancelled on unload/reload) so neither startup nor the poll cycle is
        blocked by the ~0.5s/plan bulk load. Skip spawning a new task entirely while a previous
        cycle is still running, instead of creating one just to have it return immediately on
        the lock check.
        """
        if not self._function_plan_backup_lock.locked():
            _LOGGER.debug("[%s] Function Plan backup cycle: spawning background task", self.server_id)
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_function_plan_backup_cycle(),
                name=f"comexio_{self.server_id}_function_plan_backup",
            )
        else:
            _LOGGER.debug("[%s] Function Plan backup cycle: NOT spawned — lock already held", self.server_id)

    async def _async_function_plan_backup_cycle(self) -> None:
        """Load all plan wirings and rotate auto backups (runs as entry-scoped background task)."""
        if self._function_plan_backup_lock.locked():
            _LOGGER.debug("[%s] Function Plan backup cycle skipped: previous run still in progress", self.server_id)
            return
        try:
            async with asyncio.timeout(FUNCTION_PLAN_BACKUP_CYCLE_TIMEOUT_SEC):
                await self._async_function_plan_backup_cycle_locked()
        except TimeoutError:
            _LOGGER.warning(
                "[%s] Function Plan backup cycle aborted after %ss — lock released, will retry next poll",
                self.server_id,
                FUNCTION_PLAN_BACKUP_CYCLE_TIMEOUT_SEC,
            )
            if self._bulk_load_pending:
                # A load that never returns stops the auto backups as surely as one that fails.
                self._bulk_load_pending = False
                self._track_bulk_load_result(f"timed out after {FUNCTION_PLAN_BACKUP_CYCLE_TIMEOUT_SEC}s")

    async def _async_function_plan_backup_cycle_locked(self) -> None:
        """Body of the backup cycle, bounded by the outer timeout in the caller."""
        async with self._function_plan_backup_lock:
            if self._auto_backup_pauses:
                # Before the reset below: a skipped cycle leaves the last result shown as it is.
                _LOGGER.debug("[%s] Function Plan backup cycle skipped: a restore is in progress", self.server_id)
                return
            # Reset up front so a failed/empty cycle never leaves a stale result from a
            # previous poll behind — ComexioPlanChangedSensor must reflect *this* cycle only.
            self.last_changed_plans = []
            pause_generation = self._auto_backup_pause_generation
            requested = function_plan_ids(self.api.fub_data)
            names_at_load = self._existing_plan_names(requested)
            load_error: str | None = None
            # Reset after the try, not in a finally: the cycle timeout's handler must still see it set.
            self._bulk_load_pending = True
            try:
                # strict: an entry without an elements collection is a broken answer, not an empty plan
                # (Comexio sends an empty plan as "elements": []) — left out, it is reported, not saved empty.
                loaded = await self.api.function_plan_load_all_plans(strict=True, raise_errors=True)
            except ComexioError as err:
                _LOGGER.warning(
                    "[%s] Function Plan bulk load failed: %s — keeping the plans still listed", self.server_id, err
                )
                loaded = {}
                load_error = str(err) or type(err).__name__
            except Exception as err:
                _LOGGER.exception(
                    "[%s] Function Plan bulk load failed — keeping the plans still listed", self.server_id
                )
                loaded = {}
                load_error = f"unexpected {type(err).__name__}, see the log"
            self._bulk_load_pending = False
            load_failed = load_error is not None
            self._track_bulk_load_result(load_error)
            if not load_failed:
                self._track_omitted_plans(requested - loaded.keys())
            plans = self._drop_plans_deleted_meanwhile(loaded)
            if not plans:
                if not load_failed and self.live_plan_list():
                    # It left every listed plan out: the wirings kept for the audits are no full snapshot anymore.
                    self._function_plan_snapshot_from_bulk = False
                # A failed load is logged above, and plans all deleted meanwhile are no fault.
                await self._async_finish_cycle_without_plans(reason_known=load_failed or bool(loaded))
                return
            # The load could not deliver a plan created meanwhile (e.g. a managed plan seeded by a sync).
            self.function_plan_plans = {**self._plans_added_meanwhile(requested), **plans}
            self._function_plan_snapshot_from_bulk = True
            self.reference_monitor.check_plans(self.function_plan_plans)
            await self._async_recheck_after_snapshot_update()
            fub_data = self.api.fub_data
            plan_format = self._current_plan_format(fub_data)
            if self._auto_backup_held_back(pause_generation):
                # The load may hold a plan the restore just rewrote: stored now, it would duplicate
                # the snapshot async_mark_restored promotes. The next cycle catches up.
                _LOGGER.debug("[%s] Function Plan auto backup skipped: a restore ran meanwhile", self.server_id)
            else:
                steady = self._plans_named_as_at_load(plans, names_at_load)
                await self._async_follow_plan_renames(
                    steady, fub_data, lambda: self._auto_backup_held_back(pause_generation)
                )
                await self._async_auto_backup_plans(steady, fub_data, plan_format, pause_generation)
            try:
                # A restore since the format was read may have changed it: backfill next cycle.
                await self.function_plan_backup.async_backfill_paper_metadata(
                    fub_data, plan_format, held_back=lambda: self._auto_backup_held_back(pause_generation)
                )
            except Exception:
                _LOGGER.exception("[%s] Function Plan paper/DPI backfill failed", self.server_id)
            try:
                await self.function_plan_backup.async_backfill_block_keys()
            except Exception:
                _LOGGER.exception("[%s] Function Plan block-key backfill failed", self.server_id)
            await self._async_audit_orphaned_backups()
            # Refresh diagnostic entities (backup summary sensor) without a full data update
            self.async_update_listeners()

    async def _async_auto_backup_plans(
        self,
        plans: dict[int, dict],
        fub_data: dict,
        plan_format: dict[str, tuple[str, int, str]],
        pause_generation: int,
    ) -> None:
        """Rotate the auto backups of the freshly loaded plans (failures are logged, never raised)."""
        markers_by_id, webio_by_id, ios_by_id = self.function_plan_label_maps()
        try:
            self.last_changed_plans = await self.function_plan_backup.async_auto_backup(
                plans,
                fub_data,
                plan_format=plan_format,
                comexio_version=self.api.comexio_version,
                markers_by_id=markers_by_id,
                webio_by_id=webio_by_id,
                ios_by_id=ios_by_id,
                block_settings=self.api.block_settings,
                module_configs=self.api.module_configs,
                # Asked again after the store's awaits: a restore may start in between.
                held_back=lambda: self._auto_backup_held_back(pause_generation),
            )
            await self._async_refresh_service_descriptions()
        except Exception:
            _LOGGER.exception("[%s] Function Plan auto backup failed", self.server_id)

    async def _async_follow_plan_renames(
        self, plans: dict[int, dict], fub_data: dict, held_back: Callable[[], bool]
    ) -> None:
        """Follow every plan renamed in Comexio: same ID, its old name gone, its content its old name's last backup.

        The old name's backups move to the new name and a watchdog pick follows (_async_follow_rename), instead
        of an orphaned chain beside a new one. Equal content on the same ID is taken as one plan's history, also
        for a plan deleted and rebuilt identically (merging those chains loses nothing). Called before the auto
        backup: the followed chain already holds the plan's content, so no duplicate snapshot takes a slot.
        held_back: a restore started meanwhile; the next cycle follows the rest. A rename whose backups did not
        move before (_rename_move_pending) is followed again, see _rename_sources.
        """
        if not isinstance(fub_data, dict):
            _LOGGER.debug("[%s] Function Plan rename check skipped: no plan list", self.server_id)
            return
        self._forget_stale_rename_state(plans, fub_data)
        for fub_id, plan_data in plans.items():
            if held_back():
                return
            try:
                # An unreadable entry ("07", or an Id other than its key) names no plan of this ID.
                live_name = function_plan_info(fub_data, fub_id).get("Name")
                if not live_name:
                    continue
                for old_name in self._rename_sources(fub_id, live_name, plan_data):
                    if held_back():
                        return
                    await self._async_follow_rename(fub_id, old_name, live_name)
            except Exception:
                # One plan's failure leaves the others' renames and the auto backup running.
                _LOGGER.exception("[%s] Function Plan rename check of ID %s failed", self.server_id, fub_id)

    def _plans_named_as_at_load(self, plans: dict[int, dict], names_at_load: dict[int, str]) -> dict[int, dict]:
        """The loaded plans still named as before their load; the others wait for the next backup cycle.

        Renamed or reused meanwhile, a plan's loaded content and its current name may belong to different
        plans: matched against the old name's backups, the content would move them to a stranger, and its
        auto backup would store it under the stranger's name.
        """
        names_now = self._existing_plan_names(plans)
        steady = {fub_id: plan for fub_id, plan in plans.items() if names_now.get(fub_id) == names_at_load.get(fub_id)}
        if skipped := sorted(plans.keys() - steady.keys()):
            _LOGGER.debug(
                "[%s] Function Plan IDs %s were renamed during the bulk load: backed up next cycle",
                self.server_id,
                skipped,
            )
        return steady

    def _forget_stale_rename_state(self, plans: dict[int, dict], fub_data: dict) -> None:
        """Forget rename failures no longer pending (renamed again, plan gone) and noted moves of deleted plans."""
        # A failure noted for a rename no longer pending logs afresh next time.
        live = {(fub_id, fub.get("Name")) for fub_id in plans if (fub := function_plan_info(fub_data, fub_id))}
        self._rename_follow_failed = {key for key in self._rename_follow_failed if (key[0], key[2]) in live}
        # An empty plan list decides nothing, nor one with an unreadable entry: it may be the plan ("05" for 5).
        if fub_data and not unreadable_plan_keys(fub_data):
            for fub_id, old_name in [key for key in self._rename_move_pending if str(key[0]) not in fub_data]:
                self._drop_rename_move_pending(fub_id, old_name, "the plan is gone from Comexio")

    def _rename_sources(self, fub_id: int, live_name: str, plan_data: dict | None) -> list[str]:
        """The former names whose backups move to live_name: renamed by content, and earlier moves not done.

        A noted move (_rename_move_pending) follows without comparing content only while the ID holds the name
        its pick took (unless HA manages the old name on that ID), or its old name again (only the pick goes
        back): the plan may have been edited since. Under any other name its content must match as for any
        rename; otherwise the ID may hold another plan by now and the backups stay with the old name, listed
        as orphaned backups.
        """
        sources = (
            set(self._renamed_from(fub_id, live_name, plan_hash(plan_data)))
            if plan_data is not None and plan_has_elements(plan_data)
            else set()
        )
        # Collected first: dropping an entry changes _rename_move_pending.
        noted = [
            (old_name, pick_name)
            for (pending_id, old_name), pick_name in self._rename_move_pending.items()
            if pending_id == fub_id and old_name not in sources
        ]
        for old_name, pick_name in noted:
            if live_name == old_name or (live_name == pick_name and not self._managed_under(fub_id, old_name)):
                sources.add(old_name)
            elif live_name == pick_name:
                self._drop_rename_move_pending(fub_id, old_name, f"HA manages '{one_line(old_name)}' on that ID")
            else:
                reason = f"ID {fub_id} holds '{one_line(live_name)}' with other content by now"
                self._drop_rename_move_pending(fub_id, old_name, reason)
        return sorted(sources)

    def _drop_rename_move_pending(self, fub_id: int, old_name: str, reason: str) -> None:
        """Give up a noted backup move: its backups stay with old_name (orphaned backups), warned once."""
        pick_name = self._rename_move_pending.pop((fub_id, old_name), None)
        if pick_name is None:
            return
        _LOGGER.warning(
            "[%s] The backups of function plan '%s' (ID %s) no longer follow its rename to '%s' (%s); they stay "
            "listed as orphaned backups",
            self.server_id,
            one_line(old_name),
            fub_id,
            one_line(pick_name),
            reason,
        )

    def _managed_under(self, fub_id: int, name: str) -> bool:
        """Whether HA manages plan fub_id under name (plan_map)."""
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        return isinstance(raw_map, dict) and str(raw_map.get(name)) == str(fub_id)

    def _renamed_from(self, fub_id: int, live_name: str, current_hash: str) -> list[str]:
        """The former names of plan fub_id: backed up under that ID, newest auto backup holding current_hash.

        A name HA manages the plan under (plan_map) is left out: HA's own plans are renamed only by HA, and
        the managed-plan audit reports one renamed in Comexio.
        """
        backups = self.function_plan_backup
        matches = [
            old_name
            for old_name in sorted(backups.plan_names_for_fub_id_sync(fub_id) - {live_name})
            if backups.newest_auto_hash_sync(fub_id, old_name) == current_hash
        ]
        return [old_name for old_name in matches if not self._managed_under(fub_id, old_name)]

    def _backups_move_refused(self) -> bool:
        """Whether a sync, reload, restore or plan edit runs — no backups move meanwhile (refuse_while_plans_busy)."""
        return (
            self._sync_lock.locked()
            or self.in_sync
            or self.unloading
            or self._restore_lock.locked()
            or self.plan_edits_running
        )

    async def _async_follow_rename(self, fub_id: int, old_name: str, new_name: str) -> bool | None:
        """Swap plan old_name's watchdog pick to new_name, its rename, and move its backups along.

        True when followed; False when the ID no longer holds new_name; None to try again later: a sync,
        restore or plan edit runs, or the pick swap or the move failed. The pick swaps first and is never put
        back: a failed swap moves nothing; a failed or cancelled move is noted (_rename_move_pending) and the
        backup cycle moves the backups on (_rename_sources), the pick along. new_name equal to old_name
        (renamed back before the move) only takes the pick back. Runs as a plan edit, so no restore moves the
        same backups meanwhile.
        """
        attempt = (fub_id, old_name, new_name)
        if self._backups_move_refused():
            _LOGGER.debug(
                "[%s] Rename of ID %s to '%s' waits: plans are busy", self.server_id, fub_id, one_line(new_name)
            )
            return None
        if self._existing_plan_names([fub_id]).get(fub_id) != new_name:
            self._forget_rename_follow_failed(attempt)
            return False
        pick_name = self._followed_pick_name(fub_id, old_name)
        swapped = pick_name not in (None, new_name)
        with self.plan_edit():
            if swapped and pick_name is not None:
                try:
                    self._swap_watch_pick(fub_id, pick_name, new_name)
                except Exception:
                    self._log_rename_follow_failed(attempt, "its watchdog pick could not take the new name")
                    return None
            moved = await self._async_move_renamed_backups(attempt)
        if moved is None:
            return None
        self._rename_move_pending.pop((fub_id, old_name), None)
        self._forget_rename_follow_failed(attempt)
        _LOGGER.info(
            "[%s] Function plan '%s' (ID %s) was renamed to '%s' in Comexio: %d backup(s)%s follow",
            self.server_id,
            one_line(old_name),
            fub_id,
            one_line(new_name),
            moved,
            " and its watchdog pick" if swapped else "",
        )
        return True

    async def _async_move_renamed_backups(self, attempt: tuple[int, str, str]) -> int | None:
        """Move a renamed plan's backups; None when that failed (noted for the backup cycle, logged)."""
        fub_id, old_name, new_name = attempt
        if old_name == new_name:
            return 0
        try:
            return await self.function_plan_backup.async_rename_identity(fub_id, old_name, new_name)
        except asyncio.CancelledError:
            self._rename_move_pending[(fub_id, old_name)] = new_name
            _LOGGER.warning(
                "[%s] Moving the backups of renamed function plan '%s' (ID %s) to '%s' was cancelled; the next "
                "backup cycle tries again",
                self.server_id,
                one_line(old_name),
                fub_id,
                one_line(new_name),
            )
            raise
        except Exception:
            self._rename_move_pending[(fub_id, old_name)] = new_name
            self._log_rename_follow_failed(attempt, "moving its backups failed; the next backup cycle tries again")
            return None

    def _followed_pick_name(self, fub_id: int, old_name: str) -> str | None:
        """The watchdog pick a rename of old_name carries along: old_name, or the name an earlier follow gave it."""
        return next(
            (
                name
                for name in (old_name, self._rename_move_pending.get((fub_id, old_name)))
                if name is not None and self._pick_present(fub_id, name)
            ),
            None,
        )

    def _log_rename_follow_failed(self, attempt: tuple[int, str, str], what: str) -> None:
        """Log a failed rename follow-up: retried every check and cycle, its traceback once per kind, then debug."""
        fub_id, old_name, new_name = attempt
        key = (*attempt, what)
        if key in self._rename_follow_failed:
            _LOGGER.debug(
                "[%s] Following the rename of '%s' (ID %s) to '%s' failed again: %s",
                self.server_id,
                one_line(old_name),
                fub_id,
                one_line(new_name),
                what,
            )
            return
        self._rename_follow_failed.add(key)
        _LOGGER.exception(
            "[%s] Function plan '%s' (ID %s) was renamed to '%s', but %s",
            self.server_id,
            one_line(old_name),
            fub_id,
            one_line(new_name),
            what,
        )

    def _forget_rename_follow_failed(self, attempt: tuple[int, str, str]) -> None:
        """A rename follow-up came to an end: a later failure of the same rename logs its traceback again."""
        self._rename_follow_failed = {key for key in self._rename_follow_failed if key[:3] != attempt}

    @contextlib.contextmanager
    def pause_auto_backup(self) -> Iterator[None]:
        """Hold the automatic backup back while a restore rewrites a plan; resumed afterwards in any case.

        An auto backup between the restore's run_fup and async_mark_restored would store the
        restored content as an extra auto entry and push an older one out of the auto slots.
        """
        self._auto_backup_pauses += 1
        self._auto_backup_pause_generation += 1
        try:
            yield
        finally:
            self._auto_backup_pauses -= 1

    @contextlib.contextmanager
    def plan_edit(self) -> Iterator[None]:
        """Mark a plan edit as running until it ends — a restore, sync, uninstall cleanup, bus-load
        cascade or another plan edit refuses to start meanwhile, and a reload waits for it.

        Entered right after the edit's last refuse_while_plans_busy check, with no await in
        between: one of those starting after that check sees the mark, so they never overlap.
        """
        self._plan_edits_running += 1
        self._plan_edits_done.clear()
        try:
            yield
        finally:
            self._plan_edits_running -= 1
            if not self._plan_edits_running:
                self._plan_edits_done.set()

    @property
    def plan_edits_running(self) -> bool:
        """Whether a plan edit (see plan_edit) is running."""
        return self._plan_edits_running > 0

    async def async_wait_for_plan_edits(self) -> None:
        """Wait until no plan edit runs — a reload closes the API session under the edit's requests.

        Awaited with _sync_lock held, so no plan edit or bus-load cascade starts meanwhile.
        """
        if self._plan_edits_running:
            _LOGGER.info("[%s] Reload waits for the running function plan edit to finish", self.server_id)
            await self._plan_edits_done.wait()

    @contextlib.asynccontextmanager
    async def restores_held_off(self) -> AsyncIterator[None]:
        """Wait for a running function plan restore, then keep new ones out — around a reload.

        A reload tears the coordinator down and closes the API session, so one landing mid-restore
        kills the restore's remaining Comexio requests ("Session is closed", seen live 2026-10-13
        when a sync finished during a copy-restore: the copy was left half built). A restore
        started meanwhile is rejected as already running instead of starting against the
        coordinator being torn down. Lock order: callers that hold _sync_lock take this after it;
        a restore never waits for _sync_lock while it holds _restore_lock (see its reload).
        """
        if self._restore_lock.locked():
            _LOGGER.info("[%s] Reload waits for the running function plan restore to finish", self.server_id)
            if self.in_sync and not self.sync_error and not self.sync_failed_writes:
                self.sync_progress_text = "Waiting for the running function plan restore before reloading…"
                self.async_update_listeners()
        async with self._restore_lock:
            self._restores_held_for_reload = True
            try:
                yield
            finally:
                self._restores_held_for_reload = False

    async def async_wait_before_unload(self) -> None:
        """Let a running sync, function plan restore and plan edits finish before the entry unloads.

        For a reload that bypasses async_reload_entry — HA's own "Reload" in the UI, or an
        options save by HA itself: unloading closes the API session, and a restore cut off there
        leaves a half-built plan ("Session is closed", seen live 2026-10-14: an empty copy); a
        sync cut off there leaves its Web-IO writes half done. A reload through
        async_reload_entry already waited and holds the restores off, so it skips this. Bounded
        by FUNCTION_PLAN_UNLOAD_WAIT_SEC: an unload that never ends would block HA.

        It watches the locks instead of queueing for them: a reload through async_reload_entry
        (or a sync's closing one) queued first would get the lock next and then wait for HA's
        setup lock, which this unload holds; both would wait for each other until the timeout.
        Once such a reload holds the restores off, the sync or restore is over and this unload
        goes ahead. From here on no sync, restore, plan edit or plan start begins (unloading):
        one starting after the wait would lose the session mid-way.
        """
        self.unloading = True
        if self._restores_held_for_reload:
            return
        try:
            async with asyncio.timeout(FUNCTION_PLAN_UNLOAD_WAIT_SEC):
                if self._unload_must_wait():
                    _LOGGER.info(
                        "[%s] Unload waits for the running sync or function plan restore to finish", self.server_id
                    )
                while self._unload_must_wait():
                    await asyncio.sleep(FUNCTION_PLAN_UNLOAD_POLL_SEC)
                await self.async_wait_for_plan_edits()
        except TimeoutError:
            _LOGGER.warning(
                "[%s] Unloading although a sync, function plan restore or plan edit still runs after %s s; it may "
                "be left unfinished — check the Web-IO sync status and the plan in Comexio Studio",
                self.server_id,
                FUNCTION_PLAN_UNLOAD_WAIT_SEC,
            )

    def _unload_must_wait(self) -> bool:
        """Whether a sync (or cleanup) or a restore runs that no reload holding the restores off has ended yet."""
        # An OS update holds the sync lock for many minutes and Comexio installs it on its own: not waited for.
        sync_locked = self._sync_lock.locked() and not self.os_update_hint.installing
        busy = self.in_sync or sync_locked or self._restore_lock.locked()
        return busy and not self._restores_held_for_reload

    def _auto_backup_held_back(self, generation: int) -> bool:
        """Whether a restore runs now or ran since the backup cycle read `generation`."""
        return bool(self._auto_backup_pauses) or generation != self._auto_backup_pause_generation

    def _track_bulk_load_result(self, error: str | None) -> None:
        """Count failed bulk loads in a row: notify once when the auto backups have stopped, dismiss on recovery."""
        notification_id = f"comexio_function_plan_bulk_load_{self.server_id}"
        if error is None:
            if self._bulk_load_fail_streak:
                _LOGGER.info(
                    "[%s] Function Plan bulk load works again after %s failed cycle(s)",
                    self.server_id,
                    self._bulk_load_fail_streak,
                )
            # Also with no streak: a reload since the notification started the count afresh.
            persistent_notification.async_dismiss(self.hass, notification_id)
            self._bulk_load_fail_streak = 0
            return
        self._bulk_load_fail_streak += 1
        if self._bulk_load_fail_streak != FUNCTION_PLAN_BULK_LOAD_FAIL_NOTIFY_THRESHOLD:
            return
        _LOGGER.warning(
            "[%s] Function Plan bulk load failed %s times in a row — no automatic backups until it works again",
            self.server_id,
            self._bulk_load_fail_streak,
        )
        persistent_notification.async_create(
            self.hass,
            f"The function plans of Comexio '{self.server_id}' could not be loaded {self._bulk_load_fail_streak} "
            f"times in a row (last error: {error}). No automatic backups are taken until a load works again; "
            "existing backups are kept. Check the connection to Comexio and the Home Assistant log. "
            "This message disappears by itself once a load succeeds.",
            title="Comexio function plan backups stopped",
            notification_id=notification_id,
        )

    def _track_omitted_plans(self, omitted: set[int]) -> None:
        """Count the working bulk loads in a row that left a still-listed plan out: notify, dismiss once all load.

        Comexio skips a plan it cannot deliver (e.g. a malformed entry) without an error, so the load
        counts as working while that plan gets no automatic backup.
        """
        live = self.live_plan_list()
        if live is not None:
            omitted &= function_plan_ids(live)  # a plan deleted meanwhile was not left out
        self._plan_omit_streaks = {fid: self._plan_omit_streaks.get(fid, 0) + 1 for fid in omitted}
        # Rendered, not as ids: a reported plan renamed meanwhile updates the notification too.
        names = ", ".join(
            f"'{one_line(self.api.function_plan_name(fid))}' ({fid})"
            for fid, streak in sorted(self._plan_omit_streaks.items())
            if streak >= FUNCTION_PLAN_OMITTED_NOTIFY_THRESHOLD
        )
        previous, self._omitted_plans_reported = self._omitted_plans_reported, names
        notification_id = f"comexio_function_plan_omitted_{self.server_id}"
        if not names:
            if previous:
                _LOGGER.info("[%s] Function Plan bulk load leaves no listed plan out anymore", self.server_id)
            # Also with nothing reported before: a reload since the notification started the counts afresh,
            # so it may name a plan that loads again. A plan still left out is named again once its count is back.
            persistent_notification.async_dismiss(self.hass, notification_id)
            return
        if names == previous:
            return
        _LOGGER.warning(
            "[%s] Function Plan bulk load left out %s %s times in a row — no automatic backups of them",
            self.server_id,
            names,
            FUNCTION_PLAN_OMITTED_NOTIFY_THRESHOLD,
        )
        persistent_notification.async_create(
            self.hass,
            f"Comexio '{self.server_id}' left these function plans out of at least "
            f"{FUNCTION_PLAN_OMITTED_NOTIFY_THRESHOLD} plan loads in a row: {names}. They get no automatic "
            "backups until Comexio delivers them again; their existing backups are kept. Until then unnamed "
            "markers are read from the stored backups, so one wired only in these plans since may lack its "
            "entity. Check these plans in "
            "Comexio and the Home Assistant log. This message disappears by itself once every plan loads again.",
            title="Comexio function plans left out of backups",
            notification_id=notification_id,
        )

    async def _async_audit_orphaned_backups(self) -> None:
        """Raise or clear the repairs of deleted plans' backups (failures are logged, never raised)."""
        try:
            # Backups of deleted plans are never purged silently: past retention, each
            # one gets a repair where the user deletes or keeps them.
            retention_months = int(
                self.config_entry.options.get(
                    CONF_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS, DEFAULT_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS
                )
            )
            await async_audit_orphaned_backups(
                self.hass,
                entry_id=self.config_entry.entry_id,
                server_id=self.server_id,
                manager=self.function_plan_backup,
                fub_data=self.live_plan_list(),
                cutoff=retention_cutoff(retention_months),
                retention_months=retention_months,
            )
        except Exception:
            _LOGGER.exception("[%s] Function Plan orphaned-backup audit failed", self.server_id)

    async def _async_refresh_service_descriptions(self) -> None:
        """Refresh services.yaml's dynamic dropdowns after a new backup was just captured.

        The callback is registered by services.py (async_setup_services); it may not exist
        yet on the very first backup cycle right after HA startup.
        """
        if refresh := self.hass.data.get(DOMAIN, {}).get("_refresh_service_descriptions"):
            await refresh()

    def _current_plan_format(self, fub_data: dict) -> dict[str, tuple[str, int, str]]:
        """Return {fub_id_str: (paper, dpi, orientation)} for every plan in fub_data whose format is known.

        A plan whose format was not readable (e.g. $Paper did not decode) is left out: the
        backups then neither store a guessed format nor take the guess for a format change.
        """
        return {
            key: fmt
            for key in fub_data
            if (fub_id := function_plan_id(key)) is not None
            and (fmt := self.api.get_fub_known_format(fub_id)) is not None
        }

    async def async_function_plan_change_backup(
        self, fub_id: int, operation: str, plan_data: dict | None = None
    ) -> None:
        """Store a pre-mutation snapshot of one plan. Never raises — a failed backup
        is logged loudly but must not block the operation itself."""
        try:
            if plan_data is None:
                plan_data = await self.api.function_plan_load_elements(fub_id)
            if not plan_data:
                _LOGGER.warning("[%s] Pre-change backup skipped: plan %s could not be loaded", self.server_id, fub_id)
                return
            # Unreadable, or not readably listed while the list has unreadable entries (one may be this plan).
            if not function_plan_info(self.api.fub_data, fub_id) and (
                str(fub_id) in self.api.fub_data or unreadable_plan_keys(self.api.fub_data)
            ):
                _LOGGER.warning(
                    "[%s] Pre-change backup skipped: the plan list entry of plan %s is unreadable",
                    self.server_id,
                    fub_id,
                )
                return
            plan_name = function_plan_info(self.api.fub_data, fub_id).get("Name", str(fub_id))
            # Unknown stays unstored (None) rather than a guessed A4 a restore would then rebuild.
            paper, dpi, orientation = self.api.get_fub_known_format(fub_id) or (None, None, None)
            markers_by_id, webio_by_id, ios_by_id = self.function_plan_label_maps()
            await self.function_plan_backup.async_change_backup(
                fub_id,
                plan_data,
                plan_name,
                operation,
                paper=paper,
                dpi=dpi,
                orientation=orientation,
                comexio_version=self.api.comexio_version,
                markers_by_id=markers_by_id,
                webio_by_id=webio_by_id,
                ios_by_id=ios_by_id,
                block_settings=self.api.block_settings,
                module_configs=self.api.module_configs,
            )
            await self._async_refresh_service_descriptions()
        except Exception:
            _LOGGER.exception(
                "[%s] Pre-change Function Plan backup failed (fub=%s, op=%s)", self.server_id, fub_id, operation
            )

    def get_active_function_plan_fub_id(self) -> int | None:
        """Return the fub_id for the currently selected 'Plan' plan, or None.

        Shared by select.py (backup selector) — kept on the coordinator rather than as a
        free function in an entity-platform module. Parses the fub_id directly out of the
        selector's "<name> (ID <n>)" label (see services.format_plan_label) rather than
        matching on the bare name, since plan names aren't unique in Comexio.

        At startup the select entity is not in the state machine yet (the coordinator's
        first refresh runs before the platforms are set up), so the choice persisted in
        entry.options by the selector is used as the fallback.

        None while the selector shows the orphaned-plans view: that view names no plan, so
        the preview, the plan buttons and services without a fub_id have nothing to act on.
        Audit and sync use get_managed_function_plan_fub_id instead.
        """
        lp_state = self._active_plan_selector_state()
        if not lp_state or lp_state.state in ("unavailable", "unknown"):
            return self.persisted_function_plan_fub_id()
        if lp_state.state == FUNCTION_PLAN_ORPHANED_VIEW_OPTION:
            return None
        if match := _PLAN_LABEL_ID_SUFFIX_RE.search(lp_state.state):
            return int(match.group(1))
        return next((fid for fid, fi in function_plans(self.api.fub_data) if fi.get("Name") == lp_state.state), None)

    def orphaned_plans_view_active(self) -> bool:
        """Whether the 'Plan' selector shows the orphaned-plans view."""
        lp_state = self._active_plan_selector_state()
        return lp_state is not None and lp_state.state == FUNCTION_PLAN_ORPHANED_VIEW_OPTION

    def get_managed_function_plan_fub_id(self) -> int | None:
        """fub_id of the managed plan that audit and sync work on.

        Same as get_active_function_plan_fub_id, except while the selector shows the
        orphaned-plans view: that is only a look at deleted plans' backups, so the plan picked
        before it (persisted in entry.options) stays managed.
        """
        if self.orphaned_plans_view_active():
            return self.persisted_function_plan_fub_id()
        return self.get_active_function_plan_fub_id()

    def persisted_function_plan_fub_id(self) -> int | None:
        """fub_id the 'Plan' selector last persisted, or None if unset/legacy 'auto'."""
        saved = self.config_entry.options.get(CONF_FUNCTION_PLAN_FUB_ID)
        if saved in (None, "", FUNCTION_PLAN_FUB_ID_AUTO):
            return None
        try:
            return int(saved)
        except (TypeError, ValueError):
            _LOGGER.warning("[%s] Ignoring unparseable persisted function plan id %r", self.server_id, saved)
            return None

    async def _async_recheck_after_snapshot_update(self) -> None:
        """Refresh once when the new bulk snapshot changes what the last audit/parse_config saw.

        Re-evaluates which unlabeled markers are now referenced in a plan (see aiocomexio
        parse_config). Compared against the set last USED by parse_config — a no-op on every
        normal cycle; only an actual change (marker newly wired in, or dropped from every plan)
        triggers an extra refresh, so the fix isn't tied to (potentially very long)
        scan_interval waits. _last_referenced_marker_ids is deliberately NOT updated here: the
        triggered refresh does that itself, keeping the comparison anchored to what entities
        were actually built from.
        """
        new_referenced_markers = self._referenced_marker_ids()
        if new_referenced_markers is None:
            # No loaded snapshot: one refresh moves the poll from the snapshot's markers to the stored
            # backup's; after it there is nothing to compare — "no marker" would refresh every cycle.
            markers_changed = self._last_referenced_markers_from_snapshot
        else:
            markers_changed = new_referenced_markers != self._last_referenced_marker_ids
        snapshot_fub_ids = frozenset(self.function_plan_plans.keys())
        snapshot_changed = snapshot_fub_ids != self._last_bulk_snapshot_fub_ids
        self._last_bulk_snapshot_fub_ids = snapshot_fub_ids
        if (self._lp_missing_recheck_pending and snapshot_changed) or markers_changed:
            # The audit skipped the function_plan_missing check because a relevant plan
            # wasn't loaded yet — re-run it now that the snapshot actually changed. Gating
            # on snapshot_changed (not just the pending flag) keeps a relevant plan that the
            # bulk endpoint can never deliver (e.g. a persistently malformed entry) from
            # retriggering this refresh every single cycle forever.
            _LOGGER.info(
                "[%s] Refresh after plan snapshot: missing-plan recheck %s, referenced markers changed %s",
                self.server_id,
                self._lp_missing_recheck_pending and snapshot_changed,
                markers_changed,
            )
            self._lp_missing_recheck_pending = False
            await self.async_request_refresh()

    async def _async_finish_cycle_without_plans(self, reason_known: bool) -> None:
        """End a backup cycle that loaded no current plan wiring.

        reason_known: the bulk load failed (already logged), or every plan it delivered was deleted meanwhile.
        """
        if reason_known or self.live_plan_list() == {}:
            # A known state — no warning on every cycle of a server without plans.
            _LOGGER.debug(
                "[%s] Function Plan backup cycle: no current plan loaded — only auditing orphaned backups",
                self.server_id,
            )
        else:
            _LOGGER.warning(
                "[%s] Function Plan backup cycle: no plans loaded — only auditing orphaned backups",
                self.server_id,
            )
        # Keep the previous wirings of the plans the poll still lists — a plan this load
        # omitted keeps its wiring and findings — but drop the deleted ones. With no plan
        # left {} still reads as "loaded", so the audits run on the empty set instead of
        # waiting (#140). Done before the awaited audit below, so a timeout cannot skip it
        # and a managed plan seeded meanwhile is not dropped afterwards.
        # "No plan left" also counts when the snapshot was already {}: the first one confirmed empty is a change.
        self._prune_deleted_plans_from_snapshot(force=self.live_plan_list() == {})
        # Show the reset last_changed_plans before anything awaited can run into the cycle timeout.
        self.async_update_listeners()
        # Also when the poll pruned the snapshot already: the recheck compares against the last
        # cycle itself, so it rebuilds the entities of markers only the deleted plans referenced.
        await self._async_recheck_after_snapshot_update()
        # The orphaned-backup repairs need no plan wirings; with no plan left in Comexio
        # every backup is orphaned, so they must not wait for a bulk load that has nothing.
        # They judge by live_plan_list() (the poll's $Fubs), not by the snapshot: a failed
        # bulk load while plans exist cannot make their backups look orphaned.
        await self._async_audit_orphaned_backups()
        self.async_update_listeners()

    def _drop_plans_deleted_meanwhile(self, plans: dict[int, dict]) -> dict[int, dict]:
        """Drop the plans the latest poll no longer lists — e.g. deleted while the bulk load was in flight.

        The bulk load filters by the plan list it started with; a poll in between can have
        found plans deleted since, and keeping them would bring them back into audits and backups.
        Also prunes the snapshot itself (every poll, and a cycle that loads no plan) and the
        plans created during a bulk load.
        """
        live = self.live_plan_list()
        if live is None:
            return plans
        live_ids = function_plan_ids(live)
        kept = {fid: plan for fid, plan in plans.items() if fid in live_ids}
        if len(kept) < len(plans):
            _LOGGER.debug(
                "[%s] Dropping %d function plan(s) the latest poll no longer lists",
                self.server_id,
                len(plans) - len(kept),
            )
        return kept

    def _prune_deleted_plans_from_snapshot(self, force: bool = False) -> bool:
        """Drop the plans the latest poll no longer lists from the snapshot; True if it changed.

        force applies the pruned snapshot even when nothing was dropped (a confirmed "no plan left").
        """
        kept = self._drop_plans_deleted_meanwhile(self.function_plan_plans)
        changed = force or kept.keys() != self.function_plan_plans.keys()
        if changed:
            self.function_plan_plans = kept
            if not kept:
                # A plan created from here on is all the snapshot holds until the next bulk load.
                self._function_plan_snapshot_from_bulk = False
        # Also with an unchanged snapshot: the findings carried over for a plan outside it follow the
        # plan list, so a deleted one drops them and the not-checked marks stay current. Logs only changes.
        self.reference_monitor.check_plans(kept)
        return changed

    def _plans_added_meanwhile(self, requested: set[int]) -> dict[int, dict]:
        """Snapshot entries of plans the poll lists but a bulk load for `requested` did not ask for."""
        return self._drop_plans_deleted_meanwhile(
            {fid: plan for fid, plan in self.function_plan_plans.items() if fid not in requested}
        )

    def _function_plan_snapshot_loaded(self) -> bool:
        """Whether function_plan_plans holds a loaded snapshot — {} counts only while no plan is left (#140).

        Derived from the poll's plan list on every call instead of a stored flag, so a plan
        created after "no plan left" turns an empty snapshot back into "not loaded" even when
        the next bulk load fails.
        """
        return bool(self.function_plan_plans) or self.live_plan_list() == {}

    def _function_plan_snapshot_complete(self) -> bool:
        """Whether function_plan_plans holds every listed plan, from a bulk load — {} while no plan is left (#140).

        Stricter than _function_plan_snapshot_loaded, which per-plan checks like _relevant_plans_loaded
        build on: before the first bulk load the snapshot holds only plans seeded by _create_managed_plan
        or fetched one by one, and a bulk load can leave a plan out (see _track_omitted_plans). Reading
        such a snapshot as every plan drops the unnamed markers wired only in the missing plans from the
        entities (#155). A seeded entry counts as missing: wiring written since is not in it. Without a
        plan list from the poll nothing is complete: the bulk load asks only for the plans api.fub_data
        holds by then, i.e. those HA created or looked up.
        """
        live = self.live_plan_list()
        if live is None:
            return False
        if not live:
            return True
        plans = self.function_plan_plans
        return (
            self._function_plan_snapshot_from_bulk
            and bool(plans)
            and all(fid in plans and not plans[fid].get(_SEEDED_EMPTY_PLAN_MARKER) for fid in function_plan_ids(live))
        )

    def _referenced_marker_ids(self) -> set[str] | None:
        """Return marker IDs (type-2 element ref_ids) present in any existing plan.

        Built from the bulk snapshot of the backup cycle, same as _wired_source_webio_pairs;
        returns None while it lacks a listed plan — a few plans HA created or looked up are not all.
        Unlike the WebIO check this does NOT require the element to participate in a connection — a marker merely
        placed in a plan already needs its type/live value resolved in the preview.
        """
        if not self._function_plan_snapshot_complete():
            return None
        referenced: set[str] = set()
        for plan_data in self.function_plan_plans.values():
            for elem in (plan_data.get("elements") or {}).values():
                ref = elem.get("reference") or {}
                ref_id = ref.get("ref_id")
                if str(ref.get("type")) == "2" and ref_id is not None:
                    referenced.add(str(ref_id))
        return referenced

    def function_plan_label_maps(self) -> tuple[dict, dict, dict]:
        """Lookup dicts (marker/WebIO/IO id -> {"name": ..., ...}) for backup snapshot labeling.

        webio_by_id is primarily webio_names (ALL Web-IO classes, labelled Studio-style as
        '{deviceId}. {name}', so foreign commands wired into plans get real labels);
        HA's own webio_commands only fill ids missing from it (e.g. stale poll).
        """
        data = self.data or {}
        markers_by_id = {str(m["id"]): m for m in data.get("markers", [])}
        webio_by_id: dict[str, Any] = dict(data.get("webio_names", {}))
        for name, cmd in data.get("webio_commands", {}).items():
            w_id = cmd.get("webIoId")
            if w_id is not None and str(w_id) not in webio_by_id:
                # Same {2, "2"} check as aiocomexio.config._build_webio_name_lexicon, for consistency across
                # both Web-IO label sources even though this one is already int-normalized.
                webio_by_id[str(w_id)] = {"name": name, "analog": cmd.get("typeId") in {2, "2"}}
        # io_all (unfiltered, includes inactive IOs) so a plan wired to an inactive IO still
        # resolves a real name/greyed state instead of falling back to "IO ref=<id>".
        ios_by_id = {str(io["id"]): io for io in data.get("io_all", [])}
        return markers_by_id, webio_by_id, ios_by_id

    def function_plan_knx_label_map(self) -> dict[str, Any]:
        """KNX object id -> item ({"name", "type", "value", ...}) for plan-preview "K{id}" pills.

        Kept separate from function_plan_label_maps' marker map: both share the same plain
        numeric id space, so K5 and M5 would collide in one dict. Empty while import_knx is
        off (coordinator data carries no KNX items then) — pills/labels fall back to "K{id} (unknown)".
        """
        return {str(k["id"]): k for k in (self.data or {}).get("knx", [])}

    def function_plan_onewire_label_map(self) -> dict[str, Any]:
        """1-Wire config id -> sensor item for the plan-preview pills of the sensor elements (type 12).

        Named like its entity ("OT1 Kitchen"): the pill shows the address, then the rest of the name. The parse
        keeps one sensor per config id (api._one_sensor_per_config_id); should two share one anyway, the first
        labels it, as there. Empty while import_onewire is off.
        """
        by_id: dict[str, Any] = {}
        for sensor in (self.data or {}).get(ONEWIRE_DATA_KEY, []):
            by_id.setdefault(str(sensor["id"]), {**sensor, "name": onewire_entity_name(sensor)})
        return by_id

    def function_plan_source_label_maps(self) -> dict[str, dict[str, Any]]:
        """The KNX and 1-Wire label maps as keyword arguments of resolve_element_label and the SVG renderers.

        Live only: a backup captures the marker, Web-IO and IO labels (snapshot_label_maps), not these.
        """
        return {
            "knx_by_id": self.function_plan_knx_label_map(),
            "onewire_by_id": self.function_plan_onewire_label_map(),
        }

    async def async_repoint_function_plan_fub_id(
        self, plan_name: str, old_fub_id: int, new_fub_id: int, *, old_id_still_live: bool = False
    ) -> list[str]:
        """Point any config that references old_fub_id by name at the plan's new fub_id.

        Called after a restore-as-new gives a deleted/reassigned plan a fresh fub_id.
        Updates both places a fub_id can be pinned: the managed cluster plan map and the
        single-plan selector's persisted choice (CONF_FUNCTION_PLAN_FUB_ID) — a restored
        plan is otherwise silently dropped from cluster management, or leaves the selector
        pointing at a fub_id that no longer exists.
        Returns a list of human-readable descriptions of what was updated, for the
        restore service's response message. old_id_still_live: another plan holds old_fub_id now,
        so a bare-ID watchdog pick stays with it (see repointed_watchdog_user_plan_picks).
        """
        updated: list[str] = []
        new_options = dict(self.config_entry.options)
        plan_map = new_options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        if plan_map.get(plan_name) == old_fub_id:
            new_options[CONF_FUNCTION_PLAN_PLAN_MAP] = {**plan_map, plan_name: new_fub_id}
            updated.append(f"cluster plan map entry '{one_line(plan_name)}' → fub_id {new_fub_id}")
        if str(new_options.get(CONF_FUNCTION_PLAN_FUB_ID)) == str(old_fub_id):
            if old_id_still_live:
                # A bare-ID selection whose ID another plan holds now stays with that plan, like a bare-ID pick.
                _LOGGER.info(
                    "[%s] Selected function plan stays on fub_id %s: another plan holds it now, '%s' is fub_id %s",
                    self.server_id,
                    old_fub_id,
                    one_line(plan_name),
                    new_fub_id,
                )
            else:
                new_options[CONF_FUNCTION_PLAN_FUB_ID] = new_fub_id
                updated.append(f"selected function plan → fub_id {new_fub_id}")
        dismiss_alarm = False
        if (
            picks := repointed_watchdog_user_plan_picks(
                new_options, plan_name, old_fub_id, new_fub_id, old_id_still_live=old_id_still_live
            )
        ) is not None:
            new_options[CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS] = picks
            updated.append(f"function plan watchdog pick '{one_line(plan_name)}' → fub_id {new_fub_id}")
            dismiss_alarm = (old_fub_id, plan_name) in (self.plan_watchdog.vanished or ())
        if updated:
            # Written before any await: options saved meanwhile would be overwritten by this snapshot.
            self.request_options_update_without_reload(new_options)
        if dismiss_alarm:
            # The reload that follows forgets which pushes are out: the old alarm would stay on the phone.
            await self.plan_watchdog.async_dismiss_push(old_fub_id, plan_name)
        return updated

    def _parsed_webio_devices(self) -> dict[str, Any]:
        """Web-IO device/class ids per class from the last successful poll ({cls: {device_id, base_id, ...}}).

        Read from coordinator.data rather than last_audit_results: the audit is wiped to {}
        whenever an active class has no device (missing_webio_class path), which after a
        partial cleanup (e.g. scope knx) would hide the remaining classes from the next one.
        """
        return (self.data or {}).get("webio_devices", {})

    async def _delete_managed_plans(self, plan_map: dict[str, Any]) -> tuple[list[str], list[str]]:
        """Delete all HA-managed Function Plans. Returns (deleted, failed) plan names."""
        deleted_plans: list[str] = []
        failed_plans: list[str] = []
        for plan_name, fub_id in plan_map.items():
            try:
                fub_id_int = int(fub_id)
            except (TypeError, ValueError):
                _LOGGER.warning(
                    "[%s] Uninstall cleanup: skipping plan %r with invalid fub_id %r",
                    self.server_id,
                    one_line(plan_name),
                    fub_id,
                )
                failed_plans.append(plan_name)
                continue
            if await self.api.delete_fup(fub_id_int):
                deleted_plans.append(plan_name)
            else:
                failed_plans.append(plan_name)
        return deleted_plans, failed_plans

    async def _delete_webio_devices_and_classes(
        self, webio_classes: tuple[WebioClass, ...] = WEBIO_CLASSES
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
        """Delete the Web-IO device instances of webio_classes, then their classes. Returns
        (devices, classes, failed_classes, skipped)."""
        devices: dict[str, str] = {}
        classes: dict[str, str] = {}
        # Base-deletion failures are tracked separately from `skipped` so callers can tell
        # "class deletion failed" apart from "no base was configured for this class".
        failed_classes: dict[str, str] = {}
        skipped: dict[str, str] = {}
        # Force a fresh poll rather than trusting a poll-interval-old snapshot — devices
        # created/removed since the last poll would otherwise be missed or acted on stale.
        # async_refresh, not async_request_refresh: the latter is debounced and silently
        # does nothing when the cleanup button refreshed moments ago. Neither raises — a
        # failed, skipped (in_sync) or empty poll keeps old or empty data, so the outcome
        # is checked explicitly instead of deleting by stale ids or reporting "0 removed".
        await self.async_refresh()
        if not (self.last_update_success and self._last_poll_scraped):
            reason = f"refresh from Comexio failed ({self.last_exception or 'no data'}) — Web-IO not deleted"
            _LOGGER.warning(_UNINSTALL_CLEANUP_LOG, self.server_id, reason)
            for cls in webio_classes:
                skipped[cls] = reason
            return devices, classes, failed_classes, skipped
        webio_devices = self._parsed_webio_devices()
        webio_name = self.config_entry.data.get(CONF_WEBIO_NAME, DEFAULT_WEBIO_NAME)
        for cls in webio_classes:
            dev = webio_devices.get(cls) or {}
            name = webio_class_name(webio_name, cls)
            await self._delete_webio_class_entry(
                cls,
                (name, name),
                dev.get("device_id"),
                dev.get("base_id"),
                (devices, classes, failed_classes, skipped),
            )
        return devices, classes, failed_classes, skipped

    async def _delete_webio_class_entry(
        self,
        key: str,
        names: tuple[str, str],
        device_id: Any,
        base_id: Any,
        results: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]],
    ) -> None:
        """Delete one class's Web-IO device, then its class; record the outcome in results
        (devices, classes, failed_classes, skipped) under key. A class whose device is already
        gone is still deleted — nothing can use it anymore, and skipping it silently left an
        orphan.

        names are the device's and the class's name. Comexio's answers to both deletes carry no
        verdict, so each only counts once a lookup by name no longer finds it; a failure
        records why.
        """
        devices, classes, failed_classes, skipped = results
        device_name, class_name = names
        if device_id:
            error = await self.api.webio_device_delete_error(device_id) or await webio_still_present(
                self.api.get_webio_device_info, device_name
            )
            if error:
                skipped[key] = f"Web-IO device {device_id} not deleted: {error}"
                _LOGGER.warning(_UNINSTALL_CLEANUP_LOG, self.server_id, skipped[key])
                return
            devices[key] = str(device_id)
        if not base_id:
            return
        error = await self.api.webio_base_delete_error(base_id) or await webio_still_present(
            self.api.get_webio_base_info, class_name
        )
        if error:
            failed_classes[key] = f"Web-IO class {base_id} not deleted: {error}"
            _LOGGER.warning(_UNINSTALL_CLEANUP_LOG, self.server_id, failed_classes[key])
        else:
            classes[key] = str(base_id)

    async def _delete_knx_loopback_webio(
        self,
        devices: dict[str, str],
        classes: dict[str, str],
        failed_classes: dict[str, str],
        skipped: dict[str, str],
    ) -> None:
        """Delete the Phase 7 API-Loopback Web-IO device+class, if present.

        This class/device lives OUTSIDE WEBIO_CLASSES (see ensure_knx_loopback_webio's
        docstring — its commands are never keys of parse_config()'s webio_commands), so the
        per-class loop above never sees it via the parsed "webio_devices" and would otherwise
        leave it behind forever on an uninstall. Needs its own live lookup instead of the
        cached poll data. Mutates the four result dicts in place under a "knx_loopback" key —
        callers only ever report len(...) over these dicts, so no further reporting change is
        needed for this extra entry to show up in the cleanup summary.
        """
        try:
            device_id = await self.api.get_webio_device_info(WEBIO_DEVICE_NAME_KNX_LOOPBACK)
        except RuntimeError as err:
            # get_webio_device_info raises RuntimeError on any failed check — a routine
            # "couldn't delete it this time" outcome here, not a crash.
            skipped["knx_loopback"] = f"get_webio_device_info failed: {err}"
            return
        try:
            base_info = await self.api.get_webio_base_info(WEBIO_CLASS_NAME_KNX_LOOPBACK)
        except RuntimeError as err:
            # Same raise contract as get_webio_device_info above. Checked BEFORE deleting the
            # device: deleting it first and then failing the class lookup would leave the
            # class behind with no retry path. Skip everything instead.
            skipped["knx_loopback"] = f"get_webio_base_info failed: {err}"
            return
        # No device but a class: a retry after a failed class delete — the orphan is deleted too.
        # A successful lookup that found no class (base_info None): genuinely gone already.
        await self._delete_webio_class_entry(
            "knx_loopback",
            (WEBIO_DEVICE_NAME_KNX_LOOPBACK, WEBIO_CLASS_NAME_KNX_LOOPBACK),
            device_id,
            base_info[0] if base_info else None,
            (devices, classes, failed_classes, skipped),
        )

    def uninstall_cleanup_counts(self) -> dict[str, dict[str, int]]:
        """Per cleanup scope: managed plans / Web-IO devices / classes it would delete (from
        the plan map and the last audit) — the counters of the uninstall-cleanup repair dialog."""
        return scope_counts(
            dict(self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})),
            self._parsed_webio_devices(),
        )

    def create_uninstall_cleanup_issue(
        self, translation_key: str, default_scope: str | None = None, persistent: bool = False
    ) -> None:
        """Raise the (fixable) uninstall-cleanup repair issue with per-scope counters.

        translation_key: ISSUE_UNINSTALL_CLEANUP (test button) or ISSUE_KNX_PRERELEASE_CLEANUP
        (after an update from a KNX pre-release); both run the same repair flow.
        default_scope preselects a scope in the dialog — None keeps "Cancel" preselected.
        persistent keeps the issue (and its data) across an HA restart — needed for the
        one-shot pre-release issue, whose trigger flag is cleared right after raising it.
        The counters come from the last poll; callers refresh first if they need them live.
        """
        counts = self.uninstall_cleanup_counts()
        full = counts[CLEANUP_SCOPE_FULL]
        data: dict[str, Any] = {
            "entry_id": self.config_entry.entry_id,
            "plan_count": full["plans"],
            "device_count": full["devices"],
            "class_count": full["classes"],
            "counts": counts,
        }
        if default_scope is not None:
            data["default_scope"] = default_scope
        async_create_entry_issue(
            self.hass,
            self.config_entry.entry_id,
            f"{translation_key}_{self.server_id}",
            is_fixable=True,
            is_persistent=persistent,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders={
                "server_id": self.server_id,
                "plan_count": str(full["plans"]),
                "device_count": str(full["devices"]),
                "class_count": str(full["classes"]),
            },
            data=data,
        )

    def check_knx_prerelease_cleanup(self) -> None:
        """One-shot after an update from a KNX pre-release (CONF_KNX_PRERELEASE_CLEANUP_PENDING,
        set by async_migrate_entry): raise the KNX cleanup repair issue if KNX artifacts exist,
        then clear the flag.

        v0.10.0-rc1..rc3 built KNX plans, Web-IO and bridge markers with a layout the release
        no longer matches; the issue preselects the "knx" scope, which removes them and resets
        the bridge markers so the next sync rebuilds everything cleanly. Must run after the
        first refresh (needs the audit's Web-IO devices) and BEFORE the update listener is
        registered — the flag is cleared with a plain options write, which would otherwise
        reload the entry mid-setup.
        """
        options = self.config_entry.options
        if not options.get(CONF_KNX_PRERELEASE_CLEANUP_PENDING):
            return
        if not self._last_poll_scraped:
            # An empty/failed config scrape looks exactly like "no leftovers" — keep the flag
            # and decide on a later setup instead of dropping the one-shot check for good.
            _LOGGER.warning(
                "[%s] KNX pre-release check postponed: the Comexio config could not be read", self.server_id
            )
            return
        if self.has_knx_artifacts():
            _LOGGER.warning(
                "[%s] KNX pre-release leftovers found — raising the KNX cleanup repair issue", self.server_id
            )
            self.create_uninstall_cleanup_issue(
                ISSUE_KNX_PRERELEASE_CLEANUP, default_scope=CLEANUP_SCOPE_KNX, persistent=True
            )
        else:
            _LOGGER.info("[%s] Update from a KNX pre-release: no KNX leftovers found, nothing to clean", self.server_id)
        new_options = {k: v for k, v in options.items() if k != CONF_KNX_PRERELEASE_CLEANUP_PENDING}
        self.hass.config_entries.async_update_entry(self.config_entry, options=new_options)

    def has_knx_artifacts(self) -> bool:
        """Whether a KNX cluster plan, the KNX Web-IO device or a bridge marker exists (see cleanup_scope)."""
        return has_knx_artifacts(
            dict(self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})),
            self._parsed_webio_devices(),
            has_bridge_markers=bool(self._knx_bridge_marker_ids),
        )

    async def async_uninstall_cleanup(
        self, scope: str = CLEANUP_SCOPE_FULL, progress_cb: Callable[[str], None] | None = None
    ) -> dict[str, Any]:
        """Tear down what the integration created in Comexio for a cleanup scope (see
        cleanup_scope): the scope's HA-managed Function Plans (CONF_FUNCTION_PLAN_PLAN_MAP),
        then its Web-IO device instances, then their Web-IO device classes — in that order,
        since Comexio refuses to delete a device or class still in use. Scopes full/knx also
        remove the KNX API-Loopback Web-IO and undo the KNX bridge marker titles: unused ones
        are blanked, ones still placed in a plan (other than the trigger plan) only lose their
        trailing kind suffixes ("[K<n>]" and an evaluated "[RO]"/"[TRIG]"/"[TP]") and keep
        default value and store flag — skipped while the trigger plan
        still holds KNX pairs, which a re-run finds only by those titles. So the next sync
        rebuilds the bridge block from scratch. Scopes marker/knx touch the
        shared trigger plan only via _cleanup_trigger_plan (own pairs removed, the plan itself
        only when no other category's pairs remain in it). Best-effort per phase; a
        failure in one plan/class does not block the others, and failed plan deletions stay
        in plan_map for a retry. progress_cb(text) receives a status line per phase (and per
        batch of reset markers) for the running notification.
        """
        report = progress_cb or (lambda _text: None)
        steps = 4 if scope_includes_knx(scope) else 2
        full_map = dict(self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {}))
        plan_map = plans_in_scope(full_map, scope)
        report(
            f"Step 1/{steps}: removing Function Plans ({len(plan_map)} in scope, plus the shared trigger plan check)"
        )
        trigger_pairs_removed = 0
        if (own_ref_type := scope_trigger_ref_type(scope)) is not None and (
            trigger_fub_id := full_map.get(FUNCTION_PLAN_TRIGGER_PLAN_NAME)
        ) is not None:
            action, trigger_pairs_removed = await self._cleanup_trigger_plan(trigger_fub_id, own_ref_type)
            if action == TRIGGER_PLAN_DELETE:
                plan_map[FUNCTION_PLAN_TRIGGER_PLAN_NAME] = trigger_fub_id
        deleted_plans, failed_plans = await self._delete_managed_plans(plan_map)
        if trigger_pairs_removed < 0:
            failed_plans.append(FUNCTION_PLAN_TRIGGER_PLAN_NAME)
            trigger_pairs_removed = 0
        if deleted_plans:
            await self._persist_plan_map({}, removals=set(deleted_plans))

        report(f"Step 2/{steps}: deleting Web-IO devices and classes")
        devices, classes, failed_classes, skipped = await self._delete_webio_devices_and_classes(
            webio_classes_in_scope(scope)
        )
        markers = _BridgeMarkerResult()
        if scope_includes_knx(scope):
            report(f"Step 3/{steps}: removing the KNX loopback Web-IO")
            await self._delete_knx_loopback_webio(devices, classes, failed_classes, skipped)
            report(f"Step 4/{steps}: resetting KNX bridge markers (checking which are in use)")
            markers = await self._bridge_marker_phase(
                full_map, failed_plans, skipped, _marker_reset_progress(report, f"Step 4/{steps}")
            )

        _LOGGER.info(
            "[%s] Uninstall cleanup (scope=%s): plans deleted=%s failed=%s, devices=%s, classes=%s, "
            "failed_classes=%s, markers reset=%d normalized=%d failed=%s, skipped=%s",
            self.server_id,
            scope,
            deleted_plans,
            failed_plans,
            devices,
            classes,
            failed_classes,
            len(markers.reset),
            len(markers.normalized),
            markers.failed,
            skipped,
        )
        return {
            "scope": scope,
            "deleted_plans": deleted_plans,
            "failed_plans": failed_plans,
            "deleted_devices": devices,
            "deleted_classes": classes,
            "failed_classes": failed_classes,
            "reset_markers": markers.reset,
            "normalized_markers": markers.normalized,
            "failed_markers": markers.failed,
            "marker_reset_error": markers.error,
            "trigger_pairs_removed": trigger_pairs_removed,
            "skipped": skipped,
        }

    async def _cleanup_trigger_plan(self, fub_id: Any, own_ref_type: int) -> tuple[str, int]:
        """Partial cleanup of the shared trigger plan for one category (ref_type 2/11).

        Returns (action, removed element count); count -1 = failed. Deletes the plan only
        when it holds no other category's trigger pairs — otherwise just this category's
        source+Flanke pairs are removed, so the other category's self-reset keeps working.
        """
        try:
            fub_id_int = int(fub_id)
        except (TypeError, ValueError):
            return TRIGGER_PLAN_KEEP, -1
        plan_data = await self.api.function_plan_load_elements(fub_id_int)
        if plan_data is None:
            _LOGGER.error("[%s] Uninstall cleanup: could not load the trigger plan — left as is", self.server_id)
            return TRIGGER_PLAN_KEEP, -1
        marker_titles = await self.api.fetch_marker_titles()
        if marker_titles is None:
            _LOGGER.error(
                "[%s] Uninstall cleanup: could not fetch the marker titles — trigger plan left as is", self.server_id
            )
            return TRIGGER_PLAN_KEEP, -1
        sources = trigger_sources_by_category(
            self.api.function_plan_element_refs(plan_data),
            marker_titles,
            {int(cat.fub_module_type) for cat in trigger_pair_categories()},
        )
        action = trigger_plan_action(own_ref_type, set(sources))
        _LOGGER.info(
            "[%s] Uninstall cleanup: trigger plan holds sources %s — action for ref_type %s: %s",
            self.server_id,
            {t: len(ids) for t, ids in sources.items()},
            own_ref_type,
            action,
        )
        if action != TRIGGER_PLAN_REMOVE_PAIRS:
            return action, 0
        # Group by the elements' own ref_type: a KNX pair may sit in the plan as a K element
        # (11) or via its bridge marker (2) — each is removed with its own ref_type.
        by_elem_type: dict[int, list[int]] = {}
        for ref_type, ref_id in sources[own_ref_type]:
            by_elem_type.setdefault(ref_type, []).append(ref_id)
        removed = 0
        for ref_type, ref_ids in by_elem_type.items():
            count, plan_stopped = await self.api.function_plan_remove_trigger_pairs(fub_id_int, ref_ids, ref_type)
            if not count or plan_stopped:
                # 0 although pairs were found = stop/delete failed; plan_stopped = restart
                # failed, which silently breaks the other category's trigger self-reset.
                _LOGGER.error(
                    "[%s] Uninstall cleanup: removing trigger pairs (ref_type %s) from fub %s failed"
                    " (removed=%s, plan left stopped=%s)",
                    self.server_id,
                    ref_type,
                    fub_id_int,
                    count,
                    plan_stopped,
                )
                return action, -1
            removed += count
        return action, removed

    async def _bridge_marker_phase(
        self,
        full_map: dict[str, Any],
        failed_plans: list[str],
        skipped: dict[str, str],
        progress_cb: Callable[[int, int], None],
    ) -> _BridgeMarkerResult:
        """The cleanup's bridge marker phase: skipped while the shared trigger plan still holds KNX
        pairs, else resets the markers with the trigger plan's placements not counted as use."""
        if FUNCTION_PLAN_TRIGGER_PLAN_NAME in failed_plans:
            # Its KNX pairs are still placed and are told apart from marker pairs only by the
            # "[K<n>]" title (trigger_sources_by_category): blanking or stripping it now would
            # hide them from the re-run that removes them, so the markers wait for that run.
            return _BridgeMarkerResult(error=BRIDGE_MARKERS_WAIT_FOR_TRIGGER_PLAN)
        trigger_id = full_map.get(FUNCTION_PLAN_TRIGGER_PLAN_NAME)
        ignored = [int(trigger_id)] if isinstance(trigger_id, int | str) and str(trigger_id).isdigit() else []
        return await self._reset_knx_bridge_markers(skipped, progress_cb, ignored_plan_ids=ignored)

    async def _reset_knx_bridge_markers(
        self,
        skipped: dict[str, str],
        progress_cb: Callable[[int, int], None] | None = None,
        ignored_plan_ids: Iterable[int] = (),
    ) -> _BridgeMarkerResult:
        """Undo the KNX bridge marker titles as the last cleanup phase (blank unused ones, strip
        the suffixes of ones in use — see api.reset_knx_bridge_markers). Plans/Web-IO are
        already gone at this point, so a connection error must not escape and discard the
        result of those phases — it is returned as error instead, and the user re-runs the KNX
        cleanup. In-use markers whose values could not be read are reported via skipped."""
        try:
            reset, normalized, failed, unreadable, error = await self.api.reset_knx_bridge_markers(
                progress_cb, ignored_plan_ids
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.exception("[%s] Resetting the KNX bridge markers failed", self.server_id)
            return _BridgeMarkerResult(error=f"connection error: {err}")
        except Exception:  # last phase: must not discard the earlier phases' result
            _LOGGER.exception("[%s] Resetting the KNX bridge markers failed unexpectedly", self.server_id)
            return _BridgeMarkerResult(error="unexpected error, see log")
        if error:
            _LOGGER.error("[%s] Resetting the KNX bridge markers skipped: %s", self.server_id, error)
        if unreadable:
            ids = ", ".join(f"M{marker_id}" for marker_id in unreadable)
            _LOGGER.warning(
                "[%s] KNX bridge marker(s) in use kept their title (type, default value or store flag unreadable): %s",
                self.server_id,
                ids,
            )
            skipped[SKIPPED_KNX_BRIDGE_MARKERS] = (
                f"bridge marker(s) in use kept their title (type, default value or store flag unreadable): {ids}"
            )
        return _BridgeMarkerResult(reset, normalized, failed, error)

    async def async_generate_plan_preview(
        self,
        fub_id: int,
        plan_name: str,
        elements: dict[str, Any],
        connections: dict[str, Any],
        source: str,
        label_metadata: dict[str, dict[str, str]] | None = None,
        block_settings: Mapping[str, Mapping[str, str]] | None = None,
        paper_format: tuple[str, int, str] | None = None,
    ) -> None:
        """Render elements/connections (live plan or backup snapshot) to the preview SVG.

        One preview per entry — each call replaces the previous one (see _async_publish_plan_preview).
        Updates last_plan_preview so the preview image and the Plan Preview Info sensor reflect
        whatever was last generated, whether triggered by plan_preview (plan card, 'Plan'/'Backup'
        selection) or a function_plan_visualize service call with format=svg.

        A snapshot render's wiring/elements stay frozen at the stored snapshot — see
        select.py's ComexioPlanBackupSelectEntity — but its per-connection VALUES still track
        the live plan, translated through build_source_id_translation since Comexio may have
        renumbered ids since the snapshot was captured (see _resolve_preview_connection_values).

        label_metadata: a snapshot's stored labels (snapshot.get("labels"), see
        aiocomexio.function_plan.referenced_label_metadata) — when given, overlaid onto the live
        label maps so a historical snapshot shows the names it had at capture time rather
        than today's (possibly since-renamed) live names. None for a live render.

        block_settings: a snapshot's stored block settings (snapshot_block_settings), whose
        extended views and values the render shows; a live render always uses the last polled ones.
        Kept in the preview cache with the frozen elements, so a re-render never picks up
        another backup's settings after the slots rotated.

        paper_format: a snapshot's stored (paper, dpi, orientation) (snapshot_paper_format), which
        its title and canvas show; None for a live render, or for a snapshot captured without them,
        which is sized like the live plan but names no format. Cached like block_settings.
        """
        cache_generation_before = self._preview_cache_generation
        markers_by_id, webio_by_id, ios_by_id = self._resolve_preview_label_maps(label_metadata)
        catalog = await self.function_plan_catalog.async_get_catalog()
        title_suffix, canvas = self._build_preview_title_and_canvas(fub_id, paper_format, source == "live")
        sun_times = _build_sun_times(self.hass)
        # A plan switch invalidates the previous plan's connection-id values BEFORE this
        # render — otherwise one frame could color wires from an unrelated plan whose
        # connection ids happen to collide (the poll below only catches up afterwards).
        # Applies to a snapshot render too: build_source_id_translation's live_id_map keys
        # are the NEW plan's live element ids, which could numerically collide with the old
        # plan's still-cached values.
        plan_switched = self._preview_plan_cache is None or self._preview_plan_cache["fub_id"] != fub_id
        if plan_switched:
            self._connection_values = {}
        connection_values, live_id_map = await self._resolve_preview_connection_values(fub_id, elements, source)
        if source == "live":
            block_settings = self.api.block_settings
        render_elements, render_catalog = expand_autohide_blocks(elements, catalog, block_settings)
        svg_content = render_plan_svg(
            render_elements,
            connections,
            render_catalog,
            markers_by_id,
            webio_by_id,
            ios_by_id,
            plan_name,
            title_suffix,
            sun_times,
            canvas=canvas,
            connection_values=connection_values,
            knx_by_id=self.function_plan_knx_label_map(),
            onewire_by_id=self.function_plan_onewire_label_map(),
            plan_id=str(fub_id),
            # A snapshot shows its own stored settings, never today's: they match its frozen elements.
            block_values=block_settings,
        )

        if cache_generation_before != self._preview_cache_generation and self.orphaned_plans_view_active():
            # The plan card switched to a deleted plan's backup while this render was in flight —
            # publishing now would replace that frozen preview with this plan.
            _LOGGER.debug("[%s] Plan preview skipped: the orphaned-plans view took over meanwhile", self.server_id)
            return
        await self._async_publish_plan_preview(fub_id, plan_name, source, svg_content)
        # The preview may have been stopped (or auto-stopped, disarmed after repeated poll
        # failures, shut down, or re-armed by a concurrent render for a different plan) while
        # the awaits above were in flight — committing the cache now would resurrect a preview
        # that was explicitly told to stop, or clobber a newer render with a stale one (#77).
        # The SVG/last_plan_preview published above stay as the last rendered frame
        # either way; only the re-arming is skipped.
        if cache_generation_before == self._preview_cache_generation:
            if source == "live":
                self._update_live_preview_cache(fub_id, plan_name, elements, connections, plan_switched)
            else:
                kind, slot = _parse_snapshot_source(source)
                self._update_snapshot_preview_cache(
                    fub_id,
                    plan_name,
                    elements,
                    connections,
                    kind,
                    slot,
                    label_metadata,
                    block_settings,
                    live_id_map,
                    paper_format,
                )
        else:
            _LOGGER.debug(
                "[%s] Plan preview cache commit skipped: cache generation changed while rendering",
                self.server_id,
            )
        # Not async_set_updated_data: a live preview re-renders every few seconds and would keep
        # postponing the periodic poll, like the webhook pushes (see _async_publish_pushed_value).
        self.async_update_listeners()

    def snapshot_paper_format_for_source(self, fub_id: int, plan_name: str, source: str) -> tuple[str, int, str] | None:
        """The stored paper format of a 'snapshot:<kind>:<slot>' preview source; None for "live".

        Same caveat as snapshot_block_settings_for_source: only right after reading that snapshot.
        """
        if source == "live":
            return None
        kind, slot = _parse_snapshot_source(source)
        return self.function_plan_backup.paper_format_sync(kind, fub_id, plan_name, slot)

    def snapshot_block_settings_for_source(
        self, fub_id: int, plan_name: str, source: str
    ) -> Mapping[str, Mapping[str, str]] | None:
        """The stored block settings of a 'snapshot:<kind>:<slot>' preview source; None for "live".

        Only for a caller that just read that snapshot by the same slot: slots rotate with every
        new backup, which is why a rendered preview keeps its settings in the cache instead.
        """
        if source == "live":
            return None
        kind, slot = _parse_snapshot_source(source)
        return self.function_plan_backup.block_settings_sync(kind, fub_id, plan_name, slot)

    async def _async_publish_plan_preview(
        self, fub_id: int, plan_name: str, source: str, svg_content: str, captured_at: str | None = None
    ) -> None:
        """Record a rendered preview as the last preview and schedule its save for a restart.

        Only in memory and .storage (plan_preview_store), never under config/www: the image entity serves it
        through HA's authenticated image proxy. captured_at: the rendered snapshot's capture time
        (orphaned-plans view only; see image.ComexioPlanPreviewImage.extra_state_attributes).
        """
        stamped = stamp_preview_identity(svg_content, source, captured_at)
        if stamped == svg_content:
            # Shown anyway; the plan card then never trusts its identity and keeps warning before a delete.
            _LOGGER.warning(
                "[%s] Plan preview of '%s' (%s) has no <svg> root tag to name its render on",
                self.server_id,
                one_line(plan_name),
                source,
            )
        self.last_plan_preview_svg = stamped
        self.last_plan_preview = {
            "fub_id": fub_id,
            "plan_name": plan_name,
            "source": source,
            "captured_at": captured_at,
            "generated_at": dt_util.utcnow().isoformat(),
        }
        # Delayed: a live preview re-renders every few seconds. Each render pushes the save back, so nothing is
        # written while it runs; the save follows once it stops (auto-stop) or at the shutdown. A crash before
        # that loses this preview only. The data is read when the save runs, so the store always holds the
        # newest render with the metadata naming it.
        # Not after async_shutdown: a timer outliving it could overwrite a newer preview of the next coordinator.
        if self._plan_preview_store_closed:
            _LOGGER.debug("[%s] Plan preview rendered after the shutdown: not saved", self.server_id)
            return
        self._plan_preview_rendered = True
        self._plan_preview_store.async_delay_save(self._plan_preview_store_data, PLAN_PREVIEW_SAVE_DELAY_SEC)

    def _plan_preview_store_data(self) -> dict[str, Any]:
        """What plan_preview_store holds: the last preview's SVG and its last_plan_preview."""
        return {"svg": self.last_plan_preview_svg, "preview": self.last_plan_preview}

    def plan_preview_image_url(self) -> str | None:
        """The preview image's path on HA's authenticated image proxy; None without an enabled image entity."""
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("image", DOMAIN, f"comexio_{self.server_id}_plan_preview_image")
        entity = registry.async_get(entity_id) if entity_id else None
        return f"/api/image_proxy/{entity_id}" if entity is not None and not entity.disabled else None

    async def async_load_plan_preview(self) -> None:
        """Restore the last preview from .storage.

        Called once at setup, before the platforms: the image and the Plan Preview Info sensor then show the
        last preview right away. An unreadable store only leaves the preview empty until the next render, it
        never fails the setup. The copy older releases left in config/www is not imported: the plan card renders
        a fresh preview when it opens (async_remove_legacy_plan_preview deletes it earlier in the setup).
        """
        try:
            stored = await self._plan_preview_store.async_load()
        except HomeAssistantError as err:
            _LOGGER.warning(
                "[%s] Could not read the last plan preview, it stays empty for now: %s", self.server_id, err
            )
            return
        if (restored := stored_plan_preview(stored)) is not None:
            self.last_plan_preview_svg, self.last_plan_preview = restored
        elif stored is not None:
            _LOGGER.warning("[%s] Ignoring the stored plan preview: it has no usable SVG or timestamp", self.server_id)

    async def _async_close_plan_preview_store(self) -> None:
        """Save the last render for the next coordinator; no render saves after this.

        After any render of this coordinator, also when its delayed save already ran: HA's Store only logs a
        failed write, so this is its retry (one write per shutdown). async_save also cancels a pending timer.
        Once only: async_shutdown can run twice (the explicit unload call and the base class's own).
        """
        if self._plan_preview_store_closed:
            return
        self._plan_preview_store_closed = True
        if self._plan_preview_rendered:
            await self._plan_preview_store.async_save(self._plan_preview_store_data())

    def live_plan_list(self) -> dict[str, Any] | None:
        """The cached plan list ($Fubs) to judge deleted plans by, None until a full poll read one.

        Only a poll's $Fubs read is complete (see scraped_plan_ids): before it the cache is empty
        or holds just plans HA itself created or looked up, and judging by it would show every
        other backed-up plan as deleted. After it an empty cache means no plan is left in Comexio.
        None as well while the cache holds an entry function_plans skips (see unreadable_plan_keys).
        """
        if self.scraped_plan_ids is None or unreadable_plan_keys(self.api.fub_data):
            return None
        return self.api.fub_data

    def orphaned_backup_options(self) -> list[tuple[str, dict[str, Any]]]:
        """(label, choice) rows of the backup selector's orphaned-plans view (cache-only)."""
        return build_orphaned_backup_options(self.function_plan_backup.orphaned_plans_sync(self.live_plan_list()))

    def orphaned_backup_choice(self, label: str) -> dict[str, Any] | None:
        """The orphaned-plans view row behind a backup selector label, or None."""
        return next((choice for row_label, choice in self.orphaned_backup_options() if row_label == label), None)

    async def async_load_orphaned_plan_into_preview(self, fub_id: int, plan_name: str) -> bool:
        """Switch the plan card to a deleted plan's backups and render its newest one.

        Used by the orphaned_plan_backups repair: sets the 'Plan' selector to the
        orphaned-plans view and the backup selector to this plan's row, then renders it
        directly — the selectors only re-render an already armed preview (plan_preview). False
        when the plan has no backups left or the selectors are not set up.
        """
        label = next(
            (
                row_label
                for row_label, choice in self.orphaned_backup_options()
                if choice["plan_row"] and (choice["fub_id"], choice["plan_name"]) == (fub_id, plan_name)
            ),
            None,
        )
        if label is None:
            _LOGGER.warning(
                "[%s] Orphaned plan preview: no backups left for '%s' (fub=%s)",
                self.server_id,
                one_line(plan_name),
                fub_id,
            )
            return False
        registry = er.async_get(self.hass)
        plan_eid = registry.async_get_entity_id("select", DOMAIN, f"comexio_{self.server_id}_logikplan_plan_selector")
        backup_eid = registry.async_get_entity_id("select", DOMAIN, f"comexio_{self.server_id}_plan_backup_selector")
        if not plan_eid or not backup_eid:
            _LOGGER.warning("[%s] Orphaned plan preview: plan selectors are not set up", self.server_id)
            return False
        # Order matters: a 'Plan' change resets the backup selector (select.py).
        try:
            for entity_id, option in ((plan_eid, FUNCTION_PLAN_ORPHANED_VIEW_OPTION), (backup_eid, label)):
                await self.hass.services.async_call(
                    "select", "select_option", {"entity_id": entity_id, "option": option}, blocking=True
                )
        except HomeAssistantError as err:
            _LOGGER.warning("[%s] Orphaned plan preview: could not switch the plan selectors: %s", self.server_id, err)
            return False
        # A disabled or unavailable select is skipped by the service call without an error.
        if not self._orphan_label_selected(backup_eid, label):
            _LOGGER.warning(
                "[%s] Orphaned plan preview: the plan selectors did not switch (disabled or unavailable?)",
                self.server_id,
            )
            return False
        # In turn with the selection follows (plan_preview) and the other loads, so a slower render of an
        # earlier pick cannot publish after a newer one; as the newest request it supersedes the follow
        # its own selector switch queued. Selection and choice are read again under the lock: another
        # pick while it waited is left to its own follow, and a delete shifts the slots.
        async with self.preview_follow_lock:
            if not self._orphan_label_selected(backup_eid, label):
                _LOGGER.info(
                    "[%s] Orphaned plan preview of '%s' skipped: another selection was made meanwhile",
                    self.server_id,
                    one_line(plan_name),
                )
                return False
            choice = self.orphaned_backup_choice(label)
            if choice is None:
                _LOGGER.warning(
                    "[%s] Orphaned plan preview: '%s' was deleted meanwhile", self.server_id, one_line(plan_name)
                )
                return False
            self.preview_follow_generation += 1
            return await self.async_generate_orphaned_plan_preview(fub_id, plan_name, choice["kind"], choice["slot"])

    def _orphan_label_selected(self, backup_eid: str, label: str) -> bool:
        """True while the 'Plan' selector shows the orphaned-plans view and the backup selector this label."""
        backup_state = self.hass.states.get(backup_eid)
        return self.orphaned_plans_view_active() and backup_state is not None and backup_state.state == label

    async def async_generate_orphaned_plan_preview(self, fub_id: int, plan_name: str, kind: str, slot: int) -> bool:
        """Render a backup of a deleted function plan as a frozen preview.

        Returns True once it is the preview, False when the snapshot is gone (deleted meanwhile)
        or a newer preview took over while it rendered. Unlike a snapshot render of an existing plan, no live values are
        overlaid: the live plan under this fub_id (if any) is an unrelated plan that reused
        the id, so translating its connection values would color the wires with foreign
        data. Stops the preview poll for the same reason, and keeps the snapshot's stored
        labels (its markers/IOs may be gone or renamed by now).
        """
        self.stop_preview()
        cache_generation_before = self._preview_cache_generation
        snapshot = await self.function_plan_backup.async_get_snapshot(kind, fub_id, plan_name, slot)
        if snapshot is None:
            _LOGGER.warning(
                "[%s] Plan preview: backup %s[%d] of deleted plan '%s' (fub=%s) not found",
                self.server_id,
                kind,
                slot,
                one_line(plan_name),
                fub_id,
            )
            return False
        markers_by_id, webio_by_id, ios_by_id = self._resolve_preview_label_maps(snapshot.get("labels"))
        catalog = await self.function_plan_catalog.async_get_catalog()
        block_settings = snapshot_block_settings(snapshot)
        render_elements, render_catalog = expand_autohide_blocks(
            snapshot.get("elements") or {}, catalog, block_settings
        )
        format_suffix, canvas = self._snapshot_format_title_and_canvas(fub_id, snapshot_paper_format(snapshot))
        svg_content = render_plan_svg(
            render_elements,
            snapshot.get("connections") or {},
            render_catalog,
            markers_by_id,
            webio_by_id,
            ios_by_id,
            plan_name,
            f"{_ORPHANED_PREVIEW_TITLE_SUFFIX} {format_suffix}".rstrip(),
            _build_sun_times(self.hass),
            canvas=canvas,
            connection_values=None,
            knx_by_id=self.function_plan_knx_label_map(),
            onewire_by_id=self.function_plan_onewire_label_map(),
            plan_id=str(fub_id),
            block_values=block_settings,
        )
        if cache_generation_before != self._preview_cache_generation:
            # A newer render (another plan picked meanwhile) owns the preview now.
            _LOGGER.debug("[%s] Orphaned plan preview skipped: a newer preview was armed meanwhile", self.server_id)
            return False
        # captured_at from the snapshot read above, before any await: it names what was rendered,
        # even when a delete shifted the slots meanwhile.
        await self._async_publish_plan_preview(
            fub_id, plan_name, f"orphan:{kind}:{slot}", svg_content, captured_at=snapshot.get("captured_at")
        )
        self.async_update_listeners()
        return True

    def _armed_snapshot_live_id_map(self, fub_id: int, source: str) -> dict[str, str] | None:
        """The already-armed snapshot's live-id translation table, if this render refreshes it.

        Returns None when this is a first-time view of a snapshot (or of a different one than
        currently armed) — the caller then fetches the live plan once and builds a fresh table,
        instead of doing that live-elements fetch on every debounced/polled re-render.
        """
        cache = self._preview_plan_cache
        if cache is not None and cache.get("snapshot_source") == source and cache["fub_id"] == fub_id:
            return cache.get("live_id_map")
        return None

    async def _resolve_preview_connection_values(
        self, fub_id: int, elements: dict[str, Any], source: str
    ) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
        """Return (connection_values for render_plan_svg, live_id_map to cache alongside it).

        Live source: the plain live per-connection ground truth, no translation needed.
        Snapshot source: the same ground truth, translated from the live plan's element ids to
        this snapshot's own (possibly renumbered-since-capture) ids via build_source_id_translation.
        """
        if source == "live":
            return self._connection_values, None
        live_id_map = self._armed_snapshot_live_id_map(fub_id, source)
        if live_id_map is None:
            live_plan_data = await self.api.function_plan_load_elements(fub_id)
            live_id_map = (
                build_source_id_translation(elements, live_plan_data.get("elements", {})) if live_plan_data else {}
            )
        connection_values = {
            snap_id: self._connection_values[live_id]
            for snap_id, live_id in live_id_map.items()
            if live_id in self._connection_values
        }
        return connection_values, live_id_map

    def _resolve_preview_label_maps(
        self, label_metadata: dict[str, dict[str, str]] | None
    ) -> tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]:
        """Return (markers_by_id, webio_by_id, ios_by_id), overlaid with snapshot labels if given."""
        label_maps: tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]] = self.function_plan_label_maps()
        if label_metadata:
            label_maps = snapshot_label_maps(label_metadata, *label_maps)
        return label_maps

    def _build_preview_title_and_canvas(
        self, fub_id: int, paper_format: tuple[str, int, str] | None = None, live: bool = True
    ) -> tuple[str, Any]:
        """Build the Studio-style title suffix (state + paper/DPI) and canvas bounds for a live plan.

        Title suffix carries the plan's live state + paper/DPI (Studio-style header info),
        rendered at half the plan-name size. The state is read from the live fub data — a backup
        of a plan that is gone shows only its stored format (nothing without one). paper_format:
        a backup's own format, shown instead of the live one (the plan may have been switched to
        another paper since). live=False without one: a backup whose format is not known — sized
        like the live plan, but the title names no format it cannot vouch for.
        """
        if (active := self.api.get_fub_active(fub_id)) is None:
            return self._snapshot_format_title_and_canvas(fub_id, paper_format)
        state = f"[{'aktiv' if active else 'inaktiv'}]"
        if paper_format is not None:
            format_suffix, canvas = self._snapshot_format_title_and_canvas(fub_id, paper_format)
            return f"{state} {format_suffix}", canvas
        # Paper-sized viewBox: same relative element scale for every plan of this paper
        # format instead of blowing a nearly empty plan up to full card width.
        canvas = self.api.get_fub_canvas_bounds(fub_id)
        if not live:
            return state, canvas
        return f"{state} [{self.api.get_fub_paper_format(fub_id)} | {self.api.get_fub_dpi(fub_id)}dpi]", canvas

    def _snapshot_format_title_and_canvas(
        self, fub_id: int, paper_format: tuple[str, int, str] | None
    ) -> tuple[str, Any]:
        """Title suffix "[paper | dpi]" and canvas bounds of a backup's own format; ("", None) without one."""
        if paper_format is None:
            return "", None
        paper, dpi, orientation = paper_format
        canvas = self.api.get_fub_canvas_bounds(fub_id, paper_name=paper, orientation=orientation, resolution=dpi)
        return f"[{paper} | {dpi}dpi]", canvas

    def _update_live_preview_cache(
        self,
        fub_id: int,
        plan_name: str,
        elements: dict[str, Any],
        connections: dict[str, Any],
        plan_switched: bool,
    ) -> None:
        """Arm the preview cache for the live plan and restart the connection poll on plan switch."""
        self._preview_plan_cache = {
            "fub_id": fub_id,
            "plan_name": plan_name,
            "elements": elements,
            "connections": connections,
            **_plan_ref_ids(elements),
            "snapshot_source": None,
            "label_metadata": None,
            "block_settings": None,
            "paper_format": None,
            "live_id_map": None,
        }
        self._preview_cache_generation += 1
        if plan_switched:
            self._restart_connection_poll(fast=self._connection_poll_fast_requested)
            self._preview_auto_stop_minutes = _PREVIEW_AUTO_STOP_DEFAULT_MINUTES
            self._restart_preview_auto_stop()

    def _update_snapshot_preview_cache(
        self,
        fub_id: int,
        plan_name: str,
        elements: dict[str, Any],
        connections: dict[str, Any],
        kind: str,
        slot: int,
        label_metadata: dict[str, dict[str, str]] | None,
        block_settings: Mapping[str, Mapping[str, str]] | None,
        live_id_map: dict[str, str] | None,
        paper_format: tuple[str, int, str] | None = None,
    ) -> None:
        """Arm the preview cache for a frozen backup snapshot (wiring stays put, values stay live).

        label_metadata / block_settings / paper_format: the snapshot's own, frozen with its wiring.

        live_id_map: this snapshot's element-id -> live-plan element-id translation (see
        build_source_id_translation), reused as-is by subsequent refreshes of the SAME
        snapshot instead of being rebuilt on every debounced/polled re-render.
        """
        source = f"snapshot:{kind}:{slot}"
        cache = self._preview_plan_cache
        already_armed = cache is not None and cache.get("snapshot_source") == source and cache["fub_id"] == fub_id
        self._preview_plan_cache = {
            "fub_id": fub_id,
            "plan_name": plan_name,
            "elements": elements,
            "connections": connections,
            **_plan_ref_ids(elements),
            "snapshot_source": source,
            "label_metadata": label_metadata,
            "block_settings": block_settings,
            "paper_format": paper_format,
            "live_id_map": live_id_map,
        }
        self._preview_cache_generation += 1
        if not already_armed:
            self._restart_connection_poll(fast=self._connection_poll_fast_requested)
            self._preview_auto_stop_minutes = _PREVIEW_AUTO_STOP_DEFAULT_MINUTES
            self._restart_preview_auto_stop()

    def schedule_plan_preview_refresh(self) -> None:
        """Debounced re-render of the currently armed plan preview after a value update.

        Called from the webhook update paths (update_marker/update_io_by_name) so the
        preview's pill values and red HIGH wires follow the plant in near-real-time — for a
        displayed backup snapshot this refreshes its live-value overlay only, the frozen
        wiring is untouched (see _update_snapshot_preview_cache). No-op while no plan cache is
        armed or a refresh is already scheduled; the render after the debounce window reads
        the then-current coordinator values, so every push that arrives within the window is
        included in that one refresh.
        """
        if self._preview_plan_cache is None or self._preview_refresh_cancel is not None:
            return
        self._preview_refresh_cancel = async_call_later(
            self.hass, _PREVIEW_LIVE_REFRESH_DELAY, self._async_refresh_plan_preview
        )

    async def _render_armed_preview(
        self, expected: dict[str, Any] | None, connection_values: dict[str, Any] | None = None
    ) -> None:
        """Re-render whatever is currently armed — the live plan or a frozen backup snapshot.

        Shared by the webhook-driven debounce and the Stufe-2 connection-value poll. Under the
        selection renders' lock (plan_preview), and only while `expected` is still the armed cache
        once it is held: a re-render of the old plan that waited for a newer selection must neither
        publish over it nor hand it the old plan's wire values (connection_values, from the poll).
        """
        async with self.preview_follow_lock:
            cache = self._preview_plan_cache
            if cache is None or cache is not expected:
                return
            if connection_values is not None:
                self._connection_values = connection_values
            await self.async_generate_plan_preview(
                cache["fub_id"],
                cache["plan_name"],
                cache["elements"],
                cache["connections"],
                cache["snapshot_source"] or "live",
                cache["label_metadata"],
                cache["block_settings"],
                cache["paper_format"],
            )

    async def _async_refresh_plan_preview(self, _now: Any) -> None:
        self._preview_refresh_cancel = None
        if (cache := self._preview_plan_cache) is None:
            return
        try:
            await self._render_armed_preview(cache)
        except Exception:
            # Log before cleanup: a failure inside _disarm_preview_cache()/_stop_connection_poll()
            # (both synchronous, no I/O, but not provably infallible) must never mask the actual
            # render failure's traceback.
            _LOGGER.exception("[%s] Plan preview refresh failed", self.server_id)
            # Disable further refreshes; the next selection change or card open re-arms. Also stop the
            # Stufe-2 connection-value poll — otherwise its timer keeps firing indefinitely as a
            # no-op against an already-cleared cache (#77).
            self._disarm_preview_cache()
            self._stop_connection_poll()

    def _restart_connection_poll(self, fast: bool) -> None:
        """(Re)start the Stufe-2 connection-value poll at the given cadence.

        Replaces any already-running timer (a plan switch or a debug-session toggle both
        call this) rather than layering a second one — see _CONNECTION_POLL_INTERVAL_*.
        """
        if self._connection_poll_cancel is not None:
            self._connection_poll_cancel()
        interval = _CONNECTION_POLL_INTERVAL_FAST if fast else _CONNECTION_POLL_INTERVAL_NORMAL
        self._connection_poll_cancel = async_track_time_interval(
            self.hass, self._async_poll_connection_values, interval
        )

    def _stop_connection_poll(self) -> None:
        if self._connection_poll_cancel is not None:
            self._connection_poll_cancel()
            self._connection_poll_cancel = None
        if self._preview_auto_stop_cancel is not None:
            self._preview_auto_stop_cancel()
            self._preview_auto_stop_cancel = None
        self._connection_values = {}
        # stop_preview() now runs this on every routine view switch (#75), not just rare
        # true removals — reset here so a transient failure streak doesn't carry into the
        # next arm and trip the breaker after fewer than _CONNECTION_POLL_MAX_FAILURES.
        self._connection_poll_fail_count = 0

    def _restart_preview_auto_stop(self) -> None:
        """(Re)arm the auto-stop timer at the currently requested duration.

        Called on every genuine (re-)arm of the preview (see _update_live_preview_cache /
        _update_snapshot_preview_cache) — always resets to _PREVIEW_AUTO_STOP_DEFAULT_MINUTES
        first; function_plan_preview_extend then bumps _preview_auto_stop_minutes and calls
        this again for the SAME arm, without touching the default for the next one.
        """
        if self._preview_auto_stop_cancel is not None:
            self._preview_auto_stop_cancel()
        self._preview_auto_stop_cancel = async_call_later(
            self.hass, self._preview_auto_stop_minutes * 60, self._async_auto_stop_preview
        )

    async def _async_auto_stop_preview(self, _now: Any) -> None:
        """Disarm a preview left open past its auto-stop window — see _PREVIEW_AUTO_STOP_DEFAULT_MINUTES."""
        self._preview_auto_stop_cancel = None
        _LOGGER.info(
            "[%s] Function Plan preview auto-stopped after %s min of inactivity-unaware runtime",
            self.server_id,
            self._preview_auto_stop_minutes,
        )
        self._fire_plan_system_event(
            f"Live-Poll nach {self._preview_auto_stop_minutes} Minuten automatisch gestoppt — "
            "Plan erneut öffnen, um ihn fortzusetzen"
        )
        self.end_preview_following()
        self._disarm_preview_cache()
        self._stop_connection_poll()

    def set_preview_auto_stop_extension(self, minutes: int) -> bool:
        """Extend the CURRENT arm's auto-stop window (function_plan_preview_extend service).

        In-memory only, for this arm alone — the next plan view resets to the default (see
        _restart_preview_auto_stop). No-op (returns False) while nothing is armed.
        """
        if self._preview_plan_cache is None:
            return False
        self._preview_auto_stop_minutes = minutes
        self._restart_preview_auto_stop()
        return True

    def _disarm_preview_cache(self) -> None:
        """Clear the armed-preview cache and bump _preview_cache_generation (see its docstring).

        Shared by every disarm path (explicit stop, auto-stop, refresh/poll failure, coordinator
        shutdown) so none of them can forget the generation bump and reintroduce the
        stale-render race (#77).
        """
        self._preview_plan_cache = None
        self._preview_cache_generation += 1

    @property
    def preview_armed(self) -> bool:
        """True while a plan preview (live or snapshot) is armed and its wire-value poll runs."""
        return self._preview_plan_cache is not None

    @property
    def preview_following(self) -> bool:
        """Whether 'Plan'/'Backup' selection changes are shown (plan_preview.async_follow_selection).

        While a preview is armed, and within the auto-stop window after a plan card opened: a frozen
        orphaned-plan render, an empty selection or a failed opening render arm nothing while the
        card still shows them. The window bounds that, as a closed browser tab sends no preview_stop.
        """
        return self.preview_armed or self.preview_card_open

    @property
    def preview_card_open(self) -> bool:
        """Whether a plan card opened or renewed its following within the window — armed preview or not."""
        return time.monotonic() < self._preview_following_until

    def start_preview_following(self, card_id: str | None = None) -> bool:
        """A plan card opened or is still open (function_plan_preview_start): its selection changes follow.

        Returns True when this card had been dropped as gone (its keepalives stalled, e.g. a frozen
        background tab) and the last remaining card's stop disarmed the preview, with nothing armed or
        disarmed since: the card must re-send its start. An auto-stop or the poll breaker stays in force.
        """
        now = time.monotonic()
        self._preview_following_until = now + _PREVIEW_AUTO_STOP_DEFAULT_MINUTES * 60
        if not card_id:
            return False
        self._preview_cards[card_id] = now
        was_dropped = self._preview_cards_dropped.pop(card_id, None) is not None
        if self._preview_card_sweep_cancel is None:
            # A card gone without its stop (closed tab, reload) is swept, not kept until the auto-stop.
            self._prune_preview_cards()
        return was_dropped and self._preview_cards_disarm_generation == self._preview_cache_generation

    def end_preview_following(self, card_id: str | None = None) -> bool:
        """A plan card closed (function_plan_preview_stop), or with card_id None every card (auto-stop).

        Returns False while another plan card is still alive (keepalive within _PREVIEW_CARD_ALIVE_SECONDS):
        its preview keeps running and following, and a sweep disarms once the last of them goes silent
        (a closed tab or a reloaded page sends no stop). Otherwise the following ends and True tells the
        caller to disarm. A stop without card_id (an older card, a script) ends it for every card, as before.
        """
        if card_id:
            self._preview_cards.pop(card_id, None)
            self._preview_cards_dropped.pop(card_id, None)
        else:
            self._preview_cards.clear()
            self._preview_cards_dropped.clear()
        if self._prune_preview_cards():
            return False
        self._end_all_preview_following()
        return True

    def _prune_preview_cards(self) -> bool:
        """Drop the cards whose keepalive stayed away too long; True while any card is still alive."""
        now = time.monotonic()
        for card, seen in list(self._preview_cards.items()):
            if now - seen >= PREVIEW_CARD_ALIVE_SEC:
                del self._preview_cards[card]
                self._preview_cards_dropped[card] = now
        # Each page load brings a new card id: forget drops older than a preview could run unattended,
        # also while it is extended past the default (function_plan_preview_extend).
        forget_before = now - max(_PREVIEW_AUTO_STOP_DEFAULT_MINUTES, self._preview_auto_stop_minutes) * 60
        self._preview_cards_dropped = {c: t for c, t in self._preview_cards_dropped.items() if t >= forget_before}
        if not self._preview_cards:
            return False
        if self._preview_card_sweep_cancel is not None:
            self._preview_card_sweep_cancel()
        oldest = min(self._preview_cards.values())
        self._preview_card_sweep_cancel = async_call_later(
            self.hass, oldest + PREVIEW_CARD_ALIVE_SEC - now, self._async_sweep_preview_cards
        )
        return True

    def _end_all_preview_following(self) -> None:
        self._cancel_preview_card_sweep()
        self._preview_following_until = 0.0
        self.preview_stop_generation += 1

    def _cancel_preview_card_sweep(self) -> None:
        if self._preview_card_sweep_cancel is not None:
            self._preview_card_sweep_cancel()
            self._preview_card_sweep_cancel = None

    async def _async_sweep_preview_cards(self, _now: Any) -> None:
        """The open plan cards: disarm once the last of them went silent (a closed tab sends no stop)."""
        self._preview_card_sweep_cancel = None
        if self._prune_preview_cards():
            return
        self._end_all_preview_following()
        if self.stop_preview_for_closed_cards():
            _LOGGER.info(
                "[%s] Live plan preview stopped: no open plan card answered for %s s (a card that wakes up resumes it)",
                self.server_id,
                PREVIEW_CARD_ALIVE_SEC,
            )

    def stop_preview_for_closed_cards(self) -> bool:
        """stop_preview once the last plan card closed (its stop, or the sweep): remembered for rearm."""
        if not self.stop_preview():
            return False
        self._preview_cards_disarm_generation = self._preview_cache_generation
        return True

    def stop_preview(self) -> bool:
        """Disarm the currently armed preview immediately (function_plan_preview_stop service).

        Called by the plan card's disconnectedCallback when it leaves the DOM (page
        navigation/close), so the Stufe-2 poll stops right away instead of continuing until
        _PREVIEW_AUTO_STOP_DEFAULT_MINUTES elapses (#75). No-op (returns False) while nothing
        is armed, same convention as set_preview_auto_stop_extension.
        """
        if self._preview_plan_cache is None:
            return False
        self._disarm_preview_cache()
        self._stop_connection_poll()
        return True

    def set_debug_session_active(self, active: bool) -> None:
        """Switch the Stufe-2 poll cadence for the plan card's debug box (function_plan_debug_session).

        `active` bumps the currently-armed live plan's poll to the 0.5 s cadence matching
        the card's webhook-debounce responsiveness (user request: wire colors should keep
        up with the debug log while someone is actually watching it); otherwise the 2 s
        background cadence continues. A no-op while no live plan preview is armed — the
        next arm (async_generate_plan_preview) picks up the requested cadence itself.
        """
        self._connection_poll_fast_requested = active
        if self._preview_plan_cache is not None:
            self._restart_connection_poll(fast=active)

    @_skip_when_connections_closed
    async def _async_poll_connection_values(self, _now: Any) -> None:
        """Stufe 2: refresh live per-connection wire values and re-render the armed plan
        (live plan or a displayed backup snapshot — see _render_armed_preview)."""
        cache = self._preview_plan_cache
        if cache is None:
            return
        try:
            preview_session = await self.api.ensure_preview_session()
            connection_values = await self.api.get_function_plan_connection_values(
                cache["fub_id"], session=preview_session
            )
        except Exception as err:
            if self.api.read_ended_with_the_session(err):
                # Unload or Home Assistant stopping closed the connections under this request (aiohttp's refusal, or
                # a transport error / timeout of the request in flight): no failure to count. Any other error stays
                # counted and logged, whatever the session is doing.
                _LOGGER.debug(
                    "[%s] Connection-value poll ended with the session: %s", self.server_id, type(err).__name__
                )
                return
            if self._preview_plan_cache is not cache:
                # The preview was stopped/replaced (stop_preview() or a new plan armed)
                # while this request was in flight — its failure no longer belongs to the
                # now-current preview's failure streak (#75). The identity compare is reliable
                # only because the cache is always reassigned wholesale, never mutated in
                # place (see _preview_plan_cache's definition).
                return
            self._connection_poll_fail_count += 1
            if self._connection_poll_fail_count >= _CONNECTION_POLL_MAX_FAILURES:
                _LOGGER.exception(
                    "[%s] Connection-value poll failed %s times in a row — disarming plan preview "
                    "(re-open the preview to retry)",
                    self.server_id,
                    self._connection_poll_fail_count,
                )
                self._disarm_preview_cache()
                self._stop_connection_poll()
                self._connection_poll_fail_count = 0
                self._fire_plan_system_event(
                    f"Live-Poll nach {_CONNECTION_POLL_MAX_FAILURES} fehlgeschlagenen Versuchen "
                    "gestoppt — Plan erneut öffnen, um ihn fortzusetzen"
                )
            else:
                _LOGGER.warning(
                    "[%s] Connection-value poll failed (%s/%s), will retry next cycle",
                    self.server_id,
                    self._connection_poll_fail_count,
                    _CONNECTION_POLL_MAX_FAILURES,
                )
                # The armed preview still pauses the run-state timer — keep the states coming, on
                # the admin session, since the preview session may be what just failed.
                await self._async_refresh_run_states_in_preview(None)
            return
        if self._preview_plan_cache is not cache:
            # Stale response for a preview that's no longer armed (stopped/replaced while
            # this request was in flight, #75) — discard it instead of overwriting the
            # currently armed preview's fresh connection values with old data. Relies on the
            # cache being reassigned wholesale on every (re-)arm, never mutated in place
            # (see _preview_plan_cache's definition).
            return
        self._connection_poll_fail_count = 0
        _LOGGER.debug(
            "[%s] Connection-value poll fub=%s plan=%s -> %s",
            self.server_id,
            cache["fub_id"],
            one_line(cache["plan_name"]),
            connection_values,
        )
        try:
            # Stored only once the lock is held and the cache is still this plan's (see there).
            await self._render_armed_preview(cache, connection_values)
        except Exception:
            _LOGGER.exception("[%s] Connection-value plan preview refresh failed", self.server_id)
        # After the render, so the plan view never waits for it; a failure here is counted
        # by the run-state poll itself and never disarms the preview.
        await self._async_refresh_run_states_in_preview(preview_session)

    async def async_shutdown(self) -> None:
        """Cancel a pending preview refresh before the coordinator shuts down."""
        self._stop_connection_poll()
        self._cancel_preview_card_sweep()
        # A pending KNX auto-tag reload belongs to this instance — the new one after a reload
        # re-detects anything still untagged on its own first poll.
        if self._knx_dpt_reload_cancel is not None:
            self._knx_dpt_reload_cancel()
            self._knx_dpt_reload_cancel = None
        if self._preview_refresh_cancel is not None:
            self._preview_refresh_cancel()
            self._preview_refresh_cancel = None
        # Disarm the preview cache too — otherwise a render still in flight at shutdown time
        # (e.g. an in-progress async_generate_plan_preview) could commit its cache after
        # HA has already moved on, one of the disarm paths missed by the original fix (#77).
        self._disarm_preview_cache()
        if self._system_info_task is not None:
            self._system_info_task.cancel()
            # Wait until it has stopped: async_unload_entry closes the API session right after.
            # asyncio.wait does not raise, so a cancellation of this shutdown itself still propagates.
            await asyncio.wait([self._system_info_task])
        try:
            await super().async_shutdown()
        finally:
            # Last: a failing save must not skip the cleanup above.
            await self._async_close_plan_preview_store()

    def _fire_plan_system_event(self, message: str) -> None:
        """Publish a card-only status line (not a signal value) — see _fire_plan_event.

        Unlike _fire_plan_event, not gated on the preview cache: callers (e.g. the auto-stop
        timer) may need to announce a state change made just as the cache is torn down.
        """
        self.hass.bus.async_fire(EVENT_PLAN_VALUE, {"server_id": self.server_id, "type": "system", "message": message})

    def _fire_plan_event(self, kind: str, ref_id: str, label: str, value: float | int | str | None) -> None:
        """Publish a value push on the HA bus IF it belongs to the live plan on display.

        The comexio-plan-card debug box subscribes to these events to show a timestamped
        log of everything happening in the currently rendered plan. Gated on the preview
        cache so an idle dashboard (no live preview armed) causes zero bus traffic.
        """
        cache = self._preview_plan_cache
        if cache is None or ref_id not in cache.get(f"{kind}_ids", ()):
            return
        self.hass.bus.async_fire(
            EVENT_PLAN_VALUE,
            {
                "server_id": self.server_id,
                "fub_id": cache["fub_id"],
                "plan_name": cache["plan_name"],
                "type": kind,
                "id": ref_id,
                "label": label,
                "value": value,
            },
        )

    @callback
    def _async_publish_pushed_value(self) -> None:
        """Notify listeners of a pushed value already merged into self.data in place (#122).

        Pushed means a webhook push or an optimistic update after a confirmed api.set_value —
        both prove the server reachable, so no unconfirmed path may call this.

        Deliberately does NOT call async_set_updated_data: that cancels and reschedules the
        update_interval refresh (and drops a pending debounced refresh) on every call, so at a
        webhook cadence below scan_interval the periodic poll — the safety net for missed pushes
        and the audits — would never run. last_update_success = True keeps what
        async_set_updated_data did: a push makes the entities available again after a failed poll.
        """
        self.last_update_success = True
        self.async_update_listeners()

    def update_marker(self, marker_id: str | int, value: float | int | str | None) -> None:
        marker_id_str = str(marker_id)
        previous = self.marker_states.get(marker_id_str)
        self.marker_states[marker_id_str] = value
        self._webhook_updated_markers.add(marker_id_str)  # R1: mark as received during possible fetch
        label = f"M{marker_id_str}"
        if self.data and "markers" in self.data:
            for m in self.data["markers"]:
                if str(m["id"]) == marker_id_str:
                    m["value"] = value
                    label = m.get("name") or label
                    break
        _LOGGER.debug(WEBHOOK_VALUE_LOG_MSG, "marker", one_line(label), value, previous)
        self._async_publish_pushed_value()
        self._fire_plan_event("marker", marker_id_str, label, value)
        self.schedule_plan_preview_refresh()

    def update_knx(self, knx_id: str | int, value: float | int | str | None) -> None:
        knx_id_str = str(knx_id)
        previous = self.knx_states.get(knx_id_str)
        self.knx_states[knx_id_str] = value
        self._webhook_updated_knx_ids.add(knx_id_str)  # R1: mark as received during possible fetch
        label = f"K{knx_id_str}"
        if self.data and "knx" in self.data:
            for k in self.data["knx"]:
                if str(k["id"]) == knx_id_str:
                    k["value"] = value
                    label = k.get("name") or label
                    break
        _LOGGER.debug(WEBHOOK_VALUE_LOG_MSG, "knx", one_line(label), value, previous)
        self._async_publish_pushed_value()
        self._fire_plan_event("knx", knx_id_str, label, value)
        self.schedule_plan_preview_refresh()

    def cached_value(self, target_type: str, target_id: str | int) -> object:
        """HA's own live value of a write target (marker, KNX object or IO), None if it has none.

        An IO's placeholder value (nothing read yet) is no value: the first real reading after it is one that came in.
        """
        key = str(target_id)
        if target_type == "marker":
            return self.marker_states.get(key)
        if target_type == "knx":
            return self.knx_states.get(key)
        return self.io_states.get(key) if key in self._io_real_value_ids else None

    def source_states(self, source: WebioClass) -> dict[str, Any]:
        """Live value cache for a marker-like source category (registry-driven: markers/KNX)."""
        return self.knx_states if source == WebioClass.KNX else self.marker_states

    def update_source(self, source: WebioClass, source_id: str | int, value: float | int | str) -> None:
        """Dispatch an optimistic value update to the right per-category cache updater."""
        (self.update_knx if source == WebioClass.KNX else self.update_marker)(source_id, value)

    def _names_another_io_now(self, io: Mapping[str, Any]) -> bool:
        """True for an IO of the previous scrape's index whose id the current scrape already gave another IO.

        A push for it (sent before Comexio deleted it, or before the index is rebuilt) must not land on the new one.
        """
        identity = _io_identity(io)
        return self._io_identities.get(io["id"], identity) != identity

    def _store_pushed_io_value(self, io: dict[str, Any], value: float | int | str | None) -> Any:
        """Store an IO's webhook value as the live path does, and return the previous one.

        Only a finite number counts as a reading (#175) and is stored as such (decimal comma accepted); anything
        else is stored as unknown, and must neither outlive a failed live fetch nor win R1 over the live answer of
        a poll in flight.
        """
        previous = self.io_states.get(io["id"])
        number = _live_io_number(value)
        self.io_states[io["id"]] = number
        io["value"] = number
        if number is None:
            self._io_real_value_ids.discard(io["id"])
            self._webhook_updated_io_ids.discard(io["id"])
        else:
            self._io_real_value_ids.add(io["id"])
            self._webhook_updated_io_ids.add(io["id"])  # R1: mark as received during possible fetch
            if self.awaiting_poll and io["ext_name"] in (offline := self.offline_extensions or set()):
                # Saved as offline but reading, so it is back; no poll corrects the saved flag before the full setup.
                self._handle_offline_extension_transitions(offline - {io["ext_name"]})
        return previous

    def _io_type_ignored(self, identifier: str) -> bool:
        """Whether the IO's type is one of the types left out of the import (#317)."""
        return io_type({"identifier": identifier}) in ignored_io_types(self.config_entry.options)

    def io_push_count(self, io_id: str) -> int:
        """How many webhook pushes this IO has received; a write reads it before and after (#259)."""
        return self._io_push_counts.get(io_id, 0)

    def update_io_by_name(
        self, ext_name: str, identifier: str, value: float | int | str | None, *, pushed: bool = True
    ) -> None:
        """Store an IO value; pushed=False marks HA's own write, which does not count as a push (#259)."""
        key = (ext_name.lower(), identifier.lower())
        ring = False
        if (io := self._io_index.get(key)) and self._names_another_io_now(io):
            _LOGGER.debug(
                WEBHOOK_FORMER_IO_LOG_MSG, self.server_id, f"{one_line(ext_name)} {one_line(identifier)}", value
            )
            self._warned_unknown_webhook_ios.discard(_webhook_warn_key("io", *key))  # unknown again: warn again
        elif io:
            previous = self._store_pushed_io_value(io, value)
            if pushed and self.io_states.get(io["id"]) is not None:
                # Only a reading counts: a junk push (stored as unknown) must not keep a successful write's value out.
                self._io_push_counts[io["id"]] = self._io_push_counts.get(io["id"], 0) + 1
            label = io.get("name") or f"{ext_name} {identifier}"
            _LOGGER.debug(WEBHOOK_VALUE_LOG_MSG, "io", one_line(label), value, previous)
            self._fire_plan_event("io", str(io["id"]), label, value)
            ring = pushed  # the event entities (a doorstation's bell) ring on a push, not on a poll or an own write
            self._warned_unknown_webhook_ios.discard(_webhook_warn_key("io", *key))  # unknown again: warn again
        elif self._io_type_ignored(identifier):
            # Comexio pushes until a sync removed the commands of a left-out type: no warning, it is not unknown (#317).
            # No value changed, so no preview refresh and, while the last poll succeeded, no listener notification:
            # such a push can come once per second per IO, and each notification rewrites every entity's state.
            # It still proves Comexio reachable, so after a failed poll it makes the entities available again.
            _LOGGER.debug(WEBHOOK_IGNORED_TYPE_IO_LOG_MSG, one_line(ext_name), one_line(identifier))
            if not self.last_update_success:
                self._async_publish_pushed_value()
            return
        else:
            self._log_unknown_webhook_io(
                _webhook_warn_key("io", *key),
                WEBHOOK_UNKNOWN_IO_LOG_MSG,
                one_line(ext_name),
                one_line(identifier),
                value,
            )
        self._async_publish_pushed_value()
        if ring and io:
            # After the publish: a push proves Comexio reachable, so a failed poll must not leave the entities
            # unavailable and swallow the press (a listener drops a ring while its entity is unavailable).
            async_dispatcher_send(
                self.hass,
                io_push_signal(self.server_id, io.get("ext_id", ""), identifier),
                self.io_states.get(io["id"]),
            )
        self.schedule_plan_preview_refresh()

    def update_quickbus_io(self, io_id: str | int, value: float | int | str | None) -> None:
        """Webhook push for an IO of a Quickbus device, addressed by its unique IO Id."""
        io_id_str = str(io_id)
        if (io := self._quickbus_index.get(io_id_str)) and self._names_another_io_now(io):
            _LOGGER.debug(WEBHOOK_FORMER_IO_LOG_MSG, self.server_id, one_line(io_id_str), value)
            self._warned_unknown_webhook_ios.discard(_webhook_warn_key("quickbus", io_id_str))  # warn again later
        elif io:
            previous = self._store_pushed_io_value(io, value)
            label = io.get("name") or io_id_str
            _LOGGER.debug(WEBHOOK_VALUE_LOG_MSG, "quickbus", one_line(label), value, previous)
            self._fire_plan_event("io", io_id_str, label, value)
            self._warned_unknown_webhook_ios.discard(_webhook_warn_key("quickbus", io_id_str))  # warn again later
        else:
            self._log_unknown_webhook_io(
                _webhook_warn_key("quickbus", io_id_str),
                WEBHOOK_UNKNOWN_QUICKBUS_IO_LOG_MSG,
                one_line(io_id_str),
                value,
            )
        self._async_publish_pushed_value()
        self.schedule_plan_preview_refresh()

    def _merge_onewire_values(self, sensors: list[dict[str, Any]]) -> None:
        """Give the freshly parsed 1-Wire sensors their last pushed reading (the config carries none).

        A push during the config fetch already sits in _onewire_values, so it survives the new parse. A sensor
        gone from the config (or the import switched off) drops its reading.
        """
        addresses = {sensor["address"] for sensor in sensors}
        self._onewire_values = {address: v for address, v in self._onewire_values.items() if address in addresses}
        for sensor in sensors:
            sensor["value"] = self._onewire_values.get(sensor["address"])

    def onewire_sensor(self, address: str) -> dict[str, Any] | None:
        """The data item of the 1-Wire sensor at address (exact match), None if the config has none."""
        return next((s for s in (self.data or {}).get(ONEWIRE_DATA_KEY, []) if s["address"] == address), None)

    def update_onewire(self, address: str, value: float | int | str | None) -> None:
        """Store a 1-Wire sensor's pushed reading; its command pushes the sensor address as the id.

        Only a finite number counts as a reading, anything else as unknown (like an IO's push). A sensor the data
        does not have yet (a push during the config fetch that brings it) keeps its reading in _onewire_values for
        the merge of that fetch, an unknown one as well (it is the sensor's last word, see _set_onewire_value);
        the merge drops it if the new config does not have the sensor either. Before the first refresh there is no
        data at all: only the saved sensors' commands have a webhook then (_saved_onewire_items), and their
        readings wait the same way.
        """
        address = str(address)
        kind = WebioClass.ONEWIRE
        warn_key = _webhook_warn_key(kind, address)
        if (sensor := self.onewire_sensor(address)) is None:
            kept = address in self._onewire_values or self._pending_onewire_values() < ONEWIRE_PENDING_VALUES_MAX
            if kept:
                self._onewire_values[address] = _live_io_number(value)
            if kept and self.data is None:
                # A saved sensor's reading during the first refresh: expected, no warning of an unknown sensor.
                _LOGGER.debug(WEBHOOK_EARLY_ONEWIRE_LOG_MSG, one_line(address), value)
            else:
                msg = WEBHOOK_UNKNOWN_ONEWIRE_LOG_MSG if kept else WEBHOOK_UNKNOWN_ONEWIRE_DROPPED_LOG_MSG
                self._log_unknown_webhook_io(warn_key, msg, one_line(address), value)
        else:
            previous = sensor.get("value")
            self._set_onewire_value(sensor, _live_io_number(value))
            _LOGGER.debug(WEBHOOK_VALUE_LOG_MSG, kind, one_line(sensor.get("name") or address), value, previous)
            self._warned_unknown_webhook_ios.discard(warn_key)
            # The plan element refers to the config id; labelled like its plan pill (function_plan_onewire_label_map).
            self._fire_plan_event(kind, str(sensor["id"]), onewire_entity_name(sensor), value)
        self._async_publish_pushed_value()
        self.schedule_plan_preview_refresh()

    def _pending_onewire_values(self) -> int:
        """How many kept readings belong to sensors the data does not have (yet); only these count to the bound."""
        sensors = self._saved_onewire_items() if self.data is None else self.data.get(ONEWIRE_DATA_KEY, [])
        configured = {sensor["address"] for sensor in sensors}
        return sum(address not in configured for address in self._onewire_values)

    def _saved_onewire_items(self) -> list[dict[str, Any]]:
        """The saved config's 1-Wire sensors while this setup has no data yet (async_seed_saved_onewire_sensors).

        The api holds them as its last known ones until the first refresh. None once there is data, and none with
        import_onewire off: their readings would be held for a merge that drops them.
        """
        if self.data is not None:
            return []
        category = SOURCE_CATEGORIES[WebioClass.ONEWIRE]
        conf = {**self.config_entry.data, **self.config_entry.options}
        if not conf.get(category.import_conf_key, category.import_default):
            return []
        return self.api.last_known_onewire_items

    def restore_onewire_value(self, address: str, value: float) -> None:
        """Seed a 1-Wire sensor's reading from its entity's last state after a restart, unless one was pushed since.

        Comexio pushes on change only, so a steady sensor would otherwise read unknown until its value moves.
        """
        if (sensor := self.onewire_sensor(address)) is not None and address not in self._onewire_values:
            self._set_onewire_value(sensor, value)

    def _set_onewire_value(self, sensor: dict[str, Any], value: float | None) -> None:
        """Set a configured sensor's reading; an unknown one (None) is kept as well, as its last word.

        Kept, not dropped: a push that made the reading unknown before the entity was added must stay unknown,
        not give way to the restored last state (restore_onewire_value yields to every address it finds here).
        """
        sensor["value"] = value
        self._onewire_values[sensor["address"]] = value

    async def _async_refresh_onewire_status(self, sensors: list[dict[str, Any]]) -> None:
        """Fetch the 1-Wire read status with the config poll; the readings themselves only come by push.

        Skipped without configured sensors (no request then). A failed fetch leaves the status unknown and warns
        once until a fetch works again. Never raises into the config poll, ConfigEntryAuthFailed aside.
        """
        if not sensors:
            self.onewire_status = None
            return
        try:
            statuses, error = await self.api.get_onewire_status()
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            # A bug, not a lapsed connection: logged with its traceback every time, like the free storage fetch.
            _LOGGER.exception("[%s] 1-Wire status fetch failed unexpectedly", self.server_id)
            statuses, error = None, f"unexpected error ({type(err).__name__})"
        self.onewire_status = statuses
        if statuses is not None:
            if self._onewire_status_warned:
                self._onewire_status_warned = False
                _LOGGER.info("[%s] 1-Wire status fetched again", self.server_id)
            return
        # The certificate repair is already raised; the status still turns unknown, without a warning.
        if error != SYSTEM_INFO_CERTIFICATE_CHANGED and not self._onewire_status_warned:
            self._onewire_status_warned = True
            _LOGGER.warning(
                "[%s] 1-Wire status not fetched, read errors of 1-Wire sensors unknown: %s", self.server_id, error
            )

    async def _async_refresh_doorstations(self) -> None:
        """Read the Doorstations from the IO home page with the config poll, for their cameras.

        A failed read keeps the known Doorstations and warns once until a read works again; an empty result is
        kept through a few polls (DoorstationTracker). Never raises into the config poll, ConfigEntryAuthFailed aside.
        """
        try:
            found, error = await self.api.get_doorstations()
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            # A bug, not a lapsed connection: logged with its traceback every time, like the 1-Wire status fetch.
            _LOGGER.exception("[%s] Doorstation fetch failed unexpectedly", self.server_id)
            found, error = None, f"unexpected error ({type(err).__name__})"
        if found is not None:
            if self._doorstations_warned:
                self._doorstations_warned = False
                _LOGGER.info("[%s] Doorstations fetched again", self.server_id)
            self.doorstations.update(found)
            return
        # The certificate repair is already raised; the cameras stay as they were, without a warning.
        if error != SYSTEM_INFO_CERTIFICATE_CHANGED and not self._doorstations_warned:
            self._doorstations_warned = True
            _LOGGER.warning("[%s] Doorstations not fetched, keeping the known cameras: %s", self.server_id, error)

    def _update_doorstation_function_plan_hint(
        self, ios: list[dict[str, Any]], options_at_poll: Mapping[str, Any], poll_start: float, *, scraped: bool
    ) -> None:
        """Raise or clear the Repair for Doorstations outside the IO function plan (doorstation_function_plan_hint.py).

        Runs after the Doorstations of this poll are read (_async_refresh_doorstations) and the IOs are indexed
        (offline extensions), so a first poll already sees both. Not before the Doorstation reads of this run can
        be trusted (DoorstationTracker.answered): after a reload the tracker starts empty, and a failed or a single
        empty first read would clear a Repair that still holds. Not from a poll that read no config page (`scraped`
        False: an empty answer on a non-200 leaves no IOs, which would clear the Repair until the next poll raised it
        again). Not when the options changed during the poll
        (identity, like the ignore-list audit): its IO list then belongs to the old ones, an IO import switched on
        meanwhile would clear the Repair. The next poll checks afresh (or the reload an options-flow save starts);
        an option the poll writes itself (ignore-list cleanup) skips the hint of that one poll only. Not from a poll
        that started before the one whose result the hint holds (a direct async_refresh() can overlap the scheduled
        poll): its IO list is older and would bring back a state a newer poll already replaced. Its Doorstation read
        still updates the shared tracker, so a Doorstation only that read found reaches the Repair with the next poll.
        """
        if not self.doorstations.answered:
            return
        if not scraped:
            _LOGGER.debug("[%s] Doorstation plan hint skipped: the poll read no config page", self.server_id)
            return
        if self.config_entry.options is not options_at_poll:
            _LOGGER.debug("[%s] Doorstation plan hint skipped: the options changed during the poll", self.server_id)
            return
        if poll_start < self._doorstation_function_plan_hint_poll_start:
            _LOGGER.debug("[%s] Doorstation plan hint skipped: a newer poll already checked it", self.server_id)
            return
        self._doorstation_function_plan_hint_poll_start = poll_start
        conf = {**self.config_entry.data, **options_at_poll}
        self.doorstation_function_plan_hint.update(
            doorstations=self.doorstations.known,
            ios=ios,
            # From the options alone, like managed_io_groups: the same selection decides what gets wired.
            selected_extensions=options_at_poll.get(CONF_FUNCTION_PLAN_IO_EXTENSIONS, []),
            offline_extensions=self.offline_extensions or set(),
            import_ios=conf.get(_IMPORT_IOS_KEY, True),
        )

    def _log_unknown_webhook_io(self, warn_key: tuple[str, ...], msg: str, *args: Any) -> None:
        """Warn about the first push of an unknown IO, log every later push of it at DEBUG only.

        Past WEBHOOK_UNKNOWN_IO_WARNED_MAX remembered IOs, one warning says so and a further unknown IO
        logs at DEBUG only: a warning on each of its pushes would bring back the log flood of #251.
        """
        warned = self._warned_unknown_webhook_ios
        if warn_key in warned:
            _LOGGER.debug(msg, *args)
            return
        if len(warned) < WEBHOOK_UNKNOWN_IO_WARNED_MAX:
            warned.add(warn_key)
            _LOGGER.warning(msg, *args)
            return
        if not self._warned_unknown_webhook_cap:
            self._warned_unknown_webhook_cap = True
            _LOGGER.warning(WEBHOOK_UNKNOWN_IO_CAP_LOG_MSG, WEBHOOK_UNKNOWN_IO_WARNED_MAX)
        _LOGGER.debug(msg, *args)

    async def async_load_extension_firmware(self) -> None:
        """Restore the last checked firmware snapshot from disk (called once at setup).

        Without this, every HA restart would reset extension_firmware to {} and
        _last_checked_fw_version to None — the update.* entities would flip back to
        Unknown, and the version gate would spuriously re-arm (a restart is not a real
        version change), triggering an unnecessary extra run of the risky check at the
        next nightly window.
        """
        stored = await self._firmware_store.async_load()
        if not stored:
            return
        self.extension_firmware = stored.get("extension_firmware", {})
        self._last_checked_fw_version = stored.get("last_checked_fw_version")

    async def async_load_extension_registry(self) -> None:
        """Restore the last known extension serial->name registry (called once at setup).

        Without this, every HA restart would forget which name was last seen for a given
        extension serial, and a Comexio-side rename that happened while HA was offline could
        never be detected as a rename (see async_detect_and_migrate_extension_renames).
        """
        stored = await self._extension_registry_store.async_load()
        if not stored:
            return
        self.extension_registry = stored.get("extensions", {})

    async def async_load_knx_dpt_catalog(self) -> None:
        """Restore the last known-good KNX DPT catalog from disk (called once at setup).

        Seeds api.ComexioAPI's in-memory cache before the first poll so its own fetch-failure
        fallback (get_knx_dpt_catalog: "return self._knx_dpt_catalog or {}") has something
        real to fall back to even on a fresh instance — see _knx_dpt_catalog_store's docstring
        for why that matters on every reload, not just a full HA restart.
        """
        stored = await self._knx_dpt_catalog_store.async_load()
        if not stored:
            return
        self.api.seed_knx_dpt_catalog(stored.get("catalog", {}), stored.get("version"))
        self._last_persisted_knx_dpt_catalog_version = stored.get("version")

    async def _maybe_persist_knx_dpt_catalog(self) -> None:
        """Persist the KNX DPT catalog when a freshly fetched version differs from disk.

        Only called after a non-empty knx_dpt_catalog was returned this poll (see
        _async_update_data) — version-gated like the other *_store saves in this class so an
        unchanged catalog (the common case, see get_knx_dpt_catalog's own version-cache check)
        doesn't hit disk every poll.
        """
        snapshot = self.api.get_knx_dpt_catalog_snapshot()
        if snapshot is None:
            return
        catalog, version = snapshot
        if version == self._last_persisted_knx_dpt_catalog_version:
            return
        await self._knx_dpt_catalog_store.async_save({"catalog": catalog, "version": version})
        self._last_persisted_knx_dpt_catalog_version = version

    async def _async_save_config(self) -> None:
        """Save the config this scraped poll read, for a setup that meets another certificate (#250).

        Written only when it changed: names, IOs and extensions rarely do, and no live value is saved.
        """
        if self._scraped_config is None:
            return
        saved, self._scraped_config = saved_config(self._scraped_config), None
        # The firmware too: the certificate rule of #294 needs it at a setup that meets another certificate. A poll
        # that read none keeps the one saved before.
        if isinstance(firmware := self.known_firmware, str):
            saved[SAVED_FIRMWARE_KEY] = firmware
            saved[SAVED_FIRMWARE_HOST_KEY] = self.config_entry.data.get(CONF_HOST)
        if saved == self._saved_config:
            return
        await self._saved_config_store.async_save(saved)
        self._saved_config = saved

    async def _async_save_config_or_keep_onewire_status(self, status_before: dict[str, OneWireStatus] | None) -> None:
        """Save the config; a save that fails fails the poll, so the 1-Wire status it fetched must not outlive it.

        HA keeps the data of the poll before when one fails, while _async_refresh_onewire_status has already set the
        status of the sensors this poll read: the entities would judge the old sensors by the new status.
        """
        try:
            await self._async_save_config()
        except Exception:
            self.onewire_status = status_before
            raise

    async def async_seed_saved_onewire_sensors(self) -> None:
        """Hand the api the 1-Wire sensors of the saved config as its last known ones, before the first refresh.

        A poll that reads no 1-Wire sensors (ComexioAPI._parse_onewire: no $FubModules, a changed group) keeps the
        last known ones, and a new api object knows none: without these the registered 1-Wire entities would get
        no entity object for this whole setup. A first refresh that parses the sensors replaces them. A store
        that is missing or unreadable leaves the api without any, as before; it never fails the setup.
        """
        try:
            # See _async_load_saved_data for what the load raises.
            stored = await self._saved_config_store.async_load()
        except (HomeAssistantError, OSError, NotImplementedError) as err:
            _LOGGER.warning(ONEWIRE_SAVED_CONFIG_UNREADABLE_LOG_MSG, self.server_id, repr(err))
            return
        if stored is None:
            # Not for an unreadable store (above and below): it proves nothing about an earlier poll.
            self._never_polled = True
            return
        if not is_saved_config(stored):
            _LOGGER.warning(ONEWIRE_SAVED_CONFIG_UNREADABLE_LOG_MSG, self.server_id, "not a saved config")
            return
        # Only the firmware read from this entry's host counts (a reconfigure may have pointed it at another one).
        if isinstance(firmware := stored.get(SAVED_FIRMWARE_KEY), str) and stored.get(
            SAVED_FIRMWARE_HOST_KEY
        ) == self.config_entry.data.get(CONF_HOST):
            self._saved_firmware = firmware
        self.api.seed_onewire_items(stored.get(ONEWIRE_DATA_KEY, []))

    @property
    def awaiting_poll(self) -> bool:
        """True while the data comes from the saved config and no scraped poll has filled it since."""
        return self.started_from_saved_config or self.first_poll_pending

    async def _async_load_saved_data(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """The saved config and the data it stands for with this entry's options; None when nothing usable was saved.

        The data is a copy: values written into its items never reach the stored config.
        """
        try:
            # A store of a newer version (after a downgrade) raises NotImplementedError: no migration back; a file
            # HA cannot read raises HomeAssistantError or OSError.
            stored = await self._saved_config_store.async_load()
            if stored is None:
                return None
            if not is_saved_config(stored):
                raise TypeError("not a saved config")
            conf = {**self.config_entry.data, **self.config_entry.options}
            data = copy.deepcopy(_imported_data(stored, conf))
            self._index_ios(data)
        except (
            HomeAssistantError,
            OSError,
            NotImplementedError,
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
        ) as err:
            # None keeps the setup going the way without a saved config instead of failing it for good.
            _LOGGER.warning(
                "[%s] Saved Comexio config is unreadable (%r); it cannot stand in for Comexio",
                self.server_id,
                err,
                exc_info=True,
            )
            return None
        return stored, data

    def _publish_saved_data(self, stored: dict[str, Any], data: dict[str, Any]) -> None:
        """Make the saved config's data this setup's data, in place of the first refresh."""
        conf = {**self.config_entry.data, **self.config_entry.options}
        self.cover_keywords = parse_keyword_list(conf.get(CONF_COVER_KEYWORDS, DEFAULT_COVER_KEYWORDS))
        # A reading pushed meanwhile waits in _onewire_values and goes onto its sensor like after a poll.
        self._merge_onewire_values(data[ONEWIRE_DATA_KEY])
        self.data = data
        # The unfiltered list, as the api keeps it: the import_onewire option is applied to what it returns.
        self.api.seed_onewire_items(stored.get(ONEWIRE_DATA_KEY, []))
        # Stands in for the first refresh, also one that failed on the certificate: the entities are available.
        self.last_update_success = True
        self.last_exception = None
        self._saved_config = stored

    async def async_start_from_saved_config(self) -> bool:
        """Take the config the last scraped poll saved as this setup's data, read only (#250).

        For a setup that meets another certificate than the pinned one: nothing goes out to that server, so the
        entities come from what Comexio last said, without a value until it pushes one. Webhook pushes keep them up
        to date; writes fail with the certificate as their cause. False when nothing usable was saved.
        """
        if (loaded := await self._async_load_saved_data()) is None:
            return False
        self._publish_saved_data(*loaded)
        self.started_from_saved_config = True
        self._reading_through_certificate_change = True
        _LOGGER.warning(
            "[%s] Comexio presents another certificate than the pinned one (see Repairs): set up read only from the "
            "config Comexio last sent — the entities take webhook pushes and show unknown until one arrives, nothing "
            "is written, and the plan, bus load, system and firmware checks wait until the certificate is accepted",
            self.server_id,
        )
        return True

    async def async_start_from_saved_states(self) -> bool:
        """First stage of a start with Home Assistant: the saved config plus one read of the live values.

        The full poll follows in the background (async_run_first_poll). False when nothing usable was saved, the
        live values could not be read (Comexio gave none for the markers, KNX objects or IOs, or answered with another
        certificate): the setup then runs the first refresh before anything else, as without a saved config.
        """
        started = time.monotonic()
        if (loaded := await self._async_load_saved_data()) is None:
            return False
        stored, data = loaded
        try:
            answered = await self._async_apply_saved_live_states(data)
        except (_PollMetAnotherCertificate, KeyError, TypeError, ValueError) as err:
            _LOGGER.warning(
                "[%s] No live values for the saved config (%r); reading Comexio in full", self.server_id, err
            )
            self.offline_extensions = None
            return False
        if not answered:
            # Entities that are available but unknown would hide an unreachable Comexio; the polled start reports it.
            _LOGGER.warning(
                "[%s] Comexio gave no live values for the saved config; reading Comexio in full", self.server_id
            )
            self.offline_extensions = None
            return False
        self._publish_saved_data(stored, data)
        self.first_poll_pending = True
        _LOGGER.info(
            "[%s] Set up from the saved config and the live values in %.1f s; the full poll follows",
            self.server_id,
            time.monotonic() - started,
        )
        return True

    async def _async_apply_saved_live_states(self, data: dict[str, Any], *, keep_known: bool = False) -> bool:
        """Live values of the markers, KNX objects and IOs onto the items of `data`.

        A saved config holds no values, so an item Comexio gave none for is unknown. keep_known (the "Update values"
        button, on the live data) leaves such an item at its last value. False when Comexio answered no values at all.
        """
        mismatches_before = self.api.certificate_mismatch_count
        max_ids = [max((int(item["id"]) for item in data[key]), default=0) for key in ("markers", "knx")]
        markers = knx = None
        if any(max_ids):
            markers, knx = await self.api.get_live_states(*max_ids)
            self._fail_poll_on_certificate_mismatch(mismatches_before)
        self._set_live_values(data["markers"], markers or {}, keep_known)
        self._set_live_values(data["knx"], knx or {}, keep_known)
        ios = [*data["io"], *data[QUICKBUS_IO_DATA_KEY]]
        await self._async_apply_io_live_states(ios, mismatches_before)
        self._merge_polled_states(data)
        self._merge_polled_knx_states(data["knx"], knx or {})
        return (markers is not None or not any(max_ids)) and not (ios and self._io_live_fetch_failing)

    @staticmethod
    def _set_live_values(items: list[dict[str, Any]], live: dict[str, Any], keep_known: bool) -> None:
        """The live value onto each item Comexio gave one for; the others become unknown unless keep_known."""
        for item in items:
            if item["id"] in live:
                item["value"] = clean_value(live[item["id"]])
            elif not keep_known:
                item["value"] = None

    def _values_refresh_blocked(self) -> bool:
        """Whether the live values cannot be read on their own now: a sync, restore or full poll runs, or the setup
        reads only the saved config because Comexio presents another certificate than the pinned one."""
        return self.started_from_saved_config or self._poll_or_write_running()

    async def _async_read_refreshed_values(self) -> str | None:
        """The read of "Update values", once more after a new login. None when Comexio answered, else why not."""
        if await self._async_apply_saved_live_states(self.data, keep_known=True):
            return None
        # The live read does not log in, and the last poll may be long ago: a lapsed admin session (login()
        # leaves a working one alone) is the likeliest cause, so read once more.
        if not await self.api.login():
            reasons = {
                LOGIN_ERROR_REJECTED: LOGIN_REJECTED_MSG,
                LOGIN_ERROR_CERTIFICATE: CERTIFICATE_CHANGED_MSG,
                LOGIN_ERROR_CONNECTION: VALUES_REFRESH_UNREACHABLE_MSG,
            }
            return reasons.get(self.api.last_login_error, VALUES_REFRESH_FAILED_MSG)
        # A sync, restore or full poll may have started during the login.
        if self._values_refresh_blocked():
            return VALUES_REFRESH_BLOCKED_MSG
        if await self._async_apply_saved_live_states(self.data, keep_known=True):
            return None
        # The IO read logs a repeated failure at DEBUG only, so the message's "see the log" needs a line of its own.
        _LOGGER.warning(
            "[%s] Comexio gave no values for some or all items (IO read error: %s)",
            self.server_id,
            self.api.io_live_fetch_error or "none, the marker/KNX read gave nothing",
        )
        return VALUES_REFRESH_FAILED_MSG

    async def async_refresh_live_values(self) -> dict[str, int]:
        """Read the live values of markers, KNX objects and IOs once, without scraping the config ("Update values").

        The count of each kind that is shown. Raises HomeAssistantError when nothing can be read now
        (VALUES_REFRESH_BLOCKED_MSG: also while another press is reading, and when a sync or poll started during the
        new login), the new login did not work (LOGIN_REJECTED_MSG, CERTIFICATE_CHANGED_MSG,
        VALUES_REFRESH_UNREACHABLE_MSG) or Comexio gave no values (VALUES_REFRESH_FAILED_MSG). What Comexio did
        answer is applied, the rest keeps its last value.
        """
        if not self.data or self._values_refresh_blocked() or self._values_refresh_lock.locked():
            raise HomeAssistantError(VALUES_REFRESH_BLOCKED_MSG)
        async with self._values_refresh_lock:
            # A poll that waited for the lock starts as soon as it is free: look again before reading beside it.
            if self._values_refresh_blocked():
                raise HomeAssistantError(VALUES_REFRESH_BLOCKED_MSG)
            # R1: a push during the reads below wins over their (older) answer.
            self._webhook_updated_markers.clear()
            self._webhook_updated_io_ids.clear()
            self._webhook_updated_knx_ids.clear()
            try:
                failure = await self._async_read_refreshed_values()
            except _PollMetAnotherCertificate as err:
                raise HomeAssistantError(str(err)) from err
            # Also after a half answer: what was read is in the data already and goes to the entities.
            # Only a complete read proves Comexio reachable and may undo a failed poll.
            publish = self.async_update_listeners if failure else self._async_publish_pushed_value
            publish()
            self.schedule_plan_preview_refresh()
            if failure:
                raise HomeAssistantError(failure)
            return {
                "markers": len(self.data["markers"]),
                "knx": len(self.data["knx"]),
                "io": len(self.data["io"]) + len(self.data[QUICKBUS_IO_DATA_KEY]),
            }

    async def async_run_first_poll(self) -> bool:
        """Second stage of the start: the first full poll, tried again until one has read the config.

        False when the entry unloads or Comexio refused the credentials (HA then asks for new ones).
        """
        delay = FIRST_POLL_RETRY_SEC
        failures = 0
        while self.first_poll_pending and not self.unloading:
            await self.async_refresh()
            if not self.first_poll_pending or isinstance(self.last_exception, ConfigEntryAuthFailed):
                break
            failures += 1
            # One warning per streak: the entities show the saved config meanwhile and the gates only say "later".
            _LOGGER.log(
                logging.WARNING if failures == 1 else logging.DEBUG,
                "[%s] The first poll failed (%s), attempt %d; tried again in %s s",
                self.server_id,
                type(self.last_exception).__name__ if self.last_exception else "no data read",
                failures,
                delay,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, FIRST_POLL_RETRY_MAX_SEC)
        return not self.first_poll_pending

    @property
    def saved_config_data(self) -> dict[str, Any] | None:
        """The config as the last scraped poll saved it (or as the setup read it), without live values."""
        return self._saved_config

    def changed_entity_sources(self, before: dict[str, Any]) -> list[str]:
        """The parts of the config the entities are built from that differ between `before` and the saved one now."""
        conf = {**self.config_entry.data, **self.config_entry.options}
        old = _entity_sources(before, conf)
        new = _entity_sources(self._saved_config or before, conf)
        return [key for key in _ENTITY_SOURCE_KEYS if old[key] != new[key]]

    async def async_load_watchdog_history(self) -> None:
        """Restore the persisted Bus-Load-Watchdog event history (called once at setup)."""
        stored = await self._watchdog_history_store.async_load()
        if not stored:
            return
        self.watchdog_history = stored.get("events", [])

    async def async_detect_and_migrate_extension_renames(self) -> list[dict[str, str]]:
        """Detect Comexio-side extension renames via their stable serial and migrate in place.

        Must run after the first refresh (self.data["extensions"] populated) and before the
        orphan-cleanup in __init__.py builds its active-unique-ids set, so migrated entities
        already carry their new unique_id/device identifiers when cleanup compares against it.
        Extensions currently offline are skipped: their serial's format changes (see
        aiocomexio.config.is_extension_offline) when a module drops offline, which would make it
        indistinguishable from an unrelated serial.
        """
        renames: list[dict[str, str]] = []
        dirty = False

        for meta in self.data.get("extensions", {}).values():
            serial = meta.get("serial", "")
            new_name = meta.get("name", "")
            if not serial or "-" not in serial:
                continue

            known = self.extension_registry.get(serial)
            if known is None:
                self.extension_registry[serial] = {"name": new_name}
                dirty = True
            elif known["name"] != new_name:
                old_name = known["name"]
                await self._migrate_extension_entities(old_name, new_name)
                self.extension_registry[serial]["name"] = new_name
                dirty = True
                renames.append({"old_name": old_name, "new_name": new_name})

        if dirty:
            await self._extension_registry_store.async_save({"extensions": self.extension_registry})

        return renames

    async def _migrate_extension_entities(self, old_name: str, new_name: str) -> None:
        """Rewrite unique_id/device identifiers for one renamed extension, in place."""
        ent_reg = er.async_get(self.hass)
        server_slug = self.server_id.lower()
        old_prefix = f"comexio_{server_slug}_{old_name.lower()}_"
        for entity_entry in er.async_entries_for_config_entry(ent_reg, self.config_entry.entry_id):
            if not entity_entry.unique_id.startswith(old_prefix):
                continue
            suffix = entity_entry.unique_id[len(old_prefix) :]
            new_uid = f"comexio_{server_slug}_{new_name.lower()}_{suffix}"
            if not ent_reg.async_get_entity_id(entity_entry.domain, DOMAIN, new_uid):
                ent_reg.async_update_entity(entity_entry.entity_id, new_unique_id=new_uid)

        dev_reg = dr.async_get(self.hass)
        if old_device := dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{server_slug}_{old_name}".lower()), self.config_entry.entry_id
        ):
            dev_reg.async_update_device(
                old_device.id,
                new_identifiers={(DOMAIN, f"{server_slug}_{new_name}".lower())},
                name=extension_device_name(self.server_id, new_name),
            )

        # Keep the firmware cache under the new name so update.* doesn't briefly show
        # "Unknown" until the next nightly firmware check re-populates it. Persisted
        # immediately so a restart before that nightly check doesn't reload the stale
        # old-name key from disk.
        if old_name in self.extension_firmware:
            self.extension_firmware[new_name] = self.extension_firmware.pop(old_name)
            await self._firmware_store.async_save(
                {
                    "extension_firmware": self.extension_firmware,
                    "last_checked_fw_version": self._last_checked_fw_version,
                }
            )

    def async_start_firmware_update_check(self):
        """Start the nightly firmware-check gate; returns the cancel callback.

        Fires once a day at FIRMWARE_CHECK_HOUR:FIRMWARE_CHECK_MINUTE, but the actual
        (output-interrupting) API call only runs when api.comexio_version has changed since
        the last successful check — see _async_firmware_check_tick.
        """
        return async_track_time_change(
            self.hass, self._async_firmware_check_tick, hour=FIRMWARE_CHECK_HOUR, minute=FIRMWARE_CHECK_MINUTE, second=0
        )

    async def _async_firmware_check_tick(self, _now: datetime | None = None, force: bool = False) -> bool:
        """Run the extension firmware check, but only if the IO-Server version moved on.

        A base firmware update makes a matching extension firmware update likely, so this
        piggybacks on api.comexio_version (already tracked for the catalog cache) instead of
        polling the risky checkextension_fwupdate endpoint on every nightly window. `force`
        bypasses the version gate (manual button press) — the endpoint's physical risk itself
        is unchanged either way. Returns whether the API call actually ran.
        """
        if self.os_update_hint.installing:  # the check can interrupt outputs and reads a Comexio mid-update
            return False
        current_version = self.api.comexio_version
        if not force and (current_version is None or current_version == self._last_checked_fw_version):
            return False
        data = await self.api.check_extension_firmware()
        if not data:
            return False
        self.extension_firmware = {item["name"]: item for item in data if "name" in item}
        self._last_checked_fw_version = current_version
        await self._firmware_store.async_save(
            {"extension_firmware": self.extension_firmware, "last_checked_fw_version": self._last_checked_fw_version}
        )
        async_dispatcher_send(self.hass, fw_update_signal(self.server_id))
        return True

    async def async_force_firmware_check(self) -> bool:
        """Force-run the extension firmware check outside its nightly window (manual button).

        Bypasses the comexio_version gate but not the endpoint's physical risk — Comexio
        warns it can briefly interrupt extension outputs. Returns whether the API call ran.
        """
        return await self._async_firmware_check_tick(force=True)

    def async_start_os_update_check(self):
        """Start the check for a newer Comexio OS release (os_update_hint.py); returns the cancel callback.

        Runs at OS_UPDATE_CHECK_HOURS on Monday to Friday, and once OS_UPDATE_FIRST_CHECK_DELAY_SEC after the
        start on any weekday: the offer is not persistent, so without that a restart would hide an open update
        until the next working day. The request takes about 8 s and Comexio answers requests in order, so it
        never runs inside a poll.
        """
        self.os_update_hint.remove_legacy_repair()
        cancel_time = async_track_time_change(
            self.hass, self._async_os_update_check_tick, hour=OS_UPDATE_CHECK_HOURS, minute=0, second=0
        )
        cancel_first = async_call_later(self.hass, OS_UPDATE_FIRST_CHECK_DELAY_SEC, self._async_os_update_first_check)

        @callback
        def cancel() -> None:
            self._os_update_cancelled = True
            cancel_time()
            cancel_first()
            if self._os_update_retry is not None:
                self._os_update_retry()
                self._os_update_retry = None

        return cancel

    async def _async_os_update_check_tick(self, now: datetime) -> None:
        """The scheduled check: working days only (the time pattern itself cannot tell weekdays apart)."""
        if dt_util.as_local(now).weekday() > OS_UPDATE_CHECK_LAST_WEEKDAY:
            return
        await self._async_check_os_update()

    async def _async_os_update_first_check(self, _now: datetime) -> None:
        """The check after the start, tried again while it cannot tell whether Comexio installs right now.

        That is the moment an installation from before a reload or restart has to be adopted.
        """
        self._os_update_retry = None
        if self._os_update_retries and not self._os_update_state_unknown:  # a scheduled check settled it meanwhile
            return
        if self._os_update_check_running:  # a scheduled check is at it: look again later, not counted as a try
            self._retry_os_update_check()
            return
        try:
            await self._async_check_os_update()
        except Exception:  # the retry has to follow
            _LOGGER.exception("[%s] OS update check failed", self.server_id)
        # An installation started from the update entity meanwhile is followed.
        if not self._os_update_state_unknown or self.os_update_hint.installing or self.unloading:
            return
        if self._os_update_retries >= OS_UPDATE_RETRY_MAX:
            _LOGGER.warning(
                "[%s] Whether Comexio installs an OS update is still not known; a running one is not followed before "
                "the next scheduled check",
                self.server_id,
            )
            return
        self._os_update_retries += 1
        self._retry_os_update_check()

    def _retry_os_update_check(self) -> None:
        if not (self.unloading or self._os_update_cancelled):
            self._os_update_retry = async_call_later(
                self.hass, OS_UPDATE_RETRY_DELAY_SEC, self._async_os_update_first_check
            )

    @_skip_when_connections_closed
    async def _async_check_os_update(self) -> None:
        """Ask Comexio for the offered OS version and let the hint take or clear the offer."""
        if self._os_update_check_running or self.os_update_hint.installing:
            return
        self._os_update_check_running = True
        try:
            self._os_update_state_unknown = True
            update = await self.api.check_os_update()
            if update is not None:
                compared = await self.os_update_hint.async_update(
                    update.release_version, self.api.comexio_version, self._async_fetch_os_release_notes
                )
                adopted = await async_adopt_running_os_update(self.hass, self)
                self._os_update_state_unknown = not (compared and adopted)
        finally:
            self._os_update_check_running = False

    async def _async_fetch_os_release_notes(self, version: str) -> tuple[str, ...]:
        """The release notes of one version from the manufacturer's page, over Home Assistant's own session.

        Never the Comexio session: it carries the admin login cookie, which must not go to another host.
        """
        return await fetch_release_notes(async_get_clientsession(self.hass), version)

    def async_start_webio_range_check(self):
        """Start the nightly Web-IO analog range-check gate; returns the cancel callback.

        Fires once a day at WEBIO_RANGE_CHECK_HOUR:WEBIO_RANGE_CHECK_MINUTE. The bulk config
        scrape ($FubModules["10"]) never returns Min/Max for HA's own Web-IO commands (see
        api.get_webio_command_form), so drift can only be detected by reading each analog
        command's edit form individually — one HTTP GET per command. That cost is why this
        runs on its own nightly schedule instead of piggybacking on the regular poll audit
        or the manual sync button.
        """
        return async_track_time_change(
            self.hass,
            self._async_webio_range_check_tick,
            hour=WEBIO_RANGE_CHECK_HOUR,
            minute=WEBIO_RANGE_CHECK_MINUTE,
            second=0,
        )

    async def _async_check_one_webio_range(
        self, name: str, cmd_id: Any, device: dict[str, Any], target: dict[str, Any], result: dict[str, int]
    ) -> None:
        """Check one analog Web-IO command's Min/Max against target; correct on drift.

        Mutates result's "checked"/"fixed"/"failed"/"correction_failed" counters in place —
        factored out of _async_webio_range_check_tick purely to keep that method's cognitive
        complexity down. "failed" counts unreadable commands (read errors); "correction_failed"
        counts commands that were read fine, found drifted, but whose corrective write failed —
        kept separate so a run where every fix fails can't misreport as a clean success.
        """
        device_id = device["device_id"]  # the caller excludes a device without one
        form = await self.api.get_webio_command_form(cmd_id, device_id)
        if form is None or form.min is None or form.max is None:
            result[RANGE_CHECK_FAILED] += 1
            return
        result[RANGE_CHECK_CHECKED] += 1
        if form.min == target["Min"] and form.max == target["Max"]:
            return

        if await self.api.save_single_command(device.get("base_id"), device_id, target, existing_cmd_id=cmd_id):
            result[RANGE_CHECK_FIXED] += 1
            _LOGGER.warning(
                "Web-IO command '%s' Min/Max drifted (%s/%s -> %s/%s); corrected.",
                one_line(name),
                form.min,
                form.max,
                target["Min"],
                target["Max"],
            )
        else:
            result[RANGE_CHECK_CORRECTION_FAILED] += 1
            _LOGGER.error("Failed to correct Web-IO command '%s' Min/Max drift.", one_line(name))

    def _webio_range_targets(self) -> dict[str, dict[str, Any]]:
        """The range check's target command by name, as build_webio_commands would create it today.

        include_held: a command kept for an IO without an entity still gets its range checked.
        """
        return {
            cmd["Name"]: cmd
            for cmd in self.api.build_webio_commands(
                self.server_id,
                self.webio_source_data(include_held=True),
                None,
                self.ignored_marker_ids,
                self.ignored_knx_ids,
            )
        }

    async def _async_webio_range_check_tick(self, _now: datetime | None = None) -> dict[str, int]:
        """Check and correct analog Web-IO command Min/Max drift against the target range.

        For every analog Web-IO command, compares its live Min/Max (read via
        api.get_webio_command_form) against the target build_webio_commands would create
        today — WEBIO_MARKER_ANALOG_MIN/MAX for markers, the authentic IO type range for
        physical IOs — and rewrites it via api.save_single_command on a mismatch. Returns a
        {"checked": n, "fixed": n, "failed": n, "correction_failed": n, "excluded": n,
        "skipped": 0|1} summary; shared by the nightly schedule and the manual force trigger.
        "skipped" is 1 (with the other counters left at 0) when no data is loaded yet, or while
        a sync is in progress — save_single_command would otherwise race the sync button's
        delta/full-recreate writes against the same Web-IO devices (see _sync_lock / R4) — or a
        function plan restore (sync and restore exclude each other, the range check counts as a sync) — so
        callers can tell "skipped" apart from a genuine clean run that found nothing to fix.
        "excluded" counts commands that were never read at all because they couldn't be matched
        to a target (naming mismatch, stale command) or are missing an id/device — kept separate
        so a mass name-matching regression can't hide behind a "Checked: N" count that quietly
        excludes most of the fleet.
        """
        result = {
            RANGE_CHECK_CHECKED: 0,
            RANGE_CHECK_FIXED: 0,
            RANGE_CHECK_FAILED: 0,
            RANGE_CHECK_CORRECTION_FAILED: 0,
            RANGE_CHECK_EXCLUDED: 0,
            RANGE_CHECK_SKIPPED: 0,
        }
        if not self.data:
            result[RANGE_CHECK_SKIPPED] = 1
            return result
        # A correction writes the whole target command, protocol included (#165): resolve the protocol first, as
        # a start from the saved config has run no audit yet. Not while a sync or a restore runs (resolving rewrites
        # the protocol the sync's builders follow), and checked again after the resolve, so that no await sits
        # between the last check and taking the lock (R4).
        if self._range_check_blocked():
            result[RANGE_CHECK_SKIPPED] = 1
            return result
        await self.async_webhook_target()
        if self._range_check_blocked():
            result[RANGE_CHECK_SKIPPED] = 1
            return result

        async with self._sync_lock:
            webio_commands = self.data.get("webio_commands", {})
            webio_devices = self.data.get("webio_devices", {})
            target_by_name = self._webio_range_targets()

            for name, cmd in webio_commands.items():
                if cmd.get("typeId") not in {2, "2"}:
                    continue
                target = target_by_name.get(name)
                cmd_id = cmd.get("cmdId")
                device = webio_devices.get(cmd.get("webioClass"), {})
                if target is None or not cmd_id or not device.get("device_id"):
                    result[RANGE_CHECK_EXCLUDED] += 1
                    _LOGGER.warning(
                        "Web-IO command '%s' excluded from range check (no matching target/id/device)", one_line(name)
                    )
                    continue
                try:
                    await self._async_check_one_webio_range(name, cmd_id, device, target, result)
                except Exception:
                    result[RANGE_CHECK_FAILED] += 1
                    _LOGGER.exception("Unexpected error checking Web-IO command '%s' range", one_line(name))

        _LOGGER.info(
            "[%s] Web-IO range check: %d checked, %d fixed, %d failed to read, %d correction failed, %d excluded",
            self.server_id,
            result[RANGE_CHECK_CHECKED],
            result[RANGE_CHECK_FIXED],
            result[RANGE_CHECK_FAILED],
            result[RANGE_CHECK_CORRECTION_FAILED],
            result[RANGE_CHECK_EXCLUDED],
        )
        return result

    # Class default: a coordinator built without __init__ (tests) is not running one.
    _webhook_migration_running: bool = False

    def async_start_webhook_migration(self):
        """Start the nightly migration of the Web-IO commands to their own webhook ids; returns the cancel callback."""
        return async_track_time_change(
            self.hass,
            self._async_webhook_migration_tick,
            hour=WEBHOOK_MIGRATION_HOUR,
            minute=WEBHOOK_MIGRATION_MINUTE,
            second=0,
        )

    @staticmethod
    def _protocol_differs(security: WebhookSecurity, name: str, target: Mapping[str, Any]) -> bool:
        """Whether the protocol this entry last wrote the command with is not the target's (#165).

        Comexio's scrape shows no protocol, so the ledger (``https_written``) is the record: a command that is not
        in it was written with HTTP. The read-back of the migration checks the real one.
        """
        return security.carries_https(name) != (target.get("Protocol") == WEBIO_PROTOCOL_HTTPS)

    def _protocol_pending_commands(self, security: WebhookSecurity) -> list[str]:
        """Names of the stored commands that carry their own path but not the protocol HA is reached with today.

        They keep the migration going after the old id is off: Comexio has to be sent them again, and restarted.
        """
        targets = self._webio_range_targets()
        return [
            name
            for name in self.data.get("webio_commands", {})
            if name in security.migrated
            and (target := targets.get(name)) is not None
            and self._protocol_differs(security, name, target)
        ]

    def _pending_webhook_migrations(self) -> list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]]:
        """(name, stored command, its device, target) of every command to rewrite: no path of its own or other protocol.

        The protocol is the one HA is reached with (api.webhook_protocol); a command that is not written with it
        is rewritten like one that has no path of its own yet (#165).
        """
        security = self.api.webhook_security
        targets = self._webio_range_targets()
        devices = self.data.get("webio_devices", {})
        pending = []
        for name, cmd in self.data.get("webio_commands", {}).items():
            target = targets.get(name)
            device = devices.get(cmd.get("webioClass"), {})
            if target is None or security is None:
                continue
            if name in security.migrated and not self._protocol_differs(security, name, target):
                continue
            if not cmd.get("cmdId") or not device.get("device_id"):
                continue
            pending.append((name, cmd, device, target))
        return pending

    def _unmigrated_webhook_commands(self, security: WebhookSecurity) -> list[str]:
        """Names of the stored commands that should carry their own path but are not in the ledger.

        A superset of what _pending_webhook_migrations can rewrite: a command without a command id or device id
        cannot be rewritten, yet still POSTs to the old id, so it must hold the old id switched on.
        """
        targets = self._webio_range_targets()
        return [
            name for name in self.data.get("webio_commands", {}) if name in targets and name not in security.migrated
        ]

    def _report_unrewritable_webhooks(self, unmigrated: list[str]) -> None:
        """Name the commands the run cannot rewrite (no command id or device id): they keep the old id switched on.

        In the log and as a repair, which stays until a run finds none left (a sync recreates such a command with
        its ids); a night without any takes it away again.
        """
        pending = {name for name, *_ in self._pending_webhook_migrations()}
        issue_id = f"{ISSUE_WEBHOOK_COMMANDS_STUCK}_{self.server_id}"
        if not (stuck := [name for name in unmigrated if name not in pending]):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        named = ", ".join(one_line(name) for name in stuck[:WEBHOOK_STUCK_LISTED])
        _LOGGER.warning(
            "[%s] %d Web-IO commands cannot be moved to their own webhook id (no command or device id found, a "
            "sync may fix it), so the old id stays on: %s",
            self.server_id,
            len(stuck),
            named,
        )
        async_create_entry_issue(
            self.hass,
            self.config_entry.entry_id,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_WEBHOOK_COMMANDS_STUCK,
            translation_placeholders={"server_id": self.server_id, "count": str(len(stuck)), "commands": named},
        )

    async def _async_webhook_migration_tick(self, _now: datetime | None = None) -> str:
        """Rewrite the Web-IO commands that still POST to the old webhook id, within the nightly budget.

        The command is written as the builder produces it today: its own path and payload, and the protocol HA is
        reached with (api.build_webio_commands); the device address is not touched. The old id stays
        registered until every command has been rewritten and Comexio restarted after the last write (Comexio only
        sends a changed command after a restart); then it is switched off. Returns one of the WEBHOOK_MIGRATION_*
        states.
        """
        security = self.api.webhook_security
        if security is None or not self.data or self.unloading:
            return WEBHOOK_MIGRATION_SKIPPED
        if self._first_poll_blocks("the webhook migration"):
            return WEBHOOK_MIGRATION_SKIPPED
        if not await self._async_resolve_webhook_target_for_nightly_run():
            return WEBHOOK_MIGRATION_SKIPPED
        return await self._async_run_webhook_migration(security)

    async def _async_resolve_webhook_target_for_nightly_run(self) -> bool:
        """Resolve the target the nightly run writes with; False if the run must not go on (nothing is written then).

        The commands are written with the protocol HA is reached with (#165). A start from the saved config has run
        no audit yet, so the target is resolved here instead of relying on the last poll. Not while the entry
        unloads, a run, a sync or a function plan restore is going on: resolving again would rewrite the protocol
        their builders follow, and a run that went on without resolving would write with a target of before (the
        restore may release its lock before the run's per-command check); the night is skipped and the next one
        tries again. The same check after the await (like the forced run) keeps an unload, a run, a sync or a restore
        that came in meanwhile from seeing a write or a ledger change.
        """
        if self._webhook_migration_cannot_start():
            return False
        await self.async_webhook_target()
        return not self._webhook_migration_cannot_start()

    async def _async_run_webhook_migration(self, security: WebhookSecurity) -> str:
        """The run of the nightly tick (or the forced one) once the target is resolved; one at a time.

        A second call while one runs (the forced run during the nightly one) is skipped: the forced run empties the
        ledger, which would put the commands the first run already moved back.
        """
        if self._webhook_migration_running:
            return WEBHOOK_MIGRATION_SKIPPED
        if (
            not security.legacy_enabled
            and security.protocol_write is None
            and not self._protocol_pending_commands(security)
            and not self._pending_webhook_migrations()  # a command the ledger never held and that can be rewritten
        ):
            return WEBHOOK_MIGRATION_SKIPPED
        self._webhook_migration_running = True  # no await between the check above and here
        try:
            return await self._async_migrate_and_finish(security)
        finally:
            self._webhook_migration_running = False

    def _report_webhook_leftovers(
        self, security: WebhookSecurity, unmigrated: list[str], protocol_left: list[str]
    ) -> int:
        """Report what the run could not move and return how many commands keep it going.

        With the old id on, a command without ids holds it on (repair). With it off, such a command keeps its path
        and, if that differs from the target's, holds the run until a sync recreates it (it is named in the log every
        night); only the old id's repair, whose text would be wrong, is left out.
        """
        if security.legacy_enabled:
            self._report_unrewritable_webhooks(unmigrated)
            self._warn_unrewritable_protocol(protocol_left)
            return len(unmigrated) + len(protocol_left)
        # The repair ("the old id stays on") would be wrong here; what is stuck is only logged.
        ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_WEBHOOK_COMMANDS_STUCK}_{self.server_id}")
        self._warn_unrewritable_protocol(list(dict.fromkeys([*protocol_left, *unmigrated])))
        rewritable = {name for name, *_ in self._pending_webhook_migrations()}
        return len({*protocol_left, *(name for name in unmigrated if name in rewritable)})

    async def _async_migrate_and_finish(self, security: WebhookSecurity) -> str:
        try:
            written, failed = await self._async_rewrite_pending_webhooks(security)
        finally:
            # The commands rewritten before an unexpected error are in Comexio already; keep them in the ledger.
            # A failing save must not replace that error, so it is logged here.
            try:
                await security.async_save()
            except Exception:
                _LOGGER.exception("[%s] The webhook ledger could not be saved", self.server_id)
                security.schedule_save()  # the marker of the rewrites must not be lost with this save
        unmigrated = self._unmigrated_webhook_commands(security)
        protocol_left = self._protocol_pending_commands(security)
        remaining = self._report_webhook_leftovers(security, unmigrated, protocol_left)
        _LOGGER.info(
            "[%s] Webhook id migration: %d rewritten, %d failed, %d left", self.server_id, written, failed, remaining
        )
        if remaining:
            # "All commands are rewritten, restart Comexio" is not true (any more): a sync or a deviating read-back
            # put a command back. The request comes again when every command is rewritten.
            if (
                not security.legacy_enabled
                and not self._pending_webhook_migrations()
                and self._restart_pending(security)
            ):
                # What is left cannot be rewritten (no ids): the commands that were still wait for their restart.
                self._notify_webhook_restart()
            else:
                self._dismiss_webhook_restart()
            return WEBHOOK_MIGRATION_FAILED if failed and not written else WEBHOOK_MIGRATION_PENDING
        return await self._async_finish_webhook_migration()

    def _warn_unrewritable_protocol(self, protocol_left: list[str]) -> None:
        """Name the commands that carry another protocol than HA is reached with but cannot be rewritten (no ids)."""
        pending = {name for name, *_ in self._pending_webhook_migrations()}
        if stuck := [name for name in protocol_left if name not in pending]:
            _LOGGER.warning(
                "[%s] %d Web-IO commands cannot be moved to the protocol Home Assistant is reached with (no command "
                "or device id found, a sync may fix it): %s",
                self.server_id,
                len(stuck),
                ", ".join(one_line(name) for name in stuck[:WEBHOOK_STUCK_LISTED]),
            )

    def _first_poll_blocks(self, what: str) -> bool:
        """Whether the first full poll is still pending, which `what` waits for (said in the log)."""
        if self.first_poll_pending:
            _LOGGER.info("[%s] The first poll has not finished: skipping %s", self.server_id, what)
        return self.first_poll_pending

    def _range_check_blocked(self) -> bool:
        """The entry unloads, the first poll is pending, or a sync or a function plan restore runs (the latter
        logged): no resolve, no write."""
        if self.unloading or self._first_poll_blocks("the Web-IO range check"):
            return True
        if self._sync_lock.locked() or self._restore_lock.locked():
            _LOGGER.warning(
                "[%s] Sync or function plan restore in progress, skipping Web-IO range check", self.server_id
            )
            return True
        return False

    def _webhook_migration_cannot_start(self) -> bool:
        """The entry unloaded, a run, a sync or a function plan restore is going on (the last two are logged).

        Read before the target is resolved (resolving rewrites the protocol every builder follows, which a sync under
        way must not see change) and again after it, because the await in between can change any of them.
        """
        if self.unloading or self._webhook_migration_running:
            return True
        if self._sync_lock.locked() or self._restore_lock.locked():
            _LOGGER.warning(
                "[%s] Sync or function plan restore in progress, skipping the webhook migration", self.server_id
            )
            return True
        return False

    async def async_force_webhook_migration(self) -> str:
        """Rewrite every Web-IO command now: its own webhook path and the protocol HA is reached with (#165).

        The manual counterpart of the nightly run, for when a user does not want to wait for it or does not trust
        what the ledger holds: the ledger forgets which commands were rewritten, so the run takes all of them again,
        and the restart request and the read-back follow as after the nightly run. Returns the WEBHOOK_MIGRATION_*
        state of the run; SKIPPED while a sync, a function plan restore or another run is going on (checked before and
        after the target is resolved; from the second check to the run there is no await, R4: the run takes the sync
        lock command by command).
        """
        security = self.api.webhook_security
        if security is None or not self.data or self.unloading:
            return WEBHOOK_MIGRATION_SKIPPED
        if self._first_poll_blocks("the webhook migration"):
            return WEBHOOK_MIGRATION_SKIPPED
        if self._webhook_migration_cannot_start():
            return WEBHOOK_MIGRATION_SKIPPED
        await self.async_webhook_target()
        if self._webhook_migration_cannot_start():
            return WEBHOOK_MIGRATION_SKIPPED
        recorded = set(security.migrated)
        security.migrated.clear()
        if not security.legacy_enabled:
            # With the old id off, a command that has no ids now cannot be rewritten and stays in the ledger, so that
            # its protocol is still tracked (the run is not reported done while it carries another one). With the old
            # id on it is forgotten: it holds the old id on and raises the repair, as any command without ids.
            current = set(self.data.get("webio_commands", {}))
            security.migrated.update((recorded & current) - {name for name, *_ in self._pending_webhook_migrations()})
        security.protocol_write = dt_util.utcnow()  # keeps the restart request and the read-back going afterwards
        return await self._async_run_webhook_migration(security)

    async def _async_rewrite_pending_webhooks(self, security: WebhookSecurity) -> tuple[int, int]:
        """(rewritten, failed) of one nightly run: stops at its budget, an unload or a function plan restore."""
        deadline = time.monotonic() + WEBHOOK_MIGRATION_BUDGET_SEC
        written = failed = 0
        for name, *_ in self._pending_webhook_migrations():
            async with self._sync_lock:
                # Re-read under the lock: a sync that held it may have recreated the command (new ids) or the
                # entry may be unloading, so the snapshot taken before the wait is stale.
                if time.monotonic() > deadline or self.unloading or self._restore_lock.locked():
                    break
                fresh = next((p for p in self._pending_webhook_migrations() if p[0] == name), None)
                if fresh is None:
                    continue
                _, cmd, device, target = fresh
                try:
                    ok = await self.api.save_single_command(
                        device.get("base_id"), device["device_id"], target, existing_cmd_id=cmd.get("cmdId")
                    )
                except Exception:
                    _LOGGER.exception("[%s] Moving Web-IO command '%s' failed", self.server_id, one_line(name))
                    ok = False
            if not ok:
                failed += 1
                _LOGGER.warning(
                    "[%s] Web-IO command '%s' could not be moved to its own webhook id", self.server_id, one_line(name)
                )
                continue
            written += 1
            self._keep_the_request_for_the_restart(security)
            if written % WEBHOOK_MIGRATION_SAVE_EVERY == 0:
                await security.async_save()
        return written, failed

    @staticmethod
    def _keep_the_request_for_the_restart(security: WebhookSecurity) -> None:
        """With the old id off, a command this run wrote is read back after Comexio restarted, whatever the ledger held.

        A command the ledger never held sets no marker when it is written (mark_written); with the old id on, the
        old id itself keeps the run going.
        """
        if not security.legacy_enabled and security.last_write is not None:
            security.protocol_write = security.last_write

    async def _async_verify_webhook_commands(self, security: WebhookSecurity) -> tuple[dict[str, str], list[str], bool]:
        """Read every migrated command back from Comexio: (name -> why it deviates, unreadable names, complete).

        A command counts as right when its path is the target's own, its body carries the target's server field
        (webhook_security.command_deviation) and its protocol is the target's (protocol_deviation, #165).
        Unreadable: Comexio gave no form, path or body, or no protocol where the target is HTTPS or a protocol move
        was made to HTTP (protocol_unproven). Not complete: the run stopped at its budget, an unload or a
        function plan restore before every command was read.
        """
        deadline = time.monotonic() + WEBHOOK_VERIFY_BUDGET_SEC
        targets = self._webio_range_targets()
        deviating: dict[str, str] = {}
        unreadable: list[str] = []
        for name in [n for n in self.data.get("webio_commands", {}) if n in targets and n in security.migrated]:
            stopped, form = await self._async_read_webhook_command(name, deadline)
            if stopped:
                return deviating, unreadable, False
            if form is None or form.parameter is None or form.data is None:
                unreadable.append(name)
                continue
            protocol = getattr(form, "protocol", None)
            # Path and body are judged first: a form without a protocol field proves nothing about the protocol,
            # but a path that drifted is a deviation whatever the protocol is.
            if why := command_deviation(targets[name], form.parameter, form.data):
                deviating[name] = why
            elif protocol_unproven(targets[name], protocol, moving=name in security.protocol_moved):
                unreadable.append(name)
            elif why := protocol_deviation(targets[name], protocol):
                deviating[name] = why
        return deviating, unreadable, True

    async def _async_read_webhook_command(self, name: str, deadline: float) -> tuple[bool, Any]:
        """(stopped, form) of one command's edit form; stopped when the deadline, an unload or a restore ends the run.

        The ids are read under the lock: a sync that held it may have recreated the command while this waited.
        """
        async with self._sync_lock:
            if time.monotonic() > deadline or self.unloading or self._restore_lock.locked():
                return True, None
            cmd = self.data.get("webio_commands", {}).get(name, {})
            device_id = self.data.get("webio_devices", {}).get(cmd.get("webioClass"), {}).get("device_id")
            if not device_id or not cmd.get("cmdId"):
                return False, None
            try:
                return False, await self.api.get_webio_command_form(cmd["cmdId"], device_id)
            except Exception:
                _LOGGER.exception("[%s] Reading Web-IO command '%s' failed", self.server_id, one_line(name))
                return False, None

    def _warn_webhook_verification(self, deviating: dict[str, str], unreadable: list[str], complete: bool) -> None:
        """Say why the old webhook id stays on after the verification."""
        _LOGGER.warning(
            "[%s] The old webhook id stays on: %d Web-IO commands differ from their target in Comexio (%s), %d "
            "could not be read (%s)%s",
            self.server_id,
            len(deviating),
            "; ".join(f"{one_line(name)}: {why}" for name, why in deviating.items()) or "-",
            len(unreadable),
            ", ".join(one_line(name) for name in unreadable[:10]) or "-",
            "" if complete else ", the check ran out of time",
        )

    async def _async_save_webhook_security(self, security: WebhookSecurity) -> bool:
        """Persist the webhook ledger and switch; False (logged) when the store refuses."""
        try:
            await security.async_save()
        except Exception:
            _LOGGER.exception("[%s] The webhook ledger could not be saved", self.server_id)
            return False
        return True

    async def _async_finish_webhook_migration(self) -> str:
        """Switch the old webhook id off once Comexio has restarted after the last command was rewritten."""
        security = self.api.webhook_security
        if security is None:
            return WEBHOOK_MIGRATION_SKIPPED
        if self._restart_pending(security):
            self._notify_webhook_restart()
            return WEBHOOK_MIGRATION_NEEDS_RESTART
        # Comexio restarted since the last write: an earlier "restart needed" notice is out of date.
        self._dismiss_webhook_restart()
        if self._webio_range_targets() and not self.data.get("webio_commands"):
            return await self._async_finish_without_stored_commands(security)
        deviating, unreadable, complete = await self._async_verify_webhook_commands(security)
        if deviating:
            # Out of the ledger: the next run rewrites them, and Comexio has to restart after that again.
            security.migrated.difference_update(deviating)
        if deviating or unreadable or not complete:
            self._warn_webhook_verification(deviating, unreadable, complete)
            if deviating:
                await self._async_save_webhook_security(security)
            return WEBHOOK_MIGRATION_PENDING
        if self._restart_pending(security):
            # A sync wrote a command while the verification ran (it lasts minutes): that write is not restarted yet.
            self._notify_webhook_restart()
            return WEBHOOK_MIGRATION_NEEDS_RESTART
        if not security.legacy_enabled:
            # The old id was off already: this run only moved commands to another protocol (#165), and every one is
            # read back right.
            return await self._async_end_protocol_move(security)
        _LOGGER.debug(
            "[%s] Switching the old webhook id off (Comexio boot %s, last write %s)",
            self.server_id,
            self.system_info.boot_time,
            security.last_write,
        )
        security.end_protocol_move()  # every command is read back right: nothing waits for a restart any more
        if not await self._async_switch_legacy_webhook_id_off(security):
            # Not persisted: after a restart the old id would be on again, so do not run on a state that is lost.
            return WEBHOOK_MIGRATION_PENDING
        if self._restart_pending(security):
            # A sync wrote a command while the switch was being saved: it still posts to its old path.
            security.legacy_enabled = True
            if not await self._async_save_webhook_security(security):
                _LOGGER.error(
                    "[%s] The old webhook id is on again in memory, but the store still holds it switched off; a "
                    "delayed save retries",
                    self.server_id,
                )
                security.schedule_save()
            self._notify_webhook_restart()
            return WEBHOOK_MIGRATION_NEEDS_RESTART
        self._clear_webhook_migration_notices()
        self.sync_webhooks()
        _LOGGER.info("[%s] Old webhook id switched off: every Web-IO command uses its own", self.server_id)
        return WEBHOOK_MIGRATION_DONE

    async def _async_end_protocol_move(self, security: WebhookSecurity) -> str:
        """End of a run that only moved commands to another protocol: nothing waits for a restart any more."""
        security.end_protocol_move()
        if not await self._async_save_webhook_security(security):
            # The store still holds the marker, which would raise the restart request again after a start.
            security.schedule_save()
        if self._restart_pending(security):
            # A sync wrote a command while the save ran (a move to another protocol set the marker again): that write
            # is not restarted yet, so the move is not over (as after the verification above). It stays open: with
            # the marker unset, the next nightly run would skip, and no run would take the request back once Comexio
            # has restarted.
            security.protocol_write = security.last_write
            if not await self._async_save_webhook_security(security):
                security.schedule_save()  # the store holds no marker: a lost one would end the request silently
            self._notify_webhook_restart()
            return WEBHOOK_MIGRATION_NEEDS_RESTART
        self._clear_webhook_migration_notices()
        _LOGGER.info("[%s] Every Web-IO command carries the protocol Home Assistant is reached with", self.server_id)
        return WEBHOOK_MIGRATION_DONE

    async def _async_finish_without_stored_commands(self, security: WebhookSecurity) -> str:
        """End of a run that found targets but no stored command: switched off when none of our Web-IO devices exists.

        Every night an entry that never synced ends here, and nothing of ours exists that could push to the old id
        (a device of the user's own, under another name, holds no command of this entry). Otherwise Comexio may still
        hold commands this scrape did not show (a poll that did not read `$WebDevices`): an incomplete scrape,
        nothing was verified, the old id stays on.
        """
        if not security.legacy_enabled:
            if self._scrape_shows_no_device_of_ours():
                # The old id is off and `$WebDevices` was read without a device of ours: no command of ours exists,
                # so there is no protocol to move either.
                return await self._async_end_protocol_move(security)
            # An empty command list can also be an incomplete scrape (a poll that did not read `$WebDevices`): the
            # marker and the moved commands stay, so that a later complete scrape is read back.
            _LOGGER.warning(
                "[%s] The protocol move is not over: no Web-IO command is known to verify, and the last scrape does "
                "not show that none exists (a sync recreates missing commands)",
                self.server_id,
            )
            return WEBHOOK_MIGRATION_PENDING
        if self._legacy_webhook_id_unneeded(security):
            security.end_protocol_move()  # no command of ours exists: no protocol move waits for a restart
            if await self._async_switch_legacy_webhook_id_off(security):
                _LOGGER.info(
                    "[%s] No Web-IO device of this entry exists: the old webhook id is switched off", self.server_id
                )
                self.sync_webhooks()
                return WEBHOOK_MIGRATION_DONE
            _LOGGER.warning(
                "[%s] The old webhook id stays on: switching it off could not be saved, the next run tries again",
                self.server_id,
            )
            return WEBHOOK_MIGRATION_PENDING
        _LOGGER.warning("[%s] The old webhook id stays on: no Web-IO command is known to verify", self.server_id)
        return WEBHOOK_MIGRATION_PENDING

    async def _async_settle_legacy_webhook_id(self) -> None:
        """Switch the old webhook id off at the first scraped poll that proves Comexio has no Web-IO device of ours.

        A new store starts with the old id on, for the commands of an installation from before the per-command ids.
        A missing saved config only says that no poll of this entry ran before (it is no proof either: a jump from a
        version before the saved config, or a restored `.storage`, leaves it missing, too). The proof is the poll:
        `$WebDevices` was read and holds no device under one of our names (`count_own_web_devices`; the user's own
        devices do not count), so no command exists that could push to the old id, and the commands a sync creates
        later carry their own id from the start. Left on, the old id would stay open until
        the first sync, a Comexio restart and the verification of the nightly migration, accepting any marker or IO
        value on a guessable path.
        Nothing is decided without that proof: a poll that did not read `$WebDevices` (the commands of our classes
        are found through it, so `webio_commands` would be empty although they exist) leaves the question open for
        the next one, a Comexio with a Web-IO device of ours (an entry created anew on one that still holds commands
        of an earlier entry, a pre-split device) keeps the migration, and so does a store that was recorded for another
        host (`host_changed`, persisted): the commands of that host may still push to the old id, and the new host's
        empty `$WebDevices` says nothing about them. A save that fails is tried again at the next poll. Both
        retries last only as long as this run: the config is saved after the poll, and an entry with a saved config is
        not decided any more (it keeps the old id, the safe side).
        """
        if not self._never_polled:
            return
        if self._own_web_device_count is None or not self._last_poll_scraped:
            _LOGGER.debug(
                "[%s] $WebDevices was not read from a scraped config: the old webhook id is decided at a later poll",
                self.server_id,
            )
            return
        security = self.api.webhook_security
        if security is None or not self._legacy_webhook_id_unneeded(security):
            _LOGGER.debug(
                "[%s] The old webhook id is kept for the migration (%d Web-IO devices of this entry)",
                self.server_id,
                self._own_web_device_count,
            )
            self._never_polled = False
            return
        if not await self._async_switch_legacy_webhook_id_off(security):
            return
        self._never_polled = False
        _LOGGER.info(
            "[%s] Comexio has no Web-IO device of this entry yet: the old webhook id is not needed and stays off",
            self.server_id,
        )

    def _scrape_shows_no_device_of_ours(self) -> bool:
        """True when the last poll, committed and not overlapped, scraped `$WebDevices` and found no device of ours.

        The flags are set before a poll commits its data, so a poll under way (or overlapping ones) would pair them
        with the data of another poll.
        """
        return (
            self._last_poll_scraped
            and self._own_web_device_count == 0
            and self.last_update_success
            and not self._polls_open
            and not self._poll_overlap
        )

    def _legacy_webhook_id_unneeded(self, security: WebhookSecurity | None) -> bool:
        """True when the last poll scraped the config and found no Web-IO device of ours: nothing pushes to the old id.

        Not when this entry rewrote or recorded a command (`migrated`, `last_write`) or the ledger was recorded for
        another host (`host_changed`): those commands may still push to it, and the new host's empty list says
        nothing about them. A command a sync creates later carries its own id from the start.
        """
        return (
            security is not None
            and security.legacy_enabled
            and self._last_poll_scraped
            and self._own_web_device_count == 0
            and not security.migrated
            and security.last_write is None
            and not security.host_changed
        )

    async def _async_switch_legacy_webhook_id_off(self, security: WebhookSecurity) -> bool:
        """Switch the old webhook id off and persist it; False (kept on) when the store refuses.

        While the save runs the old id is already refused (`accepts` reads the flag): a push in that one store write
        is dropped, and a failing store reverts the flag at once.
        """
        security.legacy_enabled = False
        saved = False
        try:
            saved = await self._async_save_webhook_security(security)
        finally:
            if not saved:
                # Not persisted (a refused save, or the save cut short by an unload): after a restart the old id
                # would be on again, so do not run on a state that is lost (a cancel after the write went through
                # leaves the store off and memory on: the old id is gone at the next start, the intended end).
                security.legacy_enabled = True
                # An uptime reading during the save saw the old id off and counted the restore as decided.
                self._webhook_notices_restored = False
                # A restore that gave up (or failed) before starts over with its full number of attempts.
                self._webhook_restore_failures = 0
        return saved

    def _dismiss_webhook_restart(self) -> None:
        """Take back the request to restart Comexio: its notification and its repair."""
        persistent_notification.async_dismiss(self.hass, webhook_restart_notification_id(self.server_id))
        ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_WEBHOOK_RESTART}_{self.server_id}")

    def _clear_webhook_migration_notices(self) -> None:
        """Take back everything the migration asked of the user: the old id is off, there is nothing left to do."""
        self._dismiss_webhook_restart()
        ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_WEBHOOK_COMMANDS_STUCK}_{self.server_id}")

    def _restart_pending(self, security: WebhookSecurity) -> bool:
        """True while Comexio has not restarted since the last command write (it sends a changed command only then)."""
        boot_time = self.system_info.boot_time
        if security.last_write is None:
            return False
        return boot_time is None or dt_util.as_utc(boot_time) <= security.last_write

    def _notify_webhook_restart(self) -> None:
        """Ask the user to restart Comexio so it sends the rewritten commands: a notification and a repair.

        The repair stays until the old id is off or a run finds Comexio restarted (the same places that take the
        notification back), so it does not depend on the notification having been seen.
        """
        async_create_entry_issue(
            self.hass,
            self.config_entry.entry_id,
            f"{ISSUE_WEBHOOK_RESTART}_{self.server_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_WEBHOOK_RESTART,
            translation_placeholders={"server_id": self.server_id},
        )
        persistent_notification.async_create(
            self.hass,
            f"Web-IO commands of {self.server_id} were rewritten (a webhook id of their own, or the protocol "
            "Home Assistant is reached with), but Comexio only sends a changed command after a restart. Restart "
            "the Comexio server; the nightly run checks the commands after that, and switches the old webhook id "
            "off if it is still on.",
            title="Comexio: restart needed",
            notification_id=webhook_restart_notification_id(self.server_id),
        )

    def _restore_webhook_migration_notices(self) -> None:
        """After a start, raise again what the last nightly run asked of the user, once.

        The two repairs and the notification are not persistent, so a restart of Home Assistant drops them while
        the old id stays on, and they would come back only at the next 01:30 run. This runs with every uptime
        reading and only reports: nothing is rewritten, verified or switched off here, that stays with the nightly
        run, and the same stocktake that run ends with decides what is raised. The restart request waits for the
        first reading that gives Comexio's boot time (before that `_restart_pending` would take an unknown boot
        time for a restart still to come); the stuck repair does not need it. Nothing is decided
        from a poll that did not scrape the config (its `webio_commands` may be empty or incomplete, which would
        take a stuck repair away or raise a restart request wrongly): the next uptime reading tries again, and
        so it does after a failure, as the run counts as done only once it went through. A start from the saved
        config runs no uptime reading (the entry is read only and writes nothing, so there is no migration to
        report on); the full setup that follows does.
        """
        security = self.api.webhook_security
        if self._webhook_notices_restored or self.unloading or security is None:
            return
        if not security.legacy_enabled and security.protocol_write is not None:
            self._restore_protocol_restart_notice(security)
            return
        if not security.legacy_enabled:
            # Decided: the old id is off, nothing is left to ask for. A run that persisted that and ended before it
            # took its notices back (an unload cancelled it) leaves them standing in this process: take them back.
            self._clear_webhook_migration_notices()
            self._webhook_notices_restored = True
            return
        if not self._webhook_stocktake_readable(security):
            _LOGGER.debug("[%s] The webhook migration notices wait for a readable stocktake", self.server_id)
            return
        unmigrated = self._unmigrated_webhook_commands(security)
        # The stuck repair needs no boot time, so an unreadable uptime holds back neither raising it nor taking it away.
        self._report_unrewritable_webhooks(unmigrated)
        if not unmigrated and self.system_info.boot_time is None:
            # Only the restart request depends on Comexio's boot time (`_restart_pending` takes an unknown one for a
            # restart still to come): with commands left to rewrite there is none to make, so it waits only when
            # nothing is left.
            _LOGGER.debug("[%s] The webhook migration notices wait for Comexio's boot time", self.server_id)
            return
        if not unmigrated and self._restart_pending(security):
            self._notify_webhook_restart()
        else:
            # A reload of the entry (not only a restart) comes through here, too: a request to restart Comexio
            # that an earlier run raised is out of date once a command is left to rewrite or Comexio restarted.
            self._dismiss_webhook_restart()
        self._webhook_notices_restored = True

    def _restore_protocol_restart_notice(self, security: WebhookSecurity) -> None:
        """The old id is off, but commands were moved to another protocol and not read back yet (#165).

        Only the restart request is left to raise, and it waits for Comexio's boot time like the one of the id
        migration (an unknown boot time counts as a restart still to come).
        """
        if self.system_info.boot_time is None:
            _LOGGER.debug("[%s] The webhook migration notices wait for Comexio's boot time", self.server_id)
            return
        if self._restart_pending(security):
            self._notify_webhook_restart()
        else:
            self._dismiss_webhook_restart()
        self._webhook_notices_restored = True

    def _webhook_stocktake_readable(self, security: WebhookSecurity) -> bool:
        """True when `self.data` is a committed, complete read of the Web-IO side, so a stocktake may rely on it.

        Not while a poll is under way, up to the moment it returns (it sets `_last_poll_scraped` and
        `_own_web_device_count` before it commits its result, and keeps awaiting afterwards, so they would belong to
        data not yet in `self.data`), nor after polls that overlapped (the flags then belong to the poll that fetched
        last, the data to the one that returned last) until a poll ran alone, nor while a sync changes the Web-IO
        commands (the reload that closes it starts the restore again; `in_sync` is cleared before that reload, so
        the sync lock, which is held until the reload is through, counts too), nor after a poll that failed.
        `$WebDevices` must have been read (without it the commands of our classes are not found), and a ledger that
        names migrated commands next to no stored command at all means the commands were not decoded: either would
        take a stuck repair away and dismiss a restart request that is due.
        """
        return (
            bool(self.data)
            and self.last_update_success
            and not self._polls_open
            and not self._poll_overlap
            and not self.in_sync
            and not self._sync_lock.locked()
            and self._last_poll_scraped
            and self._own_web_device_count is not None
            and not (security.migrated and not self.data.get("webio_commands"))
        )

    async def async_force_webio_range_check(self) -> dict[str, int]:
        """Force-run the Web-IO analog range check outside its nightly window (manual trigger)."""
        return await self._async_webio_range_check_tick()

    def async_start_bus_load_poll(self):
        """Start the independent fast bus-workload poll; returns the cancel callback.

        Also fires one immediate tick so the diagnostics aren't stuck at "Unknown" for up
        to BUS_LOAD_POLL_INTERVAL_SEC after setup/reload (async_track_time_interval only
        fires after the first interval elapses).
        """
        self.hass.async_create_task(self._async_bus_load_tick(), name=f"comexio_{self.server_id}_bus_load_initial_tick")
        return async_track_time_interval(
            self.hass, self._async_bus_load_tick, timedelta(seconds=BUS_LOAD_POLL_INTERVAL_SEC)
        )

    def async_start_system_info_poll(self):
        """Start the uptime poll; returns the cancel callback.

        Fires one immediate tick, like async_start_bus_load_poll, so the uptime is there right after setup.
        The free storage and time server part is read by the config poll (see _async_refresh_system_info_storage).
        """
        self._async_schedule_system_info_tick()
        return async_track_time_interval(
            self.hass, self._async_schedule_system_info_tick, timedelta(seconds=UPTIME_POLL_INTERVAL_SEC)
        )

    @callback
    def _async_schedule_system_info_tick(self, _now: datetime | None = None) -> None:
        """Start a system info poll, unless one still runs or the entry unloads.

        One poll at a time, so an older one never overwrites a newer one's readings; async_shutdown
        cancels the running one before the API session closes under it.
        """
        if self.unloading:
            return
        if self._system_info_task is not None and not self._system_info_task.done():
            _LOGGER.debug("[%s] System info poll still running, skipping this tick", self.server_id)
            return
        self._system_info_task = self.hass.async_create_task(
            self._async_system_info_tick(), name=f"comexio_{self.server_id}_system_info_tick"
        )

    @_skip_when_connections_closed
    async def _async_system_info_tick(self, _now: datetime | None = None) -> None:
        """Fetch the uptime into self.system_info and notify its entities."""
        reading = await self.api.get_system_info(storage=False)
        if reading.uptime is None and self.api.session_is_gone:
            # A read that ended with the session counts no failure (same reason as the bus load tick).
            return
        self._note_system_info_dropped(self.system_info.apply_uptime(reading.uptime, dt_util.utcnow()), reading)
        try:
            self._restore_webhook_migration_notices()
        except Exception:
            # The uptime is applied already; a failing restore stays undone and is tried again at the next reading,
            # WEBHOOK_RESTORE_ATTEMPTS times (the nightly run raises what is due anyway), and must not end this task
            # as an unretrieved exception.
            self._webhook_restore_failures += 1
            gave_up = self._webhook_restore_failures >= WEBHOOK_RESTORE_ATTEMPTS
            self._webhook_notices_restored = gave_up
            _LOGGER.exception(
                "[%s] The webhook migration notices could not be raised again (attempt %d of %d%s)",
                self.server_id,
                self._webhook_restore_failures,
                WEBHOOK_RESTORE_ATTEMPTS,
                ", giving up: the nightly run raises what is due" if gave_up else "",
            )

    async def _async_refresh_system_info_storage(self) -> None:
        """Fetch free storage and time server settings; called by each config poll that fetched.

        Never raises into the config poll: an unexpected error is logged and counts as a failed fetch,
        ConfigEntryAuthFailed still propagates.
        """
        try:
            reading = await self.api.get_system_info(uptime=False)
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            if self.api.read_ended_with_the_session(err):
                # aiohttp's refusal on the closed connector passes through aiocomexio: no error line, no failed fetch.
                return
            _LOGGER.exception("[%s] Free storage fetch failed unexpectedly", self.server_id)
            reading = SystemInfoReading(None, None, "unexpected error")
        if reading.info is None and self.api.session_is_gone:
            # The read ended with the session: no failed fetch to count (it could clear the valid readings).
            return
        self._note_system_info_dropped(self.system_info.apply_storage(reading.info), reading)

    def _note_system_info_dropped(self, dropped: list[str], reading: SystemInfoReading) -> None:
        """Warn once per part whose readings just turned unknown, then tell the entities."""
        causes = {PART_SYSTEM_INFO: reading.info_error, PART_UPTIME: reading.uptime_error}
        for part in dropped:
            if causes[part] == SYSTEM_INFO_CERTIFICATE_CHANGED:
                # The certificate repair is already raised; the readings still turn unknown, without a warning.
                continue
            _LOGGER.warning(
                "[%s] System info poll failed %s times in a row, %s reset to unknown: %s",
                self.server_id,
                SYSTEM_INFO_FAIL_STREAK_THRESHOLD,
                part,
                causes[part],
            )
        async_dispatcher_send(self.hass, system_info_signal(self.server_id))

    def async_start_plan_run_state_poll(self):
        """Start the function plan run-state poll; returns the cancel callback.

        No immediate tick: the first refresh has just read every plan's Active flag.
        """
        return async_track_time_interval(
            self.hass,
            self._async_plan_run_state_tick,
            timedelta(seconds=FUNCTION_PLAN_RUN_STATE_POLL_INTERVAL_SEC),
        )

    @property
    def plan_run_states_available(self) -> bool:
        """False once FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD fetches since the last fresh state failed,
        or once FUNCTION_PLAN_LIST_UNREAD_THRESHOLD full polls brought no plan list (deleted plans unknown)."""
        return (
            self._plan_run_state_stale_count < FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD
            and self._plan_list_unread_polls < FUNCTION_PLAN_LIST_UNREAD_THRESHOLD
        )

    def plan_run_state_available(self, fub_id: int) -> bool:
        """Whether one plan's run state is fresh enough: the fetch works and answers for this plan."""
        return (
            self.plan_run_states_available
            and self._plan_run_state_missed.get(fub_id, 0) < FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD
        )

    def _poll_or_write_running(self) -> bool:
        """Whether a sync, repair, restore or full poll runs."""
        return self.in_sync or self._full_poll_running or self._sync_lock.locked() or self._restore_lock.locked()

    def _plan_run_state_poll_blocked(self) -> bool:
        """Whether a sync, repair, restore or full poll runs — the run-state fetch waits for it."""
        return self._poll_or_write_running()

    @_skip_when_connections_closed
    async def _async_plan_run_state_tick(self, _now: datetime | None = None) -> None:
        """Timer tick of the run-state poll; an armed preview's poll carries the states instead."""
        if self._preview_plan_cache is None:
            await self._async_refresh_plan_run_states()

    async def _async_refresh_run_states_in_preview(self, session: aiohttp.ClientSession | None) -> None:
        """Fetch the run states along with the preview's connection-value poll, rate-limited.

        The debug box polls the element values every 0.5 s; the run states come second there.
        """
        interval = (
            FUNCTION_PLAN_RUN_STATE_PREVIEW_DEBUG_INTERVAL_SEC
            if self._connection_poll_fast_requested
            else FUNCTION_PLAN_RUN_STATE_PREVIEW_INTERVAL_SEC
        )
        if time.monotonic() - self._plan_run_state_last_fetch >= interval:
            await self._async_refresh_plan_run_states(session)

    async def _async_refresh_plan_run_states(self, session: aiohttp.ClientSession | None = None) -> None:
        """Fetch every known plan's run state and refresh the entities if one changed.

        A failed fetch keeps the last known states; after FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD
        failures since the last fresh state the run-state sensors turn unavailable
        (plan_run_states_available). The endpoint's failure is logged once per outage, not per poll.
        """
        fub_ids = sorted(function_plan_ids(self.api.fub_data))
        if self._plan_run_state_fetching or self._plan_run_state_poll_blocked():
            return
        if not fub_ids:
            # No run state to fetch, but a watched plan deleted last still gets its vanished repair and push.
            await self._async_watch_plans_and_refresh()
            return
        self._plan_run_state_last_fetch = time.monotonic()
        run_state_mark = self.api.run_state_mark()
        cache_epoch = self.api.fub_cache_epoch()
        self._plan_run_state_fetching = True
        fetch_failed = False
        try:
            states = await self.api.get_function_plan_run_states(fub_ids, session=session)
            if not states:
                # aiocomexio skips every plan whose answer it cannot classify; none at all means
                # the answer format changed (e.g. new firmware) — no fresh state, not a success.
                raise ComexioDataError("no plan's run state could be read")
        except (RuntimeError, ComexioError, aiohttp.ClientError, TimeoutError) as err:
            if not await self._async_count_run_state_fetch_error(err, session):
                return
            fetch_failed = True
        finally:
            self._plan_run_state_fetching = False
        if fetch_failed:
            # The full polls may still read the plan list: a watched plan deleted meanwhile gets its vanished
            # repair and push. No plan is judged on the last known run states: the clock-based steps (existence
            # check, retry gap, boot grace) would run on an old reading as if it were new.
            await self._async_watch_plans_and_refresh(run_states_read=False)
            return
        # Only the fetch's own outage recovers here; an unread plan list ends with the next full poll.
        was_unavailable = self._plan_run_state_stale_count >= FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD
        if self._plan_run_state_fail_streak:
            _LOGGER.info(
                "[%s] Function plan run-state fetch works again after %s failure(s)",
                self.server_id,
                self._plan_run_state_fail_streak,
            )
        self._plan_run_state_fail_streak = 0
        self._plan_run_state_stale_count = 0
        self._note_comexio_reachable()
        # A dropped answer counts no misses either: its omissions may predate the plan list written meanwhile.
        state_changed = self._apply_fetched_run_states(states, run_state_mark, cache_epoch)
        missed_out = self.api.fub_cache_epoch() == cache_epoch and self._count_missed_plan_run_states(fub_ids, states)
        changed = state_changed or was_unavailable or missed_out
        if await self.async_watch_managed_plans() or changed:
            self.async_update_listeners()

    async def _async_count_run_state_fetch_error(self, err: Exception, session: aiohttp.ClientSession | None) -> bool:
        """Account for an error of the run-state fetch; False when it ended with the session and counts nothing.

        Unload or Home Assistant stopping closes the connections under the request, also for the callers outside
        the guarded tick (plan transition, start of a managed plan): that is no outage. A RuntimeError that is not
        aiohttp's refusal on the closed connector is a bug and goes on. Only the main session counts: a preview
        session that is closed while the main one is open still raises.
        """
        if self.api.read_ended_with_the_session(err):
            _LOGGER.debug("[%s] Run-state fetch ended with the session: %s", self.server_id, type(err).__name__)
            return False
        if isinstance(err, RuntimeError):
            raise err
        if isinstance(err, UNREACHABLE_ERRORS):
            self.note_comexio_unreachable()
        await self._async_plan_run_state_fetch_failed(err, session)
        return True

    async def _async_watch_plans_and_refresh(self, *, run_states_read: bool = True) -> None:
        """Run a watchdog check and refresh the entities when its stopped set changed."""
        if await self.async_watch_managed_plans(run_states_read=run_states_read):
            self.async_update_listeners()

    def _existing_plan_names(self, raw_ids: Iterable[Any]) -> dict[int, str]:
        """fub_id → name of those of raw_ids (ints or digit strings) Comexio still has."""
        plans: dict[int, str] = {}
        for value in raw_ids:
            try:
                fub_id = int(value)
            except (TypeError, ValueError):
                continue
            if fub := function_plan_info(self.api.fub_data, fub_id):
                plans[fub_id] = str(fub.get("Name") or fub_id)
        return plans

    def _managed_plan_names(self) -> dict[int, str]:
        """fub_id → name of the HA-managed plans (plan_map, trigger plan included) Comexio still has.

        A mapped ID that now carries another name counts as gone, as in _stale_plan_map_entries:
        Comexio reuses the IDs of deleted plans, and the watchdog must not start a stranger's plan.
        """
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        if not isinstance(raw_map, dict):
            return {}
        live = self._existing_plan_names(raw_map.values())
        return {fub_id: name for fub_id, name in live.items() if str(raw_map.get(name)) == str(fub_id)}

    def watchdog_user_plan_candidates(self) -> dict[int, str]:
        """fub_id → name of the plans the options can add to the watchdog: every plan except HA's own."""
        managed = self._managed_plan_names()
        return {
            fub_id: name
            for fub_id, name in self._existing_plan_names(self.api.fub_data).items()
            if fub_id not in managed
        }

    def _watched_user_plan_names(self) -> dict[int, str]:
        """fub_id → name of the user plans picked for the watchdog in the options (HA-managed ones left out).

        A pick whose ID now carries another name is left out (ID reused, or the plan renamed): the
        options show it as a pick to deselect next to the plan's current name.
        """
        raw_picks = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS) or []
        if not isinstance(raw_picks, list):
            return {}
        picks = [pick for value in raw_picks if (pick := parse_watchdog_user_plan_pick(value)) is not None]
        live = self._existing_plan_names(fub_id for fub_id, _ in picks)
        managed = self._managed_plan_names()
        return {
            fub_id: live[fub_id]
            for fub_id, name in picks
            if fub_id in live and fub_id not in managed and name in (None, live[fub_id])
        }

    def _unresolved_plan_identities(self) -> frozenset[tuple[int, str]]:
        """(fub_id, name) of the plan_map entries Comexio no longer has under that name.

        The user picks are not among them: such a pick raises its own repair (_vanished_user_plans).
        Empty without a live plan list: a failed fetch, or a cache holding only the plans HA itself
        created or looked up, must not read as every other plan gone. Once a poll read an empty
        plan list, every entry is unresolved (#140). An ID another entry still resolves is not
        unresolved: HA renamed the plan itself (a cluster join) and the old name is merely left over
        until the next sync prunes it — the watchdog keeps watching the plan under its new name.
        """
        if self.live_plan_list() is None:
            return frozenset()
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        identities = [(str(fub_id), name) for name, fub_id in raw_map.items()] if isinstance(raw_map, dict) else []
        live = self._existing_plan_names(fub_id for fub_id, _ in identities if fub_id.isdigit())
        resolved = {fub_id for fub_id, name in identities if fub_id.isdigit() and live.get(int(fub_id)) == name}
        return frozenset(
            (int(fub_id), name)
            for fub_id, name in identities
            if fub_id.isdigit() and fub_id not in resolved and live.get(int(fub_id)) != name
        )

    def _warn_unresolved_watch_picks(self) -> None:
        """Warn once per HA plan that drops out of the watchdog because its ID no longer carries its name."""
        unresolved = self._unresolved_plan_identities()
        for fub_id, name in sorted(unresolved - self._unresolved_watch_picks):
            _LOGGER.warning(
                "[%s] The function plan watchdog no longer watches HA's plan '%s' (ID %s): Comexio has no plan of "
                "that name under this ID any more (renamed, deleted, or the ID reused for another plan)",
                self.server_id,
                one_line(name),
                fub_id,
            )
        self._unresolved_watch_picks = unresolved

    def _watchdog_run_state(self, fub_id: int) -> bool | None:
        """A managed plan's run state for the watchdog; None while unreadable or just stopped by HA itself."""
        if not self.plan_run_state_available(fub_id) or self.api.ha_stopped_within(
            fub_id, FUNCTION_PLAN_WATCHDOG_HA_STOP_GRACE_SEC
        ):
            return None
        return self.api.get_fub_active(fub_id)

    def _watchdog_verified_run_state(self, fub_id: int) -> bool | None:
        """_watchdog_run_state, but a watched plan newly read as stopped stays None until its existence is checked.

        Comexio answers a deleted plan's run state like a stopped one's: reported straight away,
        a plan deleted in Comexio Studio raised a "not running" alarm with a "Start plan" action
        and a doomed auto-start (seen live 2026-10-14). So the first "stopped" asks for a full
        poll, which re-reads the plan list; a plan still listed after it is stopped, a deleted
        one drops out of the watched plans. A poll that brings no plan list must not silence the
        watchdog: after FUNCTION_PLAN_WATCHDOG_EXISTENCE_CHECK_MAX_SEC the plan is judged anyway.
        """
        state = self._watchdog_run_state(fub_id)
        if state is not False or fub_id in (self.plan_watchdog.stopped or {}):
            self._plan_stop_unverified.pop(fub_id, None)
            return state
        if (seen := self._plan_stop_unverified.get(fub_id)) is None:
            self._plan_stop_unverified[fub_id] = (self.plan_scrape_generation, time.monotonic())
            _LOGGER.info(
                "[%s] Function plan %s reads as not running; re-reading the plan list before reporting it",
                self.server_id,
                fub_id,
            )
            self.hass.async_create_background_task(
                self.async_request_refresh(), name=f"{DOMAIN}_{self.server_id}_plan_existence_check"
            )
            return None
        generation, since = seen
        if (
            self.plan_scrape_generation > generation
            or time.monotonic() - since >= FUNCTION_PLAN_WATCHDOG_EXISTENCE_CHECK_MAX_SEC
        ):
            return False
        return None

    def _vanished_user_plans(self) -> set[tuple[int, str]]:
        """(fub_id, name) of the user picks Comexio no longer has under their ID and name.

        Deleted, or (a named pick) its ID now carries another name: renamed and deleted-then-reused
        look alike, so both raise the same repair, which names the ID's current plan (vanished_id_holders).
        By ID and name: a reused ID can belong to two deleted picks ("47:X", "47:Y"). Only with a
        live plan list (see _unresolved_plan_identities). A bare-ID pick (saved before names were)
        watches whatever plan holds its ID; gone, it takes the name its backups carry, unless a named
        pick of the same ID names it. A pick the plan_map holds under the same ID and name is left out:
        that plan is HA's own. The ID alone proves nothing — a stale entry of another plan on a reused
        ID must not hide a deleted user plan.
        """
        raw_picks = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS) or []
        if self.live_plan_list() is None or not isinstance(raw_picks, list):
            return set()
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        if not isinstance(raw_map, dict):
            raw_map = {}
        picks = [pick for value in raw_picks if (pick := parse_watchdog_user_plan_pick(value)) is not None]
        named_ids = {fub_id for fub_id, name in picks if name is not None}
        vanished: set[tuple[int, str]] = set()
        live = self._existing_plan_names(fub_id for fub_id, name in picks if name is not None)
        for fub_id, name in picks:
            if self._user_pick_not_vanished(fub_id, name, live, named_ids):
                continue
            plan_name = name if name is not None else self._backed_up_plan_name(fub_id)
            if str(raw_map.get(plan_name)) != str(fub_id):  # else HA's own plan
                vanished.add((fub_id, plan_name))
        return vanished

    def _user_pick_not_vanished(self, fub_id: int, name: str | None, live: dict[int, str], named_ids: set[int]) -> bool:
        """Whether pick (fub_id, name) still finds its plan, or (a bare ID) a named pick of its ID speaks for it."""
        if name is None:
            return str(fub_id) in self.api.fub_data or fub_id in named_ids
        return live.get(fub_id) == name

    def vanished_id_holders(self, vanished: Iterable[tuple[int, str]]) -> dict[int, str]:
        """fub_id → name of the plan now holding the ID of a vanished pick: renamed, or the ID reused."""
        return self._existing_plan_names(fub_id for fub_id, _ in vanished)

    def plan_rename_suspected(self, fub_id: int, old_name: str, new_name: str) -> bool:
        """Whether plan new_name on fub_id looks like old_name renamed: their newest auto backups hash the same.

        A hint only (cache-only, backups loaded): the hash covers elements and wiring, not name or paper,
        so a plan deleted and rebuilt with the same content matches too. Without a backup on either side,
        or with both empty (all empty plans hash the same, see plan_has_elements), it is no rename.
        """
        if old_name == new_name:
            return False
        hashes = [self.function_plan_backup.newest_auto_hash_sync(fub_id, name) for name in (old_name, new_name)]
        return hashes[0] not in (None, EMPTY_PLAN_HASH) and hashes[0] == hashes[1]

    def _backed_up_plan_name(self, fub_id: int) -> str:
        """The one plan name the backups of fub_id carry; unnamed_plan_label for none or several (no restore then)."""
        names = self.function_plan_backup.plan_names_for_fub_id_sync(fub_id)
        return next(iter(names)) if len(names) == 1 else unnamed_plan_label(fub_id)

    def _plan_watch_blocked(self) -> bool:
        """Whether a sync, repair, restore, full poll or bus-load cascade runs — the watchdog judges nothing."""
        return self._watchdog_lock.locked() or self._plan_run_state_poll_blocked()

    @property
    def managed_plan_start_blocked(self) -> bool:
        """_plan_watch_blocked or a plan edit runs — no plan starts meanwhile.

        A plan edit leaves the judgement alone (HA's own stop is excused by ha_stopped_within), only
        an auto-start in it is deferred to the next check.
        """
        return self._plan_watch_blocked() or self.plan_edits_running or self.unloading

    async def async_watch_managed_plans(self, *, run_states_read: bool = True) -> bool:
        """Judge the watched plans' run states (see plan_watchdog); True if the stopped set changed.

        One check at a time: a check started meanwhile (e.g. by Stop watching) waits and then judges
        the picks and plan list as they are by then, after the older one has synced its view.
        run_states_read=False (the run-state fetch failed): every run state counts as unknown, so the
        check only syncs the vanished plans and keeps every verdict.
        """
        if self._plan_watch_blocked():
            return False
        async with self._plan_watch_check_lock:
            if self._plan_watch_blocked():
                return False
            return await self._async_watch_managed_plans(run_states_read)

    async def _async_watch_managed_plans(self, run_states_read: bool = True) -> bool:
        """async_watch_managed_plans' check, run under _plan_watch_check_lock."""
        if self.live_plan_list() is None:
            # Until a poll read the whole plan list, the cache holds only the plans HA created or looked
            # up, and a list with an unreadable entry may hide a watched plan: judging by either would
            # drop a watched plan without a word and clear its repair. Logged once per wait; a list that
            # stays unread is reported by _track_plan_list_read.
            if not self._plan_watch_deferred:
                _LOGGER.info(
                    "[%s] Function plan watchdog waits for a poll that reads the whole plan list", self.server_id
                )
                self._plan_watch_deferred = True
            return False
        self._plan_watch_deferred = False
        in_grace = self._plan_watch_held()
        self._warn_unresolved_watch_picks()
        user_plans = self._watched_user_plan_names()
        watched = {**user_plans, **self._managed_plan_names()}
        self._plan_stop_unverified = {
            fub_id: seen for fub_id, seen in self._plan_stop_unverified.items() if fub_id in watched
        }
        # In an outage and the boot grace after it a plan seen running still clears its verdict,
        # but no plan is judged stopped anew or started: a booting Comexio starts its plans itself.
        stopped_changed = await self.plan_watchdog.async_check(
            watched,
            self._watchdog_run_state_for(in_grace, run_states_read),
            user_plans.keys(),
            # During a plan edit the start would only be deferred, logged on every tick: it follows
            # with the first check after the edit.
            auto_start=run_states_read and not in_grace and not self.plan_edits_running,
        )
        # Read after the check's awaits (auto-starts, pushes): a vanished plan restored meanwhile is no longer
        # vanished, so its repair is not raised again nor its alarm sent again. No await between it and the sync.
        vanished = await self._async_vanished_user_plans_named()
        if await self._async_follow_vanished_renames(vanished):
            # Read again after its awaits: a rename followed or a plan restored meanwhile is no longer vanished.
            vanished = await self._async_vanished_user_plans_named()
        await self.plan_watchdog.async_sync_vanished(vanished, self.vanished_id_holders(vanished))
        # The problem sensor's last_check moves with every check, not only when a listener update follows.
        async_dispatcher_send(self.hass, plan_watch_signal(self.server_id))
        return stopped_changed

    async def _async_follow_vanished_renames(self, vanished: set[tuple[int, str]]) -> bool:
        """Follow a vanished pick's rename before its alarm: the plan on its ID holds its last backup's content.

        Loads that plan fresh (the bulk snapshot may predate an ID reuse). A settled answer is kept per (ID,
        name, holder), so a reused ID is not loaded on every check; a comparison that could not be made, or
        a follow-up held off or failed, is tried again with the next check. True if it awaited anything: the
        caller reads the vanished plans again.
        """
        holders = self.vanished_id_holders(vanished)
        candidates = {(fub_id, name, holders[fub_id]) for fub_id, name in vanished if fub_id in holders}
        self._rename_checked &= candidates
        self._rename_compare_warned &= candidates
        self._rename_check_error_logged &= candidates
        awaited = False
        for candidate in sorted(candidates - self._rename_checked):
            awaited = True
            try:
                settled = await self._async_follow_vanished_rename(*candidate)
            except Exception:
                # The vanished alarm still follows; tried again with the next check, the traceback logged once.
                if candidate in self._rename_check_error_logged:
                    _LOGGER.debug("[%s] Rename check of ID %s failed again", self.server_id, candidate[0])
                else:
                    self._rename_check_error_logged.add(candidate)
                    _LOGGER.exception(
                        "[%s] Rename check of watchdog pick '%s' (ID %s) failed",
                        self.server_id,
                        one_line(candidate[1]),
                        candidate[0],
                    )
                settled = False
            if settled:
                self._rename_checked.add(candidate)
        return awaited

    async def _async_follow_vanished_rename(self, fub_id: int, name: str, holder: str) -> bool:
        """Compare and follow one vanished pick's rename; False when that is to be tried again with the next check.

        A pick an earlier follow renamed while its backups did not move (_rename_move_pending) is compared
        with those backups, still under their old name; renamed back to that name, only the pick goes back
        (as _rename_sources). Not while HA manages the old name on that ID.
        """
        pending_old = next(
            (
                old
                for (pending_id, old), pick in self._rename_move_pending.items()
                if (pending_id, pick) == (fub_id, name) and (holder == old or not self._managed_under(fub_id, old))
            ),
            None,
        )
        backup_name = name if pending_old is None else pending_old
        if holder == pending_old:
            holds: bool | None = True
        else:
            holds = await self._async_plan_holds_backup_of(fub_id, name, holder, backup_name)
        if holds is None:
            return False
        followed = holds and (pending_old is not None or self._pick_present(fub_id, name))
        settled = not followed or await self._async_follow_rename(fub_id, backup_name, holder) is not None
        self._rename_compare_warned.discard((fub_id, name, holder))
        self._rename_check_error_logged.discard((fub_id, name, holder))
        return settled

    async def _async_plan_holds_backup_of(
        self, fub_id: int, name: str, holder: str, backup_name: str | None = None
    ) -> bool | None:
        """Whether the plan on ID fub_id holds the content of pick name's newest auto backup (read fresh).

        backup_name: the name those backups are stored under, when not the pick's. None when that could not
        be compared (backups unreadable, plan not loaded); warned once per pick and holder, then logged at
        debug. A plan without elements is no match: two empty plans hash the same.
        """
        error: str | None = None
        try:
            await self.function_plan_backup.async_load()
            backed_up = self.function_plan_backup.newest_auto_hash_sync(fub_id, backup_name or name)
            if backed_up is None:
                return False
            plan_data = await self.api.function_plan_load_elements(fub_id)  # None: failed, logged by the API
        except (ComexioError, aiohttp.ClientError, OSError) as err:  # OSError covers TimeoutError
            plan_data, error = None, f": {err}"
        if plan_data is None:
            candidate = (fub_id, name, holder)
            log = _LOGGER.debug if candidate in self._rename_compare_warned else _LOGGER.warning
            self._rename_compare_warned.add(candidate)
            log(
                "[%s] Function plan watchdog pick '%s' (ID %s): could not compare '%s' on its ID for a rename%s",
                self.server_id,
                one_line(name),
                fub_id,
                one_line(holder),
                error or "",
            )
            return None
        return plan_has_elements(plan_data) and plan_hash(plan_data) == backed_up

    async def _async_vanished_user_plans_named(self) -> set[tuple[int, str]]:
        """_vanished_user_plans after loading the backups a bare-ID pick takes its name from.

        The check goes on when they fail to load: such a pick keeps the name the last check gave it
        (a fallback "ID <n>" would offer a Restore that finds no backup). Logged once per outage.
        """
        try:
            await self.function_plan_backup.async_load()
        except Exception as err:
            if not self._plan_watch_backups_unloadable:
                _LOGGER.warning("[%s] Function plan watchdog could not load the backups: %r", self.server_id, err)
                self._plan_watch_backups_unloadable = True
            previous = self.plan_watchdog.vanished or set()
            return {
                (fub_id, _previous_vanished_name(previous, fub_id) if name == unnamed_plan_label(fub_id) else name)
                for fub_id, name in self._vanished_user_plans()
            }
        if self._plan_watch_backups_unloadable:
            _LOGGER.info("[%s] Function plan watchdog loads the backups again", self.server_id)
            self._plan_watch_backups_unloadable = False
        return self._vanished_user_plans()

    def _report_certificate_changed(self, actual: str) -> None:
        """Comexio presents `actual` instead of the pinned certificate: the rule of #294 or the repair decides."""
        async_certificate_changed(self.hass, self.config_entry, actual, self.known_firmware)

    @property
    def known_firmware(self) -> str | None:
        """Comexio's firmware version: from this run's polls, else as the last scraped poll saved it, else None.

        None once the entry points to another host than the API was built for: what it read belongs to the old one.
        """
        if self.api.host != self.config_entry.data.get(CONF_HOST):
            return None
        return self.api.comexio_version or self._saved_firmware

    def _clear_certificate_changed(self) -> None:
        """A poll got through with the pinned certificate: drop the repair, whoever raised it."""
        if self._reading_through_certificate_change:
            self._reading_through_certificate_change = False
            _LOGGER.info("[%s] Comexio presents the pinned certificate again; polls and writes resume", self.server_id)
        async_clear_certificate_changed(self.hass, self.config_entry.entry_id)
        # The read-only setup left out the checks and the entity cleanup: a full one catches them up, once this
        # poll is done (_async_update_data), so the reload does not tear the coordinator down under it.
        self._full_setup_due = self.started_from_saved_config

    def _schedule_full_setup(self) -> None:
        """Reload a read-only setup (#250) into a full one; a reload that fails is tried again after the next poll."""
        if not self._full_setup_due:
            return
        self._full_setup_due = self.started_from_saved_config = False
        self.hass.async_create_task(
            self._async_full_setup(), f"comexio reload after read-only start {self.config_entry.entry_id}"
        )

    async def _async_full_setup(self) -> None:
        """Run the reload of _schedule_full_setup and report how it ended."""
        if self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id) is not self:
            # Another reload replaced this coordinator before the task ran; the new setup decides on its own whether
            # it starts read only, so a reload here would only tear it down again.
            _LOGGER.debug(
                "[%s] Reload after the read-only start skipped: the entry was reloaded or unloaded meanwhile",
                self.server_id,
            )
            return
        try:
            reloaded = await self.async_reload_entry("pinned certificate answers again")
        except Exception:
            _LOGGER.exception("[%s] Reload after the read-only start failed", self.server_id)
            reloaded = False
        if self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id) is self:
            # Not replaced, so no reload ran: it failed, or a running sync skipped it (its closing reload is due).
            _LOGGER.warning(
                "[%s] Still set up read only after the pinned certificate answered; the reload is tried again after "
                "the next poll",
                self.server_id,
            )
            self.started_from_saved_config = True
        elif not reloaded:
            # Torn down or never set up again: Home Assistant's setup retry builds a new coordinator.
            _LOGGER.warning(
                "[%s] Reload after the read-only start did not complete; Home Assistant retries the setup",
                self.server_id,
            )

    def note_comexio_unreachable(self) -> None:
        """Comexio could not be reached (or HA rebooted it): the next successful read starts the boot grace."""
        self._comexio_unreachable = True

    @property
    def comexio_unreachable(self) -> bool:
        """Whether Comexio could not be reached and has not answered a read since."""
        return self._comexio_unreachable

    def _note_comexio_reachable(self) -> None:
        """A successful read; right after an outage it starts the watchdog's boot grace."""
        if not self._comexio_unreachable:
            return
        self._comexio_unreachable = False
        self._plan_watch_grace_until = time.monotonic() + FUNCTION_PLAN_WATCHDOG_BOOT_GRACE_SEC
        _LOGGER.info(
            "[%s] Comexio answers again after an outage; for %s min the function plan watchdog neither reports "
            "stopped plans nor starts them, since a rebooting Comexio starts them itself",
            self.server_id,
            FUNCTION_PLAN_WATCHDOG_BOOT_GRACE_SEC // 60,
        )

    def _in_plan_watch_boot_grace(self) -> bool:
        """Whether the boot grace after an outage still runs (FUNCTION_PLAN_WATCHDOG_BOOT_GRACE_SEC); logs its end."""
        if self._plan_watch_grace_until is None:
            return False
        if time.monotonic() < self._plan_watch_grace_until:
            return True
        self._plan_watch_grace_until = None
        _LOGGER.info("[%s] Function plan watchdog reports and starts stopped plans again", self.server_id)
        return False

    def _plan_watch_held(self) -> bool:
        """Whether Comexio is unreachable or the boot grace after it runs: no plan is judged stopped or started."""
        return self._comexio_unreachable or self._in_plan_watch_boot_grace()

    def _watchdog_run_state_for(self, in_grace: bool, run_states_read: bool) -> Callable[[int], bool | None]:
        """The run-state reader of a watchdog check: all unknown without a fresh read, only "running" in the grace."""
        if not run_states_read:
            return _unknown_run_state
        return self._watchdog_grace_run_state if in_grace else self._watchdog_verified_run_state

    def _watchdog_grace_run_state(self, fub_id: int) -> bool | None:
        """_watchdog_run_state in the boot grace: only "running" counts, anything else keeps the last verdict."""
        return True if self._watchdog_run_state(fub_id) is True else None

    async def async_initial_plan_watch(self) -> None:
        """First watchdog judgement right after setup, not only with the first run-state poll.

        The first refresh has just read every plan's Active flag, so the problem sensor and the
        repairs need not stay unknown for a poll interval.
        """
        if await self.async_watch_managed_plans():
            self.async_update_listeners()

    def plan_transition(self, fub_id: int) -> str | None:
        """PLAN_TRANSITION_STARTING/STOPPING while HA itself starts or stops the plan, else None."""
        return self._plan_transitions.get(fub_id)

    @contextlib.asynccontextmanager
    async def async_plan_transition(self, fub_id: int, transition: str, *, refresh: bool = True) -> AsyncIterator[None]:
        """Mark a plan as starting/stopping on its run-state sensor for the duration of HA's own action.

        With `refresh`, the run states are read from Comexio right after the action, so the sensors,
        the plan selector and the watchdog show the real result instead of waiting for the next poll.
        The watchdog's auto-start runs inside that very fetch and passes refresh=False.
        """
        self._plan_transitions[fub_id] = transition
        self.async_update_listeners()
        try:
            yield
        finally:
            self._plan_transitions.pop(fub_id, None)
            if refresh:
                await self._async_refresh_plan_run_states()
            self.async_update_listeners()

    async def _async_watchdog_start_plan(self, fub_id: int) -> bool | None:
        """Start a stopped managed plan for the watchdog's auto-start.

        True if started, False if Comexio refused it, None if not attempted (a sync, restore or poll
        runs) or not answered — the auto-start counts only a refusal as a failed attempt.
        Marked as a plan edit with no await since the check: a sort, connect, restore or sync starting
        meanwhile refuses until the start request is answered.
        """
        if self.managed_plan_start_blocked:
            return None
        with self.plan_edit():
            async with self._watchdog_lock, self.async_plan_transition(fub_id, PLAN_TRANSITION_STARTING, refresh=False):
                return await self.api.function_plan_run_fup_outcome(fub_id)

    async def _async_watchdog_auto_start_plan(self, fub_id: int) -> bool | None:
        """_async_watchdog_start_plan for the auto-start, which stays off in an outage and the boot grace after it.

        Re-checked per start: an outage noted while an earlier start awaited Comexio stops the later
        ones of the same check (None: deferred). A start from a repair or push is the user's own call.
        """
        if self._plan_watch_held():
            return None
        result = await self._async_watchdog_start_plan(fub_id)
        if result is False:
            # A plan judged stopped earlier and deleted since refuses its start: the plan list tells.
            self.hass.async_create_background_task(
                self.async_request_refresh(), name=f"{DOMAIN}_{self.server_id}_plan_existence_check"
            )
        return result

    async def async_start_managed_plan(self, fub_id: int, *, from_push: bool = False) -> bool | None:
        """Start a stopped managed plan from its repair or push.

        False if Comexio did not confirm it, None if not sent: a sync, restore, poll, plan edit or
        cascade runs (checked again after the login, which awaits Comexio).
        """
        if self.managed_plan_start_blocked:
            return None
        if not await self.api.login():
            return False
        if self.managed_plan_start_blocked:
            return None
        if not await self._async_watchdog_start_plan(fub_id):
            return False
        # Clear the stopped verdict before the verification fetch: a plan that stopped again
        # right away gets its repair and push back from that fetch instead of losing them.
        await self.plan_watchdog.async_plan_started(fub_id, confirm=from_push)
        # Outside the watchdog lock: the fetch judges the watched plans again.
        await self._async_refresh_plan_run_states()
        self.async_update_listeners()
        return True

    def watched_plan_name(self, fub_id: int) -> str | None:
        """Name of the plan watched under this ID right now (HA-managed or a picked user plan), else None."""
        managed = self._managed_plan_names()
        if fub_id in managed:
            return managed[fub_id]
        return self._watched_user_plan_names().get(fub_id)

    def is_watched_user_plan(self, fub_id: int) -> bool:
        """Whether this plan is watched as a user plan now, read from the options: known before the first check."""
        return fub_id in self._watched_user_plan_names()

    def is_watched_plan(self, fub_id: int) -> bool:
        """Whether the watchdog watches this plan right now (HA-managed or a picked user plan)."""
        return self.watched_plan_name(fub_id) is not None

    def watches_plan_raised_for(self, fub_id: int, name_matches: Callable[[str], bool]) -> bool:
        """Whether the plan a push or repair was raised for is still the one watched under its ID.

        name_matches tells whether the watched plan's name is the one it was raised for: Comexio may
        have given the ID to another watched plan since. A bare-ID pick (no name) watches whichever
        plan holds the ID, renamed or not, so any name passes for it.
        """
        name = self.watched_plan_name(fub_id)
        if name is None:
            return False
        return name_matches(name) or (fub_id not in self._managed_plan_names() and self._has_bare_pick(fub_id))

    def _has_bare_pick(self, fub_id: int) -> bool:
        raw_picks = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS) or []
        return isinstance(raw_picks, list) and any(
            parse_watchdog_user_plan_pick(value) == (fub_id, None) for value in raw_picks
        )

    def _plan_watchdog_notify_targets(self) -> list[str]:
        targets = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_NOTIFY) or []
        return [str(target) for target in targets] if isinstance(targets, list) else []

    @callback
    def async_handle_notification_action(self, event: Event) -> None:
        """A button of a watchdog push was pressed on a phone: start, restore or stop watching a plan."""
        parsed = parse_plan_action(self.server_id, event.data.get("action"))
        if parsed is None:
            return
        kind, fub_id, token = parsed
        if kind != ACTION_START and token is not None:
            self._handle_vanished_plan_action(kind, fub_id, token)
            return
        # A "Start plan" sent before the action carried the name digest (token None) names no plan:
        # only a bare-ID pick, which watches whichever plan holds the ID, still starts from it.
        if self.watches_plan_raised_for(fub_id, lambda name: token == vanished_plan_token(fub_id, name)):
            self.hass.async_create_background_task(
                self._async_start_plan_from_push(fub_id), name=f"{DOMAIN}_{self.server_id}_start_plan_{fub_id}"
            )
            return
        # The ID's plan stopped: its own alarm holds the tag (sent again if undelivered). Running (or no
        # check yet): no alarm replaced a stale push and its clear may have failed, so it is taken off the phone.
        stopped = fub_id in (self.plan_watchdog.stopped or {})
        if token is None and (name := self.watched_plan_name(fub_id)) is not None:
            # The alarm is pushed on the stop only: replaced (same tag) by one naming the ID's plan now. Renamed
            # since the last check (judged under the old name): that check's successor pushes the alarm instead.
            current = (self.plan_watchdog.stopped or {}).get(fub_id) == name
            _LOGGER.warning(
                "[%s] Watchdog push action for function plan %s ignored: the push was sent before the update and "
                "does not name the plan; %s",
                self.server_id,
                fub_id,
                _outdated_push_outcome(name, stopped=stopped, current=current),
            )
            if stopped and current:
                self.hass.async_create_background_task(
                    self.plan_watchdog.async_push_start_outdated(fub_id, name),
                    name=f"{DOMAIN}_{self.server_id}_outdated_push_{fub_id}",
                )
            elif not stopped:
                self._dismiss_stale_push(fub_id)
            return
        if self.is_watched_plan(fub_id):
            # Comexio gave the ID to another watched plan since.
            _LOGGER.warning(
                "[%s] Watchdog push action for function plan %s ignored: the ID belongs to another watched plan "
                "now (%s)",
                self.server_id,
                fub_id,
                self.watched_plan_name(fub_id),
            )
            if not stopped:
                self._dismiss_stale_push(fub_id)
            return
        # A push from before the plan was unselected or deleted in Comexio: starting it is no longer
        # the watchdog's call, so the stale push is taken off the phone instead.
        _LOGGER.warning(
            "[%s] Watchdog push action for function plan %s ignored: the plan is no longer watched",
            self.server_id,
            fub_id,
        )
        self._dismiss_stale_push(fub_id)

    def _dismiss_stale_push(self, fub_id: int) -> None:
        self.hass.async_create_background_task(
            self.plan_watchdog.async_dismiss_push(fub_id), name=f"{DOMAIN}_{self.server_id}_dismiss_push_{fub_id}"
        )

    def _handle_vanished_plan_action(self, kind: str, fub_id: int, token: str) -> None:
        """ "Restore" or "Stop watching" from the push of a watched user plan Comexio no longer has.

        token (vanished_plan_token) names the deleted plan by ID and name: two can share an ID.
        """
        if self.plan_watchdog.vanished is None:
            # Not checked since setup (no plan list read yet): unknown, not "no longer missing".
            _LOGGER.warning(
                "[%s] Watchdog push action for function plan %s deferred: the plan list was not read yet",
                self.server_id,
                fub_id,
            )
            self.hass.async_create_background_task(
                self.plan_watchdog.async_push_check_pending(fub_id, token),
                name=f"{DOMAIN}_{self.server_id}_check_pending_push_{fub_id}",
            )
            return
        name = self.plan_watchdog.vanished_name(token)
        if name is None:
            # Restored, unpicked or back meanwhile: the push is stale.
            _LOGGER.warning(
                "[%s] Watchdog push action for function plan %s ignored: the plan is not missing (any more)",
                self.server_id,
                fub_id,
            )
            self.hass.async_create_background_task(
                self.plan_watchdog.async_dismiss_vanished_push(fub_id, token),
                name=f"{DOMAIN}_{self.server_id}_dismiss_push_{token}",
            )
            return
        if kind == ACTION_RESTORE:
            self.hass.async_create_background_task(
                self.async_restore_vanished_plan(fub_id, name, from_push=True),
                name=f"{DOMAIN}_{self.server_id}_restore_plan_{fub_id}",
            )
            return
        self.hass.async_create_background_task(
            self.async_unwatch_user_plan(fub_id, name), name=f"{DOMAIN}_{self.server_id}_unwatch_plan_{fub_id}"
        )

    async def async_restore_vanished_plan(self, fub_id: int, name: str, *, from_push: bool = False) -> bool:
        """Restore a deleted watched user plan from its newest backup, as a new plan; False without a backup.

        Runs the function_plan_restore action like the plan card's restore of a deleted plan: its
        checks, locks, notifications and the move of the watchdog pick to the new ID (restore-as-new)
        all apply. The plan is started: it was watched, so it is meant to run. The action reports a
        refusal or failure only as a notification, so the outcome is what the restore itself
        reports (note_plan_restored_as_new). The phone hears it either way (from_push), and the old
        alarm push goes once the plan is back. A live plan of that name proves nothing: plan names
        are not unique, and a failed restore leaves a half-built one. A second tap for the same plan
        while its restore runs is left to that restore. Restores of other plans, or one started
        elsewhere, are waited for; a plan whose pick has moved meanwhile (restored, unwatched) is
        not restored again.
        """
        key = (fub_id, name)
        if key in self._vanished_restores:
            _LOGGER.info(
                "[%s] Restore of function plan '%s' (ID %s) skipped: its restore is already running and reports itself",
                self.server_id,
                one_line(name),
                fub_id,
            )
            return False
        # Marked before the first await: a second tap meanwhile sees it (no duplicate, no false "failed").
        self._vanished_restores.add(key)
        try:
            async with self._vanished_restore_lock:
                return await self._async_restore_vanished_when_free(fub_id, name, from_push=from_push)
        finally:
            self._vanished_restores.discard(key)

    def vanished_restore_running(self, fub_id: int, name: str) -> bool:
        """Whether a Restore of the deleted plan (fub_id, name) runs: the restore must then build a new plan."""
        return (fub_id, name) in self._vanished_restores

    async def _async_restore_vanished_when_free(self, fub_id: int, name: str, *, from_push: bool) -> bool:
        """Wait for a restore running elsewhere, then restore; any error is reported like a failed restore.

        Refused while the ID holds a plan that looks like this one renamed (repair and push alike: either may
        have offered Restore while the ID was free); its push then offers no Restore again.
        """
        offer_restore = True
        try:
            await self._async_wait_for_restore_slot()
            if self.unloading:
                # The restore would run on the torn-down coordinator; the new one takes the next tap.
                self._notify_vanished_restore_not_run(fub_id, name, "the integration reloaded while it waited")
            elif not self._vanished_pick_present(fub_id, name):
                _LOGGER.info(
                    "[%s] Restore of function plan '%s' (ID %s) skipped: it was restored or unwatched meanwhile",
                    self.server_id,
                    one_line(name),
                    fub_id,
                )
                return False
            elif (holder := await self._async_suspected_rename_holder(fub_id, name)) is not None:
                # Offered while the ID was free: for a renamed plan its Restore would start a copy beside it.
                offer_restore = False
                self._notify_vanished_restore_not_run(
                    fub_id,
                    name,
                    f"ID {fub_id} now holds '{one_line(holder)}' with its content, most likely the plan renamed",
                    hint="Take the rename over in its Home Assistant repair.",
                )
            else:
                return await self._async_restore_vanished_from_backup(fub_id, name, from_push=from_push)
        except Exception as err:
            # A background task: anything left uncaught would only surface as "never retrieved".
            _LOGGER.exception(
                "[%s] Restore of function plan '%s' (ID %s) failed", self.server_id, one_line(name), fub_id
            )
            detail = one_line(err)[:FUNCTION_PLAN_RESTORE_ERROR_DETAIL_MAX]
            reason = f"it failed ({type(err).__name__})" + (f": {detail}" if detail else "")
            self._notify_vanished_restore_not_run(fub_id, name, reason)
        if from_push and offer_restore:
            await self.plan_watchdog.async_push_restore_failed(fub_id, name)
        elif from_push:
            await self.plan_watchdog.async_push_restore_failed(fub_id, name, offer_restore=False)
        return False

    async def _async_wait_for_restore_slot(self) -> None:
        """Wait (bounded) until no function plan restore runs; the restore action refuses one still running."""
        if not self._restore_lock.locked():
            return
        _LOGGER.info("[%s] Restore of a deleted function plan waits for the running restore", self.server_id)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(FUNCTION_PLAN_VANISHED_RESTORE_WAIT_SEC):
                while self._restore_lock.locked() and not self.unloading:
                    await asyncio.sleep(FUNCTION_PLAN_UNLOAD_POLL_SEC)

    def _vanished_pick_present(self, fub_id: int, name: str) -> bool:
        """Whether a watchdog pick still points at the deleted plan (fub_id, name), by ID and name or bare ID."""
        raw_picks = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS) or []
        if not isinstance(raw_picks, list):
            return False
        return any(parse_watchdog_user_plan_pick(value) in ((fub_id, name), (fub_id, None)) for value in raw_picks)

    async def _async_suspected_rename_holder(self, fub_id: int, name: str) -> str | None:
        """The plan holding the vanished plan's ID now, if it holds the plan's content: most likely the plan renamed.

        Compared live (_async_plan_holds_backup_of): a holder without a backup of its own yet counts, one whose
        content changed since its newest backup does not. Only when that cannot be compared does the backup
        hint decide (plan_rename_suspected). The plan list is read afresh first (_async_read_plan_list); should
        another plan take the ID while one is compared, that one is compared in turn.
        """
        await self._async_read_plan_list()
        holder = self._existing_plan_names([fub_id]).get(fub_id)
        for _attempt in range(FUNCTION_PLAN_RENAME_CHECK_ATTEMPTS):
            if holder is None or holder == name:
                return None
            # Unreadable backups raise here (a failed restore), rather than an empty cache letting the restore run.
            await self.function_plan_backup.async_load()
            holds = await self._async_plan_holds_backup_of(fub_id, name, holder)
            if holds is None:
                holds = self.plan_rename_suspected(fub_id, name, holder)
            await self._async_read_plan_list()  # the compare awaits: another plan may have taken the ID meanwhile
            current = self._existing_plan_names([fub_id]).get(fub_id)
            if current == holder:
                return holder if holds else None
            _LOGGER.info(
                "[%s] Function plan ID %s changed from '%s' to %s during the rename check",
                self.server_id,
                fub_id,
                one_line(holder),
                "no plan" if current is None else f"'{one_line(current)}'",
            )
            holder = current
        if holder is None or holder == name:
            return None
        raise ComexioError(f"the plan on ID {fub_id} kept changing")

    async def _async_read_plan_list(self) -> None:
        """Read Comexio's plan list afresh; raises when it cannot be read.

        The cached one is up to a poll interval old: a plan renamed onto a freed ID since would go unseen,
        and a Restore would build a copy beside it.
        """
        raw_config = await self.api.get_raw_config()
        # aiocomexio decodes each page variable on its own: a page whose $Fubs did not decode keeps the stale list.
        if not isinstance(raw_config.get("Fubs"), dict):
            raise ComexioError("the plan list could not be read")
        self.api.parse_config(raw_config)

    def _notify_vanished_restore_not_run(
        self, fub_id: int, name: str, reason: str, *, hint: str = "Choose Restore again."
    ) -> None:
        """The notification a "not restored" push points at, for a restore that never reached the restore action."""
        persistent_notification.async_create(
            self.hass,
            f"Function plan '{one_line(name)}' (ID {fub_id}) was not restored: {reason}. {hint}",
            title=f"Comexio Function Plan Restore ({self.server_id})",
            notification_id=f"comexio_vanished_restore_{self.server_id}_{vanished_plan_token(fub_id, name)}",
        )

    async def _async_restore_vanished_from_backup(self, fub_id: int, name: str, *, from_push: bool) -> bool:
        """async_restore_vanished_plan's restore: judged by the restore itself (note_plan_restored_as_new).

        A plan of that name alone proves nothing: a restore that failed mid-build leaves a half-built one.
        """
        snapshot = await self.async_newest_backup_field(fub_id, name)
        if snapshot is None:
            _LOGGER.warning(
                "[%s] Function plan '%s' (ID %s) cannot be restored: it has no backup",
                self.server_id,
                one_line(name),
                fub_id,
            )
            if from_push:
                await self.plan_watchdog.async_push_no_backup(fub_id, name)
            return False
        _LOGGER.info(
            "[%s] Restoring deleted function plan '%s' from backup %s", self.server_id, one_line(name), snapshot
        )
        self._restored_as_new.pop((fub_id, name), None)
        self._vanished_plans_back.discard((fub_id, name))
        try:
            await self.hass.services.async_call(
                DOMAIN,
                "function_plan_restore",
                {
                    "config_entry": self.config_entry.entry_id,
                    "snapshot": snapshot,
                    "confirm": True,
                    "on_conflict": "new_id",
                    "auto_start": True,
                },
                blocking=True,
            )
        except Exception:
            # The action's own errors; it notifies only those it catches itself.
            _LOGGER.exception("[%s] Restore of function plan '%s' failed", self.server_id, one_line(name))
        if (fub_id, name) in self._vanished_plans_back:
            self._vanished_plans_back.discard((fub_id, name))
            # Back under its ID and name (the restore action told the user): no "failed" push, the alarm goes.
            _LOGGER.info(
                "[%s] Function plan '%s' (ID %s) is back in Comexio; it was not restored",
                self.server_id,
                one_line(name),
                fub_id,
            )
            await self.plan_watchdog.async_dismiss_push(fub_id, name)
            return False
        if (restored := self._restored_as_new.pop((fub_id, name), None)) is None:
            _LOGGER.warning(
                "[%s] Function plan '%s' (ID %s) was not restored; see the restore notification",
                self.server_id,
                one_line(name),
                fub_id,
            )
            if from_push:
                await self.plan_watchdog.async_push_restore_failed(fub_id, name)
            return False
        new_fub_id, complete = restored
        if not complete:
            _LOGGER.warning(
                "[%s] Function plan '%s' was restored as ID %s, but not completely; see the restore notification",
                self.server_id,
                one_line(name),
                new_fub_id,
            )
        try:
            # Normally moved by the restore already; not when moving its references failed.
            self._repoint_vanished_pick(name, fub_id, new_fub_id)
            await self._async_report_vanished_restored(fub_id, name, from_push=from_push, complete=complete)
        except Exception:
            # The plan is back: a failing follow-up must not be reported as "not restored".
            _LOGGER.exception(
                "[%s] Function plan '%s' was restored as ID %s, but updating its watchdog pick or push failed",
                self.server_id,
                one_line(name),
                new_fub_id,
            )
        return True

    def note_plan_restored_as_new(self, old_fub_id: int, plan_name: str, new_fub_id: int, *, complete: bool) -> None:
        """A restore-as-new rebuilt plan_name (formerly old_fub_id) as new_fub_id; read by async_restore_vanished_plan.

        Keyed by the old ID too: a restore of another deleted plan of the same name must not hand
        its new ID to this plan's Restore. complete: False for a PARTIAL restore (elements,
        connections or block settings missing).
        """
        self._restored_as_new[(old_fub_id, plan_name)] = (new_fub_id, complete)

    def note_vanished_plan_back(self, fub_id: int, plan_name: str) -> None:
        """The restore action refused a vanished-plan Restore: plan_name is back under fub_id; read by that Restore."""
        self._vanished_plans_back.add((fub_id, plan_name))

    def _repoint_vanished_pick(self, name: str, old_fub_id: int, new_fub_id: int) -> None:
        """Move a vanished plan's watchdog pick to its restored plan; nothing if none points at it.

        A bare-ID pick stays when another plan holds the old ID by now: it watches that plan.
        """
        picks = repointed_watchdog_user_plan_picks(
            self.config_entry.options,
            name,
            old_fub_id,
            new_fub_id,
            # Any unreadable entry may be a plan holding the old ID ("05" for 5): keep the bare pick.
            old_id_still_live=str(old_fub_id) in self.api.fub_data or bool(unreadable_plan_keys(self.api.fub_data)),
        )
        if picks is None:
            return
        if new_fub_id == old_fub_id:
            # Comexio handed the restored plan its old, free ID again: nothing moved.
            _LOGGER.info(
                "[%s] Function plan watchdog pick '%s' stays on ID %s (restored under its old ID)",
                self.server_id,
                one_line(name),
                new_fub_id,
            )
        else:
            _LOGGER.info(
                "[%s] Function plan watchdog pick '%s' moved from ID %s to ID %s",
                self.server_id,
                one_line(name),
                old_fub_id,
                new_fub_id,
            )
        self.request_options_update_without_reload(
            {**self.config_entry.options, CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS: picks}
        )

    async def _async_report_vanished_restored(self, fub_id: int, name: str, *, from_push: bool, complete: bool) -> None:
        """Replace the vanished alarm push: "restored" for a Restore from the phone, else just remove it."""
        if from_push:
            await self.plan_watchdog.async_push_restored(fub_id, name, complete=complete)
        else:
            await self.plan_watchdog.async_dismiss_push(fub_id, name)

    async def async_newest_backup_field(self, fub_id: int, name: str) -> str | None:
        """The restore action's 'snapshot' value of a plan identity's newest backup (auto or change)."""
        manager = self.function_plan_backup
        await manager.async_load()
        dated = [
            (captured, entry)
            for entry in manager.plan_backups_for_identity_sync(fub_id, name)
            if (captured := dt_util.parse_datetime(str(entry.get("captured_at") or ""))) is not None
        ]
        if not dated:
            return None
        _captured, newest = max(dated, key=lambda item: item[0])
        return f"{fub_id}:{newest['kind']}:{newest['slot']}:{name}"

    async def async_unwatch_user_plan(self, fub_id: int, name: str) -> bool:
        """Take a user plan off the watchdog's list (its pick by ID and name, or a bare-ID one); False if not picked.

        A bare-ID pick stays once another plan holds the ID again: it watches that plan by now. The plan
        itself still holding its ID is no reuse: its bare-ID pick goes too.
        """
        raw_picks = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS) or []
        if not isinstance(raw_picks, list):
            return False
        # An unreadable entry for the ID is no known reuse: function_plan_name would read it as plan "<id>".
        id_reused = bool(function_plan_info(self.api.fub_data, fub_id)) and self.api.function_plan_name(fub_id) != name
        dropped = {(fub_id, name)} if id_reused else {(fub_id, name), (fub_id, None)}
        kept = [value for value in raw_picks if parse_watchdog_user_plan_pick(value) not in dropped]
        if len(kept) == len(raw_picks):
            if id_reused and any(parse_watchdog_user_plan_pick(value) == (fub_id, None) for value in raw_picks):
                self._notify_bare_pick_kept(fub_id, name)
            return False
        _LOGGER.info(
            "[%s] Function plan '%s' (ID %s) is no longer watched (stop watching)",
            self.server_id,
            one_line(name),
            fub_id,
        )
        self.request_options_update_without_reload(
            {**self.config_entry.options, CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS: kept}
        )
        # Drops its repair and push right away, not only with the next run-state poll.
        if await self.async_watch_managed_plans():
            self.async_update_listeners()
        return True

    async def async_watch_id_holder(self, fub_id: int, name: str, holder: str, *, rename: bool) -> bool:
        """Swap the vanished pick (fub_id, name) for holder, the plan holding its ID now; False if that changed.

        rename: holder is the picked plan renamed (see plan_rename_suspected); its backups move to the new
        name first, so its history goes on as one chain instead of an orphaned one. A failing backup save
        raises PlanBackupsNotMovedError with the pick unchanged. The caller holds plan_edit (no restore
        moves the same backups meanwhile).
        """
        if not self._holder_and_pick_unchanged(fub_id, name, holder):
            return False
        if rename:
            try:
                moved = await self.function_plan_backup.async_rename_identity(fub_id, name, holder)
            except Exception as err:
                raise PlanBackupsNotMovedError from err
            if not self._holder_and_pick_unchanged(fub_id, name, holder):
                await self._async_settle_rename_changed_meanwhile(fub_id, name, holder, moved)
                return False
        self._swap_watch_pick(fub_id, name, holder)
        _LOGGER.info(
            "[%s] Function plan watchdog pick '%s' (ID %s) now watches '%s'%s",
            self.server_id,
            one_line(name),
            fub_id,
            one_line(holder),
            " (taken over as a rename, backups moved)" if rename else "",
        )
        # Drops the vanished repair and push right away, not only with the next run-state poll.
        try:
            changed = await self.async_watch_managed_plans()
        except Exception:
            # The swap is done: the next run-state poll repeats the check.
            _LOGGER.exception("[%s] Function plan watchdog check after the pick swap failed", self.server_id)
            return True
        if changed:
            self.async_update_listeners()
        return True

    async def _async_settle_rename_changed_meanwhile(self, fub_id: int, name: str, holder: str, moved: int) -> None:
        """The ID or the pick changed while a rename's backups moved to holder; the pick stays as it is.

        While the ID still holds holder (the pick was edited), the backups stay with that plan. Otherwise
        they go back to (fub_id, name), so its still-vanished pick keeps its restore (the chain is one
        plan's history: the rename was suspected by its equal content). The holder's own snapshots from
        before the take-over go along: the merged chain records no origin per snapshot.
        """
        if self._existing_plan_names([fub_id]).get(fub_id) == holder:
            _LOGGER.warning(
                "[%s] Function plan watchdog pick '%s' (ID %s) changed while %d backup(s) moved to '%s'; "
                "the backups stay with it, the pick was left as it is",
                self.server_id,
                one_line(name),
                fub_id,
                moved,
                one_line(holder),
            )
            return
        try:
            await self.function_plan_backup.async_rename_identity(fub_id, holder, name)
        except Exception:
            _LOGGER.exception(
                "[%s] ID %s no longer holds '%s' after %d backup(s) moved to it, and moving them back to '%s' "
                "failed; they are listed as orphaned backups",
                self.server_id,
                fub_id,
                one_line(holder),
                moved,
                one_line(name),
            )
            return
        _LOGGER.warning(
            "[%s] ID %s no longer holds '%s' after its rename was taken over: the backups moved back to '%s', "
            "whose pick was left as it is",
            self.server_id,
            fub_id,
            one_line(holder),
            one_line(name),
        )

    def _swap_watch_pick(self, fub_id: int, name: str, holder: str) -> None:
        """Replace the watchdog pick (fub_id, name) by (fub_id, holder) in the options, without a reload."""
        raw_picks = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS) or []
        picks: list[Any] = []
        for value in raw_picks if isinstance(raw_picks, list) else []:
            pick = (
                watchdog_user_plan_pick(fub_id, holder)
                if parse_watchdog_user_plan_pick(value) == (fub_id, name)
                else value
            )
            if pick not in picks:
                picks.append(pick)
        self.request_options_update_without_reload(
            {**self.config_entry.options, CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS: picks}
        )

    def _holder_and_pick_unchanged(self, fub_id: int, name: str, holder: str) -> bool:
        """Whether ID fub_id still holds holder and the options still hold the pick (fub_id, name)."""
        return self._existing_plan_names([fub_id]).get(fub_id) == holder and self._pick_present(fub_id, name)

    def _pick_present(self, fub_id: int, name: str) -> bool:
        """Whether the options hold the named pick (fub_id, name)."""
        raw_picks = self.config_entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS) or []
        return isinstance(raw_picks, list) and any(
            parse_watchdog_user_plan_pick(value) == (fub_id, name) for value in raw_picks
        )

    def _notify_bare_pick_kept(self, fub_id: int, name: str) -> None:
        """Stop watching left a bare-ID pick: the ID belongs to another plan by now, which it watches."""
        shown, current = one_line(name), one_line(self.api.function_plan_name(fub_id))
        _LOGGER.info(
            "[%s] Function plan '%s' (ID %s) stays watched: its pick names only the ID, which plan '%s' holds now",
            self.server_id,
            shown,
            fub_id,
            current,
        )
        persistent_notification.async_create(
            self.hass,
            f"Function plan '{shown}' (ID {fub_id}) is watched by its ID only, and plan '{current}' holds that ID "
            "now, so the watchdog keeps watching it. Remove the pick in the integration options to stop that.",
            title="Comexio: function plan still watched",
            notification_id=f"{DOMAIN}_unwatch_kept_{self.server_id}_{fub_id}",
        )

    async def _async_start_plan_from_push(self, fub_id: int) -> None:
        _LOGGER.info("[%s] Starting function plan %s from the watchdog push", self.server_id, fub_id)
        if self.api.get_fub_active(fub_id):
            await self.plan_watchdog.async_plan_started(fub_id, confirm=True)
            self.async_update_listeners()
            return
        started = await self.async_start_managed_plan(fub_id, from_push=True)
        if started:
            return
        name = self.api.function_plan_name(fub_id)
        if started is None:
            _LOGGER.warning(
                "[%s] Function plan %s not started from the watchdog push: a sync, restore, poll, function plan "
                "edit or bus-load cascade is running",
                self.server_id,
                fub_id,
            )
            await self.plan_watchdog.async_push_start_busy(fub_id, name)
            return
        _LOGGER.warning("[%s] Function plan %s could not be started from the watchdog push", self.server_id, fub_id)
        await self.plan_watchdog.async_push_start_failed(fub_id, name)

    def _apply_fetched_run_states(self, states: dict[int, bool], run_state_mark: int, cache_epoch: int) -> bool:
        """Write a run-state answer into the cache unless a newer plan list arrived meanwhile; True if changed.

        A full poll, sync or restore that wrote a fetched plan list or plan while this answer was
        on its way may carry newer Active flags than this answer: it is dropped then, the next
        tick reads the states again. The endpoint still counts as working (the fetch succeeded).
        """
        if self.api.fub_cache_epoch() != cache_epoch:
            _LOGGER.debug(
                "[%s] Function plan run states dropped: the plan cache was refreshed during the fetch",
                self.server_id,
            )
            return False
        return self.api.apply_fub_run_states(states, since=run_state_mark)

    def _count_missed_plan_run_states(self, fub_ids: list[int], states: dict[int, bool]) -> bool:
        """Count the plans this fetch left out; True when one just crossed or recovered from the threshold."""
        changed = False
        for fub_id in fub_ids:
            before = self._plan_run_state_missed.get(fub_id, 0)
            if fub_id in states:
                self._plan_run_state_missed.pop(fub_id, None)
                if before >= FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD:
                    _LOGGER.info(
                        "[%s] Run state of function plan %s readable again after %s misses",
                        self.server_id,
                        fub_id,
                        before,
                    )
                    changed = True
                continue
            self._plan_run_state_missed[fub_id] = before + 1
            if before + 1 == FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD:
                _LOGGER.warning(
                    "[%s] Run state of function plan %s unreadable %s times in a row; its sensor turns "
                    "unavailable (debug logging for aiocomexio shows the answer)",
                    self.server_id,
                    fub_id,
                    before + 1,
                )
                changed = True
        return changed

    async def _async_plan_run_state_fetch_failed(self, err: Exception, session: aiohttp.ClientSession | None) -> None:
        """Count a failed run-state fetch, log it once per outage and heal a lapsed main session."""
        self._plan_run_state_fail_streak += 1
        self._plan_run_state_stale_count += 1
        if isinstance(err, ComexioCertificateMismatchError):
            # Raised right away rather than at the next full poll, which may be 15 min off.
            self._report_certificate_changed(err.actual)
        level = logging.WARNING if self._plan_run_state_fail_streak == 1 else logging.DEBUG
        _LOGGER.log(
            level,
            "[%s] Function plan run-state fetch failed (%s in a row): %s",
            self.server_id,
            self._plan_run_state_fail_streak,
            err,
        )
        if self._plan_run_state_stale_count == FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD:
            self.async_update_listeners()
        # The main session lapsed; log it in again for the next tick (the preview session is
        # renewed by ensure_preview_session on its own). Refused credentials are left to the
        # full poll, which reports them — a login a minute would only risk a server-side lockout.
        if session is not None or not isinstance(err, ComexioAuthenticationError):
            return
        if self._plan_run_state_relogin_refused or await self.api.login():
            return
        if self.api.last_login_error == LOGIN_ERROR_CONNECTION:
            # The fetch's own error was the lapsed session, but the re-login got no reply: an outage too.
            self.note_comexio_unreachable()
        if self.api.last_login_error == LOGIN_ERROR_REJECTED:
            self._plan_run_state_relogin_refused = True
            _LOGGER.warning(
                "[%s] Comexio refused the re-login for the function plan run states; waiting for the next full poll",
                self.server_id,
            )
        else:
            _LOGGER.debug("[%s] Re-login for the function plan run states failed: %s", self.server_id, err)

    @_skip_when_connections_closed
    async def _async_bus_load_tick(self, _now: datetime | None = None) -> None:
        """Poll internal bus workload (%) + SD-card presence on a fast, independent cadence.

        Deliberately does NOT call async_set_updated_data — at a 10s cadence that would
        notify every coordinator entity for no benefit. Only
        the dedicated bus-load sensors listen for this dispatcher signal.

        Values are type-checked (not just presence-checked) since they come straight from
        an external HTTP endpoint — an unexpected type falls back to None (HA renders that
        as "unknown") rather than exposing a wrongly-typed state. `workload` accepts int or
        float (Comexio's JSON serializer isn't guaranteed to always emit whole numbers) but
        never bool, since bool is a native int subclass and would otherwise slip through as
        0/1.

        After BUS_LOAD_FAIL_STREAK_THRESHOLD consecutive failed ticks, the readings are
        reset to None instead of silently keeping the last successful value forever — a
        persistent fetch failure should surface as "unknown", not a stale-but-plausible
        percentage.
        """
        result = await self.api.get_bus_workload()
        if not result:
            if self.api.session_is_gone:
                # aiocomexio turns a failed read into {}: one that ended with the session (unload, Home Assistant
                # stopping) says nothing about Comexio and must not advance the streak towards "unknown".
                return
            self._bus_load_fail_streak += 1
            if self._bus_load_fail_streak == BUS_LOAD_FAIL_STREAK_THRESHOLD:
                _LOGGER.warning(
                    "Bus workload poll failed %s times in a row; diagnostics reset to unknown",
                    self._bus_load_fail_streak,
                )
                self.bus_workload = None
                self.bus_sd_card = None
                async_dispatcher_send(self.hass, bus_load_signal(self.server_id))
            return
        self._bus_load_fail_streak = 0
        workload = result.get("workload")
        if isinstance(workload, bool) or not isinstance(workload, int | float):
            self.bus_workload = None
        else:
            self.bus_workload = int(workload)
        sd_card = result.get("sd_card")
        self.bus_sd_card = sd_card if isinstance(sd_card, bool) else None
        async_dispatcher_send(self.hass, bus_load_signal(self.server_id))

        now = dt_util.utcnow()
        if self.bus_workload is not None:
            self._bus_load_samples.append((now, self.bus_workload))
        cutoff = now - timedelta(seconds=max(BUS_LOAD_RISE_WINDOW_SEC, EMERGENCY_REBOOT_WINDOW_SEC))
        while self._bus_load_samples and self._bus_load_samples[0][0] < cutoff:
            self._bus_load_samples.popleft()
        self._evaluate_bus_load_watchdog(now)

    def _evaluate_bus_load_watchdog(self, now: datetime) -> None:
        """Check the latest bus-load samples for a sustained rise or emergency-level average.

        Pure detection, no I/O — spawns background tasks (see _async_bus_load_cascade_restart /
        _async_bus_load_emergency_reboot) for the actual reaction. Emergency takes priority over
        a plain rise so only one background task is spawned per tick.
        """
        if self.bus_workload is None:
            return
        if (now - self._watchdog_started_at).total_seconds() < BUS_LOAD_STARTUP_GRACE_SEC:
            return
        if self._watchdog_lock.locked() or self.os_update_hint.installing:  # never a reboot into an OS update
            return
        if self._watchdog_cooldown_until and now < self._watchdog_cooldown_until:
            return

        conf = {**self.config_entry.data, **self.config_entry.options}
        recent = [v for _, v in list(self._bus_load_samples)[-BUS_LOAD_SMOOTHING_SAMPLES:]]
        if not recent:
            return
        current = sum(recent) / len(recent)

        if conf.get(
            CONF_BUS_WATCHDOG_AUTO_REBOOT, DEFAULT_BUS_WATCHDOG_AUTO_REBOOT
        ) and self._bus_load_emergency_average_exceeded(now):
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_bus_load_emergency_reboot(),
                name=f"comexio_{self.server_id}_bus_load_emergency_reboot",
            )
            return

        if conf.get(CONF_BUS_WATCHDOG_ENABLED, DEFAULT_BUS_WATCHDOG_ENABLED) and self._bus_load_rise_detected(
            now, current
        ):
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_bus_load_cascade_restart(current),
                name=f"comexio_{self.server_id}_bus_load_cascade",
            )

    def _bus_load_emergency_average_exceeded(self, now: datetime) -> bool:
        """Whether the average bus load over EMERGENCY_REBOOT_WINDOW_SEC exceeds the threshold.

        Requires the sample buffer to already span the full window — otherwise a fresh restart
        with only a few samples could look like a sustained high average.
        """
        window_start = now - timedelta(seconds=EMERGENCY_REBOOT_WINDOW_SEC)
        if not self._bus_load_samples or self._bus_load_samples[0][0] > window_start:
            return False
        windowed = [v for ts, v in self._bus_load_samples if ts >= window_start]
        return sum(windowed) / len(windowed) > EMERGENCY_REBOOT_THRESHOLD_PCT

    def _bus_load_rise_detected(self, now: datetime, current: float) -> bool:
        """Whether bus load has risen by BUS_LOAD_RISE_THRESHOLD_PCT over BUS_LOAD_RISE_WINDOW_SEC.

        Compares against the oldest samples still inside the window, not an absolute high value —
        a stable-but-high or falling reading must not trigger (see project backlog rationale). The
        baseline is smoothed the same way as `current` (average of BUS_LOAD_SMOOTHING_SAMPLES) so a
        single low outlier at the start of the window can't fake a sustained rise.
        """
        window_start = now - timedelta(seconds=BUS_LOAD_RISE_WINDOW_SEC)
        if not self._bus_load_samples or self._bus_load_samples[0][0] > window_start:
            return False
        windowed = [v for ts, v in self._bus_load_samples if ts >= window_start]
        baseline_samples = windowed[:BUS_LOAD_SMOOTHING_SAMPLES]
        if not baseline_samples:
            return False
        baseline = sum(baseline_samples) / len(baseline_samples)
        return (current - baseline) >= BUS_LOAD_RISE_THRESHOLD_PCT

    async def _async_bus_load_cascade_restart(self, baseline: float) -> None:
        """Cascade-restart HA-managed cluster function plans (back to front) to relieve a
        sustained bus-load rise — automates what the user previously did by hand (stop/start
        each managed plan, checking after each one whether the bus load recovers).
        """
        async with self._watchdog_lock:
            plan_map = self._cascade_plan_map()
            if not plan_map:
                _LOGGER.warning(
                    "[%s] Bus-load watchdog: rise detected but no managed cluster plans to restart",
                    self.server_id,
                )
                self._watchdog_cooldown_until = dt_util.utcnow() + timedelta(seconds=CASCADE_COOLDOWN_SEC)
                return

            _LOGGER.warning(
                "[%s] Bus-load watchdog: sustained rise detected (baseline %.0f%%) — "
                "cascading restart of %d managed plan(s)",
                self.server_id,
                baseline,
                len(plan_map),
            )
            if await self._async_os_update_runs():
                return
            if (
                self._restore_lock.locked()
                or self._sync_lock.locked()
                or self.in_sync
                or self.plan_edits_running
                or self.unloading
            ):
                # A restore (or sync) rewrites and restarts plans itself, a plan edit stops and changes
                # one — a stop or restart now could leave one stopped or mixed; an unload closes the session.
                _LOGGER.warning(
                    "[%s] Bus-load watchdog: cascade not started — a function plan restore, edit, sync or reload "
                    "is running",
                    self.server_id,
                )
                return
            # No await since the check: a restore starting from here on refuses until the cascade ends.
            with self.plan_edit():
                culprit = await self._async_cascade_plans(plan_map, baseline)
            await self._async_finish_watchdog_cascade(baseline, culprit, len(plan_map))

    def _cascade_plan_map(self) -> dict[str, int]:
        """The managed cluster plans (name -> fub_id) a bus-load cascade restarts; bad entries skipped."""
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        plan_map: dict[str, int] = {}
        if not isinstance(raw_map, dict):
            return plan_map
        for plan_name, fub_id in raw_map.items():
            try:
                plan_map[plan_name] = int(fub_id)
            except (TypeError, ValueError):
                _LOGGER.warning(
                    "[%s] Bus-load watchdog: skipping non-numeric plan_map entry '%s' -> %r",
                    self.server_id,
                    one_line(plan_name),
                    fub_id,
                )
        return plan_map

    async def _async_cascade_plans(self, plan_map: dict[str, int], baseline: float) -> str | None:
        """Restart the plans back to front until the bus load recovers; returns the plan that did it."""
        for plan_name, fub_id in reversed(list(plan_map.items())):
            if not await self.api.function_plan_stop_fup(fub_id):
                _LOGGER.warning(
                    "[%s] Bus-load watchdog: stop_fup failed for plan '%s' (fub=%s) — "
                    "restarting it anyway, run_fup re-applies its state authoritatively",
                    self.server_id,
                    one_line(plan_name),
                    fub_id,
                )
            await asyncio.sleep(CASCADE_POST_STOP_WAIT_SEC)
            if not await self.api.function_plan_run_fup(fub_id):
                _LOGGER.warning(
                    "[%s] Bus-load watchdog: run_fup failed for plan '%s' (fub=%s) — it may now be left stopped",
                    self.server_id,
                    one_line(plan_name),
                    fub_id,
                )
            await asyncio.sleep(CASCADE_POST_RESTART_SETTLE_SEC)
            if self.bus_workload is not None and baseline - self.bus_workload >= CASCADE_RECOVERY_DROP_PCT:
                return plan_name
        return None

    async def _async_finish_watchdog_cascade(self, baseline: float, culprit: str | None, plan_count: int) -> None:
        """Notify + persist history for a finished cascade run, and start its cooldown."""
        now = dt_util.utcnow()
        self._watchdog_cooldown_until = now + timedelta(seconds=CASCADE_COOLDOWN_SEC)
        if culprit:
            outcome = "recovered"
            msg = (
                f"Sustained bus-load rise detected (baseline ~{baseline:.0f}%). Cascade-restarted "
                f"managed function plans — **{culprit}** was the trigger, bus load has recovered."
            )
        else:
            outcome = "cascade_failed"
            msg = (
                f"Sustained bus-load rise detected (baseline ~{baseline:.0f}%). Cascade-restarted "
                f"all {plan_count} managed function plan(s), but bus load did NOT recover. The "
                "problem may be deeper than a single plan — manual investigation (or an emergency "
                "reboot) may be needed."
            )
        _LOGGER.warning("[%s] Bus-load watchdog cascade finished: %s", self.server_id, outcome)
        await self._async_persist_watchdog_event(
            {
                "timestamp": now.isoformat(),
                "trigger_type": "rise",
                "culprit_plan": culprit,
                "outcome": outcome,
            }
        )
        self._notify_watchdog(f"comexio_watchdog_cascade_{self.server_id}", "Comexio Bus-Load Watchdog", msg)

    async def _async_bus_load_emergency_reboot(self) -> None:
        """Trigger Comexio's immediate, unconfirmed full system reboot (emergency threshold only).

        Notification + history are written BEFORE the API call so there's a paper trail even if
        the reboot makes the instance briefly unreachable right after.
        """
        async with self._watchdog_lock:
            # Checked under the lock, which the start of an OS update refuses: none can begin after this.
            if self.os_update_hint.installing:
                _LOGGER.warning(
                    "[%s] Bus-load watchdog: no emergency reboot while an OS update is installed", self.server_id
                )
                return
            if await self._async_os_update_runs():
                return
            now = dt_util.utcnow()
            _LOGGER.warning(
                "[%s] Bus-load watchdog: EMERGENCY threshold (%s%% over %ss) exceeded — "
                "triggering immediate Comexio reboot",
                self.server_id,
                EMERGENCY_REBOOT_THRESHOLD_PCT,
                EMERGENCY_REBOOT_WINDOW_SEC,
            )
            self._notify_watchdog(
                f"comexio_watchdog_emergency_{self.server_id}",
                "Comexio Emergency Reboot Triggered",
                f"Bus load stayed above {EMERGENCY_REBOOT_THRESHOLD_PCT}% for over "
                f"{EMERGENCY_REBOOT_WINDOW_SEC // 60} minutes. Triggering an immediate Comexio "
                "system reboot (no confirmation — this happens instantly on the Comexio side).",
            )
            await self._async_persist_watchdog_event(
                {
                    "timestamp": now.isoformat(),
                    "trigger_type": "emergency",
                    "culprit_plan": None,
                    "outcome": "reboot_attempted",
                }
            )
            if await self.api.system_emergency_reboot():
                self._watchdog_cooldown_until = now + timedelta(seconds=EMERGENCY_REBOOT_COOLDOWN_SEC)
                self.note_comexio_unreachable()
                return

            _LOGGER.error(
                "[%s] Bus-load watchdog: emergency reboot request failed (HTTP error) — "
                "will re-evaluate on the next tick instead of waiting out the reboot cooldown",
                self.server_id,
            )
            await self._async_persist_watchdog_event(
                {
                    "timestamp": dt_util.utcnow().isoformat(),
                    "trigger_type": "emergency",
                    "culprit_plan": None,
                    "outcome": "reboot_request_failed",
                }
            )
            self._notify_watchdog(
                f"comexio_watchdog_emergency_failed_{self.server_id}",
                "Comexio Emergency Reboot Request Failed",
                "The emergency reboot request could not be delivered to Comexio (HTTP error). "
                "The watchdog will retry on the next bus-load evaluation instead of waiting out "
                "the normal reboot cooldown.",
            )

    async def _async_os_update_runs(self) -> bool:
        """Whether Comexio installs an OS update right now, also one this run does not follow.

        Asked before the watchdog restarts anything: nothing here knows of an installation from before a reload or
        restart, one the following gave up on, or one started in Comexio itself. An unreadable state does not hold
        the watchdog back.
        """
        try:
            running = (await self.api.os_update_status()).running
        except ComexioError as err:
            _LOGGER.warning(
                "[%s] Bus-load watchdog: whether Comexio installs an OS update is not known, restarting anyway"
                " (%s: %s)",
                self.server_id,
                type(err).__name__,
                one_line(str(err)[:200]),
            )
            return False
        if running:
            self._watchdog_cooldown_until = dt_util.utcnow() + timedelta(seconds=CASCADE_COOLDOWN_SEC)
            _LOGGER.warning(
                "[%s] Bus-load watchdog: Comexio installs an OS update, nothing is restarted", self.server_id
            )
        return running

    def _notify_watchdog(self, notification_id: str, title: str, message: str) -> None:
        """Persistent-notification helper for watchdog events, gated on CONF_ENABLE_NOTIFICATIONS."""
        conf = {**self.config_entry.data, **self.config_entry.options}
        if not conf.get(CONF_ENABLE_NOTIFICATIONS, DEFAULT_ENABLE_NOTIFICATIONS):
            return
        persistent_notification.async_create(self.hass, message, title=title, notification_id=notification_id)

    async def _async_persist_watchdog_event(self, event: dict[str, Any]) -> None:
        """Append one event to the watchdog history, trim it, persist to disk, and refresh listeners.

        Watchdog events are rare (unlike the 10s bus-load tick, see _async_bus_load_tick), so
        unlike that tick this safely calls async_set_updated_data to push the new history to
        ComexioWatchdogEventSensor — a CoordinatorEntity that would otherwise stay stale until
        the next unrelated main-coordinator refresh.

        A disk-write failure here must not propagate: callers persist this event either right
        before the actual emergency reboot call or right before the cascade-finished notification,
        so an unhandled exception would silently skip that action too — turning a storage hiccup
        into a lost recovery action.
        """
        self.watchdog_history.append(event)
        self.watchdog_history = self.watchdog_history[-WATCHDOG_HISTORY_MAX_ENTRIES:]
        try:
            await self._watchdog_history_store.async_save({"events": self.watchdog_history})
        except Exception:
            _LOGGER.exception(
                "[%s] Failed to persist watchdog history to disk — continuing with in-memory history only",
                self.server_id,
            )
        self.async_set_updated_data(self.data)

    async def async_config_entry_updated(self) -> None:
        """Handle config entry update (e.g. from Options Flow)."""
        _LOGGER.info("[%s] Configuration updated, reloading API settings", self.server_id)

        data = self.config_entry.data
        self.api.host = data[CONF_HOST]
        self.api.username = data[CONF_USERNAME]
        self.api.password = data[CONF_PASSWORD]
        self.api.api_user = data.get(CONF_API_USERNAME)
        self.api.api_pass = data.get(CONF_API_PASSWORD)
        self.api.fingerprint = data.get(CONF_CERTIFICATE_FINGERPRINT)

        # Re-authenticate with new credentials
        await self.api.login()

        # Trigger an immediate refresh to verify new settings
        await self.async_request_refresh()

    def _handle_offline_extension_transitions(self, new_offline: set[str]) -> None:
        """Log transitions and manage the extension-offline HA Repair issue."""
        went_offline = new_offline - self.offline_extensions  # type: ignore[operator]
        came_online = self.offline_extensions - new_offline  # type: ignore[operator]
        if went_offline:
            _LOGGER.warning("[%s] Extensions went offline: %s", self.server_id, went_offline)
            self._extension_offline_issue_active = True
        if came_online:
            _LOGGER.info("[%s] Extensions came back online: %s", self.server_id, came_online)
        if self._extension_offline_issue_active:
            if new_offline:
                async_create_entry_issue(
                    self.hass,
                    self.config_entry.entry_id,
                    f"extension_offline_{self.server_id}",
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="extension_offline",
                    translation_placeholders={
                        "server_id": self.server_id,
                        "extensions": ", ".join(sorted(one_line(ext) for ext in new_offline)),
                    },
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, f"extension_offline_{self.server_id}")
                self._extension_offline_issue_active = False
        self.offline_extensions = new_offline

    def detect_entity_id_mismatches(self) -> list[dict[str, str]]:
        """Scan the entity registry for entity_ids that don't follow the Comexio id scheme.

        See const.entity_id_migration_target: IO/Marker/KNX entities whose entity_id differs
        from their stable technical-address id, plus the legacy doubled server prefix. A
        target already taken by another entity is skipped (HA would refuse the rename).
        Returns a list of dicts with 'current_id' and 'corrected_id'.
        """
        ent_reg = er.async_get(self.hass)
        mismatches: list[dict[str, str]] = []
        for entity_entry in er.async_entries_for_config_entry(ent_reg, self.config_entry.entry_id):
            corrected_id = entity_id_migration_target(
                entity_entry.entity_id, entity_entry.unique_id, entity_entry.suggested_object_id, self.server_id
            )
            if not corrected_id:
                continue
            # async_available() is True for a free id (no state, no reservation) — the same test
            # the registry applies before a rename, so a taken target would raise ValueError there.
            target_free = ent_reg.async_get(corrected_id) is None and self.hass.states.async_available(corrected_id)
            if not target_free:
                if entity_entry.entity_id not in self._entity_id_target_taken_logged:
                    self._entity_id_target_taken_logged.add(entity_entry.entity_id)
                    _LOGGER.warning(
                        "[%s] Cannot migrate %s to %s: that entity_id is already in use by another entity",
                        self.server_id,
                        entity_entry.entity_id,
                        corrected_id,
                    )
                continue
            mismatches.append({"current_id": entity_entry.entity_id, "corrected_id": corrected_id})

        self.entity_id_mismatches = mismatches
        return mismatches

    async def async_check_orphaned_statistics(self, conf: dict[str, Any]) -> None:
        """Detect orphaned long-term statistics and manage the corresponding repair issue."""
        orphans = await self.async_detect_orphaned_statistics()
        issue_id = f"statistics_orphaned_{self.server_id}"
        if orphans and not conf.get(CONF_STATISTICS_CLEANUP_IGNORED, False):
            async_create_entry_issue(
                self.hass,
                self.config_entry.entry_id,
                issue_id,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="statistics_orphaned",
                translation_placeholders={"server_id": self.server_id, "count": str(len(orphans))},
                data={"entry_id": self.config_entry.entry_id, "count": len(orphans)},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def request_options_update_without_reload(self, new_options: dict[str, Any]) -> None:
        """Persist new_options to the config entry, marking the listener-triggered reload
        it schedules as redundant (see R2) — used when the caller either doesn't need a
        reload at all, or is about to trigger its own explicit one. update_listener only
        honors the skip if entry.options still equals new_options when it runs; if another
        write landed in between (e.g. a concurrent user options-flow save), it reloads
        anyway instead of silently dropping that write.

        Unchanged options are not written at all: HA schedules no listener run for them, so a
        snapshot set here would outlive this call and swallow the reload of the next, unrelated
        listener run whose options happen to match (e.g. a data-only entry update). A snapshot
        still pending from an earlier, real write is left untouched for its own listener run.
        """
        if new_options == self.config_entry.options:
            return
        self._skip_next_listener_reload_options = new_options.copy()
        self.hass.config_entries.async_update_entry(self.config_entry, options=new_options)

    def take_pending_reload_skip_options(self) -> dict[str, Any] | None:
        """Return and clear the options snapshot recorded by
        request_options_update_without_reload(), if any (see R2). One-shot: the snapshot is
        consumed on read so a stale value can't leak into a later, unrelated listener run.
        """
        options = self._skip_next_listener_reload_options
        self._skip_next_listener_reload_options = None
        return options

    def _ignored_ids_for(self, category: WebioClass) -> AbstractSet[int]:
        """Configured IDs excluded from entity creation and Web-IO command generation for a category.

        Registry-driven: resolves the option key via SourceCategory.ignored_conf_key, then
        parses it with parse_ignored_ids() (comma/semicolon/space separators, optional
        letter prefix, ranges like '8-12', kept unexpanded). Empty if unset or unsupported.
        KNX bridge markers are never ignorable (see _unignorable_ids) and never returned.
        """
        return self._configured_ignored_ids(source_category(category)) - self._unignorable_ids(category)

    def _configured_ignored_ids(self, category: SourceCategory) -> AbstractSet[int]:
        """Every id in the category's ignore-list option as currently stored, unignorable ones included."""
        conf_key = category.ignored_conf_key
        if conf_key is None:
            return frozenset()
        if ignored_raw := self.config_entry.options.get(conf_key, "").strip():
            return parse_ignored_ids(ignored_raw, _ignore_list_prefix_chars(category))
        return frozenset()

    def _unignorable_ids(self, category: WebioClass) -> set[int]:
        """Ids of a category the ignore-list must never act on: the KNX bridge markers.

        A bridge marker carries the KNX write path; ignoring it (e.g. a typo, 333 for 33) would
        let the ignored-source cleanup delete its plan element and wiring and silently break
        writing to that KNX object. They have no entity and no Web-IO command to ignore anyway.
        """
        return set(self._knx_bridge_marker_ids) if category == WebioClass.MARKER else set()

    @property
    def ignored_marker_ids(self) -> AbstractSet[int]:
        """Configured marker IDs excluded from entity creation and Web-IO command generation."""
        return self._ignored_ids_for(WebioClass.MARKER)

    @property
    def ignored_knx_ids(self) -> AbstractSet[int]:
        """Configured KNX object IDs excluded from entity creation and Web-IO command generation."""
        return self._ignored_ids_for(WebioClass.KNX)

    def ignored_ids_for(self, webio_class: WebioClass) -> AbstractSet[int]:
        """Registry-driven public accessor for a category's ignore-list (markers/KNX)."""
        return self._ignored_ids_for(webio_class)

    @property
    def active_webio_classes(self) -> tuple[WebioClass, ...]:
        """Web-IO classes currently opted into (see active_webio_classes() in const.py)."""
        conf = {**self.config_entry.data, **self.config_entry.options}
        return active_webio_classes(conf)

    @property
    def required_webio_classes(self) -> tuple[WebioClass, ...]:
        """Opted-in classes that must exist on the server (see required_webio_classes() in const.py)."""
        conf = {**self.config_entry.data, **self.config_entry.options}
        data = self.data or {}
        return self._webio_classes_with_commands(required_webio_classes(conf, data), data)

    def _webio_classes_with_commands(
        self, classes: Iterable[WebioClass], data: dict[str, Any]
    ) -> tuple[WebioClass, ...]:
        """classes less those with no wanted Web-IO command (e.g. KNX with every object ignored).

        Comexio creates no device instance for an empty class: reported missing, it would be a
        repair no sync can fix, and the sync's recreate of it would fail. Without data (no poll yet)
        nothing is known to be empty, so every class stays.
        """
        if not data:
            return tuple(classes)
        source = self.webio_source_data(data)
        return tuple(
            cls
            for cls in classes
            if self.api.build_webio_commands(
                self.server_id,
                source,
                webio_class=cls,
                ignored_marker_ids=self.ignored_marker_ids,
                ignored_knx_ids=self.ignored_knx_ids,
            )
        )

    async def _async_audit_ignored_categories(
        self, conf: dict[str, Any], final_data: dict[str, Any], options_at_poll: Mapping[str, Any]
    ) -> None:
        """Marker, then KNX ignored-source audit, sharing the plans they load live (_audit_plan_memo)."""
        self._audit_plan_memo = {}
        try:
            await self.async_check_ignored_markers(conf, final_data, options_at_poll)
            # A marker prune writes the options, which the KNX audit then cannot tell from a user save:
            # its stale pruning waits for the next poll — accepted, a stale K-ID costs nothing meanwhile.
            await self.async_check_ignored_knx(conf, final_data, options_at_poll)
        finally:
            self._audit_plan_memo = None

    async def async_check_ignored_sources(
        self,
        conf: dict[str, Any],
        final_data: dict[str, Any],
        webio_class: WebioClass,
        options_at_poll: Mapping[str, Any],
    ) -> None:
        """Check ignored source IDs and manage repair issues (registry-driven: markers=2/KNX=11).

        - Stale IDs (source no longer in Comexio) are auto-removed from options + notified.
        - Unignorable IDs (KNX bridge markers, see _unignorable_ids) are auto-removed + notified,
          also while the category is opted out.
        - Legacy IDs that still have HA entities or Function Plan links extend the shared
          self._cleanup_entity_ids / self._cleanup_function_plan_count accumulator (reset once
          per audit cycle by the caller, see the "IGNORED SOURCES AUDIT" block above).
        - IDs whose source exists but has no entities/links are the intended normal state — no action.

        options_at_poll is the options mapping conf was built from; a save since then defers the
        stale pruning to the next poll (see _ignore_list_saved_since).
        """
        category = source_category(webio_class)
        conf_key = category.ignored_conf_key
        if conf_key is None:
            return

        # Clean up the legacy "invalid" issue if it still exists from a previous version
        ir.async_delete_issue(self.hass, DOMAIN, f"{conf_key}_invalid_{self.server_id}")

        # A category the user has opted out of contributes an empty final_data[data_key] by
        # design (see _async_update_data). Running the stale-ID sweep against that empty list
        # would flag EVERY configured ignore-id as "no longer in Comexio" and silently wipe the
        # user's ignore list on a mere toggle-off. The list is dormant config while the category
        # is off — no stale sweep; it resumes when the category is re-enabled.
        active = webio_class in active_webio_classes(conf)
        if not active:
            ir.async_delete_issue(self.hass, DOMAIN, f"{conf_key}_cleanup_{self.server_id}")
            self._ignored_plan_links.pop(webio_class, None)

        # get_raw_config returns {} on a transient HTTP or re-login failure: every source would
        # look gone, and the stale-ID sweep would wipe the user's whole ignore list.
        if not self._last_poll_scraped:
            return

        stale_ids, cleanup_ids, affected_fub_ids = (
            await self._audit_ignored_sources(conf, final_data, webio_class, conf_key) if active else (set(), [], set())
        )
        if self._ignore_list_saved_since(options_at_poll, conf, conf_key):
            # The verdicts judge the list the audit read, not the one the user saved meanwhile
            # (which may re-add an ID for a source created since, or unignore a source with
            # leftovers): the next poll re-judges both.
            stale_ids, cleanup_ids, affected_fub_ids = set(), [], set()
        # Extend the shared cleanup accumulator for the combined sync_mismatch repair
        self._cleanup_entity_ids.extend((webio_class.value, sid) for sid in cleanup_ids)
        self._cleanup_function_plan_count += len(affected_fub_ids)
        # Bridge markers come from the unfiltered scrape, so they are known (and pruned) even
        # while the category is opted out.
        self._prune_ignored_ids(category, webio_class, conf_key, stale_ids)

    async def _audit_ignored_sources(
        self, conf: dict[str, Any], final_data: dict[str, Any], webio_class: WebioClass, conf_key: str
    ) -> tuple[set[int], list[int], set[int]]:
        """Audit an active category's ignore-list -> (stale IDs, IDs to clean up, affected plan IDs).

        A plan this poll could not load keeps the last audit's links into it: unknown, not clean —
        otherwise one failed load would clear the cleanup repair while the wiring is still there.
        """
        category = source_category(webio_class)
        ignored_raw = conf.get(conf_key, "").strip()
        if not ignored_raw:
            ir.async_delete_issue(self.hass, DOMAIN, f"{conf_key}_cleanup_{self.server_id}")
            self._ignored_plan_links.pop(webio_class, None)
            return set(), [], set()

        sources_by_id = {int(item["id"]): item for item in final_data.get(category.data_key, [])}
        stale_ids: set[int] = set()
        cleanup_ids: list[int] = []
        affected_fub_ids: set[int] = set()

        single_ids, ranges = split_ignored_ids(ignored_raw, _ignore_list_prefix_chars(category))
        # A range contributes only the sources Comexio has in it: its gaps are never stale, and
        # walking every ID of a wide range would cost memory and time on every poll.
        audited_ids = single_ids | {sid for sid in sources_by_id if ignored_id_in_ranges(sid, ranges)}
        # Only managed plans: the cleanup never touches a user's own plan (e.g. the one the
        # plan selector shows), so wiring there must not raise a repair it cannot resolve.
        # A plan whose list entry is unreadable may be managed: its wiring counts (unknown, not clean).
        load_failures: list[int] = []
        lp_plans = await self._load_managed_plan_check_data(
            load_failures=load_failures, include_unknown=True, memo=self._audit_plan_memo
        )
        unaudited = self._unaudited_plans(load_failures, lp_plans)
        last_links = self._ignored_plan_links.get(webio_class, {})
        links: dict[int, set[int]] = {}
        ids_with_entities = set(self.marker_entities_by_id(list(audited_ids), category.unique_id_infix).keys())
        _LOGGER.debug(
            "[%s] async_check_ignored_sources[%s]: audited=%s, ranges=%s, plans_loaded=%s, not_loaded=%s",
            self.server_id,
            category.label,
            sorted(audited_ids),
            sorted(ranges),
            sorted(lp_plans.keys()),
            sorted(unaudited),
        )
        for source_id in sorted(audited_ids - self._unignorable_ids(webio_class)):
            source = sources_by_id.get(source_id)
            if not source:
                # A single ID whose source no longer exists in Comexio → stale, auto-remove (a range
                # only yields the sources Comexio has). An existing source stays ignored even when it
                # is unnamed ("#nn"), so its leftover entities and links are checked below.
                if source_id in single_ids:
                    stale_ids.add(source_id)
                continue

            # Source exists and is intentionally ignored — only flag if legacy entities/links remain
            has_entities = source_id in ids_with_entities
            linked = self._ignored_source_plan_links(
                category, source_id, lp_plans, last_links.get(source_id, set()) & unaudited
            )
            _LOGGER.debug(
                "[%s] ignored %s%s: has_entities=%s, function_plan_fub_ids=%s",
                self.server_id,
                category.audit_key_prefix,
                source_id,
                has_entities,
                sorted(linked),
            )
            if linked:
                links[source_id] = linked
                affected_fub_ids |= linked
            if has_entities or linked:
                cleanup_ids.append(source_id)
        self._ignored_plan_links[webio_class] = links

        # Remove legacy ignored_<category>_cleanup issue if it still exists from an older version
        ir.async_delete_issue(self.hass, DOMAIN, f"{conf_key}_cleanup_{self.server_id}")
        return stale_ids, cleanup_ids, affected_fub_ids

    def _unaudited_plans(self, load_failures: list[int], checked: dict[int, Any]) -> set[int]:
        """Plans this poll could not check that Comexio may still have — their last links carry over.

        A plan a complete plan list (live_plan_list) no longer names is gone, and its links with it.
        """
        plans = self.live_plan_list()
        return {
            fub_id
            for fub_id in load_failures
            if fub_id not in checked and (plans is None or function_plan_info(plans, fub_id))
        }

    def _ignored_source_plan_links(
        self, category: SourceCategory, source_id: int, plans: dict[int, dict], carried: set[int]
    ) -> set[int]:
        """Plans in which the ignored source feeds a WebIO element, plus carried.

        carried: the plans this poll could not load that the last audit found the source wired in.
        """
        linked = set(self._source_function_plan_links(source_id, plans, int(category.fub_module_type)))
        if carried:
            _LOGGER.info(
                "[%s] ignored %s%s: function plan(s) %s could not be loaded — keeping the last audit's finding",
                self.server_id,
                category.audit_key_prefix,
                source_id,
                sorted(carried),
            )
        return linked | carried

    def _ignore_list_saved_since(self, options_at_poll: Mapping[str, Any], conf: dict[str, Any], conf_key: str) -> bool:
        """True if the options were saved since conf was read, or the ignore-list differs from conf.

        HA replaces the options mapping on every save, so a save that restored the audited
        string (A -> B -> A) still counts.
        """
        current_raw = self.config_entry.options.get(conf_key, "")
        return self.config_entry.options is not options_at_poll or current_raw.strip() != conf.get(conf_key, "").strip()

    def _prune_ignored_ids(
        self, category: SourceCategory, webio_class: WebioClass, conf_key: str, stale_ids: set[int]
    ) -> None:
        """Drop stale and unignorable single IDs from the ignore-list option — one update, separate notifications.

        Re-reads the option instead of the poll's conf snapshot: an options-flow save that landed
        while the audit awaited the plan data would otherwise be overwritten, dropping IDs the
        user just added and reactivating their sources.

        Ranges are kept as written: a range covering a bridge marker or a gap would otherwise be
        flattened into single IDs on every poll. The bridge markers in it stay unignored anyway
        (_ignored_ids_for leaves them out).
        """
        raw = self.config_entry.options.get(conf_key, "")
        single_ids, ranges = split_ignored_ids(raw, _ignore_list_prefix_chars(category))
        stale = single_ids & stale_ids
        protected = single_ids & self._unignorable_ids(webio_class)
        if not (stale or protected):
            return
        if invalid := invalid_ignored_tokens(raw, _ignore_list_prefix_chars(category)):
            _LOGGER.warning("Dropping invalid entries %s from the %s option", invalid, conf_key)
        self._write_ignored_ids(conf_key, format_ignored_ids(single_ids - stale - protected, ranges))
        if stale:
            self._notify_removed_ignored_ids(
                category,
                sorted(stale),
                "stale",
                "because they no longer exist in Comexio. "
                "They will be created as entities again on the next integration restart.",
            )
        if protected:
            self._notify_removed_ignored_ids(
                category,
                sorted(protected),
                "protected",
                "because they are KNX bridge markers: they carry the write path to a KNX object "
                "and can never be ignored.",
            )

    def _write_ignored_ids(self, conf_key: str, ignored_raw: str) -> None:
        """Rewrite an ignore-list option to ignored_raw (dropping the key when empty), without a reload."""
        new_options = {**self.config_entry.options}
        if ignored_raw:
            new_options[conf_key] = ignored_raw
        else:
            new_options.pop(conf_key, None)
        self.request_options_update_without_reload(new_options)

    def _notify_removed_ignored_ids(
        self, category: SourceCategory, ids: list[int], reason_key: str, reason: str
    ) -> None:
        """Log and notify that ids were auto-removed from the category's ignore-list, and why."""
        conf_key = category.ignored_conf_key
        ids_str = ", ".join(f"{category.audit_key_prefix}{sid}" for sid in ids)
        _LOGGER.info("[%s] Auto-removed %s %s IDs: %s", self.server_id, reason_key, conf_key, ids_str)
        # persistent_notification has no per-user language context; use English
        persistent_notification.async_create(
            self.hass,
            f"{category.label} IDs **{ids_str}** were automatically removed from `{conf_key}` {reason}",
            title=f"Comexio ({self.server_id})",
            notification_id=f"comexio_{reason_key}_ignored_{category.key.value}_{self.server_id}",
        )

    async def async_check_ignored_markers(
        self, conf: dict[str, Any], final_data: dict[str, Any], options_at_poll: Mapping[str, Any]
    ) -> None:
        """Check ignored marker IDs and manage repair issues (thin wrapper, see async_check_ignored_sources)."""
        await self.async_check_ignored_sources(conf, final_data, WebioClass.MARKER, options_at_poll)

    async def async_check_ignored_knx(
        self, conf: dict[str, Any], final_data: dict[str, Any], options_at_poll: Mapping[str, Any]
    ) -> None:
        """Check ignored KNX object IDs and manage repair issues (thin wrapper, see async_check_ignored_sources)."""
        await self.async_check_ignored_sources(conf, final_data, WebioClass.KNX, options_at_poll)

    async def async_detect_orphaned_statistics(self) -> list[str]:
        """Return statistic_ids for this integration that no longer have a matching entity.

        Statistics of live entities (still in the registry) are never flagged.
        """
        from homeassistant.helpers import entity_registry as er

        if "recorder" not in self.hass.config.components or self.offline_entity_statistic_ids is None:
            self.orphaned_statistics = []
            return []

        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import list_statistic_ids
        except ImportError:
            _LOGGER.warning("[%s] Recorder statistics API not available, skipping orphan detection", self.server_id)
            self.orphaned_statistics = []
            return []

        try:
            instance = get_instance(self.hass)
            all_stats = await instance.async_add_executor_job(list_statistic_ids, self.hass)
        except Exception:
            _LOGGER.exception("[%s] Failed to list statistic IDs", self.server_id)
            self.orphaned_statistics = []
            return []

        ent_reg = er.async_get(self.hass)
        server_slug = slugify(self.server_id)
        # Fallbacks for statistics whose registry entry HA has already purged: the old comexio_
        # prefixes and the stable scheme (sensor.iosrv1_m12 / _iox1_ai7). Extension names come
        # from the persisted serial registry too, so extensions no longer reported still count.
        extension_slugs = {slugify(meta.get("name", "")) for meta in self.extension_registry.values()}
        extension_slugs.update(slugify(io["ext_name"]) for io in (self.data or {}).get("io", []))
        extension_slugs.add("base")
        # Primary ownership signal: entities of this entry the registry still remembers as deleted.
        # Device-name-based entity_ids (sensor.iosrv1_iox2_…) match neither fallback.
        entry_id = self.config_entry.entry_id
        known_entity_ids = {
            deleted.entity_id
            for deleted in ent_reg.deleted_entities.values()
            if deleted.platform == DOMAIN and deleted.config_entry_id == entry_id
        }

        # The live check is the authoritative safety gate: registered entities plus every sensor
        # with a current state — YAML sensors without unique_id (e.g. sensor.iosrv1_base_ai2_daily)
        # have statistics but no registry entry and could otherwise match a fallback.
        orphans = find_orphaned_statistic_ids(
            (stat["statistic_id"] for stat in all_stats),
            live_entity_ids=set(ent_reg.entities) | set(self.hass.states.async_entity_ids("sensor")),
            known_entity_ids=known_entity_ids,
            legacy_prefixes=legacy_statistic_prefixes(server_slug),
            protected_entity_ids=self.offline_entity_statistic_ids,
            stable_id_pattern=stable_statistic_id_pattern(server_slug, extension_slugs),
        )

        _LOGGER.debug(
            "[%s] Orphaned statistics detected: %d (total recorder stats scanned: %d): %s",
            self.server_id,
            len(orphans),
            len(all_stats),
            orphans,
        )

        self.orphaned_statistics = orphans
        return orphans

    def async_migrate_entity_ids(self) -> int:
        """Rename every entity in entity_id_mismatches to its corrected id. Returns count of migrated IDs.

        The recorder moves history and long-term statistics along with the rename; automations,
        scripts and dashboards referencing the old ids are not touched (see repairs flow).
        """
        ent_reg = er.async_get(self.hass)
        migrated = 0
        failed: list[dict[str, str]] = []
        for mismatch in self.entity_id_mismatches:
            try:
                ent_reg.async_update_entity(mismatch["current_id"], new_entity_id=mismatch["corrected_id"])
                migrated += 1
            except ValueError:
                # HA refuses a target taken since detection (registered, or a live/reserved state).
                _LOGGER.exception(
                    "[%s] Failed to migrate entity_id %s to %s",
                    self.server_id,
                    mismatch["current_id"],
                    mismatch["corrected_id"],
                )
                failed.append(mismatch)
        # Failed renames stay pending, so the button/repair keep offering them.
        self.entity_id_mismatches = failed
        _LOGGER.info(
            "[%s] Entity ID migration complete: %d IDs updated, %d failed", self.server_id, migrated, len(failed)
        )
        return migrated

    def marker_entities_by_id(self, marker_ids: list[int], unique_id_infix: str = "m") -> dict[int, er.RegistryEntry]:
        """Return registry entries for the given source ids that still have an HA entity.

        Single pass over this config entry's entities regardless of how many marker_ids are
        checked, instead of one scan per marker. Shared by the audit check (read-only) and the
        cleanup button (which also deletes the returned entries) to avoid divergent matching
        logic between the two. unique_id_infix distinguishes source categories sharing this
        helper (e.g. "m" for markers, "k" for KNX objects, see SourceCategory.unique_id_infix).

        Only this entry's entities count: a unique_id is unique per integration, not across
        HA, so another integration's entity with the same unique_id must never be deleted.
        """
        ent_reg = er.async_get(self.hass)
        marker_id_by_unique_id = {
            f"{DOMAIN}_{self.server_id}_{unique_id_infix}{mid}".lower(): mid for mid in marker_ids
        }
        return {
            marker_id: entity
            for entity in er.async_entries_for_config_entry(ent_reg, self.config_entry.entry_id)
            if (marker_id := marker_id_by_unique_id.get((entity.unique_id or "").lower())) is not None
        }

    # --- MANAGED CLUSTER PLANS ---

    def _function_plan_prefix(self) -> str:
        """Configured name prefix of the HA-managed cluster plans (default 'HA')."""
        return self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_PREFIX, DEFAULT_FUNCTION_PLAN_PLAN_PREFIX)

    def _is_managed_function_plan(self, fub_id: int) -> bool:
        """True if fub_id's live plan name follows the '{prefix} - ...' managed naming.

        _function_plan_check_fub_ids() also includes the plan currently picked in the plan
        selector — which the user is free to point at any plan on the server, including one
        they author and lay out by hand (e.g. "Rolladen") — for the read-only missing-wiring
        check. Any *destructive* action (deleting debris elements, unwiring, re-sorting) must
        never touch a plan outside HA's own naming convention, or it silently rewrites the
        user's own logic. Callers that mutate plan elements must filter through this first.
        """
        return self.api.function_plan_name(fub_id).startswith(f"{self._function_plan_prefix()} - ")

    def _function_plan_cluster_size(self) -> int:
        """Configured maximum number of element pairs per managed cluster plan."""
        return int(
            self.config_entry.options.get(
                CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN, DEFAULT_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN
            )
        )

    @staticmethod
    def _cluster_plan_name(source_id: int, prefix: str, cluster_size: int, category_label: str) -> str:
        """Name of the managed cluster plan a marker/KNX object belongs to (deterministic bucket math).

        KNX ignores the passed-in cluster_size and always buckets at FUNCTION_PLAN_KNX_CLUSTER_SIZE
        (50), regardless of the shared CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN option (user decision,
        2026-09-20) — a KNX bridge row needs its own K-object column plus a wider WebIO column and
        reserves an extra row-slot per pair for the Phase 7 API-Loopback fan-out (see services/_grid.py
        _KNX_COLUMN_WIDTH / _assign_grid_positions). With the KNX-only pair-to-pair row pitch
        (FUNCTION_PLAN_KNX_LAYOUT_Y_STEP = 18.75, see is_knx_cluster_plan's row_step override in
        services/plan_actions.py) an A3-formatted canvas fits 2 columns × 26 two-slot pairs = 52
        pairs — just above 50, so bucketing at 50 leaves a little headroom rather than exactly
        maxing out the canvas. (This docstring went through two corrections on 2026-09-20: first
        it claimed "25 rows = 50 pairs" using the generic, untightened row pitch, which was never
        actually reachable; then, once the pair-to-pair pitch was tightened to match the
        within-pair hop pitch exactly [15.0], user testing found that made every row equidistant
        with no visual gap between pairs at all ["press an press"] — FUNCTION_PLAN_KNX_LAYOUT_Y_STEP
        [18.75] is the resulting compromise value, see its own docstring in const.py.) Bucketing
        more than the canvas can hold under the generic (marker-sized) default would silently
        overflow the canvas and drop pairs.
        """
        if category_label == SOURCE_CATEGORIES[WebioClass.KNX].label:
            cluster_size = FUNCTION_PLAN_KNX_CLUSTER_SIZE
        start = ((source_id - 1) // cluster_size) * cluster_size + 1
        return f"{prefix} - {category_label} [{start}-{start + cluster_size - 1}]"

    def expected_source_cluster_name(self, source_id: int, category_label: str) -> str:
        """Deterministic cluster-plan name a marker/KNX ID currently maps to (config-aware)."""
        return self._cluster_plan_name(
            source_id, self._function_plan_prefix(), self._function_plan_cluster_size(), category_label
        )

    def expected_marker_cluster_name(self, marker_id: int) -> str:
        """Deterministic cluster-plan name a marker ID currently maps to (config-aware)."""
        return self.expected_source_cluster_name(marker_id, SOURCE_CATEGORIES[WebioClass.MARKER].label)

    def expected_knx_cluster_name(self, knx_id: int) -> str:
        """Deterministic cluster-plan name a KNX object ID currently maps to (config-aware)."""
        return self.expected_source_cluster_name(knx_id, SOURCE_CATEGORIES[WebioClass.KNX].label)

    def io_cluster_plan_contains(self, live_plan_name: str, ext_name: str, kind: IoPlanKind = IO_PLAN_KIND_IO) -> bool:
        """True if a live plan name still parses as a managed IO cluster plan naming ext_name.

        Used right before writing IO pairs to catch a plan that was renamed/repurposed
        between resolve_io_clusters() resolving its fub_id and the actual write (e.g. its
        fub_id got reused by an unrelated create elsewhere in the meantime) — see
        expected_marker_cluster_name() for the marker-side counterpart.
        """
        members = self._io_plan_members(live_plan_name, self._function_plan_prefix(), kind)
        return members is not None and ext_name in members

    async def resolve_marker_clusters(
        self, marker_ids: list[int], category_label: str
    ) -> tuple[dict[int, list[int]], set[int], list[str]]:
        """Group marker/KNX IDs by cluster plan and resolve/create each plan.

        Returns ({fub_id: [source_ids_in_cluster]}, {fub_ids of freshly created plans},
        [names of cluster plans that could not be resolved/created]). The third element lets
        callers surface a partial failure to the user instead of it only appearing in the log —
        a plan can fail (e.g. the _verify_new_plan_is_empty guard rejecting a contaminated
        fub_id) while other clusters in the same batch succeed, so the emptiness of the first
        dict alone is not a reliable "something went wrong" signal.
        Lookup order per cluster: CONF_FUNCTION_PLAN_PLAN_MAP cache → name scan → create.
        category_label picks the plan-name category ("Marker"/"KNX") — see resolve_knx_clusters.
        """
        prefix = self._function_plan_prefix()
        cluster_size = self._function_plan_cluster_size()
        fub_data = self.api.fub_data

        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        plan_map: dict[str, int] = {k: int(v) for k, v in raw_map.items()} if isinstance(raw_map, dict) else {}
        stale = self._stale_plan_map_entries(fub_data)

        if category_label == SOURCE_CATEGORIES[WebioClass.KNX].label and cluster_size != FUNCTION_PLAN_KNX_CLUSTER_SIZE:
            _LOGGER.debug(
                "[%s] KNX cluster plans ignore the configured max-pairs-per-plan (%d) and always "
                "bucket at %d — see _cluster_plan_name",
                self.server_id,
                cluster_size,
                FUNCTION_PLAN_KNX_CLUSTER_SIZE,
            )

        clusters: dict[str, list[int]] = {}
        for mid in marker_ids:
            clusters.setdefault(self._cluster_plan_name(mid, prefix, cluster_size, category_label), []).append(mid)

        result: dict[int, list[int]] = {}
        created_plans: set[int] = set()
        plan_map_updates: dict[str, int] = {}
        failed_plans: list[str] = []

        for plan_name, cluster_ids in clusters.items():
            fub_id, created = await self._resolve_single_cluster_plan(plan_name, plan_map, fub_data)
            if fub_id is None:
                _LOGGER.error("[%s] Failed to resolve/create cluster plan '%s'", self.server_id, one_line(plan_name))
                failed_plans.append(plan_name)
                continue
            result[fub_id] = cluster_ids
            if created:
                created_plans.add(fub_id)
            plan_map_updates[plan_name] = fub_id

        plan_map_updates = {**self._renamed_managed_plans(stale, plan_map_updates), **plan_map_updates}
        if plan_map_updates or stale:
            await self._persist_plan_map(plan_map_updates, removals=set(stale))

        return result, created_plans, failed_plans

    async def resolve_knx_clusters(self, knx_ids: list[int]) -> tuple[dict[int, list[int]], set[int], list[str]]:
        """Group KNX object IDs by cluster plan and resolve/create each plan (KNX counterpart of
        resolve_marker_clusters — same bucket math, plans named "HA - KNX [x-y]")."""
        return await self.resolve_marker_clusters(knx_ids, category_label=SOURCE_CATEGORIES[WebioClass.KNX].label)

    async def resolve_trigger_plan(self) -> tuple[int | None, bool]:
        """Find or create the single dedicated "HA - TRIGGER" plan. Returns (fub_id, freshly_created)."""
        fub_data = self.api.fub_data
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        plan_map: dict[str, int] = {k: int(v) for k, v in raw_map.items()} if isinstance(raw_map, dict) else {}
        fub_id, created = await self._resolve_single_cluster_plan(FUNCTION_PLAN_TRIGGER_PLAN_NAME, plan_map, fub_data)
        if fub_id is not None:
            await self._persist_plan_map({FUNCTION_PLAN_TRIGGER_PLAN_NAME: fub_id})
        return fub_id, created

    async def _resolve_single_cluster_plan(
        self, plan_name: str, plan_map: dict[str, int], fub_data: dict
    ) -> tuple[int | None, bool]:
        """Find or create a single cluster plan by name. Returns (fub_id, freshly_created)."""
        cached = plan_map.get(plan_name)
        if (
            cached is not None
            and cached not in self._distrusted_fub_ids
            and function_plan_info(fub_data, cached).get("Name") == plan_name
        ):
            return cached, False

        for fid, fub_info in function_plans(fub_data):
            # Skip a plan _verify_new_plan_is_empty rejected but couldn't fully remove — see
            # _distrusted_fub_ids' docstring. Without this, a plain by-name match would silently
            # re-adopt the still-contaminated plan the moment fub_data gets refreshed again.
            if fid not in self._distrusted_fub_ids and fub_info.get("Name") == plan_name:
                _LOGGER.info("[%s] Found cluster plan '%s' (fub_id=%s)", self.server_id, one_line(plan_name), fid)
                return fid, False

        fub_id = await self._create_managed_plan(plan_name)
        return fub_id, fub_id is not None

    async def _create_managed_plan(self, plan_name: str, orientation: str = _ORIENT_LANDSCAPE) -> int | None:
        """Create a managed A3 cluster plan carrying the 'administrated by HA' comment.

        Refused while the plan list holds an unreadable entry: it may be this very plan, and creating
        it again would leave two plans of the same name.
        """
        if bad_keys := unreadable_plan_keys(self.api.fub_data):
            _LOGGER.error(
                "[%s] Not creating cluster plan '%s': the plan list has unreadable entries %r",
                self.server_id,
                one_line(plan_name),
                bad_keys,
            )
            return None
        _LOGGER.info("[%s] Creating cluster plan '%s'", self.server_id, one_line(plan_name))
        fub_id = await self.api.create_fup(
            plan_name=plan_name, paper_format=_MANAGED_PLAN_PAPER, orientation=orientation
        )
        if fub_id is None:
            _LOGGER.error("[%s] Failed to create cluster plan '%s'", self.server_id, one_line(plan_name))
            return None

        if not await self._verify_new_plan_is_empty(plan_name, fub_id):
            return None

        # Seed the bulk plan-snapshot cache immediately instead of waiting for the next full
        # poll's function_plan_load_all_plans() to pick this fub_id up. Without this, a plan
        # created earlier in THIS SAME sync run (e.g. Full Sync creating "HA - KNX [1-100]"
        # before wiring bridge Markers into it) is invisible to _relevant_plans_loaded() for
        # the rest of the run — async_fresh_trigger_audit()/async_fresh_knx_audits() then
        # defer their whole check to "next poll" even though nothing is actually missing from
        # the data, silently pushing the wiring itself out to a second, separate button press.
        # {"elements": {}, "connections": {}} is the exact shape function_plan_load_elements()/
        # function_plan_load_all_plans() use per plan — just-verified-empty is accurate as of
        # this line; the "administrated by HA" comment element added a few lines below won't be
        # reflected here until the next real poll, but no consumer filters on comment elements
        # (all of them look for a specific reference type — Marker/IO/KNX), so that particular
        # gap is harmless. _SEEDED_EMPTY_PLAN_MARKER flags this entry as a placeholder rather
        # than real bulk data — see its own docstring for why _load_function_plan_check_data()
        # needs to tell the difference.
        self.function_plan_plans[fub_id] = {"elements": {}, "connections": {}, _SEEDED_EMPTY_PLAN_MARKER: True}

        # paper_name/orientation override is required: the freshly created plan is not in the
        # cached $Fubs data yet, so bounds lookup by fub_id would fall back to A4 landscape.
        x_max, _ = self.api.get_fub_canvas_bounds(fub_id, paper_name=_MANAGED_PLAN_PAPER, orientation=orientation)
        await self.api.function_plan_add_comment_element(
            fub_id=fub_id,
            text=FUNCTION_PLAN_MANAGED_PLAN_COMMENT,
            x=snap_to_grid(x_max / 2),
            y=FUNCTION_PLAN_LAYOUT_COMMENT_Y,
        )
        return fub_id

    async def _verify_new_plan_is_empty(self, plan_name: str, fub_id: int) -> bool:
        """Guard against building a managed plan on top of stale leftover elements.

        Comexio's element/connection storage (loadelements/saveelements) is keyed purely by
        fub_id and is NOT tied to a plan's actual registration lifetime — an id that was ever
        written to before (a plan deleted directly in Comexio, a client that wrote elements
        under an id before any plan existed there, ...) can still be handed back by
        create_fup() as a "new" plan while its element storage silently carries the old data.
        Building on top of that would corrupt the fresh plan with someone else's leftover
        elements/wiring instead of the pristine canvas the rest of this method assumes.
        Confirmed live 2026-09-15: a stale KNX-bridge test write under an unregistered fub_id
        got inherited wholesale by a brand-new "HA - Marker [301-400]" plan that reused that
        same id, mixing unrelated ghost elements (positioned far outside the visible canvas)
        into the real plan.

        Leftover elements are cleared in place first (function_plan_delete_elements also
        removes their connections) so the freshly created plan/fub_id itself stays usable —
        discarding it via delete_fup would only free the fub_id to be handed back by a later
        create_fup() still carrying the same leftover data, since delete_fup does not touch
        the fub_id-keyed element storage that caused the contamination in the first place.
        The cleanup result is re-verified with a second load (the delete endpoint's boolean
        result alone isn't proof the plan is actually empty afterwards — trusting it blindly
        could let a partially-cleaned plan through undetected). Only if cleanup isn't possible
        (load failure, no elements to delete despite orphaned connections, or the delete/
        re-verify fails) is the plan discarded — see _discard_contaminated_plan. Either success
        path lifts a prior quarantine entry for this fub_id (_distrusted_fub_ids): once
        genuinely re-verified empty, a reused id is trustworthy again.
        """
        existing = await self.api.function_plan_load_elements(fub_id)
        if self._plan_contents_clean(existing):
            self._distrusted_fub_ids.discard(fub_id)
            return True

        if existing is None:
            _LOGGER.error(
                "[%s] Could not verify new cluster plan '%s' (fub_id=%s) is empty — removing it and aborting",
                self.server_id,
                one_line(plan_name),
                fub_id,
            )
            await self._discard_contaminated_plan(plan_name, fub_id)
            return False

        elem_ids = [int(eid) for eid in existing.get("elements") or {}]
        conn_count = len(existing.get("connections") or {})
        if not elem_ids:
            # function_plan_delete_elements operates on element ids — orphaned connections
            # with no elements behind them aren't cleanable through this endpoint at all.
            _LOGGER.error(
                "[%s] New cluster plan '%s' (fub_id=%s) has %d orphaned connection(s) but no elements — "
                "not cleanable via the API; removing the plan and aborting instead of building on top of "
                "it. Inspect/clear fub_id=%s directly in Comexio Studio.",
                self.server_id,
                one_line(plan_name),
                fub_id,
                conn_count,
                fub_id,
            )
            await self._discard_contaminated_plan(plan_name, fub_id)
            return False

        _LOGGER.warning(
            "[%s] New cluster plan '%s' (fub_id=%s) unexpectedly already has %d element(s)/%d connection(s) — "
            "Comexio likely reused a stale fub_id still carrying leftover data; clearing it before use.",
            self.server_id,
            one_line(plan_name),
            fub_id,
            len(elem_ids),
            conn_count,
        )
        cleared = await self.api.function_plan_delete_elements(elem_ids)
        if cleared and self._plan_contents_clean(await self.api.function_plan_load_elements(fub_id)):
            _LOGGER.info(
                "[%s] Cleared %d leftover element(s) from '%s' (fub_id=%s) — plan is usable now",
                self.server_id,
                len(elem_ids),
                one_line(plan_name),
                fub_id,
            )
            self._distrusted_fub_ids.discard(fub_id)
            return True

        _LOGGER.error(
            "[%s] Could not clear leftover elements from new cluster plan '%s' (fub_id=%s) — removing it "
            "and aborting instead of building on top of it",
            self.server_id,
            one_line(plan_name),
            fub_id,
        )
        await self._discard_contaminated_plan(plan_name, fub_id)
        return False

    @staticmethod
    def _plan_contents_clean(existing: dict | None) -> bool:
        """True if a function_plan_load_elements() result has neither elements nor connections."""
        return existing is not None and not existing.get("elements") and not existing.get("connections")

    async def _discard_contaminated_plan(self, plan_name: str, fub_id: int) -> None:
        """Best-effort remove a plan that failed the new-plan emptiness check and couldn't be
        cleaned in place, and make sure it can't be silently re-adopted afterwards.

        delete_fup() only un-registers the plan in Comexio — the fub_id-keyed element storage
        that caused the contamination is untouched, so the id could still be handed back by a
        later create_fup() and reproduce the exact same corruption; there is no fix for that
        beyond a human clearing it in Comexio Studio. Dropping the cache entry alone is not
        durable either: the very next parse_config() (every poll, and the reload every sync
        ends with) repopulates fub_data wholesale from Comexio's still-live $Fubs listing if
        delete_fup failed, which would let _resolve_single_cluster_plan's by-name scan silently
        re-adopt the same poisoned plan with no re-check at all. The session-local quarantine
        in _distrusted_fub_ids closes that gap for the lifetime of this coordinator.

        Does not touch function_plan_plans: _create_managed_plan only seeds that cache AFTER
        _verify_new_plan_is_empty returns True, and every path that reaches this method returns
        False from there first — so a discarded fub_id can never have a cache entry to begin
        with. This method must not become reachable from anywhere else without re-checking that.
        """
        self._distrusted_fub_ids.add(fub_id)
        if not await self.api.delete_fup(fub_id):
            _LOGGER.error(
                "[%s] Could not remove contaminated/unverified plan '%s' (fub_id=%s) — quarantined for "
                "this session, but manual cleanup in Comexio Studio is still required to free the name/id",
                self.server_id,
                one_line(plan_name),
                fub_id,
            )
        self.api.fub_data.pop(str(fub_id), None)

    @staticmethod
    def _io_plan_members(plan_name: str, prefix: str, kind: IoPlanKind = IO_PLAN_KIND_IO) -> list[str] | None:
        """Member names encoded in a managed column plan name '{prefix} - IO [A,B]' / '... - QB [A,B]', else None."""
        if m := re.fullmatch(rf"{re.escape(prefix)} - {re.escape(kind.label)} \[(.+)\]", plan_name):
            return [p.strip() for p in m[1].split(",") if p.strip()]
        return None

    @staticmethod
    def _io_plan_name(prefix: str, members: list[str], kind: IoPlanKind = IO_PLAN_KIND_IO) -> str:
        """Managed column plan name encoding its membership (extensions / Quickbus devices)."""
        return f"{prefix} - {kind.label} [{','.join(members)}]"

    def _io_plan_membership(self, prefix: str, kind: IoPlanKind = IO_PLAN_KIND_IO) -> dict[int, list[str]]:
        """Live membership of every managed column plan of one kind: {fub_id: [member names]}.

        Read from the live $Fubs plan names (authoritative — plan_map keys can go stale
        after renames); membership order defines each member's column index. Excludes
        _distrusted_fub_ids — the single choke point resolve_io_clusters/_join_or_create_io_plan/
        managed_column_plan all go through, so a plan _verify_new_plan_is_empty rejected but
        couldn't fully remove can't be found-by-name-and-written-into or joined-as-having-free-
        capacity here either (see _resolve_single_cluster_plan's analogous check for Marker/KNX).
        """
        result: dict[int, list[str]] = {}
        for fid, fub_info in function_plans(self.api.fub_data):
            if fid in self._distrusted_fub_ids:
                continue
            if members := self._io_plan_members(str(fub_info.get("Name", "")), prefix, kind):
                result[fid] = members
        return result

    def managed_io_groups(self, data: dict[str, Any] | None = None) -> set[tuple[str, str]]:
        """(kind label, member) of every column-plan member whose IOs are wired: opted in and present.

        An offline extension is left out (its hardware is not there, wiring it is pointless), and
        so is a Quickbus device on an offline extension or one no longer present — each logged
        once per change. Quickbus members are device ids (see IO_PLAN_KIND_QUICKBUS).
        """
        data = self.data if data is None else data
        options = self.config_entry.options
        offline = self.offline_extensions or set()
        groups = {
            (IO_PLAN_KIND_IO.label, ext) for ext in options.get(IO_PLAN_KIND_IO.conf_key, []) if ext not in offline
        }
        if wanted := selected_quickbus_devices(options, data or {}):
            skipped = self._skipped_quickbus_devices(wanted, data)
            self._log_skipped_quickbus_devices(data, skipped)
            groups |= {(IO_PLAN_KIND_QUICKBUS.label, device) for device in wanted if device not in skipped}
        return groups

    @staticmethod
    def _skipped_quickbus_devices(wanted: set[str], data: dict[str, Any] | None) -> dict[str, str]:
        """{device id: reason} of the selected Quickbus devices that are not wired into a QB plan."""
        present: set[str] = set()
        offline_devices: set[str] = set()
        for io in (data or {}).get(QUICKBUS_IO_DATA_KEY, []):
            device = IO_PLAN_KIND_QUICKBUS.member_of(io)
            present.add(device)
            if io.get("offline"):
                offline_devices.add(device)
        skipped: dict[str, str] = {}
        for device in wanted:
            if device not in present:
                skipped[device] = "not found (removed or Quickbus import off)"
            elif device in offline_devices:
                skipped[device] = "on an offline extension"
        return skipped

    def _log_skipped_quickbus_devices(self, data: Mapping[str, Any] | None, skipped: dict[str, str]) -> None:
        """Warn once per change about selected Quickbus devices left out of the QB plans.

        managed_io_groups runs on every poll and sync, so an unchanged state stays quiet.
        """
        if skipped == getattr(self, "_quickbus_skip_logged", {}):
            return
        self._quickbus_skip_logged = dict(skipped)
        for device, reason in sorted(skipped.items()):
            _LOGGER.warning(
                "[%s] Selected Quickbus device '%s' is not wired into a Quickbus function plan: %s",
                self.server_id,
                one_line(IO_PLAN_KIND_QUICKBUS.member_label(data, device)),
                reason,
            )

    def webio_source_data(self, data: dict[str, Any] | None = None, *, include_held: bool = False) -> dict[str, Any]:
        """data (default: coordinator.data) as the Web-IO builders get it: only IOs with an entity.

        IOs per io_has_entity, Quickbus IOs of selected devices on an online extension (or with
        include_offline_extensions on) — the same rule as their entities. An IO without an entity
        gets no command: nothing would show the value it pushes. include_held keeps those held IOs
        (see _build_com_audit_map_without_held), for checks of the commands Comexio already has.
        """
        data = (self.data if data is None else data) or {}
        options = self.config_entry.options
        quickbus_ios = webio_quickbus_ios(options, data)
        if include_held:
            return {**data, QUICKBUS_IO_DATA_KEY: quickbus_ios}
        include_offline = {**self.config_entry.data, **options}.get(CONF_INCLUDE_OFFLINE_EXTENSIONS, False)
        return {
            **data,
            "io": [io for io in data.get("io", []) if io_has_entity(io, include_offline)],
            QUICKBUS_IO_DATA_KEY: [io for io in quickbus_ios if include_offline or not io.get("offline")],
        }

    def webhook_command_ids(self) -> set[str]:
        """The webhook ids the Web-IO commands of this server can POST to (dg): one per source item.

        include_held and the ignored items are not told apart: an id registered for a command that does not exist
        is never called, so the set errs on the wide side and never misses a command that does.

        Before the first data only the ids of the saved 1-Wire sensors: their readings come by push alone, and
        update_onewire holds one pushed during the first refresh for its merge. Every other kind needs the data
        to take a push.
        """
        security = self.api.webhook_security
        if not security:
            return set()
        if not self.data:
            return {
                derive_webhook_id(security.secret, command_key(WebioClass.ONEWIRE, item))
                for item in self._saved_onewire_items()
            }
        source = self.webio_source_data(include_held=True)
        items = (
            (WebioClass.MARKER, source.get("markers", [])),
            (WebioClass.IO, source.get("io", [])),
            (WebioClass.QUICKBUS, source.get(QUICKBUS_IO_DATA_KEY, [])),
            (WebioClass.KNX, source.get("knx", [])),
            (WebioClass.ONEWIRE, source.get(ONEWIRE_DATA_KEY, [])),
        )
        return {
            derive_webhook_id(security.secret, command_key(webio_class, item))
            for webio_class, group in items
            for item in group
        }

    def managed_column_plan(self, fub_id: int) -> tuple[IoPlanKind, list[str]] | None:
        """(kind, members) when fub_id is an HA-managed IO or Quickbus column plan, else None.

        Public counterpart of _io_plan_membership for the services module's grid/sort code.
        """
        prefix = self._function_plan_prefix()
        for kind in IO_PLAN_KINDS:
            if members := self._io_plan_membership(prefix, kind).get(fub_id):
                return kind, members
        return None

    def is_trigger_plan(self, fub_id: int) -> bool:
        """Whether fub_id is the single HA-managed trigger plan ("HA - TRIGGER").

        The sort/grid code needs this to pick FUNCTION_PLAN_TRIGGER_LAYOUT_Y_STEP over the
        generic row pitch — the Flanke block renders taller than a plain marker/WebIO pair.
        """
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        plan_map: dict[str, int] = {k: int(v) for k, v in raw_map.items()} if isinstance(raw_map, dict) else {}
        return plan_map.get(FUNCTION_PLAN_TRIGGER_PLAN_NAME) == fub_id

    def is_knx_cluster_plan(self, fub_id: int) -> bool:
        """Whether fub_id's live plan name is one of this coordinator's managed KNX cluster plans.

        The sort/grid code needs this UPFRONT — before plan elements are even loaded, at the
        same point it already asks is_trigger_plan() — to pick the tighter KNX bridge row pitch
        (FUNCTION_PLAN_KNX_LAYOUT_Y_STEP, see services/plan_actions.py's row_step selection)
        instead of the generic marker/WebIO pitch. A KNX bridge pair reserves TWO row-slots
        (K-object row + Phase 7 loopback hop — see services/_grid.py _assign_grid_positions), so
        packing those slots at the generic pitch leaves a full blank row's worth of unused
        vertical gap between one pair and the next (user report, 2026-09-20, screenshot comparing
        old K5-K6-K7 spacing against the desired tighter K8-K9-K10 stacking). Deliberately NOT the
        exact same value as the within-pair hop pitch (_KNX_LOOPBACK_Y_OFFSET) though — an earlier
        attempt at that made every row in the plan perfectly equidistant with no visual gap
        between separate pairs at all ("alles press an press", same-day follow-up report) — see
        FUNCTION_PLAN_KNX_LAYOUT_Y_STEP's own docstring in const.py for the resulting numbers.

        Matches by live plan name (like _is_managed_function_plan), not CONF_FUNCTION_PLAN_PLAN_MAP
        membership — cluster plans aren't necessarily cached there under a name reverse-lookup,
        and the name pattern alone ("{prefix} - {KNX label} [...]") is already the same
        authoritative check _cluster_plan_name's callers rely on elsewhere.
        """
        prefix = f"{self._function_plan_prefix()} - {SOURCE_CATEGORIES[WebioClass.KNX].label} ["
        return self.api.function_plan_name(fub_id).startswith(prefix)

    def _io_rows_needed(self, ext_name: str, kind: IoPlanKind = IO_PLAN_KIND_IO) -> int:
        """Column rows one member package needs (IOs + header/blank separator rows)."""
        return kind.rows_needed(self.data, ext_name)

    def io_member_rows(self, members: list[str], kind: IoPlanKind) -> dict[str, int]:
        """{member: rows it needs} as the origins of a column plan derive from them (io_plan_origins)."""
        return {member: self._io_rows_needed(member, kind) for member in members}

    def io_plan_origins(self, members: list[str], kind: IoPlanKind, rows_per_col: int) -> dict[str, tuple[int, int]]:
        """(column, first row) of every member of a column plan — see const.io_plan_member_origins.

        Shared by the wire path (resolve_io_clusters) and the grid/sort code, so both place a
        member at the same slot.
        """
        return io_plan_member_origins(kind, members, lambda member: self._io_rows_needed(member, kind), rows_per_col)

    def _io_plan_columns(self, members: list[str], kind: IoPlanKind, rows_per_col: int) -> int:
        """Columns the members take in a plan whose columns offer rows_per_col rows."""
        return io_plan_columns(kind, members, lambda member: self._io_rows_needed(member, kind), rows_per_col)

    def io_plan_overflow(self, members: list[str], kind: IoPlanKind, rows_per_col: int, max_columns: int) -> list[str]:
        """Members past the last of max_columns canvas columns — see const.io_plan_overflow.

        Shared by the wire path and the sort, so neither puts a pair off the canvas.
        """
        return io_plan_overflow(
            kind,
            members,
            lambda member: self._io_rows_needed(member, kind),
            rows_per_col,
            max_columns,
            check_first=bool(members) and self._fits_fresh_io_plan(members[0], kind),
        )

    def _fresh_io_plan_orientation(self, member: str, kind: IoPlanKind) -> str:
        """Orientation of a fresh plan for this member: portrait when the landscape columns are too short."""
        landscape_rows = self._io_plan_rows_per_col(_ORIENT_LANDSCAPE)
        return _ORIENT_PORTRAIT if self._io_rows_needed(member, kind) > landscape_rows else _ORIENT_LANDSCAPE

    def _fits_fresh_io_plan(self, member: str, kind: IoPlanKind) -> bool:
        """Whether the canvas of a fresh plan for this member alone takes it."""
        orientation = self._fresh_io_plan_orientation(member, kind)
        rows_per_col = self._io_plan_rows_per_col(orientation)
        return self._io_plan_columns([member], kind, rows_per_col) <= self._plan_canvas_columns(-1, orientation)

    def _plan_canvas_columns(self, fub_id: int, fresh_orientation: str | None = None) -> int:
        """Column groups the canvas of a plan takes — see _plan_rows_per_col for fresh_orientation."""
        if fresh_orientation is not None or str(fub_id) not in self.api.fub_data:
            orientation = fresh_orientation or _ORIENT_LANDSCAPE
            x_max, _ = self.api.get_fub_canvas_bounds(-1, paper_name=_MANAGED_PLAN_PAPER, orientation=orientation)
        else:
            x_max, _ = self.api.get_fub_canvas_bounds(fub_id)
        return canvas_columns(x_max)

    def _plan_rows_per_col(self, fub_id: int, fresh_orientation: str | None = None) -> int:
        """Row slots one column of a plan offers — the same formula as api.function_plan_add_io_pairs.

        fresh_orientation: for a plan created in this run, not in the cached $Fubs data yet.
        """
        if fresh_orientation is not None or str(fub_id) not in self.api.fub_data:
            return self._io_plan_rows_per_col(fresh_orientation or _ORIENT_LANDSCAPE)
        _, y_max = self.api.get_fub_canvas_bounds(fub_id)
        return max(1, int((y_max - FUNCTION_PLAN_LAYOUT_Y_START) / FUNCTION_PLAN_LAYOUT_Y_STEP))

    async def resolve_io_clusters(
        self, ext_names: list[str], kind: IoPlanKind = IO_PLAN_KIND_IO
    ) -> tuple[dict[str, tuple[int, tuple[int, int]]], set[int], dict[str, str]]:
        """Resolve/create the managed IO cluster plan of every extension (membership-true).

        Returns ({ext_name: (fub_id, (column, first row))}, {fub_ids of freshly created plans},
        {ext_name not wired: why — a PLAN_FAILURE_* reason}). The third element lets callers
        surface a partial failure to the user — see resolve_marker_clusters' docstring for why
        an empty first dict is not a reliable "something went wrong" signal when several
        extensions are being resolved at once.
        An extension already encoded in a managed IO plan name keeps that plan and column
        forever; a new extension joins the first plan with free capacity (the plan is
        renamed to extend its membership list) or gets a fresh plan. Capacity derives from
        CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN: 50 → 1, 100 → 2, 150 → 3 columns per plan.
        kind: IO extensions (one column each) or Quickbus devices (stacked within the columns,
        "{prefix} - QB [<device ids>]" plans).
        """
        prefix = self._function_plan_prefix()
        capacity = max(1, self._function_plan_cluster_size() // 50)

        stale = self._stale_plan_map_entries(self.api.fub_data)
        membership = self._io_plan_membership(prefix, kind)
        placed_in: dict[str, int] = {}
        fresh_orientations: dict[int, str] = {}
        created_plans: set[int] = set()
        failed_exts: dict[str, str] = {}
        members_before = {fid: list(members) for fid, members in membership.items()}

        try:
            for ext in ext_names:
                fub_id: int | str | None = next((fid for fid, members in membership.items() if ext in members), None)
                if fub_id is None:
                    fub_id = await self._place_new_io_member(
                        ext, membership, capacity, prefix, kind, fresh_orientations
                    )
                if isinstance(fub_id, str):
                    failed_exts[ext] = fub_id
                    continue
                placed_in[ext] = fub_id
                if fub_id not in membership:
                    created_plans.add(fub_id)
                    membership[fub_id] = [ext]
        finally:
            # Also when the run stops part-way (an error, HA shutting down): a plan already renamed
            # in Comexio left in plan_map under its old name only would read as lost to the watchdog.
            changed = {fid for fid, members in membership.items() if members != members_before.get(fid)}
            await self._persist_io_plan_names(prefix, kind, membership, changed | set(placed_in.values()), stale)

        result = self._io_member_slots(placed_in, membership, kind, fresh_orientations, failed_exts)
        return result, created_plans, failed_exts

    async def _persist_io_plan_names(
        self, prefix: str, kind: IoPlanKind, membership: dict[int, list[str]], fub_ids: set[int], stale: dict[str, int]
    ) -> None:
        """Write the final names of these IO plans to plan_map, dropping stale and superseded names.

        Final names only: several joins in one run rename a plan step by step, and the names it
        carried before ([1], [1,2]) are no plan any more — left in plan_map, the watchdog warned
        about each of them.
        """
        final_names = {fid: self._io_plan_name(prefix, membership[fid], kind) for fid in fub_ids}
        plan_map_updates = {name: fid for fid, name in final_names.items()}
        plan_map_updates = {**self._renamed_managed_plans(stale, plan_map_updates), **plan_map_updates}
        removals = set(stale) | self._superseded_plan_map_names(final_names)
        if plan_map_updates or removals:
            await self._persist_plan_map(plan_map_updates, removals=removals)

    async def _place_new_io_member(
        self,
        ext: str,
        membership: dict[int, list[str]],
        capacity: int,
        prefix: str,
        kind: IoPlanKind,
        fresh_orientations: dict[int, str],
    ) -> int | str:
        """The plan a member no managed plan holds yet joins or gets, else why not (a PLAN_FAILURE_* reason)."""
        label = one_line(kind.member_label(self.data, ext))
        # An unreadable entry may be this member's plan: joining or creating would place it in a
        # second plan and wire its IOs twice.
        if bad_keys := unreadable_plan_keys(self.api.fub_data):
            _LOGGER.error(
                "[%s] Not placing '%s' in a %s cluster plan: the plan list has unreadable entries %r",
                self.server_id,
                label,
                kind.label,
                bad_keys,
            )
            return PLAN_FAILURE_UNREADABLE_PLAN_LIST
        fub_id = await self._join_or_create_io_plan(ext, membership, capacity, prefix, kind, fresh_orientations)
        if fub_id is None:
            _LOGGER.error("[%s] Failed to resolve/create %s cluster plan for '%s'", self.server_id, kind.label, label)
            return PLAN_FAILURE_NOT_RESOLVED
        return fub_id

    def _io_member_slots(
        self,
        placed_in: dict[str, int],
        membership: dict[int, list[str]],
        kind: IoPlanKind,
        fresh_orientations: dict[int, str],
        failed_exts: dict[str, str],
    ) -> dict[str, tuple[int, tuple[int, int]]]:
        """{member: (fub_id, (column, first row))} of every placed member that fits its plan's canvas.

        Origins only once every member is placed: a later join appends to the plan, which never
        moves an earlier member (see io_plan_member_origins). A member past the canvas edge (see
        io_plan_overflow) or behind a member without IOs (see io_plan_shifted) goes to failed_exts
        instead: wiring it would put its pairs off the plan or onto existing wiring.
        """
        slots: dict[str, tuple[int, tuple[int, int]]] = {}
        unwirable: dict[int, dict[str, str]] = {}
        for ext, fub_id in placed_in.items():
            orientation = fresh_orientations.get(fub_id)
            rows_per_col = self._plan_rows_per_col(fub_id, orientation)
            members = membership[fub_id]
            if fub_id not in unwirable:
                unwirable[fub_id] = self._unwirable_members(fub_id, members, kind, rows_per_col, orientation)
            if reason := unwirable[fub_id].get(ext):
                self._log_unwirable_member(ext, fub_id, kind, reason)
                failed_exts[ext] = reason
                continue
            slots[ext] = (fub_id, self.io_plan_origins(members, kind, rows_per_col)[ext])
        return slots

    def _log_unwirable_member(self, ext: str, fub_id: int, kind: IoPlanKind, reason: str) -> None:
        """Log why a member of a column plan is not wired, with the way out."""
        why = (
            f"no longer fits on the canvas of {kind.label} plan fub={fub_id} (a {kind.member_noun} before it"
            " grew, or the plan's paper changed) and is not wired —"
            if reason == PLAN_FAILURE_OFF_CANVAS
            else f"sits in {kind.label} plan fub={fub_id} behind a {kind.member_noun} with no IOs loaded"
            " (removed from Comexio, every IO ignored, or missing from this poll) and is not wired, as its pairs"
            f" would land on that {kind.member_noun}'s wiring — if that stays so,"
        )
        _LOGGER.error(
            "[%s] '%s' %s delete the plan in Comexio to have the next sync lay it out afresh",
            self.server_id,
            one_line(kind.member_label(self.data, ext)),
            why,
        )

    def _unwirable_members(
        self, fub_id: int, members: list[str], kind: IoPlanKind, rows_per_col: int, orientation: str | None
    ) -> dict[str, str]:
        """{member: why its pairs must not be added (a PLAN_FAILURE_* reason)} of one column plan."""
        canvas = self._plan_canvas_columns(fub_id, orientation)
        reasons = dict.fromkeys(self.io_plan_overflow(members, kind, rows_per_col, canvas), PLAN_FAILURE_OFF_CANVAS)
        shifted = io_plan_shifted(kind, members, lambda member: self._io_rows_needed(member, kind))
        return reasons | dict.fromkeys(shifted, PLAN_FAILURE_AFTER_GONE_MEMBER)

    def _renamed_managed_plans(self, stale: dict[str, int], updates: dict[str, int]) -> dict[str, int]:
        """Live name → fub_id of the stale plan_map entries whose plan Comexio still has under a managed name.

        A run prunes every stale entry but writes names only for the plans it resolves: a plan of
        another kind renamed without plan_map following (a run stopped mid-rename) would drop out
        of plan_map instead of following its new name. Plans in updates already get their name,
        and a name plan_map already maps stays as it is.
        """
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        mapped = raw_map if isinstance(raw_map, dict) else {}
        renamed: dict[str, int] = {}
        for fub_id in set(stale.values()) - set(updates.values()):
            if not self._is_managed_function_plan(fub_id):
                continue
            name = self.api.function_plan_name(fub_id)
            if name in mapped:
                # The same plan listed under its live name too stays as it is; another plan is a name clash.
                if str(mapped[name]) != str(fub_id):
                    _LOGGER.warning(
                        "[%s] plan_map drops plan fub=%s: its name '%s' already maps to fub=%s (two plans of one name)",
                        self.server_id,
                        fub_id,
                        one_line(name),
                        mapped[name],
                    )
                continue
            renamed[name] = fub_id
        return renamed

    def _superseded_plan_map_names(self, final_names: dict[int, str]) -> set[str]:
        """plan_map names pointing at one of these plans under a name other than its final one."""
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        if not isinstance(raw_map, dict):
            return set()
        return {
            name
            for name, fid in raw_map.items()
            if str(fid).isdigit() and int(fid) in final_names and final_names[int(fid)] != name
        }

    async def _join_or_create_io_plan(
        self,
        ext: str,
        membership: dict[int, list[str]],
        capacity: int,
        prefix: str,
        kind: IoPlanKind = IO_PLAN_KIND_IO,
        fresh_orientations: dict[int, str] | None = None,
    ) -> int | None:
        """Place a new member: join an existing plan whose columns still take it (renaming the
        plan to extend its membership list) or create a fresh single-member plan.

        A fresh plan turns A3 portrait when the member package would not fit the landscape
        column height (rows derive from the live IO list incl. blank separators); its
        orientation goes to fresh_orientations, as $Fubs does not know the plan yet.
        Returns the fub_id or None; membership is updated in place on join — the caller
        registers fresh plans itself (fub_id not yet in membership = created).
        """
        fresh_orientations = {} if fresh_orientations is None else fresh_orientations
        for fid, members in membership.items():
            new_members = [*members, ext]
            if self._io_plan_takes(fid, new_members, kind, capacity, fresh_orientations.get(fid)):
                renamed = await self._rename_io_plan_confirmed(fid, self._io_plan_name(prefix, new_members, kind))
                if renamed is None:
                    # Not known whether Comexio applied it: a fresh plan could hold the member twice.
                    _LOGGER.error(
                        "[%s] '%s' not placed: the rename of %s plan fub=%s may have been applied, and the plan"
                        " list could not be read in full to tell — the next sync places it",
                        self.server_id,
                        one_line(kind.member_label(self.data, ext)),
                        kind.label,
                        fid,
                    )
                    return None
                if not renamed:
                    _LOGGER.warning(
                        "[%s] Could not rename %s plan fub=%s to add '%s' — creating a fresh plan instead",
                        self.server_id,
                        kind.label,
                        fid,
                        one_line(kind.member_label(self.data, ext)),
                    )
                    break
                membership[fid] = new_members
                return fid

        orientation = self._fresh_io_plan_orientation(ext, kind)
        fub_id = await self._create_managed_plan(self._io_plan_name(prefix, [ext], kind), orientation=orientation)
        if fub_id is not None:
            fresh_orientations[fub_id] = orientation
        return fub_id

    def _io_plan_takes(
        self, fub_id: int, members: list[str], kind: IoPlanKind, capacity: int, fresh_orientation: str | None
    ) -> bool:
        """Whether a plan's columns take these members — its capacity and its canvas, as a portrait
        plan offers fewer columns than a capacity of 3."""
        if io_plan_shifted(kind, members, lambda member: self._io_rows_needed(member, kind)):
            # A member without IOs before it would put the new member's pairs onto existing wiring.
            _LOGGER.info(
                "[%s] %s plan fub=%s holds a %s with no IOs loaded, so '%s' does not join it",
                self.server_id,
                kind.label,
                fub_id,
                kind.member_noun,
                one_line(kind.member_label(self.data, members[-1])),
            )
            return False
        rows_per_col = self._plan_rows_per_col(fub_id, fresh_orientation)
        if self._io_plan_columns(members, kind, rows_per_col) > capacity:
            return False
        canvas = self._plan_canvas_columns(fub_id, fresh_orientation)
        if not self.io_plan_overflow(members, kind, rows_per_col, canvas):
            return True
        _LOGGER.info(
            "[%s] %s plan fub=%s has no room left on its %s canvas column(s) for '%s'",
            self.server_id,
            kind.label,
            fub_id,
            canvas,
            one_line(kind.member_label(self.data, members[-1])),
        )
        return False

    def _io_plan_rows_per_col(self, orientation: str) -> int:
        """Row slots one column offers on a fresh A3 plan of the given orientation."""
        _, y_max = self.api.get_fub_canvas_bounds(-1, paper_name=_MANAGED_PLAN_PAPER, orientation=orientation)
        return max(1, int((y_max - FUNCTION_PLAN_LAYOUT_Y_START) / FUNCTION_PLAN_LAYOUT_Y_STEP))

    async def _rename_io_plan_confirmed(self, fub_id: int, new_name: str) -> bool | None:
        """_rename_io_plan, confirmed against a fresh plan list when it reports a failure.

        A request whose answer got lost (timeout) may still have renamed the plan. None: the plan
        list could not be read again, so whether the rename took effect is unknown.
        """
        if await self._rename_io_plan(fub_id, new_name):
            return True
        try:
            raw_config = await self.api.get_raw_config()
        except UNREACHABLE_ERRORS as err:
            _LOGGER.warning("[%s] Plan list not read again after the rename of fub=%s: %r", self.server_id, fub_id, err)
            return None
        if not raw_config:
            return None
        # parse_config takes the fresh plan list into the cache that function_plan_name reads.
        self.api.parse_config(raw_config)
        if unreadable_plan_keys(self.api.fub_data):
            return None
        if self.api.function_plan_name(fub_id) == new_name:
            _LOGGER.info(
                "[%s] The rename of plan fub=%s to '%s' took effect after all",
                self.server_id,
                fub_id,
                one_line(new_name),
            )
            return True
        return False

    async def _rename_io_plan(self, fub_id: int, new_name: str) -> bool:
        """Rename a managed IO plan (membership join), keeping paper/DPI/orientation as-is."""
        fub = function_plan_info(self.api.fub_data, fub_id)
        paper = _PAPER_NAME_BY_ID.get(str(fub.get("Paper")), _MANAGED_PLAN_PAPER)
        dpi = int(fub.get("Resolution", 90))
        orientation = _ORIENT_PORTRAIT if str(fub.get("Orientation")) == "1" else _ORIENT_LANDSCAPE
        return await self.api.function_plan_update_paper(fub_id, paper, dpi, orientation, name=new_name)

    async def _persist_plan_map(self, updates: dict[str, int], removals: set[str] | None = None) -> None:
        """Merge updates into CONF_FUNCTION_PLAN_PLAN_MAP, dropping any stale names in removals
        first — a single options write so a stale-prune never races the update it's paired with
        for the reload-skip flag (see R2)."""
        new_options = dict(self.config_entry.options)
        current_map = dict(new_options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {}))
        for name in removals or ():
            current_map.pop(name, None)
        current_map |= updates
        new_options[CONF_FUNCTION_PLAN_PLAN_MAP] = current_map
        self.request_options_update_without_reload(new_options)

    def _stale_plan_map_entries(self, fub_data: dict) -> dict[str, int]:
        """plan_map entries whose fub_id no longer exists (or was renamed) in the live $Fubs
        listing — leftovers from a plan deleted directly in Comexio (extension removed, or a
        forced full resync where all function plans + Web-IO were wiped and recreated under
        different names). The caller is responsible for persisting the options removal via
        _persist_plan_map.
        """
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        if not isinstance(raw_map, dict) or not fub_data or unreadable_plan_keys(fub_data):
            # No live $Fubs snapshot to compare against — an empty/unpopulated fub_data must
            # never be read as "every plan is gone", or a single fetch hiccup would wipe the
            # whole map; nor a listing with an unreadable entry, which may be a mapped plan.
            return {}
        stale = {
            name: int(fid)
            for name, fid in raw_map.items()
            if str(fid) not in fub_data or fub_data[str(fid)].get("Name") != name
        }
        for name, fub_id in stale.items():
            _LOGGER.info(
                "[%s] Pruned stale plan_map entry '%s' (fub %s) — no longer exists in Comexio",
                self.server_id,
                one_line(name),
                fub_id,
            )
        return stale

    def _check_duplicate_plan_names(self) -> None:
        """Warn (informational, no fix flow) if two or more LIVE plans share the same name.

        Comexio does not enforce unique plan names — only fub_id is a real identity — but
        this integration resolves plans by name in several places (function_plan_connect/
        sort/stop/activate/restore). A name collision means those lookups could silently
        target the wrong plan; there's nothing HA can safely auto-fix here (which of the
        duplicates should be renamed is a Comexio-side, human decision), so this is a
        plain heads-up rather than an actionable repair.
        """
        names_to_ids: dict[str, list[int]] = {}
        for fid, fub in function_plans(self.api.fub_data):
            if name := fub.get("Name"):
                names_to_ids.setdefault(name, []).append(fid)
        duplicates = {name: ids for name, ids in names_to_ids.items() if len(ids) > 1}

        issue_id = f"duplicate_plan_names_{self.server_id}"
        if not duplicates:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return

        plans_str = "; ".join(
            f"'{one_line(name)}' (fub {', '.join(str(fid) for fid in sorted(ids))})"
            for name, ids in sorted(duplicates.items())
        )
        async_create_entry_issue(
            self.hass,
            self.config_entry.entry_id,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="duplicate_plan_names",
            translation_placeholders={"plans": plans_str},
        )

    def _active_plan_selector_state(self) -> State | None:
        """State of this server's Function Plan selector entity, or None if not registered yet."""
        uid = f"comexio_{self.server_id}_logikplan_plan_selector"
        entity_id = er.async_get(self.hass).async_get_entity_id("select", DOMAIN, uid)
        return self.hass.states.get(entity_id) if entity_id else None

    def _has_active_function_plan(self) -> bool:
        """Whether a Managed Function Plan is configured and its selector isn't disabled/gone.

        Shared has_active_plan guard for async_fresh_knx_audits (bridge and loopback audit) —
        both need it for the same reason (a fresh
        re-audit against a plan nobody actually has active would be meaningless work), factored
        out so the boolean expression isn't duplicated a third time and to keep each caller's
        own cognitive complexity down (SonarQube S3776).
        """
        _lp_sel = self._active_plan_selector_state()
        return (_lp_sel is not None and _lp_sel.state not in ("unavailable", "unknown")) or (
            self.config_entry.options.get(CONF_FUNCTION_PLAN_FUB_ID) is not None
            or bool(self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP))
        )

    def _api_credentials_configured(self) -> bool:
        """Whether both optional API Basic-Auth credentials (username + password) are set.

        Several Phase 7 API-Loopback code paths need these (ensure_knx_loopback_webio aborts
        deterministically without them) — a shared check so the audit gates that decide whether
        to flag a loopback gap agree exactly with what the actual repair attempt requires,
        instead of two independently-written boolean expressions drifting apart over time.
        """
        return bool(self.api.api_user and self.api.api_pass)

    def _function_plan_check_fub_ids(self) -> set[int]:
        """Collect the fub_ids of every managed plan relevant for the wiring audit.

        Union of the plan selected in the selector entity (with the persisted option as
        startup fallback) and every cluster plan from CONF_FUNCTION_PLAN_PLAN_MAP.
        """
        fub_ids: set[int] = set()
        # Resolved via get_managed_function_plan_fub_id() (parses the "(ID n)" suffix) rather
        # than matching the selector state against the bare Name here: the selector label can
        # carry the "⏸ " inactive-plan prefix (see select.py's _plan_option_label), which a
        # direct Name comparison would never match — silently dropping the selected plan from
        # every audit below.
        if (active_fub_id := self.get_managed_function_plan_fub_id()) is not None:
            fub_ids.add(active_fub_id)

        plan_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        if isinstance(plan_map, dict):
            fub_ids.update(int(v) for v in plan_map.values())
        return fub_ids

    async def _load_function_plan_check_data(
        self, load_failures: list[int] | None = None, *, memo: dict[int, dict] | None = None
    ) -> dict[int, dict]:
        """Load wiring data of all managed function plans for batch marker checks.

        Prefers the bulk snapshot from the backup cycle; plans missing there are fetched
        directly. Returns {fub_id: {"elements": ..., "connections": ...}}; failed plans
        are skipped, and their fub_ids appended to load_failures when the caller passes one.
        So are plans without a readable plan list entry while the list has unreadable entries:
        whether such a plan is managed is unknown (its name is), so a cleanup filtering by
        _is_managed_function_plan would skip it in silence (see plan_load_failures).

        A _SEEDED_EMPTY_PLAN_MARKER entry (a plan _create_managed_plan created and verified
        empty earlier in this same run, not yet refreshed by a real bulk load) counts as a
        cache miss here too — this method feeds marker-cleanup/unwire lookups that need to see
        whatever was actually wired into the plan afterward, not the seed's now-possibly-stale
        empty snapshot.

        Several cache misses (every managed plan at startup, before the first backup cycle) are
        fetched in one bulk request; a plan the bulk answer lacks (or holds empty) is fetched on its own.
        memo (only the read-only ignored-source audit passes one, _audit_plan_memo) serves a miss an
        earlier call loaded and keeps what this one loads; a failed plan is tried again.
        """
        cached = {fub_id: self.function_plan_plans.get(fub_id) for fub_id in self._function_plan_check_fub_ids()}
        misses = [fub_id for fub_id, data in cached.items() if data is None or data.get(_SEEDED_EMPTY_PLAN_MARKER)]
        fetched = await self._fetch_check_plans(misses, load_failures, memo)
        plans = {fub_id: plan_data for fub_id, plan_data in {**cached, **fetched}.items() if plan_data}
        if load_failures is not None:
            load_failures.extend(self._plans_without_readable_entry(plans))
        if not plans:
            _LOGGER.debug("[%s] No function plans available for link check", self.server_id)
        return plans

    async def _fetch_check_plans(
        self, fub_ids: list[int], load_failures: list[int] | None, memo: dict[int, dict] | None
    ) -> dict[int, dict | None]:
        """Live wiring data of fub_ids for a link check, None for a plan that failed (appended to load_failures).

        Plans already in memo are reused; memo then also keeps every plan this call loaded.
        """
        fetched: dict[int, dict | None] = {}
        if memo is not None:
            fetched = {fub_id: memo[fub_id] for fub_id in fub_ids if fub_id in memo}
        to_load = [fub_id for fub_id in fub_ids if fub_id not in fetched]
        bulk = await self._bulk_load_check_plans(to_load)
        for fub_id in to_load:
            plan_data = bulk.get(fub_id) or await self._load_check_plan(fub_id)
            if not plan_data and load_failures is not None:
                load_failures.append(fub_id)
            fetched[fub_id] = plan_data
        if memo is not None:
            memo.update({fub_id: plan_data for fub_id, plan_data in fetched.items() if plan_data})
        return fetched

    async def _load_check_plan(self, fub_id: int) -> dict | None:
        """One plan's live wiring data for a link check, None on a failure (logged).

        strict: a payload without real elements and connections collections is a failure too, not
        a plan without wiring that would let the audit read the plan as clean.
        """
        try:
            return await self.api.function_plan_load_elements(fub_id, strict=True)
        except Exception:
            _LOGGER.exception("[%s] Error loading function plan %s for link check", self.server_id, fub_id)
            return None

    async def _bulk_load_check_plans(self, fub_ids: list[int]) -> dict[int, dict]:
        """All plans in one request once fub_ids reach FUNCTION_PLAN_CHECK_BULK_LOAD_MIN_MISSES, else {}.

        {} on a failure as well (function_plan_load_all_plans logs a ComexioError): the caller then
        loads every plan on its own, as it does for a plan the bulk answer lacks. strict drops an
        entry without real elements and connections collections (an empty plan stays), so such a
        plan is loaded on its own (strict too, see _load_check_plan) instead of counting as a plan
        without wiring.
        """
        if len(fub_ids) < FUNCTION_PLAN_CHECK_BULK_LOAD_MIN_MISSES:
            return {}
        try:
            return await self.api.function_plan_load_all_plans(strict=True)
        except Exception:
            _LOGGER.exception("[%s] Error bulk-loading the function plans for link check", self.server_id)
            return {}

    def _plans_without_readable_entry(self, fub_ids: Iterable[int]) -> list[int]:
        """The fub_ids without a readable plan list entry, [] while the list has no unreadable entries."""
        if not unreadable_plan_keys(self.api.fub_data):
            return []
        return [fub_id for fub_id in fub_ids if not function_plan_info(self.api.fub_data, fub_id)]

    async def _load_managed_plan_check_data(
        self,
        load_failures: list[int] | None = None,
        *,
        include_unknown: bool = False,
        memo: dict[int, dict] | None = None,
    ) -> dict[int, dict]:
        """_load_function_plan_check_data (memo passed on) without the plans outside HA's naming and the trigger plan.

        include_unknown keeps the cluster plans HA mapped whose plan list entry is unreadable
        (managed by name is unknown then, see _plans_without_readable_entry): the read-only audit
        counts their wiring, so a leftover there stays a finding instead of reading as clean; the
        cleanup leaves them out and reports them as skipped (plan_load_failures). A selector-only
        plan may be the user's own and the trigger plan is the trigger audit's, so neither is kept.

        The ignored-source audit and its cleanup share this set, so the audit never flags
        wiring in a plan the cleanup may not touch (see _is_managed_function_plan) — except the
        unknown-entry plans above, which the cleanup reports as skipped. The trigger
        plan is left to the trigger-pair audit: an ignored [TRIG] source no longer counts as a
        trigger source (_trigger_ids_by_ref), so its Source+Flanke pair is reported as orphaned
        and removed as a whole — the generic cleanup would only see the source wired to its
        Flanke, keep it, and flag it again on every audit.
        """
        plans = await self._load_function_plan_check_data(load_failures, memo=memo)
        unknown = set(self._plans_without_readable_entry(plans)) if include_unknown else set()
        unknown &= self._mapped_cluster_plan_ids()
        return {
            fub_id: plan_data
            for fub_id, plan_data in plans.items()
            if fub_id in unknown or (self._is_managed_function_plan(fub_id) and not self._is_live_trigger_plan(fub_id))
        }

    def _mapped_cluster_plan_ids(self) -> set[int]:
        """fub_ids of the plans HA created (CONF_FUNCTION_PLAN_PLAN_MAP), the trigger plan left out."""
        plan_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        if not isinstance(plan_map, dict):
            return set()
        return {int(fub_id) for name, fub_id in plan_map.items() if name != FUNCTION_PLAN_TRIGGER_PLAN_NAME}

    def _is_live_trigger_plan(self, fub_id: int) -> bool:
        """is_trigger_plan, confirmed by the live plan name (same freshness guard as _audit_trigger_pairs).

        A stale mapping whose fub_id Comexio reused for another plan must not hide that plan from
        the ignored-source scan — the trigger audit skips it too, so nothing would flag its wiring.
        """
        return self.is_trigger_plan(fub_id) and self.api.function_plan_name(fub_id) == FUNCTION_PLAN_TRIGGER_PLAN_NAME

    async def resolve_source_cleanup_plans(
        self,
        source_ids: list[int],
        ref_type: int = 2,
        load_failures: list[int] | None = None,
    ) -> dict[int, list[int]]:
        """Group markers/KNX objects by every managed plan holding them, for per-plan cleanup.

        Every managed plan is searched and every match counts, wired or not: the plan
        selector only picks the plan shown in HA, while a marker lives in its range-cluster
        plan (and a stray duplicate can sit in a second one). Plans outside HA's naming are
        never touched (see _is_managed_function_plan). ref_type selects the source
        category's plan-element type (marker=2, KNX=11 — blind guess).
        """
        plans = await self._load_managed_plan_check_data(load_failures)
        plan_to_ids: dict[int, list[int]] = {}
        for fub_id, plan_data in plans.items():
            elements = plan_data.get("elements", {})
            if found := [sid for sid in source_ids if self.api._find_source_element_id(elements, sid, ref_type)]:
                plan_to_ids[fub_id] = found
        return plan_to_ids

    async def _resolve_unwire_plan_targets(
        self, webio_ids: list[int], preferred_fub_id: int | None, load_failures: list[int]
    ) -> tuple[dict[int, dict], dict[int, list[int]]]:
        """Resolve which plan(s) each webio_id needs to be unwired from.

        Scoped to preferred_fub_id when given; otherwise scans every managed plan for a
        wiring match. Plans that could not be loaded go to load_failures — their wiring was
        not checked. See unwire_webio_commands for the overall contract.
        """
        if preferred_fub_id is not None:
            plan_data = await self.api.function_plan_load_elements(preferred_fub_id)
            if not plan_data:
                load_failures.append(preferred_fub_id)
                return {}, {}
            return {preferred_fub_id: plan_data}, {preferred_fub_id: list(webio_ids)}

        plans = await self._load_function_plan_check_data(load_failures)
        plan_to_ids: dict[int, list[int]] = {}
        for webio_id in webio_ids:
            for fub_id, plan_data in plans.items():
                if not self._is_managed_function_plan(fub_id):
                    continue
                if self._unwire_element_ids(webio_id, plan_data):
                    # No break: a stray duplicate element (e.g. left behind by a delete+
                    # recreate cycle, see _wired_source_webio_pairs) can reuse the same
                    # webIoId in more than one managed plan. Collecting into every matching
                    # plan instead of just the first keeps the promise made by
                    # unwire_webio_commands' docstring ("across managed plans") — cmd_ids/
                    # touched_fub_ids are deduplicated by the caller either way.
                    plan_to_ids.setdefault(fub_id, []).append(webio_id)
        return plans, plan_to_ids

    async def _unwire_plan(
        self, fub_id: int, ids: list[int], plan_data: dict, webio_id_to_cmd_id: dict[str, Any]
    ) -> dict[str, Any]:
        """Unwire the given webio_ids from ONE plan and resolve their real cmdIds.

        Returns {"deleted_elem_count", "cmd_ids", "stopped_plan" (name, fub_id)|None,
        "stop_failure" (name, fub_id)|None, "failures" [(name, detail), ...], "touched" bool,
        "was_running" bool — False for a plan that was not running and stays stopped}
        for this single plan — aggregated by the caller across every plan (see
        unwire_webio_commands).
        """
        elem_ids: list[int] = []
        found_webio_ids: list[int] = []
        for webio_id in ids:
            if plan_elem_ids := self._unwire_element_ids(webio_id, plan_data):
                elem_ids.extend(plan_elem_ids)
                found_webio_ids.append(webio_id)
        return await self.delete_plan_elements_for_commands(fub_id, elem_ids, found_webio_ids, webio_id_to_cmd_id)

    def _unwire_element_ids(self, webio_id: int, plan_data: dict) -> list[int]:
        """The plan elements unwiring webio_id removes: each of its WebIO elements and the source wired to it.

        A WebIO element nothing is wired to goes too: the dangling-element cleanup removes source
        elements only, so it would outlive the command. Empty if the plan holds no element of webio_id.
        """
        # An element with a null or malformed reference is no match. Stricter than plan_webio_ids on purpose:
        # an element only that one reads as WebIO stays, and so does its command.
        elements = plan_data.get("elements", {})
        found = ComexioAPI._find_source_element_ids(elements, webio_id, FUNCTION_PLAN_REF_TYPE_WEBIO)
        elem_ids = [
            elem_id for found_id in found for elem_id in self._webio_element_unwiring(found_id, webio_id, plan_data)
        ]
        return list(dict.fromkeys(elem_ids))

    def _webio_element_unwiring(self, elem_id: str, webio_id: int, plan_data: dict) -> list[int]:
        """The elements unwiring one WebIO element of webio_id removes: none, the element, or it and its source.

        The element stays when no delete request can carry its id, when it feeds anything, when more than one
        wire feeds it or when a connection cannot be read: that is plan logic beyond the integration's one wire
        (see ComexioAPI._wired_elsewhere), and the plan check after the unwiring keeps the command for it. The
        source goes only when it feeds nothing else (_source_shared).
        """
        if not ComexioAPI._deletable_element_id(elem_id):
            return []
        sources: list[str] = []
        feeds = unreadable = False
        for conn_data in plan_data.get("connections", {}).values():
            ends = ComexioAPI._connection_ends(conn_data)
            if ends is None:
                unreadable = True
            elif ends[0] == elem_id:
                feeds = True
            elif elem_id in ends[1]:
                sources.append(ends[0])
        if unreadable:
            _LOGGER.warning(
                "[%s] Unwiring webIoId %s: a plan connection cannot be read, element %s stays",
                self.server_id,
                webio_id,
                elem_id,
            )
            return []
        if feeds or len(sources) > 1:
            _LOGGER.info(
                "[%s] Unwiring webIoId %s: element %s takes part in more plan logic, it stays",
                self.server_id,
                webio_id,
                elem_id,
            )
            return []
        if not sources:
            return [int(elem_id)]
        if _source_shared(sources[0], webio_id, plan_data):
            # Deleting the source would cut the other wire (e.g. to the duplicate's retained namesake).
            _LOGGER.info(
                "[%s] Unwiring webIoId %s: source element %s feeds more than it, it stays",
                self.server_id,
                webio_id,
                sources[0],
            )
            return [int(elem_id)]
        return [int(elem_id), int(sources[0])]

    def webio_id_to_cmd_id(self) -> dict[str, Any]:
        """webIoId (as str) -> real Web-IO command id, from the last poll's commands (duplicates included)."""
        return {
            str(cmd["webIoId"]): cmd.get("cmdId")
            for _name, cmd in _stored_commands(self.data or {})
            if cmd.get("webIoId") is not None
        }

    async def delete_plan_elements_for_commands(
        self,
        fub_id: int,
        elem_ids: list[int],
        webio_ids: list[int],
        webio_id_to_cmd_id: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Delete elem_ids from ONE plan, then resolve the real cmdIds of the webio_ids it unwired.

        Returns {"deleted_elem_count", "cmd_ids", "stopped_plan" (name, fub_id)|None,
        "stop_failure" (name, fub_id)|None, "failures" [(name, detail), ...], "touched" bool,
        "was_running" bool — False for a plan that was not running and stays stopped}.
        webio_id_to_cmd_id defaults to webio_id_to_cmd_id() of the last poll.
        """
        if not elem_ids:
            return {
                "deleted_elem_count": 0,
                "cmd_ids": [],
                "stopped_plan": None,
                "stop_failure": None,
                "failures": [],
                "touched": False,
                "was_running": True,
            }
        if webio_id_to_cmd_id is None:
            webio_id_to_cmd_id = self.webio_id_to_cmd_id()

        elem_ids = list(dict.fromkeys(elem_ids))
        result = await self.api._delete_plan_elements_and_restart(
            fub_id, elem_ids, webio_ids, self.api.function_plan_name(fub_id)
        )
        stopped_plan, stop_failure, failure = plan_cleanup_outcome(result, fub_id)
        failures = [failure] if failure else []

        # webio_cmd_ids echoes back only the ids actually unwired (empty on failure) —
        # resolving cmdIds only for those avoids deleting a command whose plan element
        # deletion never actually succeeded.
        cmd_ids: list[int] = []
        for webio_id in result.get("webio_cmd_ids", []):
            cmd_id = webio_id_to_cmd_id.get(str(webio_id))
            if cmd_id is not None:
                cmd_ids.append(cmd_id)
                continue
            _LOGGER.warning(
                "[%s] plan cleanup: no cmdId found for webIoId=%s, skipping command deletion",
                self.server_id,
                webio_id,
            )
            # Unwired from the plan, but the command itself stays in Comexio — a failed step.
            failures.append((result.get("plan_name", "?"), f"{PLAN_CMD_NOT_FOUND} (webIoId {webio_id})"))
        return {
            "deleted_elem_count": result.get("deleted_elem_count", 0),
            "cmd_ids": cmd_ids,
            "stopped_plan": stopped_plan,
            "stop_failure": stop_failure,
            "failures": failures,
            "touched": result.get("deleted_elem_count", 0) > 0,
            "was_running": result.get("was_running") is not False,
        }

    async def deletable_source_command_ids(
        self, category: SourceCategory, source_ids: list[int], unwired_cmd_ids: Iterable[Any]
    ) -> SourceCommandCheck:
        """The sources' Web-IO commands no plan holds a WebIO element of, and why the others stay.

        Two kinds of command are checked: those the plan cleanup unwired (unwired_cmd_ids) — it searches
        the managed plans only, so a user's own plan or a managed plan it could not load may still hold
        an element of one — and those of an ignored source whose WebIO element sits in no plan (never
        wired, or removed by hand), which would otherwise stay behind as orphans. Every plan counts — a
        user's own plan may use the command too, and the trigger plan's pairs belong to the trigger
        audit. One plan that could not be checked keeps every command (its element may sit there) and
        is returned as a failure (name, detail).
        """
        candidates, unchecked = self._source_commands(category, source_ids, set(unwired_cmd_ids))
        if not candidates:
            return SourceCommandCheck([], [], unchecked, [])
        placed, failures = await self._placed_webio_ids()
        if failures:
            _LOGGER.warning(
                "[%s] cleanup %s: %d plan(s) could not be checked — %d Web-IO command(s) kept",
                self.server_id,
                category.label,
                len(failures),
                len(candidates),
            )
            return SourceCommandCheck([], failures, unchecked, [])
        in_use = [name for name, _cmd_id, webio_id in candidates if webio_id in placed]
        if in_use:
            _LOGGER.info(
                "[%s] cleanup %s: a function plan still holds the WebIO element of Web-IO command(s) %s — kept",
                self.server_id,
                category.label,
                [one_line(name) for name in in_use],
            )
        deletable = [cmd_id for _name, cmd_id, webio_id in candidates if webio_id not in placed]
        return SourceCommandCheck(deletable, [], unchecked, in_use)

    async def webio_ids_in_plans(self, webio_ids: Iterable[int]) -> tuple[set[int], list[tuple[str, str]]]:
        """(the webio_ids a plan still holds a WebIO element of, plans not checked).

        The delta sync unwires its orphans from the managed plans only, so a user's own plan may still
        use one, and so may a managed plan the unwiring failed in; deleting its command would leave that
        plan an element of a deleted command. One plan that could not be checked keeps every command
        (its element may sit there), as in deletable_source_command_ids.
        """
        wanted = set(webio_ids)
        placed, failures = await self._placed_webio_ids()
        return (wanted, failures) if failures else (wanted & placed, [])

    async def _placed_webio_ids(self) -> tuple[set[int], list[tuple[str, str]]]:
        """(webIoIds with an element in any plan, (name, detail) of each plan that could not be checked).

        The plan list ($Fubs) is read fresh first: the one the last poll read lacks a plan the user
        created in Comexio since, which may hold the command. If it cannot be read, nothing counts as
        checked. All plans are read fresh in one bulk request — the plan cleanup has just changed some,
        and a user may have placed the command since the backup cycle's snapshot; a listed plan the bulk
        answer lacks is loaded on its own. An unreadable plan list entry may be a plan holding the
        command: it counts as a plan that could not be checked. A managed plan the list lacks (a plan
        map entry no sync has pruned yet) is gone and not loaded.
        """
        if not await self._refresh_plan_list():
            return set(), [(PLAN_LIST_NAME, PLAN_LIST_NOT_READ)]
        fresh = await self.api.function_plan_load_all_plans(strict=True)
        placed: set[int] = set()
        failures = [(key, PLAN_ENTRY_UNREADABLE) for key in unreadable_plan_keys(self.api.fub_data)]
        for fub_id in sorted(function_plan_ids(self.api.fub_data)):
            plan_data = fresh.get(fub_id) or await self.api.function_plan_load_elements(fub_id, strict=True)
            if not plan_data:
                failures.append((self.api.function_plan_name(fub_id), PLAN_LOAD_FAILED))
                continue
            webio_ids, unreadable = ComexioAPI.plan_webio_ids(plan_data)
            if unreadable:
                failures.append((self.api.function_plan_name(fub_id), PLAN_WEBIO_ID_UNREADABLE))
            placed |= webio_ids
        return placed, failures

    async def _refresh_plan_list(self) -> bool:
        """Read Comexio's plan list ($Fubs) into the cache api.fub_data; False if it could not be read."""
        try:
            raw_config = await self.api.get_raw_config()
        except UNREACHABLE_ERRORS as err:
            _LOGGER.warning("[%s] Plan list not read for the Web-IO command cleanup: %r", self.server_id, err)
            return False
        # aiocomexio decodes each page variable on its own: a page whose $Fubs did not decode keeps the stale list.
        if not isinstance(fubs := raw_config.get("Fubs"), dict):
            _LOGGER.warning("[%s] Plan list not read for the Web-IO command cleanup: no $Fubs", self.server_id)
            return False
        # Takes the fresh plan list into the cache, or keeps a newer one a later fetch cached meanwhile.
        self.api._replace_fub_data(fubs)
        return True

    def _source_commands(
        self, category: SourceCategory, source_ids: list[int], unwired_cmd_ids: AbstractSet[Any]
    ) -> tuple[list[tuple[str, Any, int]], list[str]]:
        """((name, cmdId, webIoId) of the Web-IO commands serving the given sources, names of those not checkable).

        A command matches by the name HA gives the source ("HA <name>") or, after a rename, by the audit
        key its name carries (_fallback_audit_key) — the grouping that lists it as an orphan in the audit.
        A name another source of the category carries as well is never matched: it may be that one's.
        unwired_cmd_ids always match: the plan cleanup found them wired to these sources. Not checkable:
        a command without a readable cmdId or webIoId, and an unwired one the last poll does not list ("cmdId <id>").
        """
        data = self.data or {}
        wanted = set(source_ids)
        names: set[str] = set()
        taken: set[str] = set()
        for item in data.get(category.data_key, []):
            (names if int(item["id"]) in wanted else taken).add(f"HA {item['name']}")
        keys = {source_audit_key(category, source_id) for source_id in wanted}
        found: list[tuple[str, Any, int]] = []
        unreadable: list[str] = []
        listed: set[Any] = set()
        for name, info in _stored_commands(data):
            cmd_id = info.get("cmdId")
            listed.add(cmd_id)
            if cmd_id not in unwired_cmd_ids and not _serves_sources(name, info, category, (names, taken, keys)):
                continue
            if (webio_id := self._deletable_command_webio_id(category, name, info)) is None:
                unreadable.append(name)
            else:
                found.append((name, cmd_id, webio_id))
        if missing := sorted((cmd_id for cmd_id in unwired_cmd_ids if cmd_id not in listed), key=str):
            _LOGGER.warning(
                "[%s] cleanup %s: unwired Web-IO command(s) %s missing from the last poll — left in place",
                self.server_id,
                category.label,
                missing,
            )
            unreadable.extend(f"cmdId {cmd_id}" for cmd_id in missing)
        return found, unreadable

    def _deletable_command_webio_id(self, category: SourceCategory, name: str, info: dict[str, Any]) -> int | None:
        """The webIoId of a matched command, None (logged) when its cmdId or webIoId is unreadable."""
        if info.get("cmdId") is None:
            missing = "cmdId"
        elif (webio_id := ComexioAPI._reference_id({"ref_id": info.get("webIoId")})) is not None:
            return webio_id
        else:
            missing = "webIoId"
        _LOGGER.warning(
            "[%s] cleanup %s: Web-IO command '%s' has no readable %s — left in place",
            self.server_id,
            category.label,
            one_line(name),
            missing,
        )
        return None

    async def unwire_webio_commands(self, webio_ids: list[int], preferred_fub_id: int | None = None) -> dict[str, Any]:
        """Remove Function-Plan wiring for the given webIoIds and resolve their real cmdIds.

        For each webio_id: locates its WebIO element + connected source element (marker or
        IO) across managed plans (or just preferred_fub_id if given), deletes both — a WebIO
        element nothing is wired to on its own — and restarts the plan if it was running. The real
        Web-IO command id is resolved from self.data["webio_commands"] (webIoId -> cmdId) — never
        guessed from a plan element's ref_id, which IS the webIoId, not the WebCommandId (see
        project-logikplan-api memory).

        Returns {"deleted_elem_count": int, "cmd_ids": list[int], "stopped_plans": [...],
        "stop_failures": [...], "failures": [(name, detail), ...], "touched_fub_ids": list[int],
        "inactive_fub_ids": list[int]}.
        failures lists plans that could not be loaded (wiring not checked) or whose element
        deletion failed — both leave Function-Plan debris behind — and unwired commands whose
        cmdId could not be resolved, which stay in Comexio. cmd_ids only includes commands
        actually found in a plan and successfully unwired; the caller is responsible for deleting
        each via api.delete_single_command afterwards. touched_fub_ids lists plans that had at
        least one element successfully removed — useful for a caller that wants to re-sort the
        plan afterwards (deletion opens a gap in the grid that a sort would close);
        inactive_fub_ids the subset that was not running, cleaned up and left stopped, which
        such a re-sort must not start.
        """
        webio_id_to_cmd_id = self.webio_id_to_cmd_id()
        load_failures: list[int] = []
        plans, plan_to_ids = await self._resolve_unwire_plan_targets(webio_ids, preferred_fub_id, load_failures)

        deleted_elem_count = 0
        cmd_ids: list[int] = []
        stopped_plans: list[tuple[str, int]] = []
        stop_failures: list[tuple[str, int]] = []
        failures = self.plan_load_failures(load_failures)
        touched_fub_ids: list[int] = []
        inactive_fub_ids: list[int] = []

        for fub_id, ids in plan_to_ids.items():
            # plan_to_ids only ever holds fub_ids resolved from `plans`, so this is always set.
            plan_data = plans[fub_id]
            plan_result = await self._unwire_plan(fub_id, ids, plan_data, webio_id_to_cmd_id)
            deleted_elem_count += plan_result["deleted_elem_count"]
            cmd_ids.extend(plan_result["cmd_ids"])
            if plan_result["touched"]:
                touched_fub_ids.append(fub_id)
                if not plan_result["was_running"]:
                    inactive_fub_ids.append(fub_id)
            if plan_result["stop_failure"]:
                stop_failures.append(plan_result["stop_failure"])
            if plan_result["stopped_plan"]:
                stopped_plans.append(plan_result["stopped_plan"])
            failures.extend(plan_result["failures"])

        return {
            "deleted_elem_count": deleted_elem_count,
            "cmd_ids": list(dict.fromkeys(cmd_ids)),
            "stopped_plans": stopped_plans,
            "stop_failures": stop_failures,
            "failures": failures,
            "touched_fub_ids": list(dict.fromkeys(touched_fub_ids)),
            "inactive_fub_ids": list(dict.fromkeys(inactive_fub_ids)),
        }

    def plan_load_failures(self, fub_ids: list[int]) -> list[tuple[str, str]]:
        """(name, detail) for each plan a cleanup skipped (see _load_function_plan_check_data).

        PLAN_LOAD_FAILED for a managed plan that could not be loaded, PLAN_ENTRY_UNREADABLE for a
        plan without a readable plan list entry while the list has unreadable entries.
        """
        entries_unknown = bool(unreadable_plan_keys(self.api.fub_data))
        return [
            (self.api.function_plan_name(fub_id), detail)
            for fub_id in dict.fromkeys(fub_ids)
            if (detail := self._skipped_plan_detail(fub_id, entries_unknown))
        ]

    def _skipped_plan_detail(self, fub_id: int, entries_unknown: bool) -> str | None:
        """plan_load_failures' detail for fub_id, None for a plan a cleanup may skip in silence (not managed)."""
        if entries_unknown and not function_plan_info(self.api.fub_data, fub_id):
            return PLAN_ENTRY_UNREADABLE
        return PLAN_LOAD_FAILED if self._is_managed_function_plan(fub_id) else None

    def _source_function_plan_links(self, source_id: int, plans: dict[int, dict], ref_type: int = 2) -> list[int]:
        """fub_ids of the pre-loaded managed plans in which the source (marker=2/KNX=11) feeds a WebIO element."""
        return [
            fub_id
            for fub_id, plan_data in plans.items()
            if self._source_webio_wired_in_plan(source_id, plan_data, ref_type)
        ]

    @staticmethod
    def _source_webio_wired_in_plan(source_id: int, plan_data: dict, ref_type: int = 2) -> bool:
        """Whether any element of the source (marker=2/KNX=11) in this plan feeds a WebIO element.

        Exactly what the ignored-source cleanup removes. Wiring to plan logic alone is not counted:
        the cleanup keeps such an element, and counting it would flag the source on every audit.
        An unwired element is left to the dangling-element audit.
        """
        return any(
            ComexioAPI._source_element_wiring(elem_id, plan_data)[0]
            for elem_id in ComexioAPI._find_source_element_ids(plan_data.get("elements", {}), source_id, ref_type)
        )

    @staticmethod
    def _plan_wired_pairs(plan_data: dict, source_type: str = "2") -> set[tuple[str, str]]:
        """(source ref_id, webIoId) pairs joined by a direct connection within one plan."""
        elem_refs: dict[str, tuple[str, str]] = {}
        for elem_id, elem in (plan_data.get("elements") or {}).items():
            ref = elem.get("reference") or {}
            ref_type = str(ref.get("type"))
            if ref_type in (source_type, "10"):
                elem_refs[str(elem_id)] = (ref_type, str(ref.get("ref_id")))
        pairs: set[tuple[str, str]] = set()
        for conn in (plan_data.get("connections") or {}).values():
            endpoint_ids = {str((conn.get("input") or {}).get("FubElementId"))}
            outputs = conn.get("output") or []
            if isinstance(outputs, dict):
                outputs = list(outputs.values())
            endpoint_ids.update(str(o.get("FubElementId")) for o in outputs)

            endpoint_refs = [elem_refs[eid] for eid in endpoint_ids if eid in elem_refs]
            source_ids = {rid for typ, rid in endpoint_refs if typ == source_type}
            webio_ids = {rid for typ, rid in endpoint_refs if typ == "10"}
            pairs.update((s, w) for s in source_ids for w in webio_ids)
        return pairs

    @staticmethod
    def _plan_knx_bridge_pairs(plan_data: dict) -> set[tuple[str, str]]:
        """(bridge Marker ref_id, KNX ref_id) pairs actually wired Marker -> KNX in one plan.

        Write-path counterpart of _plan_wired_pairs, but direction-sensitive unlike it:
        a Marker and a KNX object can legitimately be connected in EITHER direction on a
        plan (e.g. a K -> Marker wire built for unrelated custom logic, independent of
        Entwurf A "Merker-Brücke"), and only Marker (input) -> KNX (output) counts as a
        write bridge — the reverse must not be misread as one just because both element
        types touch the same connection.
        """
        elem_refs: dict[str, tuple[str, str]] = {}
        for elem_id, elem in (plan_data.get("elements") or {}).items():
            ref = elem.get("reference") or {}
            ref_type = str(ref.get("type"))
            if ref_type in {"2", "11"}:
                elem_refs[str(elem_id)] = (ref_type, str(ref.get("ref_id")))
        pairs: set[tuple[str, str]] = set()
        for conn in (plan_data.get("connections") or {}).values():
            input_id = str((conn.get("input") or {}).get("FubElementId"))
            input_ref = elem_refs.get(input_id)
            if input_ref is None or input_ref[0] != "2":
                continue
            outputs = conn.get("output") or []
            if isinstance(outputs, dict):
                outputs = list(outputs.values())
            output_ids = {str(o.get("FubElementId")) for o in outputs}
            knx_ids = {elem_refs[oid][1] for oid in output_ids if elem_refs.get(oid, ("", ""))[0] == "11"}
            pairs.update((input_ref[1], k) for k in knx_ids)
        return pairs

    def _audit_knx_bridge_items(
        self,
        has_active_plan: bool,
        knx_objects: list[dict[str, Any]],
        ha_map: dict[str, Any],
        wired_knx_webio_pairs: set[tuple[str, str]] | None,
        mismatches: set[str],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """KNX write path (Entwurf A "Merker-Brücke") audit: bridge-Marker + API-Loopback fan-out.

        A KNX object is blind/read-only in Comexio unless a dedicated bridge Marker is wired
        Marker -> KNX object in its cluster plan (the K -> WebIO leg is the pre-existing,
        separately-audited read path and is intentionally NOT duplicated here). Only imported/
        non-ignored KNX objects (present in ha_map) are candidates — one without an HA entity
        has nothing to bridge.

        Phase 7 (API-Loopback fan-out): once a bridge's Marker/K-Element wiring exists
        (knx_bridge_marker_by_k_id), the K-Element's own connection must ALSO reach the
        Comexio-internal API-Loopback Web-IO (wire_knx_bridge_loopback) or the bridge Marker
        gets stuck after a Bus-Rückänderung (see project_knx_write_path_design memory,
        "Punkt 4"). Detected purely from the already-loaded wired_knx_webio_pairs —
        _plan_wired_pairs collects EVERY (source, webio) pair a connection's sinks produce, so a
        bridged K-Element with fewer than 2 such pairs is missing the loopback leg. No extra
        HTTP round trip needed, and independent of the loopback device's/webIoId's concrete
        identity (irrelevant to a plain sink count).

        Mutates `mismatches` in place and may set self._lp_missing_recheck_pending — factored
        out of _async_update_data purely to keep that method's own cognitive complexity (already
        an accepted SonarQube S3776 outlier) from growing further with each Phase 7 addition.
        """
        knx_bridge_missing_items: list[dict[str, Any]] = []
        knx_bridge_loopback_missing_items: list[dict[str, Any]] = []
        if not has_active_plan:
            return knx_bridge_missing_items, knx_bridge_loopback_missing_items
        knx_bridge_marker_by_k_id = self._knx_bridge_marker_by_k_id()
        if knx_bridge_marker_by_k_id is None:
            self._lp_missing_recheck_pending = True
            return knx_bridge_missing_items, knx_bridge_loopback_missing_items
        knx_category = category_by_fub_module_type("11")
        for k in knx_objects:
            k_id = str(k["id"])
            if source_audit_key(knx_category, k["id"]) not in ha_map:
                continue
            if k.get("kind") == MarkerKind.READ_ONLY:
                # A read-only KNX object (explicit "[RO]" suffix, or auto-tagged by
                # _auto_suffix_unambiguous_knx) has no write path to bridge — without this
                # exclusion it would be flagged as "missing bridge Marker" on every poll
                # forever, since knx_bridge_marker_by_k_id legitimately never contains it. A
                # DPT-unambiguous item auto-tagged THIS same poll still briefly races past this
                # check once (renamed remotely, but this poll's already-parsed item dict is not
                # itself mutated — see _auto_suffix_unambiguous_knx's docstring); that one-poll
                # lag self-resolves on the next poll's fresh scrape, same as the accepted lag
                # documented there (Sourcery finding, review 2026-09-21).
                continue
            if k_id not in knx_bridge_marker_by_k_id:
                knx_bridge_missing_items.append(
                    {
                        "name": k["name"],
                        "ref_id": k_id,
                        "title": k["title"],
                        "type_raw": k["type_raw"],
                        "webio_class": WEBIO_CLASS_KNX,
                    }
                )
                mismatches.add(f"knx_bridge_missing_K{k_id}")

        if wired_knx_webio_pairs is None:
            self._lp_missing_recheck_pending = True
            return knx_bridge_missing_items, knx_bridge_loopback_missing_items

        knx_by_id = {str(k["id"]): k for k in knx_objects}
        knx_bridge_loopback_missing_items = self._audit_knx_bridge_loopback_items(
            knx_bridge_marker_by_k_id, knx_by_id, wired_knx_webio_pairs, mismatches
        )
        return knx_bridge_missing_items, knx_bridge_loopback_missing_items

    def _audit_knx_bridge_loopback_items(
        self,
        knx_bridge_marker_by_k_id: dict[str, str],
        knx_by_id: dict[str, dict[str, Any]],
        wired_knx_webio_pairs: set[tuple[str, str]],
        mismatches: set[str],
    ) -> list[dict[str, Any]]:
        """Phase 7 API-Loopback fan-out audit half of _audit_knx_bridge_items.

        Split out to keep _audit_knx_bridge_items' own cognitive complexity within SonarQube
        S3776's limit — see that method's docstring for the full semantics.

        Known limitation: "complete" is decided by sink COUNT (>=2) alone, not by verifying
        one sink is actually the API-Loopback device's own command — a K-element with two
        ordinary/non-loopback Web-IO connections would suppress this repair indefinitely.
        Fixing this needs a live identity lookup of which webIoId belongs to the loopback
        class' commands (it's deliberately outside WEBIO_CLASSES, so there's no cached
        per-poll mapping for it yet — see ensure_knx_loopback_webio's docstring). Tracked as
        an open Phase 7 follow-up (Sourcery finding, review 2026-09-21), not fixed here.
        """
        sink_counts: dict[str, int] = {}
        for k_ref_id, _webio_ref_id in wired_knx_webio_pairs:
            sink_counts[k_ref_id] = sink_counts.get(k_ref_id, 0) + 1
        # The repair for this gap (ensure_knx_loopback_webio) needs the OPTIONAL API username/
        # password (CONF_API_USERNAME/CONF_API_PASSWORD) — without them it aborts
        # deterministically every time. Flagging the gap anyway would raise a repair item that
        # can never be fixed until credentials are set, re-appearing on every single poll —
        # check once, not per candidate.
        has_api_credentials = self._api_credentials_configured()
        unfixable_without_credentials: list[str] = []
        knx_bridge_loopback_missing_items: list[dict[str, Any]] = []
        for k_id, marker_id in knx_bridge_marker_by_k_id.items():
            # Not in sink_counts at all -> the read-path wire itself is missing, a different,
            # already-audited gap (knx_bridge_missing/function_plan_missing) — nothing to fan
            # the loopback onto yet.
            if k_id not in sink_counts or sink_counts[k_id] >= 2:
                continue
            if not has_api_credentials:
                unfixable_without_credentials.append(k_id)
                continue
            k = knx_by_id.get(k_id)
            knx_bridge_loopback_missing_items.append(self._knx_bridge_loopback_missing_item(k, k_id, marker_id))
            mismatches.add(f"knx_bridge_loopback_missing_K{k_id}")
        if unfixable_without_credentials:
            # One aggregated WARNING per poll rather than one INFO per candidate (a large KNX
            # install would otherwise flood the log every ~15 min) — WARNING, not INFO, because
            # this hides a real gap from the repair UI entirely (see _api_credentials_configured's
            # docstring) and the only remaining visibility into it is this log line.
            _LOGGER.warning(
                "[%s] %d KNX bridge(s) are missing their API-Loopback fan-out (K%s), but no API "
                "credentials are configured (set them via the integration's Reconfigure dialog) "
                "— not flagging as a repair item until they are set, since the repair would fail "
                "deterministically without them",
                self.server_id,
                len(unfixable_without_credentials),
                ", K".join(sorted(unfixable_without_credentials)),
            )
        return knx_bridge_loopback_missing_items

    @staticmethod
    def _knx_bridge_loopback_missing_item(k: dict[str, Any] | None, k_id: str, marker_id: str) -> dict[str, Any]:
        """Build one knx_bridge_loopback_missing audit item.

        Shared by the live-poll computation in _async_update_data and the fresh mid-sync
        re-audit (async_fresh_knx_audits) — byte-identical dict shape in both,
        factored out to avoid the two drifting apart and to keep each caller's own cognitive
        complexity down (SonarQube S3776; the two ternaries below cost +2 each inside a
        for-loop). k is None when the K-Element vanished from the live config between the
        wired-pairs check and this lookup — both callers fall back to a synthetic name/
        binary-guess in that case rather than crash.
        """
        return {
            "name": k["name"] if k else f"K{k_id}",
            "ref_id": k_id,
            "marker_id": marker_id,
            "binary": k["type"] == "digital" if k else True,
            "webio_class": WEBIO_CLASS_KNX,
        }

    def _knx_dpt_suffix_ignored_ids(self) -> AbstractSet[int]:
        """Ids the user chose "leave as writable switch" for in the knx_dpt_ambiguous repair
        flow (CONF_KNX_DPT_SUFFIX_IGNORED) — shared by both the auto-tag and the audit below
        so a manual opt-out (added by hand to the option, e.g. for an unambiguous DPT the
        installer actually wired as a real switch) is honored by both.
        """
        knx_prefix = SOURCE_CATEGORIES[WebioClass.KNX].audit_key_prefix
        raw = self.config_entry.options.get(CONF_KNX_DPT_SUFFIX_IGNORED, "").strip()
        return parse_ignored_ids(raw, knx_prefix + knx_prefix.lower())

    async def _auto_suffix_unambiguous_knx(self, knx_items: list[dict[str, Any]]) -> None:
        """Auto-append "[RO]" to a digital KNX object whose DPT is semantically unambiguous
        (KNX_DPT_DIGITAL_DEVICE_CLASS's 3 entries: Alarm/Anwesenheit/Tür-Fenster) but whose
        title carries no classification suffix yet.

        A real ETS-imported KNX object never carries Comexio's own [RO]/[TRIG] convention —
        without this it would default to ComexioKnxSwitch (writable) even though these 3
        DPTs are near-universally read-only sensor telegrams in practice (user decision
        2026-09-20, see project_knx_write_path_design memory). Self-limiting on success: once
        renamed, the next poll sees the "[RO]" suffix and MarkerKind.READ_ONLY, so this never
        re-fires for the same item — unlike every other live-mutating action in this
        integration, that makes it safe to run unconditionally on every poll instead of gating
        it behind the Sync button or a Repair issue. Ignored KNX objects (ignored_knx_ids) and
        objects the user manually added to CONF_KNX_DPT_SUFFIX_IGNORED are skipped. A rename
        failure is retried on the next few polls (KNX_DPT_AUTOTAG_MAX_RETRIES) rather than
        given up on immediately — a one-off transient error (e.g. a momentary HTTP hiccup)
        would otherwise be treated the same as a genuinely persistent one (stale admin
        session, name collision); only past that many consecutive failures is the id skipped
        for the rest of this coordinator's lifetime.
        """
        ignored = self.ignored_knx_ids
        ignored_suffix = self._knx_dpt_suffix_ignored_ids()
        renamed_count = 0
        newly_failed: list[str] = []
        for item in knx_items:
            k_id = int(item["id"])
            if (
                item["type"] != "digital"
                or item.get("dpt_device_class") is None
                or item.get("kind") != MarkerKind.NORMAL
                or k_id in ignored
                or k_id in ignored_suffix
                or self._knx_dpt_autotag_fail_counts.get(k_id, 0) >= KNX_DPT_AUTOTAG_MAX_RETRIES
            ):
                continue
            if await self.api.rename_knx_object(item["id"], f"{item['title']} {MARKER_READ_ONLY_SUFFIX}"):
                renamed_count += 1
                self._knx_dpt_autotag_fail_counts.pop(k_id, None)
                continue
            fail_count = self._knx_dpt_autotag_fail_counts.get(k_id, 0) + 1
            self._knx_dpt_autotag_fail_counts[k_id] = fail_count
            if fail_count >= KNX_DPT_AUTOTAG_MAX_RETRIES:
                newly_failed.append(one_line(item["name"]))
        if newly_failed:
            _LOGGER.warning(
                "[%s] Giving up auto-tagging %d KNX object(s) as read-only after %d failed "
                "attempts each (%s) — will not retry until the integration is reloaded; check "
                "the preceding error log for the cause",
                self.server_id,
                len(newly_failed),
                KNX_DPT_AUTOTAG_MAX_RETRIES,
                ", ".join(newly_failed),
            )
        if renamed_count:
            self._schedule_knx_dpt_reload(renamed_count)

    async def async_reload_entry(self, reason: str) -> bool:
        """Reload this config entry — unless a sync is running, whose closing reload covers it.

        A reload tears the coordinator down and detaches the API session (api.close()), so one
        landing mid-sync kills every Comexio request the sync still has to make ("Session is
        closed", seen in the field 2026-09-27 while a Full Sync wired the KNX bridges). Every
        sync ends with its own reload (button.py _finalize_sync, in a finally), which picks up
        whatever this reload was for — options written meanwhile included — so it is skipped
        here instead of queued. Outside a sync the reload runs under _sync_lock, so it cannot
        cut into a Web-IO range check, and a sync pressed meanwhile is rejected as concurrent
        instead of running against the coordinator being torn down. It also waits for a running
        function plan restore (restores_held_off) — so a caller holding _restore_lock must not
        await this, but schedule it (see the restore's own reload in services/backup.py) — and for
        running plan edits (async_wait_for_plan_edits), so a plan edit must not await it either.

        Checks the entry's *current* coordinator, not necessarily self: a caller that outlived
        an earlier reload (the uninstall cleanup task, the KNX auto-tag timer) still holds the
        torn-down instance, whose in_sync/_sync_lock say nothing about a sync on the new one.

        Returns False when Home Assistant reports the reload as failed or the entry is not loaded
        at all (an earlier reload failed); a reload skipped because another one covers it counts
        as done. Only the restore's reload reports a False result (services/backup.py).
        """
        current = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        target = current if current is not None else self
        if target.in_sync:
            _LOGGER.info(
                "[%s] Reload requested (%s) while a sync is running — skipped, the sync reloads the "
                "integration when it finishes",
                self.server_id,
                reason,
            )
            return True
        if target.os_update_hint.installing:
            _LOGGER.info(
                "[%s] Reload requested (%s) waits until the Comexio OS update is no longer followed",
                self.server_id,
                reason,
            )
        async with target._sync_lock, target.restores_held_off():
            await target.async_wait_for_plan_edits()
            # Re-checked under the locks: a sync or cleanup that held them may have reloaded meanwhile
            # (a failed sync clears in_sync before its closing reload) — that reload covered this one,
            # and a second one would cut into whatever runs on the new coordinator by now.
            if (live := self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)) is not target:
                if live is None:
                    _LOGGER.warning(
                        "[%s] Reload requested (%s) skipped — the integration is not loaded", self.server_id, reason
                    )
                    return False
                _LOGGER.info(
                    "[%s] Reload requested (%s) skipped — the integration was reloaded meanwhile",
                    self.server_id,
                    reason,
                )
                return True
            mark_full_setup(self.hass, self.config_entry.entry_id)
            return await self.hass.config_entries.async_reload(self.config_entry.entry_id)

    def _schedule_knx_dpt_reload(self, renamed_count: int) -> None:
        """Reload the integration shortly after _auto_suffix_unambiguous_knx renamed at least
        one KNX object, so the entity platforms rebuild with its new MarkerKind (switch ->
        sensor/binary_sensor) — entities are only created once, in each platform's
        async_setup_entry, so a coordinator refresh alone would leave the stale writable
        entity in place until the next full HA restart.

        Deliberately scheduled with a short delay via async_call_later rather than reloading
        synchronously from inside the poll that just wrote the rename: config_entries.
        async_reload() tears the coordinator down (async_shutdown, api.close()), which would
        race the still-running _async_update_data call this was triggered from if it fired
        immediately. Debounced to one pending timer (_knx_dpt_reload_cancel) no matter how
        many objects get renamed in this poll or across consecutive polls before it fires.
        """
        if self._knx_dpt_reload_cancel is not None:
            return
        _LOGGER.info(
            "[%s] Auto-tagged %d KNX object(s) as read-only; scheduling integration reload...",
            self.server_id,
            renamed_count,
        )
        self._knx_dpt_reload_cancel = async_call_later(self.hass, 5, self._async_fire_knx_dpt_reload)

    async def _async_fire_knx_dpt_reload(self, _now: Any) -> None:
        """async_call_later callback for _schedule_knx_dpt_reload.

        Fires from an unsupervised background timer, not a user-initiated action with its own
        status sensor to fall back on — so a failed reload is logged with full context here
        rather than left to bubble up into whatever generic handler async_call_later's executor
        uses. The renamed KNX object(s) stay on their stale entity platform until the next
        reload/restart in that case; nothing else in this coordinator retries it.
        """
        self._knx_dpt_reload_cancel = None
        try:
            await self.async_reload_entry("KNX auto-tagging")
        except Exception:
            _LOGGER.exception(
                "[%s] Reload after auto-tagging KNX object(s) as read-only failed — affected "
                "entities stay on their previous platform until the next reload or restart",
                self.server_id,
            )

    def _audit_knx_dpt_ambiguous(self, knx_items: list[dict[str, Any]]) -> None:
        """Repair-issue audit for digital KNX objects whose DPT is a physically ambivalent
        DPT1.x subtype (Schalter/Bool/Freigabe/Flanke/Binärwert — KNX_DPT_DIGITAL_AMBIGUOUS)
        with no classification suffix yet.

        Unlike the 3 unambiguous DPTs (_auto_suffix_unambiguous_knx), these need a human
        decision — the DPT alone can't tell a real toggle switch from a Taster (-> "[TRIG]")
        or a pure status readback (-> "[RO]"), see project_knx_write_path_design memory.
        Raises one combined Repair issue per server listing every currently-open item; the
        flow (repairs.py) lets the user classify each one individually, one at a time, or
        leave it unchanged (added to CONF_KNX_DPT_SUFFIX_IGNORED so it stops reappearing).
        """
        ignored_suffix = self._knx_dpt_suffix_ignored_ids()
        ignored_knx = self.ignored_knx_ids

        items = [
            {"id": item["id"], "title": item["title"], "name": item["name"]}
            for item in knx_items
            if item.get("dpt_ambiguous")
            and item.get("kind") == MarkerKind.NORMAL
            and int(item["id"]) not in ignored_knx
            and int(item["id"]) not in ignored_suffix
        ]

        issue_id = f"knx_dpt_ambiguous_{self.server_id}"
        if not items:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        async_create_entry_issue(
            self.hass,
            self.config_entry.entry_id,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="knx_dpt_ambiguous",
            translation_placeholders={"server_id": self.server_id, "count": str(len(items))},
            data={"entry_id": self.config_entry.entry_id, "items": items},
        )

    def _knx_bridge_marker_by_k_id(self) -> dict[str, str] | None:
        """{k_id: bridge marker_id} for every KNX object already wired to a bridge Marker.

        Built from the same bulk plan snapshot / relevant-plans contract as
        _wired_source_webio_pairs: returns None while any plan relevant to the audit (see
        _function_plan_check_fub_ids) is not yet loaded, so the caller can defer the check to
        the next poll instead of misreporting a still-loading plan as "no bridge wired".

        Unlike _load_function_plan_check_data, a _SEEDED_EMPTY_PLAN_MARKER entry here is read
        as-is rather than treated as a miss — reading it *as* a real snapshot is deliberate: at
        seed time the plan genuinely had zero Marker->KNX pairs, and this method only ever looks
        for that one connection shape (see _plan_knx_bridge_pairs), which the K->WebIO pairs a
        Full Sync writes into the very same plan right beforehand never produce. That's still an
        incidental non-collision between two specific connection shapes, not a structural
        guarantee — a future caller reading this cache for anything else must not assume a
        seeded entry reflects everything written into the plan since it was created.

        An empty relevant_fub_ids (no active plan selected AND no CONF_FUNCTION_PLAN_PLAN_MAP
        entries — e.g. the legacy CONF_FUNCTION_PLAN_FUB_ID == "auto" case) is deliberately
        NOT delegated to _relevant_plans_loaded here: that method treats it as vacuously
        "loaded" (see its own docstring) once function_plan_plans is merely non-empty from an
        unrelated earlier snapshot, which would make this method return {} — read by
        ComexioKnxEntity._async_source_write() as "definitely no bridge wired, run Full Sync",
        a misleading instruction when the real problem is "no managed function plan configured
        at all" (confirmed 2026-09-16 review). Returning None here instead keeps the caller on
        its "data not loaded yet" branch, which — while not naming the actual cause — at least
        never tells the user to run a sync step that cannot fix this.
        """
        relevant_fub_ids = self._function_plan_check_fub_ids()
        if not relevant_fub_ids or not self._relevant_plans_loaded(relevant_fub_ids):
            return None
        return {
            k_id: marker_id
            for fub_id, plan_data in self.function_plan_plans.items()
            if fub_id in relevant_fub_ids
            for marker_id, k_id in self._plan_knx_bridge_pairs(plan_data)
        }

    @staticmethod
    def _connection_endpoint_ids(conn: dict) -> set[str]:
        """FubElementIds referenced by one connection — its single input plus every output."""
        endpoint_ids = {str((conn.get("input") or {}).get("FubElementId"))}
        outputs = conn.get("output") or []
        if isinstance(outputs, dict):
            outputs = list(outputs.values())
        endpoint_ids.update(str(o.get("FubElementId")) for o in outputs)
        return endpoint_ids

    @classmethod
    def _plan_connected_elem_ids(cls, plan_data: dict) -> set[str]:
        """elem_ids that are an endpoint of ANY connection in the plan, regardless of type.

        Used by delete_dangling_plan_elements to re-verify — against a freshly reloaded
        snapshot, at delete time — that a candidate element is still actually unconnected in
        THIS specific plan: the same ref_id can appear as a separate element instance in
        several managed plans, dangling in one but genuinely wired in another, so a match on
        ref_id+type alone is not enough to justify deleting it everywhere it turns up.
        """
        connected: set[str] = set()
        for conn in (plan_data.get("connections") or {}).values():
            connected.update(cls._connection_endpoint_ids(conn))
        return connected

    @classmethod
    def _plan_connected_source_ids(cls, plan_data: dict, source_type: str) -> set[str]:
        """ref_ids of `source_type` (marker "2" / IO "1") elements that are an endpoint of ANY
        connection in the plan, regardless of what's on the other end.

        Used by _dangling_source_ids as a conservative floor: a source element wired only to
        non-WebIO logic (a timer, comparator, AND/OR block, ...) is still very much in active
        use within the plan and must never be treated as WebIO debris just because it lacks a
        direct WebIO pairing — only an element with NO connection at all is unambiguously
        abandoned.
        """
        ref_by_elem_id: dict[str, str] = {}
        for elem_id, elem in (plan_data.get("elements") or {}).items():
            ref = elem.get("reference") or {}
            if str(ref.get("type")) == source_type:
                ref_by_elem_id[str(elem_id)] = str(ref.get("ref_id"))
        if not ref_by_elem_id:
            return set()

        connected: set[str] = set()
        for conn in (plan_data.get("connections") or {}).values():
            endpoint_ids = cls._connection_endpoint_ids(conn)
            connected.update(ref_by_elem_id[eid] for eid in endpoint_ids if eid in ref_by_elem_id)
        return connected

    def _relevant_plans_loaded(self, relevant_fub_ids: set[int]) -> bool:
        """Whether every fub_id relevant to the wiring audit is already in the bulk snapshot.

        Checking only "is the snapshot non-empty" is not enough: right after startup/reload
        the backup cycle fills function_plan_plans incrementally, so a snapshot can already
        hold some plans while a relevant one (e.g. the marker cluster plan containing a
        marker's real Web-IO pair) has not landed yet. Treating that partial state as "ready"
        makes _wired_source_webio_pairs/_connected_source_ids scan only the fub_ids that
        happen to be loaded and silently miss the rest, which _function_plan_gap_item then
        misreports as a genuinely missing wire.

        relevant_fub_ids is narrowed to still-existing plans first: a fub_id can outlive its
        plan in CONF_FUNCTION_PLAN_PLAN_MAP (deleted/renamed directly in Comexio — the same
        stale-entry case _stale_plan_map_entries cleans up, but only on the sync-button path,
        never here). An unnarrowed check would wait forever for a fub_id that function_plan_
        load_all_plans() — itself filtered against fub_data — can never deliver, permanently
        returning False and, via _lp_missing_recheck_pending, retriggering a refresh every
        backup cycle without end. The empty-snapshot guard stays explicit so the original
        startup race (no plans loaded yet at all) is still caught even when relevant_fub_ids
        itself is empty (legacy CONF_FUNCTION_PLAN_FUB_ID == "auto"); a snapshot emptied because
        no plan is left counts as loaded, so the audit reports deleted managed plans (#140).
        A plan list with an unreadable entry is not loaded: that entry may be a relevant plan.
        """
        if not self._function_plan_snapshot_loaded() or unreadable_plan_keys(self.api.fub_data):
            return False
        existing_fub_ids = function_plan_ids(self.api.fub_data)
        return (relevant_fub_ids & existing_fub_ids) <= self.function_plan_plans.keys()

    async def _ensure_relevant_plans_cached(self, relevant_fub_ids: set[int], *, force: bool = False) -> bool:
        """Best-effort top up of self.function_plan_plans for a fresh (mid-sync) audit.

        _relevant_plans_loaded() only ever reports whether every relevant, still-existing
        fub_id is ALREADY cached — it never fetches anything itself, by design: the regular
        per-poll audit path deliberately trusts the passive backup-cycle snapshot rather than
        doing a live fetch on every tick (this cache exists specifically to avoid a per-poll
        cost of ~0.5s per plan — see project_logikplan_services memory).

        The "fresh" mid-sync audits (async_fresh_trigger_audit/async_fresh_knx_audits)
        cannot make that trade-off: right after an HA restart self.function_plan_plans starts
        completely empty, and the backup cycle that would normally fill it runs as a
        *background* task (see _async_update_data) that can still be mid-flight when Initial
        Setup is pressed moments after startup — this is what "the trigger plan re-audit
        skipped" and "the KNX bridge re-audit skipped" warnings in the same sync run actually
        trace back to, even for plans that already existed long before this run (most commonly
        the trigger plan itself). _create_managed_plan's own cache seed only ever covers the
        ONE plan it just created and cannot help here — every other plan relevant_fub_ids names
        stays missing until something actually fetches it. So this live-fetches every relevant,
        still-existing fub_id that is not in the cache yet (an entry already present — seeded
        placeholder or genuine bulk data — is left untouched) and stores the result as genuine
        data, so the audit that runs right after this call sees the real picture instead of
        deferring to "next poll" for a plan that has simply never been loaded since restart.

        Fetched results are collected in a local dict and merged into self.function_plan_plans
        in one final, non-awaiting step rather than written in directly per iteration: the
        backup cycle above replaces the whole attribute wholesale (self.function_plan_plans =
        plans, not a merge) whenever it finishes, and with an `await` between each fetch in
        this loop, that background reassignment can land in the middle of it — silently
        discarding an entry this loop already wrote into the dict object that reassignment just
        replaced. Merging once, after every fetch has completed, avoids that window entirely.

        A fub_id this couldn't fetch (load failure, or the plan vanished between the caller's
        own existence check and this one) is logged here by name/count — the caller's own
        "not yet in the bulk snapshot, will retry next poll" warning fires unconditionally
        whenever a plan is still missing afterwards, whether or not a live fetch was actually
        attempted, and would otherwise read as pure timing when a fetch genuinely just failed.

        force=True skips the "already cached" skip entirely and refetches every relevant,
        still-existing fub_id regardless of cache presence. Needed by
        async_fresh_knx_audits' loopback audit and (since 2026-09-21) async_fresh_trigger_audit:
        both can run in the same sync pass as _wire_knx_full/_wire_knx_cluster, right after
        those wrote new bridge Markers/sinks into the very plan this call is about to read
        back — by then that plan is virtually guaranteed to already be a cache entry (just a
        stale one, from before this run's writes), so the default "only fetch what's missing"
        behavior would silently skip the live refetch that specific audit needs to see its own
        run's writes (live-reproduced for the trigger case 2026-09-21: a K-object's trigger pair
        failed with "no write-path bridge marker yet" moments after its bridge was wired
        correctly in the same sync, once the KNX 3-leg consolidation removed the OLD design's
        own end-of-run re-audit that used to refresh this cache as an incidental side effect).
        async_fresh_knx_audits without the loopback audit (no API credentials) is the one caller
        that genuinely doesn't have this shape — the bridge audit alone runs before any KNX
        writes happen, so the default (cache-preserving) behavior is correct and cheaper there.

        Returns True unless a force=True refetch could not confirm freshness for at least one
        candidate (its live fetch failed, leaving whatever was already cached — genuine data or,
        just as likely, nothing at all — untouched and possibly stale). Without this signal, a
        caller that specifically asked for force=True to guarantee a fresh view would silently
        keep trusting pre-write data on a transient fetch failure instead of deferring like the
        non-forced path already does when a fub_id is simply absent. Callers that don't pass
        force=True don't need this: a fub_id that was never fetched and stays absent from the
        cache is already correctly read as "not ready" by _knx_bridge_marker_by_k_id()/
        _wired_source_webio_pairs returning None, so they're free to ignore the return value.
        """
        existing_fub_ids = function_plan_ids(self.api.fub_data)
        fetched: dict[int, dict] = {}
        candidates = relevant_fub_ids & existing_fub_ids
        to_fetch = candidates if force else {fub_id for fub_id in candidates if fub_id not in self.function_plan_plans}
        for fub_id in to_fetch:
            try:
                plan_data = await self.api.function_plan_load_elements(fub_id)
            except Exception:
                _LOGGER.exception(
                    "[%s] Error loading function plan %s for fresh mid-sync audit", self.server_id, fub_id
                )
                continue
            if plan_data:
                fetched[fub_id] = plan_data
        if fetched:
            self.function_plan_plans.update(fetched)
        failed = to_fetch - fetched.keys()
        if failed:
            _LOGGER.warning(
                "[%s] Fresh mid-sync top-up: could not load plan(s) %s live — the next audit "
                "warning for these is a genuine fetch failure, not just backup-cycle timing",
                self.server_id,
                sorted(failed),
            )
        return not (force and failed)

    def _connected_source_ids(self, source_type: str) -> set[str] | None:
        """ref_ids of `source_type` elements with ANY connection at all, across every plan
        relevant to the wiring audit — see _plan_connected_source_ids. Mirrors
        _wired_source_webio_pairs' scoping (same relevant_fub_ids, same None-while-not-loaded
        contract) since both feed the same audit cycle.
        """
        relevant_fub_ids = self._function_plan_check_fub_ids()
        if not self._relevant_plans_loaded(relevant_fub_ids):
            return None
        connected: set[str] = set()
        for fub_id, plan_data in self.function_plan_plans.items():
            if fub_id in relevant_fub_ids:
                connected.update(self._plan_connected_source_ids(plan_data, source_type))
        return connected

    def _wired_source_webio_pairs(self, source_type: str) -> set[tuple[str, str]] | None:
        """Return (ref_id, webIoId) pairs of source elements (marker "2" / IO "1") directly
        wired to a WebIO element in a managed plan.

        Built from the bulk snapshot of the backup cycle; returns None while any plan relevant
        to the audit (see _function_plan_check_fub_ids) is not loaded into that snapshot yet,
        including a partially-populated snapshot missing just one of them. A pair only counts
        as wired when the source element and the WebIO
        (type-10) element are endpoints of the SAME connection — merely having the WebIO
        ref_id appear in some unrelated connection is not enough. ref_ids are device-local and
        the server assigns them globally increasing only "in practice", so a stray element of
        another Web-IO device (e.g. recreated during a delete+recreate cycle) could reuse a
        ref_id that used to belong to this device; requiring the direct edge makes such
        collisions harmless instead of masking a real gap.

        Scoped to _function_plan_check_fub_ids() (the selected plan + plan_map clusters) rather
        than every cached plan: an unrelated plan on the server (e.g. a scratch/test copy) can
        reference the same source and WebIO command without being wired the way the managed
        plan is, and scanning it too would mask a real gap in the managed plan as "wired
        elsewhere".
        """
        relevant_fub_ids = self._function_plan_check_fub_ids()
        if not self._relevant_plans_loaded(relevant_fub_ids):
            return None
        pairs: set[tuple[str, str]] = set()
        for fub_id, plan_data in self.function_plan_plans.items():
            if fub_id in relevant_fub_ids:
                pairs.update(self._plan_wired_pairs(plan_data, source_type))
        return pairs

    def _audit_wired_pairs(
        self, has_active_plan: bool, managed_io_groups: set[tuple[str, str]]
    ) -> dict[str, WiredSources]:
        """Per plan element type (_REF_TYPE_IO and _RANGE_REF_TYPES): the wired (ref_id, webIoId) pairs for the
        audit, plus the any-connection-at-all ref_id set _dangling_source_ids needs alongside them (see there).

        Every type is present; its sets are None when its check is disabled (no active plan / no managed IO
        member) or the bulk plan snapshot is not loaded yet (recheck scheduled).
        """
        # The id-range cluster plans (markers, KNX, 1-Wire) mirror each other structurally, so they share the
        # has_active_plan gate rather than a dedicated extension-scoped flag.
        checked = [*(_RANGE_REF_TYPES if has_active_plan else ()), *((_REF_TYPE_IO,) if managed_io_groups else ())]
        wired: dict[str, WiredSources] = dict.fromkeys((*_RANGE_REF_TYPES, _REF_TYPE_IO), (None, None))
        for ref_type in checked:
            pairs = self._wired_source_webio_pairs(ref_type)
            wired[ref_type] = (pairs, self._connected_source_ids(ref_type))
            if pairs is None:
                self._lp_missing_recheck_pending = True
        return wired

    def _dangling_source_ids(
        self,
        source_type: str,
        wired_pairs: set[tuple[str, str]] | None,
        connected_ids: set[str] | None,
    ) -> dict[str, list[int]]:
        """ref_ids of marker ("2") / IO ("1") elements present in a managed plan but never
        paired with a WebIO element there AND without any other connection either —
        Function-Plan debris left behind when a Web-IO command/element was removed (e.g.
        directly in Comexio Studio) without also removing its wired source element.

        `wired_pairs`/`connected_ids` (from _audit_wired_pairs) are used only as the "bulk
        snapshot loaded yet" signal here — the actual wired/connected floor is recomputed
        PER PLAN below (via _plan_wired_pairs / _plan_connected_source_ids) and a ref_id is
        unioned in as soon as ANY relevant plan has an unconnected, unwired instance of it.
        The same ref_id can be a separate element instance in more than one managed plan —
        wired or otherwise connected in one, genuinely orphaned in another — so subtracting
        a floor combined across all plans (as an earlier version of this method did) would
        hide real debris in the second plan just because the first one still uses it.
        Maps each ref_id to the plans it dangles in, one entry per dangling element (a plan holding two of them
        is listed twice, so that a duplicate in one plan is told from a lone element).
        """
        if wired_pairs is None or connected_ids is None or not self.function_plan_plans:
            return {}
        relevant_fub_ids = self._function_plan_check_fub_ids()
        dangling: dict[str, list[int]] = {}
        for fub_id, plan_data in self.function_plan_plans.items():
            if fub_id not in relevant_fub_ids or not self._is_managed_function_plan(fub_id):
                continue
            present = _plan_source_ref_counts(plan_data, source_type)
            if not present:
                continue
            plan_wired_ids = {rid for rid, _ in self._plan_wired_pairs(plan_data, source_type)}
            plan_connected_ids = self._plan_connected_source_ids(plan_data, source_type)
            for rid in present.keys() - plan_wired_ids - plan_connected_ids:
                # One entry per element: two unconnected elements of one id in one plan list that plan twice.
                dangling.setdefault(rid, []).extend([fub_id] * present[rid])
        return dangling

    async def delete_dangling_plan_elements(self, source_type: str, ref_ids: list[str]) -> dict[str, Any]:
        """Delete Function-Plan marker/IO elements left behind after their WebIO counterpart
        was already removed — the debris _dangling_source_ids detects every audit cycle.

        Unlike unwire_webio_commands, there is no Web-IO command to resolve/delete here (it's
        already gone); this is a plain element delete + plan restart. Returns
        {"deleted_elem_count": int, "touched_fub_ids": list[int], "inactive_fub_ids": list[int],
        "stopped_plans": [...], "stop_failures": [...], "failures": [...]} — the last four as in
        unwire_webio_commands.

        `ref_ids` reflects a snapshot potentially taken cycles ago and is a global judgement
        (dangling across all managed plans combined) — the same ref_id can also exist as a
        separate, still-genuinely-wired element instance in another plan. Each candidate is
        therefore re-verified against the freshly reloaded snapshot here, per plan, via
        _plan_connected_elem_ids, instead of trusting the ref_id match alone.
        """
        load_failures: list[int] = []
        plans = await self._load_function_plan_check_data(load_failures)
        plan_to_elem_ids: dict[int, list[int]] = {}
        for fub_id, plan_data in plans.items():
            if not self._is_managed_function_plan(fub_id):
                continue
            connected_elem_ids = self._plan_connected_elem_ids(plan_data)
            for elem_id, elem in (plan_data.get("elements") or {}).items():
                ref = elem.get("reference") or {}
                if (
                    str(ref.get("type")) == source_type
                    and str(ref.get("ref_id")) in ref_ids
                    and str(elem_id) not in connected_elem_ids
                ):
                    plan_to_elem_ids.setdefault(fub_id, []).append(int(elem_id))

        outcome: dict[str, Any] = {
            "deleted_elem_count": 0,
            "touched_fub_ids": [],
            "inactive_fub_ids": [],
            "stopped_plans": [],
            "stop_failures": [],
            "failures": self.plan_load_failures(load_failures),
        }
        for fub_id, elem_ids in plan_to_elem_ids.items():
            result = await self.api._delete_plan_elements_and_restart(
                fub_id, elem_ids, [], self.api.function_plan_name(fub_id)
            )
            _append_cleanup_outcome(outcome, result, fub_id)
        return outcome

    @staticmethod
    def _function_plan_gap_item(
        key: str,
        ha_name: str,
        best_match: dict,
        wired: Mapping[str, WiredSources],
        io_meta: dict | None,
        managed_io_groups: set[tuple[str, str]],
    ) -> dict[str, Any] | None:
        """Missing-wiring item for one audit key, or None when the pair is wired or unchecked.

        wired: _audit_wired_pairs' result; a pair set of None means that check is disabled or not
        yet loadable this run. Keys of an id-range category ("M<id>", "K<id>", "1W<id>") are
        checked against that category's pairs; IO and Quickbus keys only when their extension /
        Quickbus device is a managed column-plan member (managed_io_groups).
        """
        command_id = ComexioAPI._reference_id({"ref_id": best_match.get("webIoId")})
        if command_id is None:
            # Not a wiring gap: nothing to wire without a readable command id (the pair writer takes int(): a text id
            # fails it, a bool or fraction would wire another command; the stuck-command repair reports the command).
            return None
        web_id = str(command_id)
        if (cat := _range_category_of_key(key)) is not None:
            source_id = key[len(cat.audit_key_prefix) :]
            pairs = wired[cat.fub_module_type][0]
            if pairs is not None and (source_id, web_id) not in pairs:
                return {"name": ha_name, f"{cat.key.value}_id": int(source_id)}
            return None
        wired_io_pairs = wired[_REF_TYPE_IO][0]
        if io_meta is None or wired_io_pairs is None:
            return None
        kind = io_plan_kind_of(io_meta)
        if (kind.label, kind.member_of(io_meta)) not in managed_io_groups:
            return None
        if (str(io_meta["id"]), web_id) not in wired_io_pairs:
            return io_plan_gap_item(ha_name, io_meta)
        return None

    def _range_cluster_plan_name_for_item(self, item: dict, prefix: str, cluster_size: int) -> str | None:
        """Cluster-plan name for a missing-wiring item ({marker_id|knx_id: ...}), or None for an IO item."""
        for cat in (c for c in SOURCE_CATEGORIES.values() if c.range_clustered):
            if (id_key := f"{cat.key.value}_id") in item:
                return self._cluster_plan_name(item[id_key], prefix, cluster_size, cat.label)
        return None

    def _range_cluster_plan_name_for_key(self, key: str, prefix: str, cluster_size: int) -> str | None:
        """Cluster-plan name for an audit-map key ("M<id>"/"K<id>"), or None for an IO key."""
        return next(
            (
                self._cluster_plan_name(int(key[len(cat.audit_key_prefix) :]), prefix, cluster_size, cat.label)
                for cat in SOURCE_CATEGORIES.values()
                if cat.range_clustered and key.startswith(cat.audit_key_prefix)
            ),
            None,
        )

    def _function_plan_missing_detail(
        self, missing_items: list[dict], ha_map: dict, io_meta_by_key: dict
    ) -> dict[str, Any]:
        """Split missing-wiring items into per-cluster marker/KNX gaps and per-extension IO gaps.

        The repair dialog uses this to word whole-cluster gaps (cluster plan never created,
        or deleted directly in Comexio — nothing placed/wired yet) differently from
        individual missing connections. Mirrors ios_by_ext (ext_name -> [gap, total]) and
        quickbus_by_device (Quickbus device label "QB3 MT1" -> [gap, total]) with
        markers_by_plan (cluster plan name -> [gap, total]), bucketed the same way the cluster
        plans themselves are named (_cluster_plan_name). Marker and KNX cluster plans share this
        one dict — their plan-name strings never collide ("... - Marker [...]" vs "... - KNX
        [...]"), so no separate knx_by_plan bucket is needed.
        """
        prefix = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_PREFIX, DEFAULT_FUNCTION_PLAN_PLAN_PREFIX)
        cluster_size = int(
            self.config_entry.options.get(
                CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN, DEFAULT_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN
            )
        )
        gaps_by_plan: dict[str, int] = {}
        for item in missing_items:
            if (plan_name := self._range_cluster_plan_name_for_item(item, prefix, cluster_size)) is not None:
                gaps_by_plan[plan_name] = gaps_by_plan.get(plan_name, 0) + 1
        totals_by_plan = dict.fromkeys(gaps_by_plan, 0)
        for key in ha_map:
            plan_name = self._range_cluster_plan_name_for_key(key, prefix, cluster_size)
            if plan_name in totals_by_plan:
                totals_by_plan[plan_name] += 1

        gaps_by_member: dict[tuple[str, str], int] = {}
        for item in missing_items:
            if ref := io_plan_item_member(item):
                member_key = (ref[0].label, ref[1])
                gaps_by_member[member_key] = gaps_by_member.get(member_key, 0) + 1
        totals_by_member = dict.fromkeys(gaps_by_member, 0)
        for meta in io_meta_by_key.values():
            kind = io_plan_kind_of(meta)
            if (member_key := (kind.label, kind.member_of(meta))) in totals_by_member:
                totals_by_member[member_key] += 1

        def by_member(kind: IoPlanKind) -> dict[str, list[int]]:
            # Keyed by the member as shown to the user ("QB3 MT1" rather than the device id).
            return {
                kind.member_label(self.data, member): [
                    gaps_by_member[(label, member)],
                    totals_by_member[(label, member)],
                ]
                for label, member in sorted(gaps_by_member)
                if label == kind.label
            }

        return {
            "markers_by_plan": {name: [gaps_by_plan[name], totals_by_plan[name]] for name in sorted(gaps_by_plan)},
            "ios_by_ext": by_member(IO_PLAN_KIND_IO),
            "quickbus_by_device": by_member(IO_PLAN_KIND_QUICKBUS),
        }

    def _trigger_ids_by_ref(self, data: dict[str, Any], include_ignored: bool = False) -> dict[int, list[int]]:
        """Trigger source ids ([TRIG]/[TP]) grouped by plan-element ref_type, one bucket per
        active, trigger-capable source category (marker ref_type=2, KNX ref_type=11 — blind guess).

        Marker and KNX ids share one numeric space, so the audit has to run per category
        rather than over a flat merged list — this produces the per-ref_type input for it.

        Deliberately skips a category the user has opted out of (not in active_webio_classes)
        instead of producing an empty bucket for it: unlike the Web-IO wiring/dangling audit,
        which reads structure straight from the plan snapshot and stays correct regardless of
        opt-in, _audit_trigger_pairs' orphan detection depends on this method's *positive*
        list of still-legitimate trigger sources — every existing plan element not in that
        list is treated as orphaned and gets deleted by the next full sync. Since data[cat.
        data_key] is deliberately empty for an opted-out category (see _async_update_data),
        an unfiltered bucket for it would misread "we didn't look" as "none of these are
        trigger sources anymore" and delete every real trigger pair the moment the category
        is toggled off. Skipping the bucket entirely leaves that category's trigger wiring
        untouched while inactive, consistent with async_check_ignored_sources' same guard.

        Ignored ids are left out as well (unless include_ignored): the user opted the source out
        of HA, so its trigger pair is reported as orphaned and removed instead of being (re-)created.
        """
        active = self.active_webio_classes
        result: dict[int, list[int]] = {}
        for cat in trigger_pair_categories():
            if cat.key not in active:
                continue
            ignored = set() if include_ignored else self.ignored_ids_for(cat.key)
            result[int(cat.fub_module_type)] = [
                int(item["id"])
                for item in data[cat.data_key]
                if item.get("kind") == MarkerKind.TRIGGER and int(item["id"]) not in ignored
            ]
        return result

    def trigger_pairs_blocked(self) -> bool:
        """True while [TRIG] sources exist but the Flanke block isn't usable on this server.

        _audit_trigger_pairs then reports nothing, so sync uses this to say why it skipped them.
        Ignored sources count too: their pairs cannot be removed while the Flanke is unusable.
        """
        if self.api.flanke_ref_id() is not None or not self.data:
            return False
        try:
            return any(self._trigger_ids_by_ref(self.data, include_ignored=True).values())
        except (KeyError, TypeError):  # partial data right after setup — no sources known yet
            _LOGGER.debug("Trigger sources not readable yet — trigger pairs not reported as blocked", exc_info=True)
            return False

    def _audit_all_trigger_pairs(
        self, trigger_ids_by_ref: dict[int, list[int]]
    ) -> tuple[dict[int, list[int]], dict[int, list[int]]] | None:
        """Run _audit_trigger_pairs once per source category, collecting the non-empty
        missing/orphan id lists keyed by ref_type.

        Returns None as soon as one per-category audit signals "trigger plan exists but is
        not in the bulk snapshot yet" — the caller then defers the whole trigger check to
        the next cycle instead of acting on a partial picture.
        """
        missing_by_ref: dict[int, list[int]] = {}
        orphan_by_ref: dict[int, list[int]] = {}
        for ref_type, ids in trigger_ids_by_ref.items():
            result = self._audit_trigger_pairs(ids, ref_type)
            if result is None:
                return None
            missing_ids, orphan_ids = result
            if missing_ids:
                missing_by_ref[ref_type] = missing_ids
            if orphan_ids:
                orphan_by_ref[ref_type] = orphan_ids
        return missing_by_ref, orphan_by_ref

    def _audit_trigger_pairs(self, trigger_source_ids: list[int], ref_type: int) -> tuple[list[int], list[int]] | None:
        """Compare trigger sources ([TRIG]/[TP]) of one category (ref_type) against the
        dedicated trigger plan's wiring.

        Returns (missing_ids, orphan_ids): missing = trigger source without a *complete*
        Source+Flanke round trip in the plan (plan may not even exist yet, or pair creation
        may have failed partway through, leaving a bare source element); orphan = any source
        element of this ref_type present in the plan — complete pair or not — whose source is
        no longer kind==TRIGGER (suffix removed, or the source was removed while its pair
        creation was still incomplete). Cleanup finds and removes whatever Flanke wiring exists
        for an orphaned source regardless of completeness, so an incomplete leftover pair must
        be reported here too, not just fully-wired ones — otherwise it never gets swept up. Uses
        the cached plan snapshot (self.function_plan_plans), consistent with the other
        Function Plan checks above — not a live reload on every audit tick. The mapped
        fub_id's live $Fubs name is checked (same freshness guard as
        _resolve_single_cluster_plan) so a renamed/repurposed/reused plan id is treated as
        "no trigger plan yet" instead of being audited as if it still were the trigger plan —
        otherwise a coincidentally-complete pair in that unrelated plan would make a trigger
        source look wired when resolve_trigger_plan() would actually create a fresh plan.

        Called once per source category (marker ref_type=2, KNX ref_type=11 — blind guess for
        KNX, unverified against real KNX plan data) — marker and KNX ids share the same numeric
        space, so a single merged call could not tell them apart. Mirrors the per-category
        _dangling_source_ids pattern above.

        KNX (ref_type=11) is a read-only label here: the *wired* plan element is always the
        source's write-path bridge Marker (type=2), never the K element itself — Comexio
        refuses to start a plan that wires a K element's Flanke self-reset loop back into
        that K element's own input, since the input is already driven by the bridge Marker's
        wiring ("mehrfach verwendete Ausgänge", confirmed live 2026-09-21; see
        button.py's _resolve_knx_trigger_bridge_markers). trigger_source_ids/missing_ids/
        orphan_ids stay in K-id space for the caller (display, audit-key prefixing); only the
        internal wired/existing lookups are translated to the bridge Marker's id.

        Returns None while the trigger plan's fub_id is a confirmed existing plan that simply
        has not landed in the bulk snapshot yet (same partial-snapshot startup/reload window
        _relevant_plans_loaded guards against for the generic Web-IO wiring check) — otherwise
        an unloaded-but-real plan would read as "zero wired pairs" and misreport every trigger
        source as missing until the next poll.

        Returns ([], []) while the Flanke block id is not trusted on this server (api.flanke_ref_id,
        reference catalog check): no pair can then be recognized or written, so reporting the
        sources as missing would only send sync into writes it refuses — the
        reference_catalog_mismatch Repair is the visible signal instead.
        """
        if self.api.flanke_ref_id() is None:
            return [], []
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        plan_map = {k: int(v) for k, v in raw_map.items()} if isinstance(raw_map, dict) else {}
        fub_id = plan_map.get(FUNCTION_PLAN_TRIGGER_PLAN_NAME)
        if (
            fub_id is None
            or function_plan_info(self.api.fub_data, fub_id).get("Name") != FUNCTION_PLAN_TRIGGER_PLAN_NAME
        ):
            # The trigger plan may be an unreadable entry: unknown, not "every source missing".
            return None if unreadable_plan_keys(self.api.fub_data) else (list(trigger_source_ids), [])
        if fub_id not in self.function_plan_plans:
            return None
        flanke_ref_id = self.api.flanke_ref_id()
        if flanke_ref_id is None:  # narrowing only — checked at the top
            return [], []

        marker_ref_type = int(category_by_fub_module_type("2").fub_module_type)
        knx_ref_type = int(category_by_fub_module_type("11").fub_module_type)
        bridge_marker_by_k_id = self._knx_bridge_marker_by_k_id()
        if bridge_marker_by_k_id is None:
            return None

        plan_data = self.function_plan_plans[fub_id]
        existing_by_ref, _ = self.api._function_plan_existing_refs(plan_data)

        if ref_type == knx_ref_type:
            marker_by_k_id = {k_id: bridge_marker_by_k_id.get(str(k_id)) for k_id in trigger_source_ids}
            wired_marker_ids = self.api._function_plan_trigger_wired_source_ids(
                plan_data, flanke_ref_id, marker_ref_type
            )
            missing_ids = [k_id for k_id, m in marker_by_k_id.items() if m is None or int(m) not in wired_marker_ids]

            all_wired_marker_ids = {ref_id for rt, ref_id in existing_by_ref if rt == marker_ref_type}
            reverse_bridge = {int(m): k_id for k_id, m in bridge_marker_by_k_id.items() if m is not None}
            trigger_id_set = set(trigger_source_ids)
            orphan_ids = [
                int(reverse_bridge[mid])
                for mid in all_wired_marker_ids
                if mid in reverse_bridge and int(reverse_bridge[mid]) not in trigger_id_set
            ]
            return missing_ids, orphan_ids

        # Plain-marker category: a KNX trigger's bridge Marker also shows up here as a bare
        # ref_type=2 plan element once wired above — its lifecycle belongs to the KNX branch
        # exclusively (kept even if KNX import is currently opted out, matching
        # _trigger_ids_by_ref's "leave inactive category's wiring untouched" rule), so it must
        # never be swept up as a plain-marker orphan.
        bridge_marker_ids = {int(m) for m in bridge_marker_by_k_id.values() if m is not None}
        all_marker_ids = {ref_id for rt, ref_id in existing_by_ref if rt == ref_type} - bridge_marker_ids
        wired_marker_ids = self.api._function_plan_trigger_wired_source_ids(plan_data, flanke_ref_id, ref_type)

        missing_ids = [mid for mid in trigger_source_ids if mid not in wired_marker_ids]
        trigger_id_set = set(trigger_source_ids)
        orphan_ids = [mid for mid in all_marker_ids if mid not in trigger_id_set]
        return missing_ids, orphan_ids

    async def async_ha_address(self) -> str:
        """HA webhook address, hinted by the address the Web-IO devices of the last poll store."""
        return (await self.async_webhook_target()).address

    async def async_webhook_target(self, webio_devices: dict[str, Any] | None = None) -> WebhookTarget:
        """HA webhook address (IP:Port) the Web-IO devices are to store.

        webio_devices: the parsed Web-IO devices whose stored addresses hint the resolver; default:
        those of the last poll.
        """
        if webio_devices is None:
            webio_devices = (self.data or {}).get("webio_devices")
        target = await self.ha_address.async_target(*webio_device_hints(webio_devices))
        # The commands every builder produces follow the protocol HA is reached with (#165).
        self.api.webhook_https = target.https
        return target

    async def async_fresh_trigger_audit(
        self, snapshot: dict[str, Any] | None = None
    ) -> tuple[dict[int, list[int]], dict[int, list[int]], list[dict[str, Any]] | None] | None:
        """Fetch Comexio's config directly and re-run the trigger-pair audit against it.

        snapshot: a parsed config from async_fresh_knx_audits whose relevant plans were
        force-refetched along with it, handed over by the caller only when this sync wrote nothing to
        Comexio since — then this sync cannot have changed the config or the plans, and fetching both
        a second time (several seconds on a loaded server) is skipped. An edit made concurrently in
        the Comexio web UI is picked up by the next poll, as for any fetch.

        Returns (missing_by_ref, orphan_by_ref, markers), or None when the audit was skipped (config
        or plan fetch failed, trigger plan not loaded) — distinct from "nothing to wire" so the sync
        result can say the check did not run. markers is the freshly parsed marker list — the caller's
        bridge-Marker title fallback (button.py _knx_bridge_marker_id_by_title) needs the bridge
        Markers this same sync just created, which self.data cannot show: it stays frozen for as long
        as in_sync is True.

        async_request_refresh() is *not* an option here: _async_update_data() returns the
        existing (possibly stale) self.data as-is whenever self.in_sync is True, which covers
        the whole duration of a manual sync — the exact window this needs a fresh picture for.
        So this bypasses the coordinator update machinery entirely and fetches raw config
        straight from the API. live_states is omitted deliberately: marker kind depends only on
        its title. referenced_markers is omitted too, so parse_config falls back to the last
        poll's set (api.referenced_markers) and the marker list matches the poll's; trigger
        markers are unaffected either way, as a trigger marker always has a real name (a suffix
        needs something to be suffixed to) and the set only concerns unnamed markers.

        get_raw_config() returns {} on an HTTP failure rather than raising — indistinguishable
        from a genuinely empty config by shape alone. Proceeding anyway would derive empty
        trigger id lists and make _audit_trigger_pairs() read every existing source element
        in the trigger plan as orphaned, deleting valid self-reset pairs over what was really
        just a transient fetch failure. So an empty result skips the audit entirely
        (None — a safe no-op); the next successful poll or sync retries it.

        _audit_all_trigger_pairs() can itself return None (trigger plan exists but its data
        hasn't landed in the bulk snapshot yet) — no longer treated as an unavoidable dead end:
        _ensure_relevant_plans_cached() below live-fetches the trigger plan (and every other
        plan CONF_FUNCTION_PLAN_PLAN_MAP names) first, since the passive backup-cycle snapshot
        this check would otherwise rely on can still be completely empty moments after an HA
        restart (see that method's docstring). The None branch below is kept as a safety net for
        whatever it still can't resolve (e.g. the live fetch itself failing) rather than treated
        as unreachable.

        force=True on that call since 2026-09-21: a Full Sync's trigger step
        (button.py's _wire_trigger_pairs, called with refresh_audit=True) now runs right after
        _wire_knx_full wrote brand-new bridge Markers into the very KNX cluster plan(s) this
        audit's _knx_bridge_marker_by_k_id() lookup reads back (via _resolve_knx_trigger_bridge_markers,
        for a K-object that just got its [TRIG]/[TP] suffix wired) — the same
        write-then-read-back-in-the-same-pass shape _ensure_relevant_plans_cached's own
        docstring already documents for async_fresh_knx_audits' loopback audit. Before the KNX
        3-leg consolidation, this cache happened to already be fresh by the time this ran, as an
        incidental side effect of that OLD design's own (now-removed) end-of-run
        loopback re-fetch. Without force=True here now, a
        just-bridged K-object's trigger pair fails with "no write-path bridge marker yet,
        cannot wire trigger pair" even though the bridge itself was wired correctly moments
        earlier in the same sync (live-reproduced 2026-09-21, K2).
        """
        parsed = snapshot if snapshot is not None else await self._async_fetch_trigger_audit_config()
        if parsed is None:
            return None
        # parse_config() itself doesn't know about import_* opt-in flags and returns every
        # category unfiltered — but that's fine here: _trigger_ids_by_ref() now does its own
        # active_webio_classes gating (an earlier version of this method instead blanked an
        # opted-out category's list to [] before handing it to _trigger_ids_by_ref, which
        # backfired — see that method's docstring for why an empty-but-present bucket reads
        # as "every existing trigger pair just got orphaned" rather than "category inactive,
        # don't touch its wiring").
        trigger_audit_result = self._audit_all_trigger_pairs(self._trigger_ids_by_ref(parsed))
        if trigger_audit_result is None:
            _LOGGER.warning(
                "[%s] Trigger re-audit: trigger plan not yet in the bulk snapshot — skipping "
                "this sync's trigger-pair check, will retry on the next poll",
                self.server_id,
            )
            return None
        # An empty list (config fetched but without the marker module) is no evidence of
        # "no bridge Markers" — None lets the caller fall back to the cached list instead.
        return (*trigger_audit_result, parsed.get("markers") or None)

    async def _async_fetch_trigger_audit_config(self) -> dict[str, Any] | None:
        """Fresh parsed config + force-refetched plans for async_fresh_trigger_audit; None when either fetch failed."""
        raw_config = await self.api.get_raw_config()
        if not raw_config:
            _LOGGER.warning(
                "[%s] Trigger re-audit: direct config fetch failed — skipping rather than risk "
                "misreading it as zero trigger markers and deleting valid self-reset pairs",
                self.server_id,
            )
            return None
        parsed = self.api.parse_config(raw_config)
        if not await self._ensure_relevant_plans_cached(self._function_plan_check_fub_ids(), force=True):
            # Same stale-data guard as the loopback audit: a cached plan from before this sync's
            # writes would misread just-wired bridge Markers and add/remove the wrong trigger pairs.
            _LOGGER.warning(
                "[%s] Trigger re-audit: forced refetch of a relevant plan failed — skipping "
                "this sync's trigger-pair check, will retry on the next poll",
                self.server_id,
            )
            return None
        return parsed

    async def async_fresh_knx_audits(
        self,
    ) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None, dict[str, Any] | None]:
        """Fetch Comexio's config once and re-run the knx_bridge_missing and knx_bridge_loopback_missing audits.

        Returns (bridge_missing, loopback_missing, snapshot). A list is None when that check was
        skipped (fetch failed, relevant plan not loaded) — distinct from [] ("nothing missing", or the
        check does not apply) so the sync result can say it did not run. snapshot is the parsed config when every
        relevant plan was also force-refetched successfully in this call — then it is exactly as fresh as
        what async_fresh_trigger_audit would fetch itself, and the trigger step reuses it as long as
        nothing was written to Comexio in between (button.py _wire_knx_full); None otherwise.

        Same staleness problem as async_fresh_trigger_audit (see its docstring for why
        async_request_refresh() cannot be used mid-sync): last_audit_results is the snapshot from the
        *previous* poll, which can still show 0 missing bridges/fan-outs even though every K-element
        genuinely lacks one now — e.g. import_knx was only just switched on, or the KNX cluster plan
        itself only came into existence earlier in *this same* sync run (a Full Sync's Initial-Setup
        pass creates the Web-IO class, wires K -> WebIO pairs, and wires Marker -> K bridges all in one
        press; without this refresh the last legs would silently see "nothing missing" and the user
        would have to run a second, separate action to close the gap Full Sync already knew about).

        Both audits used to fetch the config on their own, back to back and before any KNX write —
        two identical fetches of the same state. The plans are force-refetched once when the loopback
        audit applies (it needs a view that includes this sync's earlier writes into the same plans,
        see _ensure_relevant_plans_cached); the bridge audit alone keeps the cheaper cache top-up.

        get_raw_config() returns {} on an HTTP failure rather than raising — an empty result skips
        both audits (safe no-op) instead of misreading a transient fetch failure as "no KNX objects".
        A relevant plan not yet in the bulk snapshot defers the affected check (None) rather than
        risk misreading "not loaded yet" as "nothing wired, everything missing".

        Gated on the same has_active_plan check the live audit uses (see _async_update_data) —
        _knx_bridge_marker_by_k_id() alone is not a substitute: with no active plan,
        _function_plan_check_fub_ids() returns an empty relevant-fub_id set, which
        _relevant_plans_loaded() treats as vacuously satisfied as long as *some* unrelated plan is
        cached — every KNX object would be misreported as bridge-missing, potentially auto-creating a
        KNX cluster plan the user never opted into via Managed Function Plan.
        """
        # No relevant plan at all (legacy "auto" selection without a plan map) is "does not apply",
        # not "skipped": _knx_bridge_marker_by_k_id() would return None on every sync, and the next
        # poll could never resolve the reported skip.
        if (
            WebioClass.KNX not in self.active_webio_classes
            or not self._has_active_function_plan()
            or not self._function_plan_check_fub_ids()
        ):
            return [], [], None
        raw_config = await self.api.get_raw_config()
        if not raw_config:
            _LOGGER.warning(
                "[%s] KNX re-audit: direct config fetch failed — skipping rather than risk "
                "misreading it as zero KNX objects",
                self.server_id,
            )
            return None, None, None
        parsed = self.api.parse_config(raw_config)
        # The loopback repair needs the optional API username/password and aborts deterministically
        # without them — no item (instead of a permanently-unfixable one), same as the live poll.
        with_loopback = self._api_credentials_configured()
        plans_fresh = await self._ensure_relevant_plans_cached(self._function_plan_check_fub_ids(), force=with_loopback)
        bridge_missing = self._knx_bridge_missing_items(parsed)
        if not with_loopback:
            return bridge_missing, [], None
        if not plans_fresh:
            _LOGGER.warning(
                "[%s] KNX loopback re-audit: forced refetch of a relevant plan failed — skipping "
                "this sync's loopback check rather than risk auditing stale (pre-write) plan data",
                self.server_id,
            )
            return bridge_missing, None, None
        return bridge_missing, self._knx_loopback_missing_items(parsed), parsed

    def _knx_bridge_missing_items(self, parsed: dict[str, Any]) -> list[dict[str, Any]] | None:
        """knx_bridge_missing items for a freshly parsed config; None when skipped (see async_fresh_knx_audits)."""
        knx_bridge_marker_by_k_id = self._knx_bridge_marker_by_k_id()
        if knx_bridge_marker_by_k_id is None:
            _LOGGER.warning(
                "[%s] KNX bridge re-audit: relevant Function Plan(s) not yet in the bulk "
                "snapshot — skipping this sync's bridge check, will retry on the next poll",
                self.server_id,
            )
            return None
        ignored_ids = self.ignored_ids_for(WebioClass.KNX)
        return [
            {
                "name": k["name"],
                "ref_id": str(k["id"]),
                "title": k["title"],
                "type_raw": k["type_raw"],
                "webio_class": WEBIO_CLASS_KNX,
            }
            for k in parsed.get("knx", [])
            if int(k["id"]) not in ignored_ids and str(k["id"]) not in knx_bridge_marker_by_k_id
        ]

    def _knx_loopback_missing_items(self, parsed: dict[str, Any]) -> list[dict[str, Any]] | None:
        """knx_bridge_loopback_missing items for a fresh config; None when skipped (see async_fresh_knx_audits).

        Phase 7 counterpart of the bridge audit: a bridge Marker/K-Element pair created earlier in
        *this same* sync run is invisible to last_audit_results, so without the fresh audit the
        loopback fan-out would never get wired in the same Full Sync that just created the bridge.
        """
        knx_bridge_marker_by_k_id = self._knx_bridge_marker_by_k_id()
        wired_knx_webio_pairs = self._wired_source_webio_pairs("11")
        if knx_bridge_marker_by_k_id is None or wired_knx_webio_pairs is None:
            _LOGGER.warning(
                "[%s] KNX loopback re-audit: relevant Function Plan(s) not yet in the bulk "
                "snapshot — skipping this sync's loopback check, will retry on the next poll",
                self.server_id,
            )
            return None
        sink_counts: dict[str, int] = {}
        for k_ref_id, _webio_ref_id in wired_knx_webio_pairs:
            sink_counts[k_ref_id] = sink_counts.get(k_ref_id, 0) + 1
        knx_by_id = {str(k["id"]): k for k in parsed.get("knx", [])}
        missing_items: list[dict[str, Any]] = []
        for k_id, marker_id in knx_bridge_marker_by_k_id.items():
            # Not in sink_counts at all -> the read-path wire itself is missing, a different,
            # already-audited gap — nothing to fan the loopback onto yet.
            if k_id not in sink_counts or sink_counts[k_id] >= 2:
                continue
            k = knx_by_id.get(k_id)
            missing_items.append(self._knx_bridge_loopback_missing_item(k, k_id, marker_id))
        return missing_items

    def _function_plan_missing_eta_sec(self, missing_items: list[dict]) -> int:
        """Estimate the duration of the add-pairs repair action in seconds.

        Per affected cluster plan the finalize step dominates, and its expensive part —
        saving positions and reactivating the plan — scales with the number of elements
        already in that plan (activating a full plan takes ~10x longer than a small one,
        measured live). Element counts come from the bulk snapshot cache; a plan that
        does not exist yet only holds its new pairs (2 elements each).
        """
        if not missing_items:
            return 0
        prefix = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_PREFIX, DEFAULT_FUNCTION_PLAN_PLAN_PREFIX)
        cluster_size = int(
            self.config_entry.options.get(
                CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN, DEFAULT_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN
            )
        )
        raw_map = self.config_entry.options.get(CONF_FUNCTION_PLAN_PLAN_MAP, {})
        plan_map = {k: int(v) for k, v in raw_map.items()} if isinstance(raw_map, dict) else {}

        new_pairs_per_plan: dict[str, int] = {}
        for item in missing_items:
            # Reuses the same registry-driven lookup as _function_plan_missing_detail
            # instead of a parallel "marker_id"/"knx_id" in item chain.
            plan_name = self._range_cluster_plan_name_for_item(item, prefix, cluster_size)
            if plan_name is None:
                if (ref := io_plan_item_member(item)) is None:
                    _LOGGER.warning(
                        "[%s] Missing-wiring item without a plan left out of the ETA: %s", self.server_id, item
                    )
                    continue
                plan_name = self._io_cluster_plan_name_for_ext(ref[1], prefix, ref[0])
            new_pairs_per_plan[plan_name] = new_pairs_per_plan.get(plan_name, 0) + 1

        total = 0.0
        for plan_name, new_pairs in new_pairs_per_plan.items():
            plan_data = self.function_plan_plans.get(plan_map.get(plan_name, -1))
            elements = len(plan_data.get("elements") or {}) if plan_data else 0
            total += (
                SYNC_DURATION_FUNCTION_PLAN_FINALIZE + (elements + 2 * new_pairs) * SYNC_DURATION_FUNCTION_PLAN_ELEMENT
            )
        return round(total)

    def _io_cluster_plan_name_for_ext(self, ext_name: str, prefix: str, kind: IoPlanKind = IO_PLAN_KIND_IO) -> str:
        """Plan name the member belongs to (existing membership) or would get (new plan)."""
        for members in self._io_plan_membership(prefix, kind).values():
            if ext_name in members:
                return self._io_plan_name(prefix, members, kind)
        return self._io_plan_name(prefix, [ext_name], kind)
