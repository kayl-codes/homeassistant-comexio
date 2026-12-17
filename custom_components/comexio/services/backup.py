# Version: 0.7.6
"""Restore / Backup handlers — function_plan_restore, function_plan_delete_backups,
function_plan_purge_orphaned_backups, function_plan_list_backups.

Split out of the former monolithic services.py (Sourcery: "too large, multi-purpose") —
everything that reads/writes the stored backup catalog (function_plan_backup.py) rather
than acting on the live plan directly.
"""

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
import hashlib
import json
import logging
import time
from types import MappingProxyType
from typing import Any, NamedTuple

from aiocomexio import ComexioConnectionError
from aiocomexio.function_plan import diff_snapshots, resolve_element_label, snapshot_label_maps
import aiohttp
from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util

from ..api import plan_format_settable
from ..const import (
    CONF_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS,
    DEFAULT_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS,
    FIRST_POLL_RUNNING_MSG,
    FUNCTION_PLAN_MANAGED_PLAN_COMMENT,
    ICON_ERROR,
    ICON_INACTIVE,
    ICON_SUCCESS,
    ICON_WARNING,
    TIMESTAMP_DISPLAY_FORMAT,
    function_plan_info,
    one_line,
)
from ..coordinator import ComexioCoordinator
from ..function_plan_backup import (
    SNAPSHOT_COMEXIO_VERSION,
    format_paper_format,
    is_orphaned_identity,
    retention_cutoff,
    snapshot_paper_format,
)
from ..function_plan_block_keys import (
    BLOCK_IDS_UNCHECKED,
    CHECK_PLAUSIBLE,
    CHECK_UNRESOLVED,
    CHECK_UNVERIFIED,
    OMITTED_BLOCKS,
    block_check,
    omit_unresolved_blocks,
    omitted_block_lines,
    snapshot_identity,
)
from ..function_plan_block_settings import (
    block_settings_diff,
    live_only_settings,
    map_restored_elements,
    settings_to_write,
    snapshot_block_settings,
)
from ..function_plan_module_configs import module_configs_diff, snapshot_module_configs, uses_module_configs
from ..function_plan_module_restore import (
    TRANSPORT_ERRORS,
    ModuleConfigRestore,
    check_rules,
    module_configs_line,
    restore_in_place,
)
from ..orphaned_backups import delete_all_orphaned_backup_issues, delete_orphaned_backup_issue
from ._context import (
    NO_PLAN_SELECTED_MSG,
    _async_get_service_context,
    _parse_snapshot_field,
    _resolve_backup_identity,
    _resolve_fub_id,
    login_failed_message,
    service_flag,
)
from ._yaml_sync import _refresh_service_descriptions

_LOGGER = logging.getLogger(__name__)

_TITLE_RESTORE_ERR = "Function Plan Restore — Error"
_TITLE_RESTORE_PROGRESS = "Function Plan Restore — IN PROGRESS"
_TITLE_RESTORE_FIRMWARE = "Function Plan Restore — Other Firmware"
_TITLE_RESTORE_OMITTED = "Function Plan Restore — Blocks Left Out"
_TITLE_LIST_BACKUPS_ERR = "Function Plan Backups — Error"
_TITLE_DELETE_BACKUPS_ERR = "Function Plan Delete Backups — Error"
_TITLE_PURGE_ORPHANED_BACKUPS_ERR = "Function Plan Purge Orphaned Backups — Error"
_TITLE_KEEP_BACKUPS_ERR = "Function Plan Keep Backups — Error"
_PLAN_LIST_UNAVAILABLE = (
    "The plan list could not be read from Comexio right now — nothing changed, try again in a few minutes."
)
# Why an in-place restore stopped before deciding on a plan list it could not trust.
_PLAN_LIST_UNREAD = "Comexio's plan list could not be read (see the log) — try again once Comexio responds"
_PLAN_LIST_UNEXPECTED = (
    "Comexio's plan list has an unexpected shape (see the log), so an in-place restore is not safe — "
    "'Restore as copy' still works"
)

_AGE_KEYS = ("days", "hours", "minutes", "seconds")


class _LabelMaps(NamedTuple):
    """The maps one side of a backup diff resolves its element labels with."""

    # As snapshot_label_maps returns them: a snapshot's own names laid over the live ones.
    markers: Mapping[str, Any]
    webio: Mapping[str, Any]
    ios: Mapping[str, Any]
    # The KNX and 1-Wire maps (resolve_element_label's keywords): live only, a backup does not capture them.
    sources: Mapping[str, Any] = MappingProxyType({})

    def label(self, elem: dict, catalog: dict) -> str:
        """The label of one plan element."""
        return resolve_element_label(elem, catalog, self.markers, self.webio, self.ios, **self.sources)


# A block setting one side of a backup diff does not have.
_MISSING_VALUE = "—"
# Diff line when a side of the diff was stored before block settings were captured (#nv = no
# value): without it a values diff would silently look like "nothing changed".
_NO_BLOCK_SETTINGS = "#nv — no block values stored in {side}, not compared"
_NO_MODULE_CONFIGS = "#nv — no scene/Quantum configs stored in {side}, not compared"


_REBUILD_PAPER = "A3"
_REBUILD_DPI = 90
_REBUILD_ORIENTATION = "landscape"


def _settable_format(paper_format: tuple[str, int, str] | None) -> tuple[str, int, str] | None:
    """paper_format when a plan can be set to it, else None (Comexio would get A4 or reject the DPI)."""
    return paper_format if paper_format is not None and plan_format_settable(paper_format[0], paper_format[1]) else None


def _rebuild_paper_format(snapshot: dict[str, Any]) -> tuple[str, int, str]:
    """The format a plan rebuilt from a snapshot is created with.

    A snapshot without a stored format (taken before paper/DPI tracking, or while the plan's
    $Paper could not be read), or with a paper a plan cannot be set to, falls back to A3 @ 90 DPI
    landscape — a spacious default so the rebuild cannot come out clipped; _paper_default_note
    says so in the result.
    """
    return _settable_format(snapshot_paper_format(snapshot)) or (_REBUILD_PAPER, _REBUILD_DPI, _REBUILD_ORIENTATION)


def _paper_default_note(snapshot: dict[str, Any]) -> str:
    if (stored := snapshot_paper_format(snapshot)) is None:
        if "paper" in snapshot:
            return " (the backup's paper format is unreadable — default used)"
        return " (the backup stores no paper format — default used)"
    if _settable_format(stored) is None:
        return f" (the backup's {format_paper_format(stored)} cannot be set on a plan — default used)"
    return ""


def _restore_notification_id(coordinator: ComexioCoordinator) -> str:
    """The one notification a restore shows its progress in, replaced by its result or error."""
    return f"comexio_function_plan_restore_{coordinator.server_id}"


def _post_restore_aborted(hass: HomeAssistant, coordinator: ComexioCoordinator, what: str) -> None:
    """Replace a restore's "in progress" notice when it ends without a result of its own."""
    persistent_notification.async_create(
        hass,
        f"{what}. A plan may be left partially restored or created — check it in Comexio Studio before "
        "restoring again.",
        title=_TITLE_RESTORE_ERR,
        notification_id=_restore_notification_id(coordinator),
    )


def _coerce_int(value) -> int | None:
    """Best-effort int conversion for service field values (number selectors may deliver floats/strings)."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _age_cutoff(age) -> datetime | None:
    """Translate a max_age service field (duration dict or plain hours) into a UTC cutoff timestamp."""
    if not age:
        return None
    try:
        if isinstance(age, dict):
            delta = timedelta(**{k: float(v) for k, v in age.items() if k in _AGE_KEYS and v})
        else:
            delta = timedelta(hours=float(age))
    except (TypeError, ValueError):
        return None
    if delta.total_seconds() <= 0:
        return None
    return dt_util.utcnow() - delta


def _backup_entry_matches(
    entry: dict,
    fub_id: int | None,
    plan_name: str | None,
    slot: int | None,
    cutoff: datetime | None,
) -> bool:
    """Check a backup metadata entry against the optional list_backups filters."""
    if fub_id is not None and _coerce_int(entry.get("fub_id")) != fub_id:
        return False
    if plan_name and plan_name.lower() not in str(entry.get("plan_name", "")).lower():
        return False
    if slot is not None and _coerce_int(entry.get("slot")) != slot:
        return False
    if cutoff is not None:
        captured = dt_util.parse_datetime(str(entry.get("captured_at", "")))
        # max_age only excludes entries known to be older than the cutoff; entries with a
        # missing/unparseable captured_at (legacy or corrupted metadata) are kept rather
        # than silently dropped from the listing.
        return captured is None or captured >= cutoff
    return True


def _sort_backup_entries(entries: list[dict], order_by: str) -> list[dict]:
    """Sort list_backups metadata entries; slot 0 is always the newest snapshot of a plan."""
    if order_by == "oldest":
        return sorted(entries, key=lambda e: e.get("captured_at") or "")
    if order_by == "plan":
        return sorted(entries, key=lambda e: (str(e.get("plan_name", "")).lower(), e.get("slot", 0)))
    if order_by == "fub_id":
        return sorted(entries, key=lambda e: (_coerce_int(e.get("fub_id")) or 0, e.get("slot", 0)))
    if order_by == "slot":
        return sorted(entries, key=lambda e: (e.get("slot", 0), str(e.get("plan_name", "")).lower()))
    return sorted(entries, key=lambda e: e.get("captured_at") or "", reverse=True)  # newest (default)


def _label_backup_identity(identity: tuple, catalog: dict, maps: _LabelMaps) -> str:
    """Human-readable label for one diff_snapshots() element/endpoint identity tuple.

    identity is a fixed-shape (type, ref_id, x, y, name) tuple — x/y/name are None for types
    with a globally stable reference (marker/IO/WebIO/time module — see
    aiocomexio.function_plan.backup_diff._STABLE_REF_TYPES); populated as a position-based fallback for
    everything else (blocks/constants/comments have no stable cross-snapshot ID).
    """
    etype, ref_id, _pos_x, _pos_y, name = identity
    elem = {"reference": {"type": etype, "ref_id": ref_id}, "name": name or ""}
    return maps.label(elem, catalog)


def _label_backup_wire(wire: tuple, catalog: dict, maps: _LabelMaps) -> str:
    """Human-readable 'source → target' label for one diff_snapshots() connection tuple."""
    (src_identity, _src_port, src_inv), (dst_identity, _dst_port, dst_inv) = wire
    src_label = _label_backup_identity(src_identity, catalog, maps)
    dst_label = _label_backup_identity(dst_identity, catalog, maps)
    inv = " ¬" if src_inv or dst_inv else ""
    return f"{src_label} → {dst_label}{inv}"


def _label_backup_moved_wire(pair: tuple[tuple, tuple], catalog: dict, maps: _LabelMaps) -> str:
    """Human-readable label for one diff_snapshots() connections['moved'] (old_wire, new_wire) pair."""
    old_wire, new_wire = pair
    label = _label_backup_wire(new_wire, catalog, maps)
    (old_src, _, _), (old_dst, _, _) = old_wire
    (new_src, _, _), (new_dst, _, _) = new_wire
    moves = [
        f"({old_id[1]},{old_id[2]}) → ({new_id[1]},{new_id[2]})"
        for old_id, new_id in ((old_src, new_src), (old_dst, new_dst))
        if len(old_id) == 5 and (old_id[1], old_id[2]) != (new_id[1], new_id[2])
    ]
    suffix = f" [{', '.join(moves)}]" if moves else ""
    return f"{label}{suffix}"


def _label_diff_group(
    group: dict[str, list],
    catalog: dict,
    newer_maps: _LabelMaps,
    older_maps: _LabelMaps,
) -> dict[str, list[str]]:
    """Label an added/removed identity group.

    Added resolves against the newer snapshot's label maps, removed against the older
    snapshot's (see _attach_backup_diffs), so each side of the diff shows the name as it was
    AT THAT SNAPSHOT rather than today's possibly since-renamed live name.
    """
    return {
        "added": [_label_backup_identity(i, catalog, newer_maps) for i in group["added"]],
        "removed": [_label_backup_identity(i, catalog, older_maps) for i in group["removed"]],
    }


def _label_connection_diff(
    group: dict[str, list],
    catalog: dict,
    newer_maps: _LabelMaps,
    older_maps: _LabelMaps,
) -> dict[str, list[str]]:
    """Like _label_diff_group, but also labels the 'moved' pairs diff_snapshots() reports for
    connections (see _split_moved in aiocomexio.function_plan.backup_diff): a wire whose endpoint only shifted
    position, with no actual add/remove, shown as one entry instead of a confusing pair.
    """
    labeled = {
        "added": [_label_backup_wire(w, catalog, newer_maps) for w in group["added"]],
        "removed": [_label_backup_wire(w, catalog, older_maps) for w in group["removed"]],
    }
    labeled["moved"] = [_label_backup_moved_wire(pair, catalog, newer_maps) for pair in group["moved"]]
    return labeled


async def _attach_backup_diffs(coordinator: ComexioCoordinator, entries: list[dict], kind: str) -> None:
    """Add a 'diff' field to each entry vs. its same-kind predecessor slot (slot+1), in-place.

    Entries without a predecessor (the oldest known snapshot of that plan identity) are left
    without a 'diff' key. Each snapshot's own captured label metadata (if any — see
    aiocomexio.function_plan.snapshot_label_maps) is overlaid on the live maps, per side of the diff,
    so a renamed/deleted marker doesn't misrepresent an old backup with today's name.
    """
    live_markers, live_webio, live_ios = coordinator.function_plan_label_maps()
    sources = coordinator.function_plan_source_label_maps()
    catalog = await coordinator.function_plan_catalog.async_get_catalog()
    for entry in entries:
        fub_id, plan_name, slot = entry["fub_id"], entry["plan_name"], entry["slot"]
        older = await coordinator.function_plan_backup.async_get_snapshot(kind, fub_id, plan_name, slot + 1)
        if older is None:
            continue
        newer = await coordinator.function_plan_backup.async_get_snapshot(kind, fub_id, plan_name, slot)
        if newer is None:
            continue
        raw_diff = diff_snapshots(newer, older)
        newer_maps = _LabelMaps(*snapshot_label_maps(newer.get("labels"), live_markers, live_webio, live_ios), sources)
        older_maps = _LabelMaps(*snapshot_label_maps(older.get("labels"), live_markers, live_webio, live_ios), sources)
        entry["diff"] = {
            "markers": _label_diff_group(raw_diff["markers"], catalog, newer_maps, older_maps),
            "ios": _label_diff_group(raw_diff["ios"], catalog, newer_maps, older_maps),
            "connections": _label_connection_diff(raw_diff["connections"], catalog, newer_maps, older_maps),
        }
        if (settings_diff := block_settings_diff(newer, older)) is not None:
            entry["diff"]["block_settings"] = _label_block_settings_diff(settings_diff, newer, catalog, newer_maps)
        else:
            entry["diff"]["block_settings"] = [_no_block_settings_line(newer, older)]
        entry["diff"]["module_configs"] = _module_configs_diff(newer, older, catalog, newer_maps)
        entry["diff"]["paper_format"] = _paper_format_diff(newer, older)


def _paper_format_diff(newer: dict, older: dict) -> list[str]:
    """The diff line of a changed paper format/DPI/orientation ('older → newer'); empty when equal or not stored."""
    new_format, old_format = snapshot_paper_format(newer), snapshot_paper_format(older)
    if new_format is None or old_format is None or new_format == old_format:
        return []
    return [f"{format_paper_format(old_format)} → {format_paper_format(new_format)}"]


def _no_block_settings_line(newer: dict, older: dict) -> str:
    """The #nv diff line naming which side of the diff was stored without block settings."""
    if snapshot_block_settings(newer) is not None:
        side = "the older backup"
    elif snapshot_block_settings(older) is not None:
        side = "this backup"
    else:
        side = "either backup"
    return _NO_BLOCK_SETTINGS.format(side=side)


def _module_configs_diff(newer: dict, older: dict, catalog: dict, newer_maps: _LabelMaps) -> list[str]:
    """Diff lines of the scene block / Quantum module configs, worded like the block settings'.

    A side stored without them (before they were captured, or while Comexio's tables were not
    readable) is named by a #nv line, unless neither plan has a scene block or Quantum module.
    """
    if (changes := module_configs_diff(newer, older)) is not None:
        return _label_block_settings_diff(changes, newer, catalog, newer_maps)
    if not (uses_module_configs(newer) or uses_module_configs(older)):
        return []
    if snapshot_module_configs(newer) is not None:
        side = "the older backup"
    elif snapshot_module_configs(older) is not None:
        side = "this backup"
    else:
        side = "either backup"
    return [_NO_MODULE_CONFIGS.format(side=side)]


def _label_block_settings_diff(
    changes: list[tuple[str, str, str | None, str | None]], newer: dict, catalog: dict, newer_maps: _LabelMaps
) -> list[str]:
    """'<element> (#<id>): <setting> <old> → <new>' per changed block setting (— for one that was not set).

    The element id tells apart two blocks of the same type, which share their label.
    """
    elements = newer.get("elements") or {}
    return [
        f"{newer_maps.label(elements[elem_id], catalog)} (#{elem_id}): {one_line(name)} "
        f"{_MISSING_VALUE if old is None else old} → {_MISSING_VALUE if new is None else new}"
        for elem_id, name, old, new in changes
    ]


def _split_plan_field(raw: str) -> tuple[int, str | None] | None:
    """Split a Plan dropdown value into (fub_id, plan_name).

    Accepts the current composite 'fub_id:plan_name' value as well as a bare legacy
    fub_id (pre-hardening dropdown value, or a hand-typed numeric ID in a scripted call) —
    plan_name is then None and the caller must disambiguate via _resolve_backup_identity.
    Returns None if the fub_id part isn't numeric at all (e.g. a plain plan name or entity_id,
    which callers resolve differently).
    """
    fub_id_part, sep, name_part = str(raw).partition(":")
    if not fub_id_part.strip().lstrip("-").isdigit():
        return None
    return int(fub_id_part), (name_part if sep else None)


async def _resolve_restore_target(
    hass: HomeAssistant, call: ServiceCall, coordinator: ComexioCoordinator, api
) -> tuple[int | None, str | None, str | None]:
    """Resolve the restore target as (fub_id, plan_name_hint, error).

    Accepts the composite 'fub_id:plan_name' dropdown value (plan_name_hint is then already
    exact and unambiguous). Otherwise resolves via _resolve_fub_id (bare fub_id, plan name, or
    the 'Plan' selector entity when the field is left empty) — if that fub_id is
    currently live, its live name is used as the hint; if not (plan deleted), plan_name_hint
    stays None and the caller must disambiguate via _resolve_backup_identity. Falls back to a
    name lookup in the stored backup metadata for a plan name that no longer exists live.
    """
    raw = call.data.get("fub_id")
    if not raw:
        fub_id = coordinator.get_active_function_plan_fub_id()
        if fub_id is not None:
            return fub_id, function_plan_info(api.fub_data, fub_id).get("Name"), None
        return (
            None,
            None,
            NO_PLAN_SELECTED_MSG,
        )

    raw = str(raw)
    split = _split_plan_field(raw)
    if split and split[1] is not None:
        return split[0], split[1], None

    fub_id = _resolve_fub_id(raw, api.fub_data, hass)
    if fub_id is not None:
        return fub_id, function_plan_info(api.fub_data, fub_id).get("Name"), None

    raw_lower = raw.strip().lower()
    backups = await coordinator.function_plan_backup.async_list_backups()
    matches = {
        (entry["fub_id"], entry.get("plan_name"))
        for entries in backups.values()
        for entry in entries
        if str(entry.get("plan_name", "")).lower() == raw_lower
    }
    if len(matches) == 1:
        fub_id, plan_name = next(iter(matches))
        return fub_id, plan_name, None
    if len(matches) > 1:
        ids = sorted({m[0] for m in matches})
        return (
            None,
            None,
            (
                f"Plan name '{raw}' is ambiguous across stored backups (fub_ids {ids}) "
                "— please specify the numeric plan ID instead."
            ),
        )
    return None, None, f"Plan '{raw}' not found — neither live nor in any stored backup."


def _restore_conflict_message(fub_id: int, snapshot_name: str, live_name: str | None, on_conflict: str) -> str:
    """Build the confirmation-required notification text for a plan_missing/identity_mismatch restore."""
    reason = (
        f"Plan '{one_line(snapshot_name)}' (ID {fub_id}) no longer exists."
        if live_name is None
        else f"ID {fub_id} is now used by a different plan ('{one_line(live_name)}'), not '{one_line(snapshot_name)}'."
    )
    action = (
        f"the LIVE plan '{one_line(live_name)}' (ID {fub_id}) will be OVERWRITTEN"
        if on_conflict == "force_override" and live_name is not None
        else f"a NEW plan named '{one_line(snapshot_name)}' will be created and rebuilt from the snapshot"
    )
    return (
        f"{reason}\nWith on_conflict='{on_conflict}', {action}.\nRe-run with `confirm: true` to proceed, "
        "or change `on_conflict`."
    )


def _error_label(exc: BaseException) -> str:
    """An error for a notification: its type only — the message can carry the request URL, the log has it."""
    return f"{type(exc).__name__} — details in the Home Assistant log"


def _status_after_promotion(status: str, promoted: bool | str | None) -> str:
    """PARTIAL when the restored snapshot could not be marked restored (promoted is then the error's type)."""
    return "PARTIAL" if isinstance(promoted, str) and status == "OK" else status


async def _async_promote_restored(
    coordinator: ComexioCoordinator, kind: str, fub_id: int, plan_name: str, snapshot: dict
) -> bool | str:
    """async_mark_restored, or the error's type name when saving the history failed.

    The plan is restored by then: a failing store write must not turn the result into
    "failed unexpectedly" (the handler's catch-all).
    """
    try:
        return await coordinator.function_plan_backup.async_mark_restored(kind, fub_id, plan_name, snapshot)
    except Exception as exc:
        _LOGGER.exception(
            "Function Plan Restore: marking %s[%s] of '%s' restored failed", kind, fub_id, one_line(plan_name)
        )
        return type(exc).__name__


async def _restore_plan_in_place(
    hass: HomeAssistant,
    coordinator: ComexioCoordinator,
    api,
    fub_id: int,
    snapshot: dict,
    kind: str,
    slot: int,
    plan_hash,
    identity_was_mismatched: bool = False,
    auto_start: bool = True,
) -> None:
    """Restore a snapshot onto the SAME live plan via run_fup (the original, safe-path restore).

    Also used for force_override onto an unrelated live plan (identity_was_mismatched=True) —
    in that case the live plan's name and canvas settings likely differ from the snapshot's,
    so both are aligned first (function_plan_update_paper) so the plan comes back exactly as it
    was, not just its wiring.
    """
    live_name = function_plan_info(api.fub_data, fub_id).get("Name", str(fub_id))
    plan_name = snapshot.get("plan_name", live_name)
    was_active = bool(function_plan_info(api.fub_data, fub_id).get("Active", True))
    t_start = time.monotonic()

    # Same notification_id for the start and final message — the "in progress" notice is
    # replaced in place by the result, mirroring the sync-progress pattern in button.py.
    notif_id = _restore_notification_id(coordinator)
    persistent_notification.async_create(
        hass,
        f"Restoring plan '{one_line(plan_name)}' (ID {fub_id}) from {kind}[{slot}] — this can take up to a minute…",
        title=_TITLE_RESTORE_PROGRESS,
        notification_id=notif_id,
    )

    try:
        # Safety net: snapshot the CURRENT state before restoring, so the restore itself is undoable
        await coordinator.async_function_plan_change_backup(fub_id, f"pre_restore {kind}[{slot}]")

        apply = await _restore_apply_snapshot(api, fub_id, snapshot, live_name, plan_name, was_active, auto_start)
        verify = await _restore_verify(api, fub_id, snapshot, plan_hash)
        # After run_fup, on the plan the verify just reloaded: onto a different plan
        # (force_override) run_fup reassigns the element ids, so the snapshot's elements can
        # only be matched to the live ones now. Saving settings changes no element id.
        apply["block_settings"] = await _restore_block_settings(api, fub_id, snapshot, live_plan=verify["plan"])
        apply["element_map"] = (
            map_restored_elements(snapshot.get("elements") or {}, verify["plan"].get("elements") or {})
            if verify["plan"]
            else None
        )
        apply["module_configs"] = await restore_in_place(api, snapshot, apply["element_map"], verify["plan"])
        duration = time.monotonic() - t_start

        # identity_was_mismatched (force_override onto a DIFFERENT plan): that plan's elements
        # never existed under the snapshot's IDs, so Comexio always assigns fresh ones — a
        # byte-for-byte hash match can never be achieved there, matching counts is the
        # meaningful signal instead. Same-identity restore: elements keep their IDs, so a hash
        # match IS achievable and more precise (run_fup returns result=False on an inactive plan
        # even though the data payload IS applied).
        content_ok = verify["counts_match"] if identity_was_mismatched else verify["hash_match"]
        status = _restore_status(content_ok, apply, verify)

        # Promote the restored snapshot to slot 0 instead of leaving the next auto-backup cycle
        # write a near-duplicate entry for content that's already stored (see async_mark_restored).
        # Gated on content_ok (hash/counts match), NOT apply["run_ok"]: run_fup routinely returns
        # result=False on a plan that needs manual reactivation in Comexio even though the actual
        # element/connection data was applied correctly — using run_ok here would skip promotion
        # for exactly that (common, still-successful) case.
        # Skipped for identity_was_mismatched (force_override onto a DIFFERENT plan): this
        # snapshot's own (fub_id, plan_name) key no longer describes what's now live, so its
        # backup history is left exactly where it was.
        promoted: bool | str | None = None  # None: not attempted (see the gate below)
        if content_ok and not identity_was_mismatched:
            promoted = await _async_promote_restored(coordinator, kind, fub_id, plan_name, snapshot)
        # The plan is restored, its backup history is not: not OK, the message names the failed step.
        status = _status_after_promotion(status, promoted)

        msg = _restore_build_message(
            plan_name,
            fub_id,
            kind,
            slot,
            snapshot,
            status,
            apply,
            verify,
            identity_was_mismatched,
            was_active,
            duration,
            promoted,
            auto_start,
        )
        _LOGGER.info(
            "Function Plan Restore result: fub=%s status=%s identity_was_mismatched=%s hash_match=%s "
            "counts_match=%s pos_ok=%s run_ok=%s properties_changed=%s paper_ok=%s block_settings=%s module_configs=%s "
            "duration=%.1fs",
            fub_id,
            status,
            identity_was_mismatched,
            verify["hash_match"],
            verify["counts_match"],
            apply["pos_ok"],
            apply["run_ok"],
            apply["properties_changed"],
            apply["paper_ok"],
            apply["block_settings"],
            apply["module_configs"].summary(),
            duration,
        )
    except TRANSPORT_ERRORS as exc:
        # Without this, a connection drop mid-restore leaves the "in progress" notification
        # above stuck forever, same gap as the copy-restore path (see _restore_plan_as_copy).
        _LOGGER.exception("Function Plan in-place restore failed for '%s' (ID %s)", one_line(plan_name), fub_id)
        persistent_notification.async_create(
            hass,
            f"Restore of {kind}[{slot}] for plan '{one_line(plan_name)}' (ID {fub_id}) failed ({_error_label(exc)}). "
            "The plan may be left in a partially restored state — check it in Comexio Studio.",
            title=_TITLE_RESTORE_ERR,
            notification_id=notif_id,
        )
        return
    persistent_notification.async_create(hass, msg, title=f"Function Plan Restore — {status}", notification_id=notif_id)


async def _restore_apply_snapshot(
    api, fub_id: int, snapshot: dict, live_name: str, plan_name: str, was_active: bool, auto_start: bool = True
) -> dict:
    """Apply a snapshot onto the live plan (align paper/name, restore positions, run_fup).

    Align name + canvas settings with the snapshot first — a no-op when they already match
    (the normal same-identity restore), but required when force_override targets a plan
    whose current name/paper/DPI differs from the snapshot's.
    """
    # A snapshot whose format was unreadable when it was taken stores none, and one a plan cannot
    # be set to would turn into A4: keep the live plan's rather than "aligning" it to a guess.
    live_format = api.get_fub_known_format(fub_id)
    snapshot_format = snapshot_paper_format(snapshot)
    target_format = _settable_format(snapshot_format) or _settable_format(live_format)
    paper, dpi, orientation = target_format or (None, None, None)
    properties_changed = (target_format is not None and target_format != live_format) or live_name != plan_name
    paper_ok = True
    if properties_changed and target_format is None:
        # Comexio saves the name only together with the format, and neither the backup nor the
        # plan states one: renaming would overwrite the plan's format with a guess.
        _LOGGER.warning(
            "Function Plan Restore: plan %s not renamed to '%s' — its paper format is unreadable or cannot be set",
            fub_id,
            one_line(plan_name),
        )
        paper_ok = False
    elif properties_changed:
        paper_ok = await api.function_plan_update_paper(fub_id, paper, dpi, orientation, name=plan_name)

    await api.function_plan_stop_fup(fub_id)

    # Restore element positions via saveelementspos (known-good mechanism from sort)
    positions = [
        (int(elem_id), elem.get("position_x", 0.0), elem.get("position_y", 0.0))
        for elem_id, elem in snapshot.get("elements", {}).items()
    ]
    pos_ok = await api.function_plan_save_elements_pos(positions) if positions else True

    # A comment/header block (type=14) can be deleted independently of the plan's actual
    # wiring (e.g. during a grid re-sort) without touching connections or hash-relevant
    # structure — but its stale ID surviving in the run_fup payload crashes the ENTIRE call
    # (Comexio returns HTTP 500 for any element ID it no longer recognizes), silently failing
    # the whole restore rather than just the comment. Strip any such stale IDs from the
    # payload first — but DON'T recreate the comments yet (see _recreate_missing_comments).
    run_fup_snapshot, missing_comments, load_warning = await _sanitize_missing_comments(api, fub_id, snapshot)

    # run_fup(plan_data=...) is Comexio's ONLY mechanism for applying a structural snapshot
    # onto a live plan — it cannot be skipped just because the user doesn't want the plan
    # left running. The "auto-start disabled" outcome is achieved by stopping it again right
    # after, not by skipping the apply step (which would also drop the wiring restore).
    run_ok = await api.function_plan_run_fup(fub_id, plan_data=run_fup_snapshot)

    # Preserve previous inactive state, or leave it stopped when the user opted out of
    # auto-start. NOT gated on run_ok: run_fup routinely reports result=False even though the
    # payload WAS applied (the same Comexio quirk documented for the as-new restore path
    # above) — skipping the stop on a "failed" run_ok could leave a plan running that either
    # was inactive before the restore or that the user explicitly asked to leave stopped.
    # stop_ok IS a reliable success signal (unlike run_ok) — function_plan_stop_fup has no
    # equivalent "reports False on a technically-applied action" quirk — so it's tracked and
    # surfaced in the result message instead of being discarded.
    stop_ok = True
    if not was_active or not auto_start:
        stop_ok = await api.function_plan_stop_fup(fub_id)

    # Recreate missing comments only AFTER run_fup: run_fup treats its plan_data argument as
    # the plan's complete state, so a comment created before that call — and necessarily
    # absent from run_fup_snapshot, since its stale ID had to be stripped to avoid the crash
    # above — would be wiped out again by the call itself.
    recovered_comments, comment_warnings = await _recreate_missing_comments(api, fub_id, missing_comments)
    if load_warning:
        comment_warnings = [load_warning, *comment_warnings]

    return {
        "paper": paper,
        "dpi": dpi,
        "orientation": orientation,
        "unsettable_format": (
            snapshot_format
            if snapshot_format and snapshot_format != live_format and not _settable_format(snapshot_format)
            else None
        ),
        "properties_changed": properties_changed,
        "paper_ok": paper_ok,
        "pos_ok": pos_ok,
        "run_ok": run_ok,
        "stop_ok": stop_ok,
        "recovered_comments": recovered_comments,
        "comment_warnings": comment_warnings,
    }


async def _sanitize_missing_comments(api, fub_id: int, snapshot: dict) -> tuple[dict, dict[str, dict], str | None]:
    """Identify snapshot comment blocks (type=14) that no longer exist on the live plan.

    See the call site in _restore_apply_snapshot for why the run_fup payload must have these
    stripped out, and why recreating them has to happen AFTER run_fup rather than here.

    Returns (snapshot with those elements stripped from "elements", the stripped elements
    keyed by their stale snapshot ID, an optional warning if the live plan couldn't be
    reloaded to check for missing elements at all).
    """
    current = await api.function_plan_load_elements(fub_id)
    if current is None:
        return snapshot, {}, "could not reload the live plan to check for missing elements"

    current_ids = set(current.get("elements", {}))
    missing_comments = {
        eid: elem
        for eid, elem in snapshot.get("elements", {}).items()
        if eid not in current_ids and (elem.get("reference") or {}).get("type") == 14
    }
    if not missing_comments:
        return snapshot, {}, None

    sanitized_elements = {
        eid: elem for eid, elem in snapshot.get("elements", {}).items() if eid not in missing_comments
    }
    return {**snapshot, "elements": sanitized_elements}, missing_comments, None


async def _recreate_missing_comments(api, fub_id: int, missing_comments: dict[str, dict]) -> tuple[int, list[str]]:
    """Recreate the comment blocks identified by _sanitize_missing_comments.

    The original text IS recoverable here (unlike restore-as-new): a comment element carries
    its text in its own "name" field, and function_plan_load_elements exposes that field —
    it's the element's positional/ID metadata that's snapshot-local, not its text.

    Returns (recovered count, warnings — e.g. a comment that failed to recreate).
    """
    recovered = 0
    warnings: list[str] = []
    for eid, elem in missing_comments.items():
        text = (elem.get("name") or "").strip() or FUNCTION_PLAN_MANAGED_PLAN_COMMENT
        x, y = elem.get("position_x", 0.0), elem.get("position_y", 0.0)
        if await api.function_plan_add_comment_element(fub_id, text, x=x, y=y) is None:
            warnings.append(f"comment element {eid} ('{one_line(text)}') failed to recreate")
        else:
            recovered += 1
    return recovered, warnings


async def _restore_verify(api, fub_id: int, snapshot: dict, plan_hash) -> dict:
    """Reload the plan after a restore and compare it against the snapshot (hash + counts)."""
    fresh = await api.function_plan_load_elements(fub_id)
    fresh_hash = plan_hash(fresh) if fresh else None
    hash_match = fresh_hash == snapshot.get("hash")
    elem_count = len(snapshot.get("elements", {}))
    conn_count = len(snapshot.get("connections", {}))
    fresh_elem = len(fresh.get("elements", {})) if fresh else -1
    fresh_conn = len(fresh.get("connections", {})) if fresh else -1
    counts_match = fresh_elem == elem_count and fresh_conn == conn_count
    return {
        "hash_match": hash_match,
        "counts_match": counts_match,
        "elem_count": elem_count,
        "conn_count": conn_count,
        "fresh_elem": fresh_elem,
        "fresh_conn": fresh_conn,
        # False when function_plan_load_elements failed post-restore (fresh is None) — a restore
        # we can't verify must never be reported as OK/PARTIAL.
        "reload_ok": fresh is not None,
        "plan": fresh,
    }


def _restore_status(content_ok: bool, apply: dict, verify: dict) -> str:
    """Overall OK/PARTIAL/FAILED verdict for a restore (see _restore_plan_in_place)."""
    if not verify["reload_ok"]:
        return "FAILED"
    paper_restored = apply["paper_ok"] and apply.get("unsettable_format") is None
    if content_ok and paper_restored and _block_settings_ok(apply["block_settings"]) and apply["module_configs"].ok():
        return "OK"
    if apply["run_ok"] or apply["pos_ok"] or apply["paper_ok"] or verify["counts_match"]:
        return "PARTIAL"
    return "FAILED"


async def _restore_block_settings(
    api,
    fub_id: int,
    snapshot: dict,
    id_map: Mapping[str, Any] | None = None,
    live_plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write the snapshot's block settings ($FubBaseConfig) onto the restored plan's elements.

    id_map: {snapshot element id: new element id} of a plan the restore rebuilt. Without it
    (a restore onto an existing plan) the elements are matched against live_plan, the plan as
    reloaded after the restore, by map_restored_elements. The result feeds _block_settings_line
    / _block_settings_ok: included False for a snapshot stored before settings were captured,
    error when there was no reloaded plan to match against, otherwise the new element ids
    whose save failed, the snapshot element ids without a restored element and, in place,
    the settings the live elements have beyond the backup (live_only, Comexio cannot remove them).
    """
    wanted = snapshot_block_settings(snapshot)
    result: dict[str, Any] = {
        "included": wanted is not None,
        "written": 0,
        "failed": [],
        "unmapped": [],
        "live_only": {},
    }
    if wanted is None:
        return result
    if id_map is None:
        id_map = _match_in_place(api, fub_id, snapshot, wanted, live_plan, result)
    if id_map is None:
        return result
    writes, result["unmapped"] = settings_to_write(wanted, id_map)
    for elem_id, settings in writes.items():
        if await api.function_plan_save_block_settings(elem_id, settings):
            result["written"] += len(settings)
        else:
            result["failed"].append(elem_id)
    _log_block_settings_gaps(fub_id, result)
    return result


def _match_in_place(
    api, fub_id: int, snapshot: dict, wanted: Mapping[str, Any], live_plan: Mapping[str, Any] | None, result: dict
) -> dict[str, str] | None:
    """{snapshot element id: live element id} for a restore onto an existing plan; fills result's
    live_only, or error when there is no reloaded plan for settings that need one (then None)."""
    if not live_plan:
        if wanted:
            result["error"] = "the plan could not be reloaded to match its elements"
            _LOGGER.warning(
                "Function Plan Restore: block settings of plan %s not restored — %s", fub_id, result["error"]
            )
        return None
    id_map = map_restored_elements(snapshot.get("elements") or {}, live_plan.get("elements") or {})
    result["live_only"] = live_only_settings(wanted, id_map, api.block_settings or {})
    return id_map


def _log_block_settings_gaps(fub_id: int, result: dict[str, Any]) -> None:
    """Log the stored settings that found no element and the live ones the restore could not remove."""
    if result["unmapped"]:
        _LOGGER.warning(
            "Function Plan Restore: block settings of snapshot element(s) %s of plan %s have no restored element",
            ", ".join(result["unmapped"]),
            fub_id,
        )
    if result["live_only"]:
        _LOGGER.warning(
            "Function Plan Restore: plan %s keeps block settings the backup does not have: %s",
            fub_id,
            result["live_only"],
        )


def _block_settings_line(result: dict[str, Any]) -> str:
    """Restore message line about the block settings (see _restore_block_settings)."""
    if not result["included"]:
        return (
            f"Block settings: {ICON_WARNING} not in this backup (stored before they were captured) — "
            "check shutter times, dimmer settings and hidden input values in Comexio\n"
        )
    if error := result.get("error"):
        return f"Block settings: {ICON_ERROR} not restored — {error}\n"
    line = f"Block settings: {ICON_ERROR if result['failed'] else ICON_SUCCESS} {result['written']} written"
    if result["failed"]:
        line += f", saving failed for restored element(s) #{', #'.join(result['failed'])}"
    if result["unmapped"]:
        line += f" | {ICON_WARNING} no restored element for backup element(s) #{', #'.join(result['unmapped'])}"
    if live_only := result.get("live_only"):
        kept = "; ".join(f"#{elem_id} {', '.join(names)}" for elem_id, names in live_only.items())
        line += f" | {ICON_WARNING} kept settings the backup does not have (Comexio cannot remove them): {kept}"
    return line + "\n"


def _block_settings_ok(result: dict[str, Any]) -> bool:
    """False when the restored plan's block settings differ from the backup's."""
    return not (result.get("error") or result["failed"] or result["unmapped"] or result.get("live_only"))


def _restore_run_label(apply: dict, was_active: bool, auto_start: bool) -> tuple[str, str]:
    """(run_label, reactivation_note) for the run_fup line of a restore result message."""
    # A stop is attempted whenever the plan needs to end up inactive (see
    # _restore_apply_snapshot) — surface a failed stop regardless of which of those two
    # conditions triggered it, since either way the plan may still be running unexpectedly.
    if (not was_active or not auto_start) and not apply["stop_ok"]:
        note = (
            f"\n{ICON_WARNING} Plan could not be stopped after restore — it may still be running, "
            "please check/stop it manually in Comexio."
        )
        return f"{ICON_ERROR} (stop failed after restore)", note
    if not auto_start:
        # run_fup still ran (it's the only apply mechanism), but the result was deliberately
        # stopped again right after — this is neither a success nor a failure to report.
        return f"{ICON_SUCCESS if apply['run_ok'] else ICON_ERROR} (left stopped — auto-start disabled)", ""
    if apply["run_ok"]:
        return ICON_SUCCESS, ""
    if was_active:
        note = f"\n{ICON_WARNING} Plan could not be re-activated — please check/activate it in Comexio."
        return ICON_ERROR, note
    # Data payload was applied; the server merely skipped activating an inactive plan.
    return f"{ICON_INACTIVE} (plan inactive — activation skipped)", ""


def _restore_build_message(
    plan_name: str,
    fub_id: int,
    kind: str,
    slot: int,
    snapshot: dict,
    status: str,
    apply: dict,
    verify: dict,
    identity_was_mismatched: bool,
    was_active: bool,
    duration: float,
    promoted: bool | str | None = None,
    auto_start: bool = True,
) -> str:
    """Human-readable persistent_notification body for a restore result."""
    run_label, reactivation_note = _restore_run_label(apply, was_active, auto_start)
    paper_line = _aligned_properties_line(apply, plan_name)
    if identity_was_mismatched:
        content_line = (
            f"Content match: {ICON_SUCCESS if verify['counts_match'] else ICON_ERROR} "
            "(element IDs are always reassigned when overriding a different plan — "
            "matching counts is what matters here, not a byte-for-byte hash)\n"
        )
    else:
        content_line = f"Hash match: {ICON_SUCCESS if verify['hash_match'] else ICON_ERROR} | "
    comment_line = ""
    if apply["recovered_comments"]:
        comment_line = (
            f"Comment/header blocks recreated: {apply['recovered_comments']} "
            "(were missing on the live plan — a hash mismatch above can be this alone, not a real problem)\n"
        )
    if apply["comment_warnings"]:
        shown = apply["comment_warnings"][:5]
        comment_line += "\n".join(f"{ICON_WARNING} {w}" for w in shown) + "\n"
    promoted_line = ""
    if promoted is True:
        promoted_line = f"Backup slot: promoted {kind}[{slot}] → {kind}[0] (now marked restored *)\n"
    elif promoted is False:
        promoted_line = f"Backup slot: {kind}[{slot}] not found in the backup history — not marked restored\n"
    elif promoted is not None:
        promoted_line = (
            f"Backup slot: {ICON_WARNING} {kind}[{slot}] could not be marked restored ({promoted} — see log)\n"
        )
    return (
        f"Restore of plan '{one_line(plan_name)}' (ID {fub_id}) from {kind}[{slot}] "
        f"({snapshot.get('captured_at')}): **{status}**\n"
        f"Snapshot: {verify['elem_count']} elements / {verify['conn_count']} connections → "
        f"now: {verify['fresh_elem']} / {verify['fresh_conn']}\n"
        f"{paper_line}"
        f"{content_line}positions: {ICON_SUCCESS if apply['pos_ok'] else ICON_ERROR} | "
        f"run_fup: {run_label}"
        f"{reactivation_note}\n"
        f"{_block_settings_line(apply['block_settings'])}"
        f"{module_configs_line(snapshot, apply['module_configs'])}"
        f"{comment_line}"
        f"{promoted_line}"
        f"Duration: {duration:.1f}s"
    )


async def _rebuild_new_plan(
    api, new_fub_id: int, snapshot: dict
) -> tuple[dict[str, Any], int, list[str], dict[str, Any], ModuleConfigRestore]:
    """({snapshot element id: new element id}, connections created, warnings, block settings result,
    scene/Quantum config result) of rebuilding a new plan."""
    module_restore = ModuleConfigRestore.for_snapshot(snapshot)
    id_map, connections_created, warnings = await api.function_plan_rebuild_plan_from_snapshot(
        new_fub_id, snapshot, module_restore
    )
    block_settings = await _restore_block_settings(api, new_fub_id, snapshot, id_map)
    await check_rules(api, module_restore)
    return id_map, connections_created, warnings, block_settings, module_restore


def _new_plan_status(
    snapshot: dict,
    elements_created: int,
    connections_created: int,
    warnings: list[str],
    block_settings: dict,
    module_restore: ModuleConfigRestore,
) -> str:
    """OK when a restore that built a new plan recreated everything, PARTIAL otherwise."""
    structurally_complete = elements_created == len(snapshot.get("elements", {})) and connections_created == len(
        snapshot.get("connections", {})
    )
    # A copy without the blocks Comexio no longer has is what the user asked for, but not the whole backup.
    complete = structurally_complete and not warnings and not snapshot.get(OMITTED_BLOCKS)
    return "OK" if complete and _block_settings_ok(block_settings) and module_restore.ok() else "PARTIAL"


async def _start_new_plan(api, new_fub_id: int, plan_name: str, auto_start: bool) -> tuple[bool | None, str | None]:
    """run_fup of a plan a restore built: (run_ok, start error label).

    run_ok is None with auto_start off (create_fup leaves it inactive). A start that raises —
    whatever the error — does not undo the build: the plan stays restored, only not started — not
    reported as a failed restore, whose retry would build it a second time. Its error label names
    it in the result; an unexpected error is logged with its traceback.
    """
    if not auto_start:
        return None, None
    try:
        return await api.function_plan_run_fup(new_fub_id), None
    except (aiohttp.ClientError, TimeoutError) as exc:
        _LOGGER.warning(
            "Restored function plan '%s' (ID %s) was built, but starting it failed: %r",
            one_line(plan_name),
            new_fub_id,
            exc,
        )
        return False, _error_label(exc)
    except Exception as exc:  # the plan exists: any start error must leave it restored
        _LOGGER.exception(
            "Restored function plan '%s' (ID %s) was built, but starting it failed", one_line(plan_name), new_fub_id
        )
        return False, _error_label(exc)


def _new_plan_activation_line(
    run_ok: bool | None, auto_start: bool, start_error: str | None = None, lacks_blocks: bool = False
) -> str:
    """Activation line of a restore that built a new plan (as new ID or as copy).

    lacks_blocks: the plan was built without logic blocks. A call that did not pass auto_start is
    held back for that reason; one that passed it as false chose it, so the line names both facts.
    """
    if not auto_start:
        if lacks_blocks:
            return (
                f"Activation: {ICON_INACTIVE} not started (auto-start is off and the copy lacks logic blocks — "
                "check it, then start it in Comexio Studio)"
            )
        return f"Activation: {ICON_INACTIVE} not started (auto-start disabled for this restore)"
    if start_error is not None:
        return f"Activation: {ICON_WARNING} starting it failed ({start_error}) — start it in Comexio Studio"
    if run_ok:
        return f"Activation: {ICON_SUCCESS} active"
    return (
        f"Activation: {ICON_INACTIVE} not active yet (Comexio always creates new plans inactive — "
        "activate manually in Comexio Studio if needed)"
    )


def _aligned_properties_line(apply: dict, plan_name: str) -> str:
    """The restore result's line on aligning the live plan's name/paper with the snapshot ("" when nothing changed)."""
    if (unsettable := apply.get("unsettable_format")) is not None:
        line = (
            f"Paper format: {ICON_WARNING} the backup's {format_paper_format(unsettable)} cannot be set on a plan "
            "— the plan keeps its own\n"
        )
    else:
        line = ""
    if not apply["properties_changed"]:
        return line
    if apply["paper"] is None:
        return (
            f"{line}Name not aligned with snapshot ('{one_line(plan_name)}'): {ICON_ERROR} "
            "neither the backup nor the plan states "
            "a paper format a plan can be set to, and renaming would overwrite it — rename the plan in Comexio Studio\n"
        )
    return (
        f"{line}Aligned with snapshot: name '{one_line(plan_name)}', paper {apply['paper']} @ {apply['dpi']} DPI, "
        f"{apply['orientation']} — "
        f"{ICON_SUCCESS if apply['paper_ok'] else f'{ICON_ERROR} failed, restore may look wrong'}\n"
    )


async def _async_reload_after_restore(hass: HomeAssistant, coordinator: ComexioCoordinator) -> None:
    """Reload so the repointed consumers (plan selector, cluster plan_map) pick up the new plan ID.

    Runs as its own task after the restore, so a failure is reported here: the restore's result
    notification already went out. Home Assistant reports a failed reload by returning False, too.
    """
    try:
        if await coordinator.async_reload_entry("function plan restore"):
            return
        _LOGGER.error("[%s] Reload after a function plan restore failed", coordinator.server_id)
    except Exception:
        _LOGGER.exception("[%s] Reload after a function plan restore failed", coordinator.server_id)
    persistent_notification.async_create(
        hass,
        "The integration could not be reloaded after the restore — the plan selector and clusters may "
        "still point at the old plan ID. Reload the Comexio integration manually.",
        title=_TITLE_RESTORE_ERR,
    )


async def _move_restored_plan_lineage(
    coordinator: ComexioCoordinator, plan_name: str, old_fub_id: int, new_fub_id: int, old_id_still_live: bool
) -> tuple[int, list[str], str | None, str | None]:
    """Move a plan's backups and references to its new ID, each step on its own.

    The plan is built by then: a failing step is logged and reported (its error type name), never
    raised into the restore's "failed unexpectedly" handler, and never skips the other step — the
    references must follow the plan even when its backups could not move.
    Returns (purged snapshots, updated references, backups error, references error).
    """
    purged, backups_error = 0, None
    try:
        if old_id_still_live:
            purged = await coordinator.function_plan_backup.async_purge_identity(old_fub_id, plan_name)
        else:
            await coordinator.function_plan_backup.async_rekey_fub_id(old_fub_id, new_fub_id, plan_name)
    except Exception as exc:
        _LOGGER.exception("Function Plan restore as new plan: backups of '%s' not moved", one_line(plan_name))
        backups_error = type(exc).__name__
    updated: list[str] = []
    refs_error = None
    try:
        updated = await coordinator.async_repoint_function_plan_fub_id(
            plan_name, old_fub_id, new_fub_id, old_id_still_live=old_id_still_live
        )
    except Exception as exc:
        _LOGGER.exception("Function Plan restore as new plan: references to '%s' not updated", one_line(plan_name))
        refs_error = type(exc).__name__
    return purged, updated, backups_error, refs_error


def _restored_references_line(
    old_fub_id: int, updated_consumers: list[str], refs_error: str | None, old_id_still_live: bool
) -> str:
    """Result line of a restore as new plan: what happened to the references to the old ID."""
    if refs_error:
        return (
            f"References: {ICON_WARNING} not updated — they still point at old ID {old_fub_id} "
            f"({refs_error} — see log)."
        )
    if old_id_still_live:
        # A selection by the ID alone (plan selector, unnamed watchdog pick) means the plan holding it now.
        kept = (
            f"another plan holds old ID {old_fub_id} now, so a selection by that ID alone "
            "(plan selector, unnamed watchdog pick) stays with that plan."
        )
        if updated_consumers:
            return f"Updated references: {', '.join(updated_consumers)}; {kept}"
        return f"References: none moved — {kept}"
    if updated_consumers:
        return f"Updated references: {', '.join(updated_consumers)}"
    return "References: nothing pointed at the old ID (cluster plan map / plan selector) — nothing to update."


def _restored_lineage_line(
    plan_name: str, old_fub_id: int, new_fub_id: int, old_id_still_live: bool, purged: int, lineage_error: str | None
) -> str:
    """Result line of a restore as new plan: what happened to the plan's backups under the old ID."""
    if lineage_error:
        return (
            f"Backup lineage: {ICON_WARNING} not moved from old ID {old_fub_id} to new ID {new_fub_id} "
            f"({lineage_error} — see log)."
        )
    if old_id_still_live:
        return (
            f"Backup lineage: {purged} old snapshot(s) for '{one_line(plan_name)}' removed from old ID {old_fub_id} "
            f"(superseded — the plan now lives at {new_fub_id}; the old ID's OTHER plan is untouched)."
        )
    return f"Backup lineage: moved from old ID {old_fub_id} to new ID {new_fub_id}."


async def _restore_plan_as_new(
    hass: HomeAssistant,
    coordinator: ComexioCoordinator,
    api,
    old_fub_id: int,
    snapshot: dict,
    kind: str,
    slot: int,
    old_id_still_live: bool = False,
    auto_start: bool = True,
) -> None:
    """Recreate a deleted/reassigned plan as a brand-new plan and rebuild it from the snapshot.

    old_id_still_live: True for the identity-mismatch/on_conflict='new_id' case, where
    old_fub_id is occupied by an unrelated live plan rather than genuinely deleted — that
    plan's own backup lineage must stay under its own ID, so the rekey below is skipped.
    auto_start: False leaves the new plan inactive (Comexio creates it that way) instead of
    starting it via run_fup — same as the copy-restore path.
    """
    plan_name = snapshot.get("plan_name", str(old_fub_id))
    t_start = time.monotonic()

    notif_id = _restore_notification_id(coordinator)
    persistent_notification.async_create(
        hass,
        f"Restoring plan '{one_line(plan_name)}' (former ID {old_fub_id}) from {kind}[{slot}] as a new plan — "
        "this can take up to a minute…",
        title=_TITLE_RESTORE_PROGRESS,
        notification_id=notif_id,
    )

    paper, dpi, orientation = _rebuild_paper_format(snapshot)
    new_fub_id = await api.create_fup(plan_name, paper_format=paper, dpi=dpi, orientation=orientation)
    if new_fub_id is None:
        persistent_notification.async_create(
            hass,
            f"Could not create a replacement plan named '{one_line(plan_name)}' (the name may already be in use live, "
            "or the plan was created but its ID could not be read back — see the log). "
            f"Restore of {kind}[{slot}] for the former plan {old_fub_id} was aborted.",
            title=_TITLE_RESTORE_ERR,
            notification_id=notif_id,
        )
        return

    try:
        id_map, connections_created, warnings, block_settings, module_restore = await _rebuild_new_plan(
            api, new_fub_id, snapshot
        )
    except TRANSPORT_ERRORS as exc:
        # Same gap as the copy-restore path closes: without this the "in progress" notification
        # above would stay forever. The backup lineage stays at the old ID — nothing was rekeyed.
        _LOGGER.exception("Function Plan restore as new plan failed while building '%s'", one_line(plan_name))
        persistent_notification.async_create(
            hass,
            f"Restore of {kind}[{slot}] for the former plan {old_fub_id} failed while building '{one_line(plan_name)}' "
            f"(new ID {new_fub_id}): {_error_label(exc)}. The new plan may be partially created — check Comexio Studio "
            "and delete it manually before restoring again.",
            title=_TITLE_RESTORE_ERR,
            notification_id=notif_id,
        )
        return
    # create_fup always creates plans inactive (fub_active="0"); run_fup's very first call
    # therefore routinely reports result=False even though the data payload IS applied — the
    # same Comexio quirk documented for the in-place restore path. run_ok is NOT a success
    # criterion here; the recreated/expected element+connection counts are.
    run_ok, start_error = await _start_new_plan(api, new_fub_id, plan_name, auto_start)
    duration = time.monotonic() - t_start

    purged, updated_consumers, lineage_error, refs_error = await _move_restored_plan_lineage(
        coordinator, plan_name, old_fub_id, new_fub_id, old_id_still_live
    )
    if updated_consumers:
        # Scheduled, not awaited: the reload waits for this restore to release _restore_lock
        # (restores_held_off), so awaiting it here would deadlock.
        hass.async_create_task(_async_reload_after_restore(hass, coordinator), name="comexio_reload_after_restore")

    elem_count = len(snapshot.get("elements", {}))
    conn_count = len(snapshot.get("connections", {}))
    elements_created = len(id_map)
    status = _new_plan_status(snapshot, elements_created, connections_created, warnings, block_settings, module_restore)
    if (lineage_error or refs_error) and status == "OK":
        status = "PARTIAL"
    # Built: a Restore from a watchdog push judges its outcome by this, not by the plan's name.
    coordinator.note_plan_restored_as_new(old_fub_id, plan_name, new_fub_id, complete=status == "OK")

    captured_raw = snapshot.get("captured_at")
    captured_ts = dt_util.parse_datetime(str(captured_raw)) if captured_raw else None
    captured_label = dt_util.as_local(captured_ts).strftime(TIMESTAMP_DISPLAY_FORMAT) if captured_ts else "?"

    activation_line = _new_plan_activation_line(run_ok, auto_start, start_error)
    consumer_line = _restored_references_line(old_fub_id, updated_consumers, refs_error, old_id_still_live)
    lineage_line = _restored_lineage_line(plan_name, old_fub_id, new_fub_id, old_id_still_live, purged, lineage_error)

    msg = (
        f"Plan '{one_line(plan_name)}' restored as a NEW plan (old ID {old_fub_id} → new ID {new_fub_id})\n\n"
        f"Source: {kind}[{slot}], captured {captured_label}\n"
        f"Elements: {elements_created}/{elem_count} recreated\n"
        f"Connections: {connections_created}/{conn_count} recreated\n"
        f"{_block_settings_line(block_settings)}"
        f"{module_configs_line(snapshot, module_restore)}"
        f"Paper: {paper} @ {dpi} DPI, {orientation}{_paper_default_note(snapshot)}\n"
        f"{activation_line}\n\n"
        f"{consumer_line}\n"
        f"{lineage_line}\n\n"
        f"Duration: {duration:.1f}s"
    )
    if warnings:
        shown = warnings[:10]
        msg += "\n\nWarnings:\n" + "\n".join(f"- {w}" for w in shown)
        if len(warnings) > len(shown):
            msg += f"\n… and {len(warnings) - len(shown)} more (see log)"

    _LOGGER.info(
        "Function Plan Restore (new plan): old_fub=%s new_fub=%s status=%s elements=%d connections=%d/%d "
        "block_settings=%s run_ok=%s duration=%.1fs",
        old_fub_id,
        new_fub_id,
        status,
        elements_created,
        connections_created,
        conn_count,
        block_settings,
        run_ok,
        duration,
    )
    persistent_notification.async_create(hass, msg, title=f"Function Plan Restore — {status}", notification_id=notif_id)


async def _restore_plan_as_copy(
    hass: HomeAssistant,
    coordinator: ComexioCoordinator,
    api,
    source_fub_id: int,
    snapshot: dict,
    kind: str,
    slot: int,
    new_plan_name: str,
    auto_start: bool,
) -> None:
    """Restore a snapshot as a brand-new, independent plan — a true copy.

    Unlike _restore_plan_as_new (which supersedes a deleted/reassigned plan's identity: it
    rekeys the backup lineage onto the new ID and repoints any consumers), the source plan
    here is untouched and still live: its backup lineage stays exactly where it is, and no
    consumer (cluster plan_map, 'Plan' selector) is repointed at the copy. The copy
    is not part of any backup lineage yet — it just starts fresh from here on.
    """
    source_name = snapshot.get("plan_name", str(source_fub_id))
    t_start = time.monotonic()

    notif_id = _restore_notification_id(coordinator)
    persistent_notification.async_create(
        hass,
        f"Restoring {kind}[{slot}] of plan '{one_line(source_name)}' as a new copy '{one_line(new_plan_name)}' — "
        "this can take up to a minute…",
        title=_TITLE_RESTORE_PROGRESS,
        notification_id=notif_id,
    )

    paper, dpi, orientation = _rebuild_paper_format(snapshot)
    try:
        new_fub_id = await api.create_fup(new_plan_name, paper_format=paper, dpi=dpi, orientation=orientation)
        if new_fub_id is None:
            persistent_notification.async_create(
                hass,
                f"Could not create plan '{one_line(new_plan_name)}' (the name may already be in use live, "
                "or the plan was created but its ID could not be read back — see the log). "
                f"Copy-restore of {kind}[{slot}] for '{one_line(source_name)}' was aborted.",
                title=_TITLE_RESTORE_ERR,
                notification_id=notif_id,
            )
            return

        # A copy exists from here on, so it is told what it lacks now: a build that fails halfway leaves
        # a partial copy, and the user should still see which blocks were left out on purpose.
        _warn_blocks_omitted(
            hass,
            snapshot,
            coordinator.server_id,
            source_fub_id,
            source_name,
            new_plan_name,
            new_fub_id,
            (kind, slot),
            auto_start,
        )
        id_map, connections_created, warnings, block_settings, module_restore = await _rebuild_new_plan(
            api, new_fub_id, snapshot
        )
    except TRANSPORT_ERRORS as exc:
        # Without this, a connection drop mid-restore leaves the "in progress" notification
        # above stuck forever — the exception propagates past the persistent_notification calls
        # instead of replacing it, even though the restore lock is released either way.
        _LOGGER.exception("Function Plan copy-restore failed while building '%s'", one_line(new_plan_name))
        persistent_notification.async_create(
            hass,
            f"Copy-restore of {kind}[{slot}] for '{one_line(source_name)}' "
            f"failed while building '{one_line(new_plan_name)}': "
            f"{_error_label(exc)}. "
            "The new plan may be partially created — check Comexio Studio and delete it manually if needed.",
            title=_TITLE_RESTORE_ERR,
            notification_id=notif_id,
        )
        return
    # No plan_data payload here: the structure was already built above via individual
    # element/connection calls, not via run_fup.
    run_ok, start_error = await _start_new_plan(api, new_fub_id, new_plan_name, auto_start)
    duration = time.monotonic() - t_start

    elem_count = len(snapshot.get("elements", {}))
    conn_count = len(snapshot.get("connections", {}))
    elements_created = len(id_map)
    status = _new_plan_status(snapshot, elements_created, connections_created, warnings, block_settings, module_restore)

    captured_raw = snapshot.get("captured_at")
    captured_ts = dt_util.parse_datetime(str(captured_raw)) if captured_raw else None
    captured_label = dt_util.as_local(captured_ts).strftime(TIMESTAMP_DISPLAY_FORMAT) if captured_ts else "?"

    activation_line = _new_plan_activation_line(
        run_ok, auto_start, start_error, lacks_blocks=bool(snapshot.get(OMITTED_BLOCKS))
    )

    msg = (
        f"Plan '{one_line(new_plan_name)}' created as a COPY of '{one_line(source_name)}' "
        f"(source ID {source_fub_id} unchanged, new copy ID {new_fub_id})\n\n"
        f"Source: {kind}[{slot}], captured {captured_label}\n"
        f"Elements: {elements_created}/{elem_count} recreated\n"
        f"Connections: {connections_created}/{conn_count} recreated\n"
        f"{_omitted_blocks_line(snapshot)}"
        f"{_block_settings_line(block_settings)}"
        f"{module_configs_line(snapshot, module_restore)}"
        f"Paper: {paper} @ {dpi} DPI, {orientation}{_paper_default_note(snapshot)}\n"
        f"{activation_line}\n\n"
        "Backup lineage: unchanged — snapshots stay with the source plan; the copy starts fresh.\n\n"
        f"Duration: {duration:.1f}s"
    )
    if warnings:
        shown = warnings[:10]
        msg += "\n\nWarnings:\n" + "\n".join(f"- {w}" for w in shown)
        if len(warnings) > len(shown):
            msg += f"\n… and {len(warnings) - len(shown)} more (see log)"

    _LOGGER.info(
        "Function Plan Restore (copy): source_fub=%s new_fub=%s new_name=%s status=%s elements=%d "
        "connections=%d/%d block_settings=%s run_ok=%s auto_start=%s omitted=%d duration=%.1fs",
        source_fub_id,
        new_fub_id,
        one_line(new_plan_name),
        status,
        elements_created,
        connections_created,
        conn_count,
        block_settings,
        run_ok,
        auto_start,
        len(snapshot.get(OMITTED_BLOCKS) or ()),
        duration,
    )
    persistent_notification.async_create(hass, msg, title=f"Function Plan Restore — {status}", notification_id=notif_id)


async def _resolve_restore_params(
    hass: HomeAssistant, call: ServiceCall, coordinator: ComexioCoordinator, api
) -> tuple[int, str, int, str | None] | None:
    """Resolve (fub_id, kind, slot, plan_name_hint) from the call's 'snapshot' or 'fub_id' field.

    Returns None if resolution failed — the error notification has already been shown.
    """
    if snapshot_raw := call.data.get("snapshot"):
        parsed = _parse_snapshot_field(str(snapshot_raw))
        if parsed is None:
            persistent_notification.async_create(
                hass, f"Invalid 'snapshot' value: '{snapshot_raw}'.", title=_TITLE_RESTORE_ERR
            )
            return None
        return parsed
    fub_id, plan_name_hint, resolve_err = await _resolve_restore_target(hass, call, coordinator, api)
    if resolve_err or fub_id is None:
        persistent_notification.async_create(
            hass, resolve_err or "The restore target could not be resolved.", title=_TITLE_RESTORE_ERR
        )
        return None
    kind = str(call.data.get("kind", "auto")).strip().lower()
    slot = int(call.data.get("slot", 0))
    return fub_id, kind, slot, plan_name_hint


async def _resolve_restore_snapshot(
    hass: HomeAssistant, coordinator: ComexioCoordinator, fub_id: int, plan_name: str, kind: str, slot: int
) -> dict[str, Any] | None:
    """Look up the requested snapshot; notifies with the available alternatives if missing."""
    snapshot = await coordinator.function_plan_backup.async_get_snapshot(kind, fub_id, plan_name, slot)
    if snapshot is not None:
        return snapshot
    backups = await coordinator.function_plan_backup.async_list_backups()
    available = [
        f"{kind}[{b['slot']}] {b['captured_at']}"
        for b in backups.get(kind, [])
        if b["fub_id"] == fub_id and b.get("plan_name") == plan_name
    ]
    persistent_notification.async_create(
        hass,
        f"No snapshot found for plan '{one_line(plan_name)}' (fub {fub_id}, kind={kind}, slot={slot}).\n"
        f"Available {kind} snapshots: {', '.join(available) if available else 'none'}",
        title=_TITLE_RESTORE_ERR,
    )
    return None


_ACCEPT_UNVERIFIED_HINT = "Check the preview, then restore with 'accept_unverified_blocks: true' to restore it anyway."
_OMIT_HINT = (
    "To get a copy without these blocks and the connections that end at them, restore with "
    "'as_copy: true' and 'omit_unresolved_blocks: true'."
)
_OMITTED_NOTICE_LINES = 10  # lines of the omitted blocks one notice names; the log has them all
# Why a block is left out: missing, or ambiguous (the stored block id fits more than one block Comexio has)
_OMITTED_REASON = "that Comexio no longer has (or has more than one of)"


class _BlockOptIns(NamedTuple):
    """The two choices a restore makes about logic blocks that cannot be placed as the backup has them."""

    accept_unverified: bool
    omit_unresolved: bool
    expected_hash: str | None = None  # the hash of the backup the caller reviewed; another one is refused


def _expected_hash(call: ServiceCall) -> str | None:
    """The hash of the backup the caller reviewed; none when the field is absent or blank."""
    return str(call.data.get("expected_hash") or "").strip() or None


def _refuse_changed_backup(
    hass: HomeAssistant, snapshot: dict[str, Any], expected_hash: str | None, plan_name: str, kind: str, slot: int
) -> bool:
    """True (user told, nothing touched) when the slot no longer holds the backup the caller reviewed.

    The plan card's restore dialog names the blocks a copy would leave out; a backup rotating into
    the slot (or a catalog change that resolves the blocks otherwise) after that must not be cut
    by what the user was shown for another one.
    """
    if expected_hash is None or snapshot_identity(snapshot) == expected_hash:
        return False
    _LOGGER.warning(
        "Function Plan Restore of '%s' %s[%s] refused: the backup is not the one that was reviewed",
        one_line(plan_name),
        one_line(kind),
        slot,
    )
    persistent_notification.async_create(
        hass,
        f"The backup {one_line(kind)}[{slot}] of '{one_line(plan_name)}' is not the one the restore dialog showed — "
        "a newer backup took its place, or the logic blocks of Comexio changed meanwhile. Nothing was changed. "
        "Open the restore dialog again.",
        title=_TITLE_RESTORE_ERR,
    )
    return True


def _problem_lines(check: dict[str, Any]) -> str:
    return "\n".join(f"- {line}" for line in check["problems"])


def _block_ids_restore_error(snapshot: dict[str, Any], accept_unverified: bool) -> str | None:
    """Why the snapshot's logic blocks can't be restored on today's catalog, or None.

    A block without a unique live counterpart always blocks (a restore would build a wrong or
    unknown block). Blocks that can't be checked — unknown at capture, not backfilled yet, no
    verified catalog, or backfilled with wires that don't fit today's blocks — need
    accept_unverified_blocks (see function_plan_block_keys.block_check) — a field of its own,
    since the plan card always confirms the restore of a deleted plan. The plan card sends it when
    its restore dialog showed these problems (backup selector attribute block_check).
    """
    check = block_check(snapshot)
    if check is None:
        return None
    if check["status"] == CHECK_UNRESOLVED:
        return (
            f"Restore refused: {len(check['problems'])} logic block(s) of this backup have no unique matching "
            "block on Comexio today (block ids shift after an app install or firmware update):\n"
            f"{_problem_lines(check)}\n{_OMIT_HINT}"
        )
    if check["status"] == CHECK_UNVERIFIED and not accept_unverified:
        return (
            "Restore refused: the logic blocks of this backup cannot be checked against today's blocks on "
            "Comexio (block ids shift after an app install or firmware update, and this backup may be "
            f"older than the last shift):\n{_problem_lines(check)}\n{_ACCEPT_UNVERIFIED_HINT}"
        )
    return None


def _log_block_ids_trust(snapshot: dict[str, Any], plan_name: str, accept_unverified: bool) -> None:
    """Leave a trace when a restore runs on block ids that are not exactly known."""
    status = (block_check(snapshot) or {}).get("status")
    if accept_unverified and status == CHECK_UNVERIFIED:
        _LOGGER.warning("Function Plan Restore of '%s': restoring unverified block ids (accepted)", one_line(plan_name))
    elif status == CHECK_PLAUSIBLE:
        _LOGGER.warning(
            "Function Plan Restore of '%s': block ids derived from today's catalog (backup predates the last "
            "block-id change, wiring fits) — check the restored plan",
            one_line(plan_name),
        )


def _warn_firmware_differs(
    hass: HomeAssistant, snapshot: dict[str, Any], server_id: str, fub_id: int, plan_name: str, live: str | None
) -> None:
    """Warn (log + notification, the restore goes on) when the backup was taken on another Comexio firmware.

    Block ids are already translated to today's catalog (resolve_block_ids); what a firmware
    update changed in a block's behaviour or settings is not, so the user should check the plan.
    Silent when either version is unknown (snapshots stored before the stamp, no poll yet).
    """
    stored = snapshot.get(SNAPSHOT_COMEXIO_VERSION)
    if not stored or not live or str(stored) == str(live):
        return
    message = (
        f"The backup of '{one_line(plan_name)}' was taken on Comexio firmware {stored}, Comexio now runs {live}. "
        "Once restored, check the plan's blocks and their values."
    )
    _LOGGER.warning("Function Plan Restore: %s", message)
    # One notification per backup (server + fub_id + plan name, the backup's own key): a re-run
    # replaces it instead of stacking, another plan or server keeps its own.
    persistent_notification.async_create(
        hass,
        message,
        title=_TITLE_RESTORE_FIRMWARE,
        notification_id=f"comexio_restore_firmware_{server_id}_{fub_id}_{plan_name}",
    )


def _omitted_blocks_line(snapshot: dict[str, Any]) -> str:
    """The line of a copy's result that says logic blocks were left out ('' when none were)."""
    if not (omitted := snapshot.get(OMITTED_BLOCKS)):
        return ""
    return f"Left out: {len(omitted)} logic block(s) {_OMITTED_REASON}, with their connections (see the notice)\n"


def _hold_back_auto_start(call: ServiceCall, snapshot: dict[str, Any], plan_name: str, auto_start: bool) -> bool:
    """auto_start of a restore: off for a copy that lacks blocks, unless the caller asked for it by name.

    A plan whose elements lost their inputs would run against the building before anyone read the
    notice. The default of the flag is "on", so only a call that does not pass it is held back.
    """
    if not (auto_start and snapshot.get(OMITTED_BLOCKS) and "auto_start" not in call.data):
        return auto_start
    _LOGGER.info(
        "Function Plan Restore of '%s': the copy lacks logic blocks, so it is not started "
        "(pass auto_start to start it)",
        one_line(plan_name),
    )
    return False


def _omitted_notification_id(
    server_id: str, fub_id: int, plan_name: str, copy_fub_id: int, backup: tuple[str, int]
) -> str:
    """Id of the notice for one copy (server, plan, copy's plan id, kind, slot), safe against names with the delimiter.

    Joined with underscores, (server "a", fub 1, plan "2_x") and (server "a_1", fub 2, plan "x") would
    be one id; the digest of the JSON list keeps every part apart and the id free of a plan's characters.
    The copy is told apart by its plan id, not its name: a copy can be renamed and its old name taken by
    the next copy of the same backup. So a later copy never replaces another copy's notice, and a copy
    that leaves no block out takes none down; a notice stays until the user dismisses it.
    """
    identity = json.dumps([server_id, fub_id, plan_name, copy_fub_id, *backup])
    return f"comexio_restore_omitted_{hashlib.sha256(identity.encode()).hexdigest()[:24]}"


def _warn_blocks_omitted(
    hass: HomeAssistant,
    snapshot: dict[str, Any],
    server_id: str,
    fub_id: int,
    plan_name: str,
    copy_name: str,
    copy_fub_id: int,
    backup: tuple[str, int],
    auto_start: bool,
) -> None:
    """Warn (log + notification, the restore goes on) which logic blocks the copy is built without.

    Called as soon as the copy exists, before its structure is built, so a build that fails halfway
    still leaves the list. Silent when the snapshot left nothing out. The lines come from
    omitted_block_lines, which keep ids, keys and names on one line each; the notification names
    the first ones, the log all.
    The notification is one per copy (see _omitted_notification_id): a copy of the same backup that
    leaves no block out posts nothing and leaves the warning of an earlier copy standing, as that
    copy still lacks its blocks. backup is the (kind, slot) the snapshot came from.
    """
    if not (omitted := snapshot.get(OMITTED_BLOCKS)):
        return
    lines = omitted_block_lines(omitted)
    _LOGGER.warning(
        "Function Plan Restore of '%s' (fub=%s): %d logic block(s) left out of the copy '%s' (fub=%s):\n%s",
        one_line(plan_name),
        fub_id,
        len(lines),
        one_line(copy_name),
        copy_fub_id,
        "\n".join(lines),
    )
    shown = lines[:_OMITTED_NOTICE_LINES]
    message = (
        f"The copy '{one_line(copy_name)}' of '{one_line(plan_name)}' is built without {len(lines)} logic "
        f"block(s) {_OMITTED_REASON}, and without the connections that end at them:\n"
        + "\n".join(f"- {line}" for line in shown)
    )
    if len(lines) > len(shown):
        message += f"\n… and {len(lines) - len(shown)} more (see log)"
    message += "\nCheck the copy before relying on it: an element that lost its input needs a new wire."
    if not auto_start:
        message += " It was not started."
    persistent_notification.async_create(
        hass,
        message,
        title=_TITLE_RESTORE_OMITTED,
        notification_id=_omitted_notification_id(server_id, fub_id, plan_name, copy_fub_id, backup),
    )


async def _load_restorable_snapshot(
    hass: HomeAssistant,
    coordinator: ComexioCoordinator,
    fub_id: int,
    plan_name: str,
    kind: str,
    slot: int,
    opt_ins: _BlockOptIns,
) -> dict[str, Any] | None:
    """The backup snapshot to restore, or None (already reported) if it is missing or its blocks cannot be placed.

    With omit_unresolved the blocks Comexio no longer has are cut out first (the caller allows that
    for a copy only), so what the block check judges is what the copy will be built from.
    """
    snapshot = await _resolve_restore_snapshot(hass, coordinator, fub_id, plan_name, kind, slot)
    if snapshot is None or _refuse_changed_backup(hass, snapshot, opt_ins.expected_hash, plan_name, kind, slot):
        return None
    accept_unverified = opt_ins.accept_unverified
    if opt_ins.omit_unresolved:
        cut = omit_unresolved_blocks(snapshot)
        if cut is snapshot:
            _LOGGER.info(
                "Function Plan Restore of '%s' (fub=%s): omit_unresolved_blocks is set, but %s — nothing is left out",
                one_line(plan_name),
                fub_id,
                "the blocks of this backup could not be checked (keys or catalog unavailable)"
                if snapshot.get(BLOCK_IDS_UNCHECKED)
                else "no block of this backup was found missing or ambiguous",
            )
        snapshot = cut
    if block_error := _block_ids_restore_error(snapshot, accept_unverified):
        _LOGGER.warning(
            "Function Plan Restore of '%s' (fub=%s) %s[%s]: %s", one_line(plan_name), fub_id, kind, slot, block_error
        )
        persistent_notification.async_create(hass, block_error, title=_TITLE_RESTORE_ERR)
        return None
    _log_block_ids_trust(snapshot, plan_name, accept_unverified)
    return snapshot


def _is_named_plan(key: str, plan: Any) -> bool:
    """A $Fubs entry is a plan dict with a str Name, filed under its own Id.

    The key must be a plan id as str(fub_id) spells it, also for an entry that carries no Id
    itself — under any other key the lookup by id would miss a plan that still runs.
    """
    return (
        isinstance(plan, dict)
        and isinstance(plan.get("Name"), str)
        and isinstance(key, str)
        and key.isascii()
        and key.isdecimal()
        and (key == "0" or not key.startswith("0"))
        and str(plan.get("Id", key)) == key
    )


def _plan_list_entry(page: dict[str, Any], fub_id: int) -> tuple[dict[str, Any] | None, str | None]:
    """fub_id's entry in a fetched page's plan list ($Fubs), or (None, why) if the list is not safely read.

    aiocomexio decodes an empty plan list (PHP's []) to {}. Only a map of plan dicts that all carry
    a name, each under its own id, counts as read — in anything else a missing, null, nameless or
    misfiled entry could hide a plan that still runs. An empty name is still a name: it only
    differs from the backup's and then goes through the identity check, which needs confirm.
    """
    fubs = page.get("Fubs")
    if fubs is None:
        if page:  # an empty page: get_raw_config already logged why it was not read
            _LOGGER.warning("Function Plan Restore: the Comexio page carries no plan list ($Fubs)")
        return None, _PLAN_LIST_UNREAD
    if not isinstance(fubs, dict):
        _LOGGER.warning("Function Plan Restore: unexpected plan list ($Fubs is a %s)", type(fubs).__name__)
        return None, _PLAN_LIST_UNEXPECTED
    if unexpected := {key: plan for key, plan in fubs.items() if not _is_named_plan(key, plan)}:
        _LOGGER.warning(
            "Function Plan Restore: unexpected plan list while looking for fub %s "
            "(%d of %d entries are no named plan under its id): %.200r",
            fub_id,
            len(unexpected),
            len(fubs),
            unexpected,
        )
        return None, _PLAN_LIST_UNEXPECTED
    return fubs.get(str(fub_id)), None


async def _fetch_live_plan(api, fub_id: int, as_copy: bool) -> tuple[dict[str, Any] | None, str | None]:
    """fub_id's entry in a fresh plan list ($Fubs) — api.fub_data may be up to one poll interval stale.

    The in-place decision (does the plan still exist, under what name?) must not be made on
    stale data; the fetch also refreshes api.comexio_version, so the firmware check sees an
    update since the last poll. Returns (entry or None if the plan is gone, None), or
    (None, why) when the list or the entry could not be read: an in-place restore must stop
    then — an unread entry looks like a deleted plan, and confirm would rebuild a plan that
    still runs. A copy only needs the version and goes on (it reports its own errors); its
    firmware check then may use the last polled version.
    """
    error: str | None
    try:
        page = await api.get_raw_config()
    except (aiohttp.ClientError, TimeoutError, ComexioConnectionError) as err:
        _LOGGER.warning("Function Plan Restore: the plan list could not be read: %r", err)
        error = f"Comexio is not reachable ({_error_label(err)}) — try again once it responds"
    else:
        entry, error = _plan_list_entry(page, fub_id)
        if error is None:
            return entry, None
    if as_copy:
        _LOGGER.warning(
            "Function Plan Restore: %s — the firmware check may use the version from the last poll (%s)",
            error,
            api.comexio_version,
        )
        return None, None
    return None, error


def _refuse_restore_over_returned_plan(
    hass: HomeAssistant, coordinator: ComexioCoordinator, fub_id: int, plan_name: str
) -> bool:
    """True (user told) when a deleted plan's Restore finds a plan of its name back under its ID.

    That Restore (watchdog push or repair) builds a new plan; it never overwrites the plan back there.
    """
    if not coordinator.vanished_restore_running(fub_id, plan_name):
        return False
    # The Restore that runs this judges its outcome by it: the plan is back, not "restore failed".
    coordinator.note_vanished_plan_back(fub_id, plan_name)
    _LOGGER.warning(
        "Function Plan Restore of deleted plan '%s' (fub=%s) not run: a plan of that name is back under its ID",
        one_line(plan_name),
        fub_id,
    )
    persistent_notification.async_create(
        hass,
        f"'{one_line(plan_name)}' (ID {fub_id}) is back in Comexio, so it was not restored over it. "
        "Nothing was changed.",
        title=_TITLE_RESTORE_ERR,
    )
    return True


async def _resolve_restore_conflict(
    hass: HomeAssistant,
    coordinator: ComexioCoordinator,
    api,
    fub_id: int,
    snapshot: dict[str, Any],
    kind: str,
    slot: int,
    live_fub: dict[str, Any] | None,
    live_name: str | None,
    snapshot_name: str,
    on_conflict: str,
    confirm: bool,
    auto_start: bool,
) -> bool:
    """Handle an identity-mismatch conflict. Returns True if the caller should stop here."""
    if not confirm:
        persistent_notification.async_create(
            hass,
            _restore_conflict_message(fub_id, snapshot_name, live_name, on_conflict),
            title=_TITLE_RESTORE_ERR,
        )
        return True
    if live_fub is None or on_conflict != "force_override":
        await _restore_plan_as_new(
            hass,
            coordinator,
            api,
            fub_id,
            snapshot,
            kind,
            slot,
            old_id_still_live=live_fub is not None,
            auto_start=auto_start,
        )
        return True
    # force_override on an identity mismatch: fall through and deliberately
    # overwrite the plan that now occupies this fub_id.
    return False


async def _handle_function_plan_restore(hass: HomeAssistant, call: ServiceCall):
    """Restore a function plan from a stored backup snapshot.

    Branches on the CURRENT live state of the snapshot's fub_id:
    - free (plan deleted) → always rebuilt as a new plan (see _restore_plan_as_new).
    - live under the SAME name → normal in-place restore via run_fup (unchanged, safe path).
    - live under a DIFFERENT name (ID reused by an unrelated plan) → identity mismatch;
      requires explicit `confirm: true` plus `on_conflict` ('new_id' rebuilds separately,
      'force_override' overwrites the live plan anyway).
    """
    from aiocomexio.function_plan import plan_hash

    ctx = await _async_get_service_context(hass, call, _TITLE_RESTORE_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return
    coordinator, api, _unused_fub_id = ctx

    if coordinator.first_poll_pending:
        # The plan list is not read yet (async_run_first_poll).
        _LOGGER.warning("Function Plan Restore not started: Comexio is still being read after the start")
        persistent_notification.async_create(hass, FIRST_POLL_RUNNING_MSG, title=_TITLE_RESTORE_ERR)
        return

    # A sync, an uninstall cleanup and a plan edit write into function plans too, and a reload closes
    # the API session: none may overlap a restore (they refuse to start while one runs, see
    # restores_held_off and refuse_while_plans_busy). From the check to the lock below runs no await.
    if (
        coordinator._restore_lock.locked()
        or coordinator._sync_lock.locked()
        or coordinator.in_sync
        or coordinator.plan_edits_running
        or coordinator.unloading
    ):
        _LOGGER.warning("Function Plan Restore not started — a restore, sync, cleanup, reload or plan edit is running")
        persistent_notification.async_create(
            hass,
            "A restore, sync, Web-IO range check, uninstall cleanup, integration reload, function plan edit "
            "(sort, stop, activate, connect, marker delete, bus-load cascade) or backup deletion is running — "
            "please wait for it to finish before starting a restore.",
            title=_TITLE_RESTORE_ERR,
            # Not the running restore's own id: that would overwrite its progress notice.
            notification_id=f"comexio_function_plan_restore_blocked_{coordinator.server_id}",
        )
        return

    async with coordinator._restore_lock:
        # Fire an immediate coordinator update so the backup-select entity's
        # 'restore_in_progress' attribute (select.py) reaches every dashboard card instance
        # right away — a card only disables its OWN restore button on click, so a second
        # card instance (or a stale browser tab) needs this push to grey out too, instead
        # of relying solely on the lock rejection above.
        coordinator.async_update_listeners()
        try:
            # No auto backup while a restore rewrites or rebuilds a plan: in place it would store the
            # restored content next to the snapshot async_mark_restored promotes, for a new plan or a
            # copy a half-built plan — each pushing an older entry out of the auto slots.
            with coordinator.pause_auto_backup():
                await _run_function_plan_restore(hass, call, coordinator, api, plan_hash)
        except asyncio.CancelledError:
            # Home Assistant stopping or the service call cancelled: the restore ends here too.
            _post_restore_aborted(hass, coordinator, "The restore was cancelled")
            raise
        except Exception as exc:
            # The restore paths catch connection errors themselves; anything else (a closed API
            # session, an unexpected response) would leave their "in progress" notification
            # stuck forever and the half-built plan unreported. Re-raised so the service call
            # fails too (HA logs it with the traceback). Only the type: the message of e.g. a
            # response error carries the request URL, which every notification viewer would see.
            _post_restore_aborted(
                hass,
                coordinator,
                f"The restore failed unexpectedly ({_error_label(exc)})",
            )
            raise
        finally:
            coordinator.async_update_listeners()
    # Outside the guard above: a failing services.yaml rewrite must not replace the restore's
    # posted result with "failed unexpectedly" (the service call still fails and logs it).
    await _refresh_service_descriptions(hass)


def _restore_identity_conflict(
    snapshot: dict[str, Any], fub_id: int, live_fub: dict[str, Any] | None
) -> tuple[bool, str, str | None]:
    """Whether the plan at fub_id is gone or carries another name than the snapshot's, plus both names."""
    snapshot_name = snapshot.get("plan_name", str(fub_id))
    live_name = live_fub.get("Name") if live_fub else None
    return live_fub is None or live_name != snapshot_name, snapshot_name, live_name


def _refuse_copy_options(
    hass: HomeAssistant, fub_id: int, plan_name: str, as_copy: bool, new_plan_name: str, omit_unresolved: bool
) -> bool:
    """True (user told, nothing touched) when the copy options of a restore do not fit together.

    A copy needs a name, and only a copy may leave blocks out: the plan that is live now is never
    rebuilt without a block.
    """
    if as_copy and not new_plan_name:
        persistent_notification.async_create(
            hass, "A name is required for 'Restore as copy' ('new_plan_name').", title=_TITLE_RESTORE_ERR
        )
        return True
    if omit_unresolved and not as_copy:
        _LOGGER.warning(
            "Function Plan Restore of '%s' (fub=%s) refused: omit_unresolved_blocks needs as_copy",
            one_line(plan_name),
            fub_id,
        )
        persistent_notification.async_create(
            hass,
            "'omit_unresolved_blocks' only works together with 'Restore as copy' ('as_copy'): the plan that is "
            "live now is never rebuilt without blocks. Nothing was changed.",
            title=_TITLE_RESTORE_ERR,
        )
        return True
    return False


async def _resolve_restore_identity(
    hass: HomeAssistant, coordinator: ComexioCoordinator, fub_id: int, plan_name_hint: str | None
) -> str | None:
    """The plan name a restore acts on, or None when the identity is ambiguous (the reason is notified)."""
    plan_name, identity_err = await _resolve_backup_identity(coordinator, fub_id, plan_name_hint)
    if identity_err or plan_name is None:
        persistent_notification.async_create(
            hass, identity_err or f"No plan identity for fub {fub_id}.", title=_TITLE_RESTORE_ERR
        )
        return None
    return plan_name


async def _run_function_plan_restore(
    hass: HomeAssistant, call: ServiceCall, coordinator: ComexioCoordinator, api, plan_hash
) -> None:
    """Body of _handle_function_plan_restore, run while holding coordinator._restore_lock."""
    resolved = await _resolve_restore_params(hass, call, coordinator, api)
    if resolved is None:
        return
    fub_id, kind, slot, plan_name_hint = resolved

    plan_name = await _resolve_restore_identity(hass, coordinator, fub_id, plan_name_hint)
    if plan_name is None:
        return

    on_conflict = str(call.data.get("on_conflict", "new_id")).strip().lower()
    confirm = service_flag(call, "confirm", False)
    as_copy = service_flag(call, "as_copy", False)
    new_plan_name = str(call.data.get("new_plan_name", "")).strip()
    auto_start = service_flag(call, "auto_start", True)
    accept_unverified = service_flag(call, "accept_unverified_blocks", False)
    omit_unresolved = service_flag(call, "omit_unresolved_blocks", False)
    _LOGGER.info(
        "Function Plan Restore: fub_id=%s plan_name=%s kind=%s slot=%s on_conflict=%s confirm=%s "
        "as_copy=%s new_plan_name=%s auto_start=%s accept_unverified_blocks=%s omit_unresolved_blocks=%s",
        fub_id,
        one_line(plan_name),
        kind,
        slot,
        on_conflict,
        confirm,
        as_copy,
        one_line(new_plan_name),
        auto_start,
        accept_unverified,
        omit_unresolved,
    )
    if _refuse_copy_options(hass, fub_id, plan_name, as_copy, new_plan_name, omit_unresolved):
        return

    snapshot = await _load_restorable_snapshot(
        hass,
        coordinator,
        fub_id,
        plan_name,
        kind,
        slot,
        _BlockOptIns(accept_unverified, omit_unresolved, _expected_hash(call)),
    )
    if snapshot is None:
        return

    if not await api.login():
        persistent_notification.async_create(hass, login_failed_message(api), title=_TITLE_RESTORE_ERR)
        return

    live_fub, fetch_error = await _fetch_live_plan(api, fub_id, as_copy)
    if fetch_error:
        _LOGGER.warning("Function Plan Restore of '%s' (fub=%s) aborted: %s", one_line(plan_name), fub_id, fetch_error)
        persistent_notification.async_create(
            hass,
            f"Restore of '{one_line(plan_name)}' aborted: {fetch_error}. Nothing was changed.",
            title=_TITLE_RESTORE_ERR,
        )
        return

    def warn_firmware() -> None:
        _warn_firmware_differs(hass, snapshot, coordinator.server_id, fub_id, plan_name, api.comexio_version)

    if as_copy:
        # The source plan is never touched here — no conflict/identity check applies.
        warn_firmware()
        auto_start = _hold_back_auto_start(call, snapshot, plan_name, auto_start)
        await _restore_plan_as_copy(hass, coordinator, api, fub_id, snapshot, kind, slot, new_plan_name, auto_start)
        return

    if live_fub is not None:
        api.update_fub_cache_entry(fub_id, live_fub)  # keep the cache fresh for _restore_plan_in_place's reads
    conflict, snapshot_name, live_name = _restore_identity_conflict(snapshot, fub_id, live_fub)
    if not conflict and _refuse_restore_over_returned_plan(hass, coordinator, fub_id, snapshot_name):
        return
    # A conflict without confirm stops the restore (_resolve_restore_conflict) — no warning then.
    if confirm or not conflict:
        warn_firmware()

    if conflict and await _resolve_restore_conflict(
        hass,
        coordinator,
        api,
        fub_id,
        snapshot,
        kind,
        slot,
        live_fub,
        live_name,
        snapshot_name,
        on_conflict,
        confirm,
        auto_start,
    ):
        return

    await _restore_plan_in_place(
        hass,
        coordinator,
        api,
        fub_id,
        snapshot,
        kind,
        slot,
        plan_hash,
        identity_was_mismatched=conflict,
        auto_start=auto_start,
    )


async def _delete_one_snapshot(hass: HomeAssistant, coordinator: ComexioCoordinator, snapshot_raw: str) -> str | None:
    """Delete the single snapshot named by the call's 'snapshot' field.

    Returns the result message, or None on error (the notification has already been shown).
    """
    parsed = _parse_snapshot_field(str(snapshot_raw))
    if parsed is None:
        persistent_notification.async_create(
            hass, f"Invalid 'snapshot' value: '{snapshot_raw}'.", title=_TITLE_DELETE_BACKUPS_ERR
        )
        return None
    fub_id, kind, slot, plan_name_hint = parsed
    plan_name, identity_err = await _resolve_backup_identity(coordinator, fub_id, plan_name_hint)
    if plan_name is None:  # exactly when identity_err is set
        persistent_notification.async_create(hass, str(identity_err), title=_TITLE_DELETE_BACKUPS_ERR)
        return None
    manager = coordinator.function_plan_backup
    deleted = await manager.async_delete_snapshot(kind, fub_id, plan_name, slot)
    if deleted and not manager.plan_backups_for_identity_sync(fub_id, plan_name):
        delete_orphaned_backup_issue(hass, coordinator.server_id, fub_id, plan_name)
    if deleted:
        return f"Deleted snapshot {kind}[{slot}] for plan '{one_line(plan_name)}' (fub {fub_id})."
    return f"No snapshot found at {kind}[{slot}] for plan '{one_line(plan_name)}' (fub {fub_id}) — nothing deleted."


async def _delete_plan_backups_by_fub_id(
    hass: HomeAssistant, coordinator: ComexioCoordinator, fub_id_raw: str
) -> str | None:
    """Delete all snapshots of the plan named by the call's 'fub_id' field.

    Returns the result message, or None on error (the notification has already been shown).
    """
    split = _split_plan_field(str(fub_id_raw))
    if split is None:
        persistent_notification.async_create(
            hass, f"Invalid 'fub_id' value: '{fub_id_raw}'.", title=_TITLE_DELETE_BACKUPS_ERR
        )
        return None
    fub_id, plan_name_hint = split
    plan_name, identity_err = await _resolve_backup_identity(coordinator, fub_id, plan_name_hint)
    if plan_name is None:  # exactly when identity_err is set
        persistent_notification.async_create(hass, str(identity_err), title=_TITLE_DELETE_BACKUPS_ERR)
        return None
    count = await coordinator.function_plan_backup.async_delete_plan_backups(fub_id, plan_name)
    delete_orphaned_backup_issue(hass, coordinator.server_id, fub_id, plan_name)
    if count:
        return f"Deleted all {count} snapshot(s) for plan '{one_line(plan_name)}' (fub {fub_id})."
    return f"No stored snapshots for plan '{one_line(plan_name)}' (fub {fub_id}) — nothing deleted."


async def _handle_function_plan_delete_backups(hass: HomeAssistant, call: ServiceCall):
    """Delete stored function plan backup snapshots — one snapshot, one plan's, or all of them.

    Pick ONE of "snapshot" (deletes just that one snapshot) or "fub_id" (deletes ALL
    snapshots of that plan, auto + change). Leave both empty to wipe every stored backup
    for every plan on this instance — new ones are rebuilt automatically starting with
    the next backup cycle / next change. Local storage only, no Comexio API call needed.
    """
    ctx = await _async_get_service_context(hass, call, _TITLE_DELETE_BACKUPS_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return
    coordinator, _api, _unused_fub_id = ctx

    if not service_flag(call, "confirm", False):
        persistent_notification.async_create(
            hass, "Nothing deleted — 'confirm' must be enabled.", title=_TITLE_DELETE_BACKUPS_ERR
        )
        return

    if _refuse_backup_change_while_restoring(hass, coordinator, _TITLE_DELETE_BACKUPS_ERR):
        return
    # No await since the check: a restore starting from here on refuses until the deletion ends.
    with coordinator.plan_edit():
        msg = await _delete_requested_backups(hass, call, coordinator)
    if msg is None:
        return

    _LOGGER.info("Function Plan Delete Backups: %s", msg)
    coordinator.async_update_listeners()  # refresh the backup-summary diagnostic sensor
    await _refresh_service_descriptions(hass)
    persistent_notification.async_create(hass, msg, title="Function Plan Delete Backups")


def _refuse_backup_change_while_restoring(hass: HomeAssistant, coordinator: ComexioCoordinator, title: str) -> bool:
    """Whether a restore runs or the entry unloads — then notify and return True.

    A restore moves and marks backups, and a deletion or keep decision meanwhile could be undone on
    disk. Once the unload has waited for the running plan edits (async_wait_before_unload), a change
    starting after it would still write the backup store while the entry is torn down.
    """
    if coordinator.unloading:
        reason = "the integration is reloading or unloading"
        msg = "The Comexio integration is reloading or unloading. Please try again once it has finished."
    elif coordinator._restore_lock.locked():
        reason = "a function plan restore is running"
        msg = "A function plan restore is running — it moves and marks backups. Please try again once it has finished."
    else:
        return False
    _LOGGER.warning("[%s] %s not started — %s", coordinator.server_id, title, reason)
    persistent_notification.async_create(hass, msg, title=title)
    return True


async def _delete_requested_backups(
    hass: HomeAssistant, call: ServiceCall, coordinator: ComexioCoordinator
) -> str | None:
    """The deletion of _handle_function_plan_delete_backups; its result message (None: reported already)."""
    snapshot_raw = call.data.get("snapshot")
    fub_id_raw = call.data.get("fub_id")
    if snapshot_raw:
        return await _delete_one_snapshot(hass, coordinator, snapshot_raw)
    if fub_id_raw not in (None, ""):
        return await _delete_plan_backups_by_fub_id(hass, coordinator, fub_id_raw)
    count = await coordinator.function_plan_backup.async_delete_all_backups()
    delete_all_orphaned_backup_issues(hass, coordinator.server_id)
    return (
        f"Deleted ALL {count} stored snapshot(s) across ALL plans on this instance.\n"
        "Fresh backups will be created automatically starting with the next backup cycle / next change."
    )


async def _handle_function_plan_purge_orphaned_backups(hass: HomeAssistant, call: ServiceCall):
    """Delete backup snapshots (auto + change) of plans that no longer exist live in Comexio.

    Only orphaned identities (fub_id/plan_name pairs whose plan was deleted directly in
    Comexio Studio) are ever touched, and only once their newest snapshot is older than
    the configured retention (Options → Function Plan, default 6 months), or of any age with
    include_recent — a live plan's
    backups are never purged, no matter how old, and neither are kept ones. The periodic
    backup cycle never deletes; it raises an orphaned_plan_backups repair per expired plan
    instead, so this service is the bulk "delete them all" shortcut. Local storage only, no
    Comexio API call needed.
    """
    ctx = await _async_get_service_context(
        hass, call, _TITLE_PURGE_ORPHANED_BACKUPS_ERR, resolve_plan=False, do_login=False
    )
    if ctx is None:
        return
    coordinator, _api, _unused_fub_id = ctx

    if not service_flag(call, "confirm", False):
        persistent_notification.async_create(
            hass, "Nothing purged — 'confirm' must be enabled.", title=_TITLE_PURGE_ORPHANED_BACKUPS_ERR
        )
        return
    if (live_plans := coordinator.live_plan_list()) is None:
        persistent_notification.async_create(hass, _PLAN_LIST_UNAVAILABLE, title=_TITLE_PURGE_ORPHANED_BACKUPS_ERR)
        return

    retention_months = coordinator.config_entry.options.get(
        CONF_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS, DEFAULT_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS
    )
    include_recent = service_flag(call, "include_recent", False)
    _LOGGER.info("Function Plan Purge Orphaned Backups: called (include_recent=%s)", include_recent)
    if _refuse_backup_change_while_restoring(hass, coordinator, _TITLE_PURGE_ORPHANED_BACKUPS_ERR):
        return
    # include_recent: every orphan, however young — its newest snapshot is older than now.
    cutoff = dt_util.utcnow() if include_recent else retention_cutoff(int(retention_months))
    age = "of any age" if include_recent else f"older than {retention_months} month(s)"
    # No await since the check: a restore starting from here on refuses until the purge ends.
    with coordinator.plan_edit():
        purged = await coordinator.function_plan_backup.async_purge_orphaned(live_plans, cutoff=cutoff)
    for plan in purged:
        delete_orphaned_backup_issue(hass, coordinator.server_id, plan["fub_id"], plan["plan_name"])
    total = sum(p["removed"] for p in purged)
    msg = (
        f"Purged {total} snapshot(s) across {len(purged)} orphaned plan(s) ({age})."
        if purged
        else f"No orphaned plan backups {age} found — nothing purged."
    )

    _LOGGER.info("Function Plan Purge Orphaned Backups: %s", msg)
    coordinator.async_update_listeners()  # refresh the backup-summary diagnostic sensor
    await _refresh_service_descriptions(hass)
    persistent_notification.async_create(hass, msg, title="Function Plan Purge Orphaned Backups")


async def _apply_keep_decision(
    hass: HomeAssistant, coordinator: ComexioCoordinator, fub_id: int, plan_name: str, keep: bool
) -> str:
    """Keep (or stop keeping) a deleted plan's backups; returns the result message."""
    manager = coordinator.function_plan_backup
    if keep:
        newly_kept = await manager.async_keep_orphaned(fub_id, plan_name)
        delete_orphaned_backup_issue(hass, coordinator.server_id, fub_id, plan_name)
        return (
            f"Keeping the backups of deleted plan '{one_line(plan_name)}' (fub {fub_id}) — they are no longer purged."
            if newly_kept
            else f"The backups of deleted plan '{one_line(plan_name)}' (fub {fub_id}) are kept already — "
            "nothing changed."
        )
    if await manager.async_unkeep_orphaned(fub_id, plan_name):
        return (
            f"No longer keeping the backups of deleted plan '{one_line(plan_name)}' (fub {fub_id}) — you are asked "
            "about them again once the retention period has passed."
        )
    return f"The backups of deleted plan '{one_line(plan_name)}' (fub {fub_id}) were not kept — nothing changed."


async def _handle_function_plan_keep_backups(hass: HomeAssistant, call: ServiceCall):
    """Keep (or stop keeping) the backups of a deleted function plan.

    Same decision as the "Keep backups" choice of the orphaned_plan_backups repair: a kept
    plan is never asked about again and never purged. keep=false takes that decision back
    (plan card's orphaned-plans view), so the repair returns once the retention has passed.
    Local storage only, no Comexio API call needed.
    """
    ctx = await _async_get_service_context(hass, call, _TITLE_KEEP_BACKUPS_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return
    coordinator, _api, _unused_fub_id = ctx

    fub_id_raw = call.data.get("fub_id")
    split = _split_plan_field(str(fub_id_raw)) if fub_id_raw not in (None, "") else None
    if split is None:
        persistent_notification.async_create(
            hass, f"Invalid 'fub_id' value: '{fub_id_raw}'.", title=_TITLE_KEEP_BACKUPS_ERR
        )
        return
    fub_id, plan_name_hint = split
    plan_name, identity_err = await _resolve_backup_identity(coordinator, fub_id, plan_name_hint)
    if plan_name is None:  # exactly when identity_err is set
        persistent_notification.async_create(hass, str(identity_err), title=_TITLE_KEEP_BACKUPS_ERR)
        return
    if (live_plans := coordinator.live_plan_list()) is None:
        persistent_notification.async_create(hass, _PLAN_LIST_UNAVAILABLE, title=_TITLE_KEEP_BACKUPS_ERR)
        return
    manager = coordinator.function_plan_backup
    await manager.async_load()
    if not manager.plan_backups_for_identity_sync(fub_id, plan_name):
        persistent_notification.async_create(
            hass, f"No stored backups for plan '{one_line(plan_name)}' (fub {fub_id}).", title=_TITLE_KEEP_BACKUPS_ERR
        )
        return
    if not is_orphaned_identity(live_plans, fub_id, plan_name):
        persistent_notification.async_create(
            hass,
            f"Plan '{one_line(plan_name)}' (fub {fub_id}) still exists in Comexio — "
            "only a deleted plan's backups can be kept.",
            title=_TITLE_KEEP_BACKUPS_ERR,
        )
        return

    keep = service_flag(call, "keep", True)
    if _refuse_backup_change_while_restoring(hass, coordinator, _TITLE_KEEP_BACKUPS_ERR):
        return
    # No await since the check: a restore starting from here on refuses until the change ends.
    with coordinator.plan_edit():
        msg = await _apply_keep_decision(hass, coordinator, fub_id, plan_name, keep)

    _LOGGER.info("Function Plan Keep Backups: %s", msg)
    coordinator.async_update_listeners()  # refresh the backup selector's orphaned-plans view
    persistent_notification.async_create(hass, msg, title="Function Plan Keep Backups")


async def _handle_function_plan_list_backups(hass: HomeAssistant, call: ServiceCall) -> dict:
    """List stored function plan backup snapshots as a service response, optionally filtered."""
    ctx = await _async_get_service_context(hass, call, _TITLE_LIST_BACKUPS_ERR, resolve_plan=False, do_login=False)
    if ctx is None:
        return {"error": "Comexio instance could not be resolved — see notification for details."}
    coordinator, api, _fub_id = ctx

    # Optional filters: plan (ID or name via the usual resolver), name substring, slot, age.
    # fub_id alone can be ambiguous (a reused ID may carry two identities in the backup
    # store) — that's harmless for a pure listing filter, but if the dropdown's composite
    # 'fub_id:plan_name' value is used, the name is extracted to pre-fill the separate
    # plan_name filter for free when it wasn't already set explicitly.
    plan_raw = call.data.get("fub_id")
    plan_name = call.data.get("plan_name") or None
    fub_id = None
    if plan_raw not in (None, ""):
        split = _split_plan_field(str(plan_raw))
        if split:
            fub_id, name_hint = split
            plan_name = plan_name or name_hint
        else:
            fub_id = _resolve_fub_id(str(plan_raw), api.fub_data, hass)
            if fub_id is None:
                fub_id = _coerce_int(plan_raw)  # deleted plans: accept the raw numeric ID
    slot = _coerce_int(call.data.get("slot"))
    cutoff = _age_cutoff(call.data.get("max_age"))
    kind = call.data.get("kind", "all")
    order_by = call.data.get("order_by", "newest")
    export_as_json = service_flag(call, "export_as_json", False)
    diff = service_flag(call, "diff", False)

    backups = await coordinator.function_plan_backup.async_list_backups()

    def _filtered(entries: list[dict]) -> list[dict]:
        matches = [e for e in entries if _backup_entry_matches(e, fub_id, plan_name, slot, cutoff)]
        return _sort_backup_entries(matches, order_by)

    auto_entries = _filtered(backups.get("auto", [])) if kind != "change" else []
    change_entries = _filtered(backups.get("change", [])) if kind != "auto" else []
    if diff:
        await _attach_backup_diffs(coordinator, auto_entries, "auto")
        await _attach_backup_diffs(coordinator, change_entries, "change")
    _LOGGER.info(
        "Function Plan Backups: %d auto / %d change listed "
        "(plan=%s name=%s slot=%s max_age=%s kind=%s order=%s diff=%s)",
        len(auto_entries),
        len(change_entries),
        one_line(plan_raw),
        one_line(plan_name),
        slot,
        call.data.get("max_age"),
        kind,
        order_by,
        diff,
    )
    result = {
        "auto_count": len(auto_entries),
        "change_count": len(change_entries),
        "auto_backups": auto_entries,
        "change_backups": change_entries,
    }
    if export_as_json:
        return {"json": json.dumps(result, indent=2, default=str)}
    return result
