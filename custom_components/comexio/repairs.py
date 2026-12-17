# Version: 0.7.5
import asyncio
from collections.abc import Mapping
import logging
import time

from homeassistant.components import persistent_notification
from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode
import voluptuous as vol

from .certificate import (
    ACCEPT_CHANGED_AGAIN,
    ACCEPT_ENTRY_CHANGED,
    ACCEPT_ENTRY_GONE,
    ACCEPT_PINNED,
    ACCEPT_RESTORED,
    ISSUE_CERTIFICATE_CHANGED,
    async_accept_certificate,
    certificate_placeholders,
    presented_fingerprint,
)
from .cleanup_scope import (
    CLEANUP_SCOPE_FULL,
    CLEANUP_SCOPE_IO,
    CLEANUP_SCOPE_KNX,
    CLEANUP_SCOPE_MARKER,
    CLEANUP_SCOPE_ONEWIRE,
    CLEANUP_SCOPE_QUICKBUS,
    CLEANUP_SCOPES,
    SKIPPED_KNX_BRIDGE_MARKERS,
    count_placeholder,
    scope_includes_knx,
    scope_of_class,
)
from .const import (
    CONF_CERTIFICATE_FINGERPRINT,
    CONF_ENABLE_NOTIFICATIONS,
    CONF_ENTITY_ID_MIGRATION_IGNORED,
    CONF_IMPORT_DISABLED_IGNORED,
    CONF_KNX_DPT_SUFFIX_IGNORED,
    CONF_SERVER_ID,
    CONF_STATISTICS_CLEANUP_IGNORED,
    DEFAULT_ENABLE_NOTIFICATIONS,
    DOMAIN,
    ICON_ADD,
    ICON_CLEANUP,
    ICON_DELETE,
    ICON_FIX,
    ICON_INFO,
    ICON_LINK,
    ICON_MUTE,
    ICON_NETWORK,
    ICON_PUZZLE,
    ICON_RENAME,
    ICON_ROCKET,
    ICON_SYNC,
    ICON_WARNING,
    ISSUE_IMPORT_DISABLED,
    ISSUE_KNX_PRERELEASE_CLEANUP,
    ISSUE_UNINSTALL_CLEANUP,
    MARKER_READ_ONLY_SUFFIX,
    MARKER_TRIGGER_SUFFIXES,
    PLAN_WIRING_ACTIONS,
    SOURCE_CATEGORIES,
    SYNC_DURATION_DELETE,
    SYNC_DURATION_FUNCTION_PLAN_FINALIZE,
    SYNC_DURATION_FUNCTION_PLAN_PAIR,
    SYNC_DURATION_FUNCTION_PLAN_PLAN,
    SYNC_DURATION_RECREATE,
    SYNC_DURATION_WRITE,
    WEBIO_CLASS_KNX,
    WebioClass,
    active_webio_classes,
    format_ignored_ids,
    invalid_ignored_tokens,
    one_line,
    one_line_values,
    prune_import_disabled_ignored,
    source_category,
    split_ignored_ids,
    uninstall_cleanup_notification_id,
    uninstall_cleanup_pending_notification_id,
    unreadable_plan_keys,
)
from .coordinator import mark_full_setup
from .function_plan_backup import PlanBackupsNotMovedError, is_orphaned_identity
from .orphaned_backups import ISSUE_ORPHANED_PLAN_BACKUPS, repair_placeholders
from .plan_watchdog import ISSUE_FUNCTION_PLAN_STOPPED, ISSUE_FUNCTION_PLAN_VANISHED, vanished_plan_restorable

_LOGGER = logging.getLogger(__name__)

ACTION_FIX = "fix"
ACTION_IGNORE = "ignore"
ACTION_KNX_RO = "ro"
ACTION_KNX_TRIG = "trig"
ACTION_KEEP = "keep"
ACTION_DELETE = "delete"
ACTION_PREVIEW = "preview"
ACTION_RESTORE = "restore"
ACTION_UNWATCH = "unwatch"
# A vanished plan whose ID another plan holds now: watch that plan instead, or take it over as the plan renamed.
ACTION_WATCH_HOLDER = "watch_holder"
ACTION_TAKE_OVER_RENAME = "take_over_rename"
ACTION_START_PLAN = "start"
ACTION_CLEANUP = "cleanup"
ACTION_ENABLE = "enable"


def _is_knx_cluster_plan(plan_name: str) -> bool:
    """True if a cluster-plan name from detail['markers_by_plan'] is a KNX cluster plan.

    Marker and KNX cluster plans share that one dict (see
    coordinator._function_plan_missing_detail) — their plan-name strings never collide
    ("... - Marker [...]" vs "... - KNX [...]"), so the category is recovered from the name.
    """
    knx_label = SOURCE_CATEGORIES[WEBIO_CLASS_KNX].label
    return f" - {knx_label} [" in plan_name


def _add_knx_dpt_suffix_ignored_ids(existing_raw: str, new_ids: set[int]) -> str:
    """Merge newly-ignored KNX ids into the CONF_KNX_DPT_SUFFIX_IGNORED option string.

    Same comma/range-list format as CONF_IGNORED_MARKERS/CONF_IGNORED_KNX, parsed and written
    by the shared const helpers so the two stay in sync — ranges the user wrote stay ranges.
    """
    knx_prefix = SOURCE_CATEGORIES[WebioClass.KNX].audit_key_prefix
    prefix_chars = knx_prefix + knx_prefix.lower()
    if invalid := invalid_ignored_tokens(existing_raw, prefix_chars):
        _LOGGER.warning("Dropping invalid entries %s from the KNX DPT suffix ignore list", invalid)
    singles, ranges = split_ignored_ids(existing_raw, prefix_chars)
    return format_ignored_ids(singles | new_ids, ranges, knx_prefix)


# Why the webhook URL from the options is unusable (ha_address.webhook_url_error keys): (German, English).
_ADDRESS_FALLBACK_REASONS = {
    "invalid_url": ("keine gültige http(s)-Adresse", "not a valid http(s) address"),
    "loopback_url": ("eine Loopback-Adresse", "a loopback address"),
    "insecure_url": ("unverschlüsseltes HTTP außerhalb des lokalen Netzes", "plain HTTP outside the local network"),
}


def _address_fallback_note(issue_data: dict, is_de: bool) -> str | None:
    """The note that the server address fix sets the automatic address instead of the options' URL; None if not."""
    reason = issue_data.get("address_fallback")
    if not reason:
        return None
    de_reason, en_reason = _ADDRESS_FALLBACK_REASONS.get(reason, (reason, reason))
    address = issue_data.get("ha_address") or "?"
    if is_de:
        return (
            f"{ICON_WARNING} Die Webhook-URL aus den Optionen ist nicht nutzbar ({de_reason}). Die Korrektur "
            f"der Server-Adresse setzt stattdessen die automatische Adresse **{address}**. Für die eigene Adresse "
            "zuerst die URL korrigieren."
        )
    return (
        f"{ICON_WARNING} The webhook URL from the options is unusable ({en_reason}). Fixing the server "
        f"address sets the automatic address **{address}** instead. Correct the URL first to use your own address."
    )


def _function_plan_gap_lines(lp_missing_c: int, detail: dict) -> list[str]:
    """Summary bullets for missing Function Plan wiring, split by marker/KNX-cluster vs.
    IO-extension gaps.

    A whole cluster with nothing wired (all markers/KNX objects of that ID range / all IOs
    of that extension missing) reads as "cluster plan missing/not yet created" instead of a
    bare gap count — this also covers a managed cluster plan that was deleted directly in
    Comexio. Issues created before the detail split carry no detail dict -> single legacy
    line.
    """
    if not detail:
        return [f"* {ICON_LINK} **Not wired in Function Plan:** {lp_missing_c}"]
    lines = []
    for plan_name, (gap, total) in detail.get("markers_by_plan", {}).items():
        if _is_knx_cluster_plan(plan_name):
            cluster_noun, item_noun, item_noun_cap = "KNX cluster plan", "KNX objects", "KNX objects"
        else:
            cluster_noun, item_noun, item_noun_cap = "Marker cluster plan", "markers", "Markers"
        if gap == total:
            lines.append(f"* {ICON_PUZZLE} **{cluster_noun} {one_line(plan_name)} missing:** all {gap} {item_noun}")
        else:
            lines.append(f"* {ICON_LINK} **{item_noun_cap} not wired in {one_line(plan_name)}:** {gap} of {total}")
    lines.extend(
        _io_column_gap_line(f"Extension {ext}", "an IO", gap, total)
        for ext, (gap, total) in detail.get("ios_by_ext", {}).items()
    )
    lines.extend(
        _io_column_gap_line(f"Quickbus device {one_line(device)}", "a QB", gap, total)
        for device, (gap, total) in detail.get("quickbus_by_device", {}).items()
    )
    return lines


def _io_column_gap_line(member: str, plan_noun: str, gap: int, total: int) -> str:
    """Summary bullet for one IO extension / Quickbus device with missing wiring."""
    if gap == total:
        return f"* {ICON_PUZZLE} **{member} not yet in {plan_noun} cluster plan:** all {gap} IOs"
    return f"* {ICON_PUZZLE} **{member} partially wired:** {gap} of {total} IOs missing"


def _column_noun(n_extensions: int, n_quickbus_devices: int) -> str:
    """Noun of the column-plan members an add-missing action adds (extensions / Quickbus devices)."""
    if not n_quickbus_devices:
        return "extension" if n_extensions == 1 else "extensions"
    if not n_extensions:
        return "Quickbus device" if n_quickbus_devices == 1 else "Quickbus devices"
    return "extensions and Quickbus devices"


def _offers_full_sync(specific_options: Mapping[str, str], counts: Mapping[str, int]) -> bool:
    """Whether the repair lists the full sync beside its specific actions.

    More than one specific action: yes. A lone one: no, unless a command still to be renamed waits for its wiring
    (counts "function_plan_waiting_rename"): only the full sync wires it, "Update Names Only" would leave it unwired.
    """
    return len(specific_options) > 1 or counts.get("function_plan_waiting_rename", 0) > 0


def _function_plan_option_label(lp_missing_c: int, detail: dict, eta: str) -> str:
    """Label of the add-missing repair action, worded by gap kind.

    Entirely missing cluster plans get "Add Function Plan(s)", whole extensions / Quickbus
    devices "Add extension(s) to Function Plan"; individual missing connections
    (partially wired plans/extensions, legacy issues) keep "Wire in Function Plan".
    """
    markers_by_plan = detail.get("markers_by_plan", {}) if detail else {}
    ios_by_ext = detail.get("ios_by_ext", {}) if detail else {}
    qb_by_device = detail.get("quickbus_by_device", {}) if detail else {}
    columns = [*ios_by_ext.values(), *qb_by_device.values()]
    if not markers_by_plan and not columns:
        return f"{ICON_LINK} Wire in Function Plan ({lp_missing_c}x{eta})"
    parts = []
    if marker_gap := sum(gap for name, (gap, _total) in markers_by_plan.items() if not _is_knx_cluster_plan(name)):
        parts.append(f"{marker_gap} markers")
    if knx_gap := sum(gap for name, (gap, _total) in markers_by_plan.items() if _is_knx_cluster_plan(name)):
        parts.append(f"{knx_gap} KNX objects")
    parts.extend(f"{ext} +{gap} IOs" for ext, (gap, _total) in ios_by_ext.items())
    parts.extend(f"{one_line(device)} +{gap} IOs" for device, (gap, _total) in qb_by_device.items())
    detail_str = f"({', '.join(parts)},{eta})"
    all_whole = all(gap == total for gap, total in markers_by_plan.values()) and all(
        gap == total for gap, total in columns
    )
    if not all_whole:
        return f"{ICON_LINK} Wire in Function Plan {detail_str}"
    if markers_by_plan:
        noun = "Function Plan" if len(markers_by_plan) == 1 and not columns else "Function Plans"
        return f"{ICON_PUZZLE} Add {noun} {detail_str}"
    return f"{ICON_PUZZLE} Add {_column_noun(len(ios_by_ext), len(qb_by_device))} to Function Plan {detail_str}"


_CLEANUP_SCOPE_LABELS = {
    CLEANUP_SCOPE_FULL: f"{ICON_DELETE} Everything",
    CLEANUP_SCOPE_MARKER: f"{ICON_DELETE} Markers only",
    CLEANUP_SCOPE_IO: f"{ICON_DELETE} IOs only",
    CLEANUP_SCOPE_KNX: f"{ICON_DELETE} KNX only",
    CLEANUP_SCOPE_QUICKBUS: f"{ICON_DELETE} Quickbus only",
    CLEANUP_SCOPE_ONEWIRE: f"{ICON_DELETE} 1-Wire only",
}


def _uninstall_cleanup_options(issue_data: dict) -> dict[str, str]:
    """Scope choices of the uninstall-cleanup dialog, each with what it would delete.

    Counts come from issue_data["counts"] (coordinator.uninstall_cleanup_counts at issue
    creation). Issues created before the scope choice existed only carry the totals, which
    then label the "Everything" option; the partial scopes are shown without counts.
    """
    counts = issue_data.get("counts") or {}
    if CLEANUP_SCOPE_FULL not in counts:
        counts = {
            CLEANUP_SCOPE_FULL: {
                "plans": issue_data.get("plan_count", 0),
                "devices": issue_data.get("device_count", 0),
                "classes": issue_data.get("class_count", 0),
            }
        }
    options: dict[str, str] = {}
    for scope in CLEANUP_SCOPES:
        label = _CLEANUP_SCOPE_LABELS[scope]
        if (c := counts.get(scope)) is not None:
            label += f" ({c.get('plans', 0)} plans, {c.get('devices', 0)} devices, {c.get('classes', 0)} classes)"
        if scope_includes_knx(scope):
            label += " + reset KNX bridge markers"
        options[scope] = label
    options[ACTION_IGNORE] = "Cancel"
    return options


def _post_result_notification(hass: HomeAssistant, notif_id: str, msg: str, title: str) -> None:
    """Replace the running-progress notification with the final result as a NEW notification.

    Updating notif_id in place would only fire an UPDATED event, which the frontend does not
    reliably surface as something new (same reasoning as button._post_result_notification).
    """
    result_id = f"{notif_id}_result"
    persistent_notification.async_dismiss(hass, notif_id)
    persistent_notification.async_dismiss(hass, result_id)
    persistent_notification.async_create(hass, msg, title=title, notification_id=result_id)


async def _async_reload_after_knx_classification(hass: HomeAssistant, coordinator) -> None:
    """Background reload after the KNX classification repair renamed objects.

    Runs after the repair flow has already closed, so a failure has no dialog to surface in:
    log it and tell the user to reload manually, since the renamed objects otherwise stay on
    their previous entity platform until the next reload or restart.
    """
    try:
        await coordinator.async_reload_entry("KNX classification")
    except Exception:
        _LOGGER.exception(
            "[%s] Reload after the KNX classification repair failed — renamed objects stay on "
            "their previous entity platform until the next reload or restart",
            coordinator.server_id,
        )
        persistent_notification.async_create(
            hass,
            "The KNX objects were renamed, but reloading the integration afterwards failed "
            "(see the log). Reload the Comexio integration manually so the affected entities "
            "switch to their new type.",
            title="Comexio: reload after KNX classification failed",
            notification_id=f"comexio_knx_classification_reload_{coordinator.server_id}",
        )


def _cleanup_incomplete(result: dict | None) -> bool:
    """Whether a cleanup run left something behind that a re-run could still remove."""
    if not result:
        return False
    retryable_skips = {k for k in result.get("skipped") or {} if k != SKIPPED_KNX_BRIDGE_MARKERS}
    return bool(
        result.get("failed_plans")
        or result.get("failed_classes")
        or result.get("failed_markers")
        or result.get("marker_reset_error")
        or retryable_skips
    )


def _cleanup_result_message(result: dict, scope: str) -> str:
    """Persistent-notification text summarizing an uninstall cleanup run."""
    lines = [
        f"Cleanup finished (scope: {scope})",
        "",
        f"Plans removed: {len(result['deleted_plans'])} (failed: {len(result['failed_plans'])})",
        f"Devices removed: {len(result['deleted_devices'])}",
        f"Classes removed: {len(result['deleted_classes'])} (failed: {len(result['failed_classes'])})",
    ]
    lines.extend(f"* {key}: {reason}" for key, reason in result["failed_classes"].items())
    if scope_includes_knx(scope):
        lines.append(
            f"KNX bridge markers reset: {len(result.get('reset_markers', []))}, "
            f"in use, suffixes removed: {len(result.get('normalized_markers', []))} "
            f"(failed: {len(result.get('failed_markers', []))})"
        )
        if error := result.get("marker_reset_error"):
            lines.append(f"KNX bridge marker reset FAILED: {error} — run the KNX cleanup again")
    if result.get("trigger_pairs_removed"):
        lines.append(f"Trigger plan elements removed (plan kept): {result['trigger_pairs_removed']}")
    lines.append(f"Skipped: {len(result['skipped'])}")
    lines.extend(f"* {key}: {reason}" for key, reason in result["skipped"].items())
    if _cleanup_incomplete(result):
        lines.extend(["", "Not everything could be removed — the repair issue was raised again to retry."])
    lines.extend(["", "Reloading the integration now..."])
    return "\n".join(lines)


def _import_disabled_title(action: str, label: str, is_de: bool) -> str:
    """Result title of the import_disabled repair (de/en, like the other inline result titles)."""
    titles = {
        ACTION_CLEANUP: ("Aufräumen im Hintergrund gestartet", "Cleanup started in background"),
        ACTION_ENABLE: (f"{label}-Import eingeschaltet", f"{label} import switched on"),
        ACTION_IGNORE: ("Ignoriert", "Ignored"),
    }
    de, en = titles[action]
    return de if is_de else en


async def async_setup_entry(hass: HomeAssistant, entry):
    """Set up the repairs platform."""
    return True


ABORT_SYNC_RUNNING = "sync_running"
ABORT_IMPORT_ENABLED = "import_enabled"


def _sync_running(hass: HomeAssistant, entry_id: str | None) -> bool:
    """Whether a sync or Web-IO range check currently runs for this entry (see _sync_lock / R4)."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry_id) if entry_id else None
    return coordinator is not None and (coordinator.in_sync or coordinator._sync_lock.locked())


def _without_refused_plan_options(hass: HomeAssistant, entry_id: str | None, options: dict[str, str]) -> dict[str, str]:
    """options without the plan wiring actions the sync refuses while the plan list has unreadable entries.

    The press is non-blocking, so the dialog would report a refused action as executed.
    """
    coordinator = hass.data.get(DOMAIN, {}).get(entry_id) if entry_id else None
    if coordinator is None or not unreadable_plan_keys(coordinator.api.fub_data):
        return options
    return {key: label for key, label in options.items() if key not in PLAN_WIRING_ACTIONS}


async def async_create_fix_flow(hass: HomeAssistant, issue_id: str, data: dict | None):
    """Create a flow to fix a repair issue."""
    return ComexioRepairFlow(issue_id, data)


def count_referencing_automations_and_scripts(hass: HomeAssistant, entity_ids: list[str]) -> str:
    """Number of automations and scripts that reference any of entity_ids, or "?" if unknown.

    HA renames history and statistics along with an entity_id, but not these references —
    the entity_id repair shows the count so the user knows what to update afterwards. It is
    a lower bound: references built inside templates are not detected. "?" when there is
    nothing to check against or a component isn't loaded (its lookup then returns [], which
    would read as a false "0"). Dashboards cannot be checked and are only mentioned in the text.
    """
    if not entity_ids or not {"automation", "script"} <= hass.config.components:
        return "?"
    from homeassistant.components.automation import automations_with_entity
    from homeassistant.components.script import scripts_with_entity

    referencing: set[str] = set()
    for entity_id in entity_ids:
        referencing.update(automations_with_entity(hass, entity_id))
        referencing.update(scripts_with_entity(hass, entity_id))
    return str(len(referencing))


def _action_schema(actions: list[str], translation_key: str) -> vol.Schema:
    """A repair dialog's choice of actions, the first one preselected."""
    return vol.Schema(
        {
            vol.Required("action", default=actions[0]): SelectSelector(
                SelectSelectorConfig(options=actions, mode=SelectSelectorMode.LIST, translation_key=translation_key)
            )
        }
    )


class ComexioRepairFlow(RepairsFlow):
    """Handler for Comexio repair flows."""

    def __init__(self, issue_id: str, data: dict | None):
        self.issue_id = issue_id
        self.issue_data = data or {}

    async def async_step_init(self, user_input=None):
        _LOGGER.debug("async_step_init called: issue_id=%s, user_input=%s", self.issue_id, user_input)

        if "entity_id_mismatch" in self.issue_id:
            _LOGGER.debug("Routing to async_step_entity_id_fix")
            return await self.async_step_entity_id_fix()
        if "statistics_orphaned" in self.issue_id:
            _LOGGER.debug("Routing to async_step_statistics_cleanup")
            return await self.async_step_statistics_cleanup()
        if self.issue_id.startswith(("uninstall_cleanup_", "knx_prerelease_cleanup_")):
            _LOGGER.debug("Routing to async_step_uninstall_cleanup")
            return await self.async_step_uninstall_cleanup()
        if self.issue_id.startswith("knx_dpt_ambiguous_"):
            _LOGGER.debug("Routing to async_step_knx_dpt_suffix")
            return await self.async_step_knx_dpt_suffix()
        if self.issue_id.startswith(f"{ISSUE_ORPHANED_PLAN_BACKUPS}_"):
            return await self.async_step_orphaned_backups()
        if self.issue_id.startswith(f"{ISSUE_CERTIFICATE_CHANGED}_"):
            return await self.async_step_certificate_changed()
        if self.issue_id.startswith(f"{ISSUE_FUNCTION_PLAN_STOPPED}_"):
            return await self.async_step_function_plan_stopped()
        if self.issue_id.startswith(f"{ISSUE_FUNCTION_PLAN_VANISHED}_"):
            return await self.async_step_function_plan_vanished()
        if self.issue_id.startswith(f"{ISSUE_IMPORT_DISABLED}_"):
            return await self.async_step_import_disabled()

        _LOGGER.debug("Routing to fallback async_step_select_action")
        return await self.async_step_select_action()

    async def async_step_statistics_cleanup(self, user_input=None):
        """Handle the orphaned-statistics cleanup repair flow."""
        entry_id = self.issue_data.get("entry_id")

        if user_input is not None:
            return await self._async_process_statistics_cleanup(entry_id, user_input["action"])

        return self._show_statistics_cleanup_form(entry_id)

    async def _async_process_statistics_cleanup(self, entry_id: str, action: str):
        """Handle the user's choice (ignore/fix) once the statistics-cleanup form was submitted."""
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if not entry:
            return self.async_abort(reason="entry_not_found")

        if action == ACTION_IGNORE:
            new_options = dict(entry.options)
            new_options[CONF_STATISTICS_CLEANUP_IGNORED] = True
            self.hass.config_entries.async_update_entry(entry, options=new_options)
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_create_entry(title="Ignored", data={})

        return await self._async_clear_orphaned_statistics(entry_id)

    async def _async_clear_orphaned_statistics(self, entry_id: str):
        """Clear orphaned long-term statistics via the recorder and close the issue."""
        from homeassistant.components.recorder import get_instance

        coordinator = self.hass.data[DOMAIN].get(entry_id)
        if not coordinator:
            return self.async_abort(reason="entry_not_found")

        ids = list(coordinator.orphaned_statistics)
        if ids and "recorder" in self.hass.config.components:
            instance = get_instance(self.hass)
            instance.async_clear_statistics(ids)

        coordinator.orphaned_statistics = []
        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        coordinator.async_set_updated_data(coordinator.data)

        is_de = self.hass.config.language == "de"
        title = f"{len(ids)} verwaiste Statistiken gelöscht" if is_de else f"{len(ids)} statistics cleaned up"
        return self.async_create_entry(
            title=title,
            data={},
        )

    def _show_statistics_cleanup_form(self, entry_id: str):
        """Render the confirmation form describing how many orphaned statistics were found."""
        coordinator = self.hass.data[DOMAIN].get(entry_id)
        count = len(coordinator.orphaned_statistics) if coordinator else self.issue_data.get("count", 0)

        # HA 2026.10 types data_schema as probatio.Schema; this form is built with voluptuous
        # (a type mismatch only). No suggested values are set on it, so the probatio-only branch
        # of add_suggested_values_to_schema is never reached. Drop the ignore with that switch.
        return self.async_show_form(
            step_id="statistics_cleanup",
            description_placeholders={"count": str(count)},
            data_schema=vol.Schema(  # type: ignore[arg-type]
                {
                    vol.Required("action", default=ACTION_FIX): SelectSelector(
                        SelectSelectorConfig(
                            options=[ACTION_FIX, ACTION_IGNORE],
                            mode=SelectSelectorMode.LIST,
                            translation_key="statistics_cleanup_action",
                        )
                    )
                }
            ),
        )

    def _run_entity_id_fix(self, entry_id: str):
        """Run the entity_id migration; the issue stays open while renames failed."""
        coordinator = self.hass.data[DOMAIN].get(entry_id)
        if not coordinator:
            return self.async_abort(reason="entry_not_found")

        migrated = coordinator.async_migrate_entity_ids()
        failed = len(coordinator.entity_id_mismatches)
        if not failed:
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        coordinator.async_set_updated_data(coordinator.data)

        is_de = self.hass.config.language == "de"
        if failed:
            title = (
                f"{migrated} Entitäts-IDs korrigiert, {failed} fehlgeschlagen (siehe Log)"
                if is_de
                else f"{migrated} entity IDs fixed, {failed} failed (see log)"
            )
        else:
            title = f"Entitäts-IDs für {migrated} Einträge korrigiert" if is_de else f"{migrated} entity IDs fixed"
        return self.async_create_entry(title=title, data={})

    async def async_step_entity_id_fix(self, user_input=None):
        """Handle the entity_id migration repair flow."""
        entry_id = self.issue_data.get("entry_id")

        if user_input is not None:
            action = user_input["action"]
            entry = self.hass.config_entries.async_get_entry(entry_id)
            if not entry:
                return self.async_abort(reason="entry_not_found")

            if action == ACTION_IGNORE:
                new_options = dict(entry.options)
                new_options[CONF_ENTITY_ID_MIGRATION_IGNORED] = True
                self.hass.config_entries.async_update_entry(entry, options=new_options)
                ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
                return self.async_create_entry(title="Ignored", data={})

            return self._run_entity_id_fix(entry_id)

        coordinator = self.hass.data[DOMAIN].get(entry_id)
        mismatches = coordinator.entity_id_mismatches if coordinator else []
        count = len(mismatches) if coordinator else self.issue_data.get("count", 0)
        example = f"{mismatches[0]['current_id']} → {mismatches[0]['corrected_id']}" if mismatches else "–"

        return self.async_show_form(
            step_id="entity_id_fix",
            description_placeholders={
                "count": count,
                "example": example,
                "references": count_referencing_automations_and_scripts(
                    self.hass, [m["current_id"] for m in mismatches]
                ),
            },
            data_schema=vol.Schema(
                {
                    vol.Required("action", default=ACTION_FIX): SelectSelector(
                        SelectSelectorConfig(
                            options=[ACTION_FIX, ACTION_IGNORE],
                            mode=SelectSelectorMode.LIST,
                            translation_key="entity_id_fix_action",
                        )
                    )
                }
            ),
        )

    def _sync_press_refused(self, entry, coordinator, action: str):
        """The abort for a press the sync button would not run now, else None.

        The press runs non-blocking, so a press the button turns away would be reported as started and the repair
        removed with it; the reasons are checked here instead. Accepted limit: a sync, function plan restore or
        function plan edit that starts between this check and the button's own one still gets the press turned
        away by the button (its warning), while the repair reports it as started; the next audit raises the repair
        again.
        """
        server_id = entry.data.get(CONF_SERVER_ID)
        # The audit raises this repair during the entry's first refresh, before setup stores the coordinator and
        # long before the button platform registers press_action, and it outlives a reload or a failed setup:
        # until the entry is loaded there is no sync button to press.
        if coordinator is None or entry.state is not ConfigEntryState.LOADED:
            # Loaded without a coordinator is a setup that never stored it: a fault, not a wait.
            _LOGGER.log(
                logging.WARNING if entry.state is ConfigEntryState.LOADED else logging.INFO,
                "[%s] Repair action %s refused: the entry is not loaded (%s, coordinator %s)",
                server_id,
                action,
                entry.state,
                "missing" if coordinator is None else "stored",
            )
            return self.async_abort(reason="entry_loading")
        if not server_id:
            return self.async_abort(reason="missing_server_id")
        # What ComexioSyncButton._async_acquire_sync_lock turns away (the sync lock also covers a range check and a
        # reload); in_sync was checked before the form.
        if (
            coordinator._sync_lock.locked()
            or coordinator._restore_lock.locked()
            or coordinator.plan_edits_running
            or coordinator.unloading
            or coordinator.first_poll_pending
        ):
            _LOGGER.info(
                "[%s] Repair action %s refused: a sync, range check, function plan restore or edit, unload or first "
                "poll runs",
                server_id,
                action,
            )
            return self.async_abort(reason="sync_blocked")
        return None

    def _sync_button_entity_id(self, server_id: str) -> str | None:
        """entity_id of the entry's sync button if it can take a press: registered and enabled (it has a state).

        Home Assistant derives the button's entity_id, so only the registry knows it.
        """
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "button", DOMAIN, f"comexio_{server_id}_webio_sync_start_btn"
        )
        return entity_id if entity_id and self.hass.states.get(entity_id) is not None else None

    async def _async_press_sync_action(self, entry, action: str, coordinator):
        """Press the sync button with the chosen action, then refresh the loaded entry's coordinator."""
        if (refused := self._sync_press_refused(entry, coordinator, action)) is not None:
            return refused
        server_id = entry.data[CONF_SERVER_ID]
        if (btn_entity_id := self._sync_button_entity_id(server_id)) is None:
            _LOGGER.warning("[%s] Repair action %s refused: the sync button is missing or disabled", server_id, action)
            return self.async_abort(reason="sync_button_unavailable")

        _LOGGER.warning(
            "Repair gestartet: issue_id=%s action=%s data=%s",
            self.issue_id,
            action,
            self.issue_data,
        )

        try:
            await self.hass.services.async_call(
                DOMAIN,
                "press_action",
                {"entity_id": btn_entity_id, "action": action},
                blocking=False,  # Use non-blocking to avoid UI timeout
            )
        except Exception:
            _LOGGER.exception("[%s] Repair action %s failed", server_id, action)
            return self.async_abort(reason="sync_failed")

        await asyncio.sleep(0.5)
        await self._async_refresh_after_press(entry, coordinator, server_id, action)

        # The press runs in the background (non-blocking): this says it started, not that it succeeded.
        return self.async_create_entry(
            title=f"Aktion '{action}' gestartet" if self.hass.config.language == "de" else f"Action '{action}' started",
            data={},
        )

    async def _async_refresh_after_press(self, entry, coordinator, server_id: str, action: str) -> None:
        """Refresh the loaded entry's coordinator after the press, best effort.

        A press that took the sync lock makes this refresh skip the audit (in_sync), and a sync that fails in the
        background raises the repair again with the next audit. Not on an entry an unload or reload took meanwhile:
        that coordinator is being shut down, its successor audits in its first refresh. The press is out by now, so a
        failed refresh is logged, not reported as a failed action: the user would retry an action that is running.
        """
        if entry.state is not ConfigEntryState.LOADED or self.hass.data[DOMAIN].get(entry.entry_id) is not coordinator:
            _LOGGER.debug("[%s] Repair action %s: entry unloaded or reloaded meanwhile, no refresh", server_id, action)
            return
        try:
            await coordinator.async_refresh()
        except Exception:
            _LOGGER.exception("[%s] Repair action %s started, but the refresh after it failed", server_id, action)

    async def async_step_select_action(self, user_input=None):
        """Handle the action selected by the user."""
        entry_id = self.issue_data.get("entry_id")
        coordinator = self.hass.data[DOMAIN].get(entry_id)

        # Lock menu if a sync is already in progress
        if coordinator and getattr(coordinator, "in_sync", False):
            return self.async_abort(reason="already_in_sync")

        if user_input is not None:
            action = user_input["action"]

            # Ensure the config entry is available for processing
            if not entry_id:
                return self.async_abort(reason="missing_entry_id")

            entry = self.hass.config_entries.async_get_entry(entry_id)

            if not entry:
                return self.async_abort(reason="entry_not_found")

            # Action to suppress future audit warnings
            if action == "ignore":
                new_options = dict(entry.options)
                new_options["audit_ignored"] = True

                self.hass.config_entries.async_update_entry(entry, options=new_options)

                # Remove the issue from the repair registry
                ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)

                return self.async_create_entry(title="Ignored", data={})

            return await self._async_press_sync_action(entry, action, coordinator)

        # Build the repair UI form
        is_de = self.hass.config.language == "de"
        issue_reg = ir.async_get(self.hass)
        issue = issue_reg.async_get_issue(DOMAIN, self.issue_id)

        # Fallback to empty dict if issue is not found
        placeholders = dict(issue.translation_placeholders if issue else {})

        # Check which translation key the current issue has
        is_missing_class = issue.translation_key == "missing_webio_class" if issue else False

        if is_missing_class:
            # Minimal options if one or both device classes are completely absent
            if is_de:
                options = {
                    "full_sync": f"{ICON_ROCKET} Initial Setup (fehlende Klasse(n) & Gerät(e) anlegen)",
                    "ignore": f"{ICON_MUTE} Nachricht ignorieren (Web-IO nicht nutzen)",
                }
            else:
                options = {
                    "full_sync": f"{ICON_ROCKET} Initial Setup (Create missing class(es) & device(s))",
                    "ignore": f"{ICON_MUTE} Ignore message (Do not use Web-IO)",
                }
            default_action = "full_sync"
        else:
            # Provide detailed Delta-Sync options based on audit counts
            counts = self.issue_data.get("counts", {})
            t_c = counts.get("type", 0)
            m_c = counts.get("missing", 0)
            r_c = counts.get("rename", 0)
            o_c = counts.get("orphan", 0)
            i_c = counts.get("ip_mismatch", 0)
            ce_c = counts.get("cleanup_entities", 0)
            lp_c = counts.get("cleanup_function_plan_count", 0)
            # Trigger-marker gaps/orphans are folded into the same counts: both are fixed by
            # the identical "function_plan_add_missing" action (button.py's _wire_trigger_pairs
            # runs alongside the normal Function Plan wiring pass), so they share its UI option
            # rather than needing a dedicated repair-dialog branch.
            lp_missing_c = counts.get("function_plan_missing", 0) + counts.get("function_plan_trigger_missing", 0)
            lp_dangling_c = counts.get("function_plan_dangling", 0) + counts.get("function_plan_trigger_orphan", 0)
            kb_c = counts.get("knx_bridge_missing", 0)
            # Phase 7: the API-Loopback fan-out gap is a distinct audit key from kb_c (a K-Element
            # can already have its bridge Marker but still lack the loopback sink — see
            # coordinator's knx_bridge_loopback_missing docstring), but button.py's
            # knx_bridge_add_missing action fixes both legs (plus the read path, if still open)
            # in one combined run (_wire_knx_full), so they share the same specific_options
            # entry below. The ETA below is based on kb_c+kb_lb_c only — it doesn't additionally
            # account for a read-path leg this same action would also close, since that gap is
            # tracked/estimated separately under its own function_plan_missing issue.
            kb_lb_c = counts.get("knx_bridge_loopback_missing", 0)
            lp_detail = self.issue_data.get("function_plan_missing_detail") or {}
            # Fallback for stale issues created before the coordinator started storing an
            # exact estimate: approximate the affected-plan count from the detail split (one
            # finalize cost per marker-cluster plan / IO extension / Quickbus device) instead of a flat single
            # SYNC_DURATION_FUNCTION_PLAN_FINALIZE, which would undercount multi-plan repairs.
            affected_plan_count = (
                max(
                    1,
                    len(lp_detail.get("markers_by_plan", {}))
                    + len(lp_detail.get("ios_by_ext", {}))
                    + len(lp_detail.get("quickbus_by_device", {})),
                )
                if lp_detail
                else 1
            )
            lp_missing_eta_sec = counts.get(
                "function_plan_missing_eta_sec",
                lp_missing_c * SYNC_DURATION_FUNCTION_PLAN_PAIR
                + SYNC_DURATION_FUNCTION_PLAN_FINALIZE * affected_plan_count,
            )
            # The full sync also wires the gaps that wait for a rename (counted in "rename", not in lp_missing_c).
            lp_full_wiring_eta_sec = counts.get(
                "function_plan_missing_full_eta_sec", lp_missing_eta_sec if lp_missing_c > 0 else 0
            )

            config_issues = t_c + m_c + r_c + o_c + ce_c + lp_missing_c + lp_dangling_c + kb_c + kb_lb_c
            ha_count = placeholders.get("ha_count", "0")
            com_count = placeholders.get("com_count", "0")

            # Helper function for time calculation
            def format_time(sec):
                if sec == 0:
                    return ""
                return f" ~{sec}s" if sec < 60 else f" ~{sec // 60}:{sec % 60:02d} min"

            def get_time_for_count(c, is_delete=False):
                return format_time(c * (SYNC_DURATION_DELETE if is_delete else SYNC_DURATION_WRITE))

            # 1. Calculate Full Sync ETA first to decide on the hint visibility
            total_write = t_c + r_c + m_c
            total_del = o_c + ce_c + lp_dangling_c
            total_sec = (total_write * SYNC_DURATION_WRITE) + (total_del * SYNC_DURATION_DELETE)
            # Always add IP duration if a mismatch exists, as it's a separate call in Delta-Sync
            if i_c > 0:
                total_sec += SYNC_DURATION_WRITE
            if lp_c > 0:
                total_sec += lp_c * SYNC_DURATION_FUNCTION_PLAN_PLAN
            total_sec += lp_full_wiring_eta_sec
            if kb_c > 0:
                total_sec += kb_c * SYNC_DURATION_WRITE
            if kb_lb_c > 0:
                total_sec += kb_lb_c * SYNC_DURATION_WRITE

            # Build the dynamic summary text
            if config_issues == 0 and i_c > 0:
                # CASE 1: Only IP mismatch
                if is_de:
                    summary = (
                        "Die Analyse hat festgestellt, dass die Server-Adresse (IP:Port) im "
                        "Comexio Web-IO Gerät nicht mit der aktuellen Adresse von Home Assistant "
                        "übereinstimmt. Dies verhindert den Empfang von Status-Updates (Webhooks)."
                    )
                else:
                    summary = (
                        "The analysis found that the server address (IP:Port) in the Comexio "
                        "Web-IO device does not match the current Home Assistant address. "
                        "This prevents receiving status updates via webhooks."
                    )
                if fallback := _address_fallback_note(self.issue_data, is_de):
                    summary += f"\n\n{fallback}"
            else:
                # CASE 2: Configuration issues (with optional IP mismatch)
                if is_de:
                    header = "Die Analyse hat Abweichungen festgestellt:\n\n"
                else:
                    header = "The analysis has detected differences:\n\n"
                lines = []
                if t_c > 0:
                    lines.append(f"* {ICON_FIX} **{'Typ-Konflikte' if is_de else 'Type conflicts'}:** {t_c}")
                if m_c > 0:
                    lines.append(f"* {ICON_ADD} **{'Fehlend' if is_de else 'Missing'}:** {m_c}")
                if r_c > 0:
                    lines.append(f"* {ICON_RENAME} **{'Umbenannt' if is_de else 'Renamed'}:** {r_c}")
                if o_c > 0:
                    lines.append(f"* {ICON_DELETE} **{'Verwaist' if is_de else 'Orphaned'}:** {o_c}")
                if ce_c > 0:
                    lines.append(
                        f"* {ICON_CLEANUP} "
                        f"**{'Ignorierte Merker/KNX-Objekte aufräumen' if is_de else 'Ignored marker/KNX cleanup'}:** "
                        f"{ce_c}"
                    )
                if lp_missing_c > 0:
                    lines.extend(_function_plan_gap_lines(lp_missing_c, lp_detail))
                if lp_dangling_c > 0:
                    lines.append(
                        f"* {ICON_DELETE} "
                        f"**{'Verwaiste Plan-Elemente' if is_de else 'Function Plan debris'}:** {lp_dangling_c}"
                    )
                if kb_c > 0:
                    lines.append(
                        f"* {ICON_LINK} "
                        f"**{'KNX ohne Brücken-Merker' if is_de else 'KNX without bridge Marker'}:** {kb_c}"
                    )
                if kb_lb_c > 0:
                    lines.append(
                        f"* {ICON_LINK} "
                        f"**{'KNX-Brücken ohne Rückkopplung' if is_de else 'KNX bridges without feedback loop'}:** "
                        f"{kb_lb_c}"
                    )
                if i_c > 0:
                    lines.append(
                        f"* {ICON_NETWORK} **{'Server-Adresse' if is_de else 'Server Address'}:** "
                        f"{'Falsch' if is_de else 'Incorrect'}"
                    )
                    if fallback := _address_fallback_note(self.issue_data, is_de):
                        lines.append(f"  * {fallback}")

                if is_de:
                    footer = f"\n\nWeb-IO-Befehle: {ha_count} (HA) zu {com_count} (Comexio)"
                else:
                    footer = f"\n\nWeb-IO commands: {ha_count} (HA) vs {com_count} (Comexio)"
                # Function Plan items (missing/debris) never move this count — they're plan
                # elements, not Web-IO commands — so make the scope explicit whenever they're
                # part of the picture, otherwise a matching total reads as "nothing's wrong".
                # "  \n" is a CommonMark hard line break, keeping the note on its own line.
                if lp_missing_c > 0 or lp_dangling_c > 0:
                    footer += (
                        "  \n*(ohne Funktionsplan-Abweichungen)*"
                        if is_de
                        else "  \n*(excluding Function Plan differences)*"
                    )
                else:
                    footer += "."

                prompt = "Bitte wähle eine Aktion aus:" if is_de else "Please select an action:"
                summary = header + "\n".join(lines) + footer + "\n\n" + prompt

                # Append Fast-Track Note only if config issues exist
                if total_sec > SYNC_DURATION_RECREATE:
                    if is_de:
                        summary += (
                            f"\n\n{ICON_INFO} **Hinweis:** Die Integration prüft automatisch, ob das Web-IO Gerät "
                            "in Comexio ungenutzt ist. Falls ja, wird unabhängig von der gewählten "
                            f"Option eine **Neu-Einrichtung** durchgeführt, die in "
                            f"(~{SYNC_DURATION_RECREATE} Sek.) erledigt ist."
                        )
                    else:
                        summary += (
                            f"\n\n{ICON_INFO} **Note:** The integration automatically checks if the Web-IO device "
                            "in Comexio is currently unused. If so, a **fresh setup** will be "
                            f"performed regardless of the selected option, which will be "
                            f"completed in (~{SYNC_DURATION_RECREATE} sec.)."
                        )

            placeholders["summary_text"] = summary

            # Collect specific options with timestamps
            specific_options = {}

            if counts.get("type", 0) > 0:
                t = get_time_for_count(counts["type"])
                label = f"{ICON_FIX} Typen korrigieren" if is_de else f"{ICON_FIX} Update Types Only"
                specific_options["update_types"] = f"{label} ({counts['type']}x == {t})"

            if counts.get("missing", 0) > 0:
                t = get_time_for_count(counts["missing"])
                label = f"{ICON_ADD} Fehlende anlegen" if is_de else f"{ICON_ADD} Create Missing Only"
                specific_options["create_missing"] = f"{label} ({counts['missing']}x == {t})"

            if counts.get("rename", 0) > 0:
                t = get_time_for_count(counts["rename"])
                label = f"{ICON_RENAME} Namen aktualisieren" if is_de else f"{ICON_RENAME} Update Names Only"
                specific_options["update_renames"] = f"{label} ({counts['rename']}x == {t})"

            if counts.get("orphan", 0) > 0:
                t = get_time_for_count(counts["orphan"], is_delete=True)
                label = f"{ICON_DELETE} Waisen löschen" if is_de else f"{ICON_DELETE} Delete Orphans Only"
                specific_options["delete_orphans"] = f"{label} ({counts['orphan']}x == {t})"

            if ce_c > 0:
                ce_del_t = get_time_for_count(ce_c, is_delete=True)
                lp_eta = format_time(lp_c * SYNC_DURATION_FUNCTION_PLAN_PLAN) if lp_c > 0 else ""
                label = (
                    f"{ICON_CLEANUP} Ignorierte Merker/KNX-Objekte aufräumen (Entitäten + Function Plan + WebIO)"
                    if is_de
                    else f"{ICON_CLEANUP} Cleanup Ignored Markers/KNX (entities + Function Plan + WebIO)"
                )
                specific_options["cleanup_entities"] = f"{label} ({ce_c}x{ce_del_t}{lp_eta})"

            if lp_missing_c > 0:
                lp_add_eta = format_time(lp_missing_eta_sec)
                specific_options["function_plan_add_missing"] = _function_plan_option_label(
                    lp_missing_c, lp_detail, lp_add_eta
                )

            if kb_c > 0 or kb_lb_c > 0:
                # One action fixes both legs of Entwurf A "Merker-Brücke" in a single run
                # (button.py's knx_bridge_add_missing, via _wire_knx_full — also closes the
                # read path if that's open too) — share the combined count/ETA rather than a
                # second dialog option, since a user pressing this expects "KNX write path
                # fixed", not two separate near-identical buttons.
                kb_total = kb_c + kb_lb_c
                kb_t = get_time_for_count(kb_total)
                label = (
                    f"{ICON_LINK} Brücken-Merker + Rückkopplung für KNX anlegen"
                    if is_de
                    else f"{ICON_LINK} Create KNX bridge Markers + feedback loop"
                )
                specific_options["knx_bridge_add_missing"] = f"{label} ({kb_total}x{kb_t})"

            if counts.get("ip_mismatch", 0) > 0:
                if is_de:
                    label = f"{ICON_NETWORK} HA Server-Adresse (IP:Port) aktualisieren"
                else:
                    label = f"{ICON_NETWORK} Update HA Server Address (IP:Port)"
                specific_options["update_ip"] = f"{label} ({format_time(SYNC_DURATION_WRITE).strip()})"

            specific_options = _without_refused_plan_options(
                self.hass, self.issue_data.get("entry_id"), specific_options
            )

            # Calculate Full Sync ETA
            total_write = counts.get("type", 0) + counts.get("rename", 0) + counts.get("missing", 0)
            total_del = counts.get("orphan", 0) + ce_c
            total_sec = (total_write * SYNC_DURATION_WRITE) + (total_del * SYNC_DURATION_DELETE)

            # Always add IP duration if a mismatch exists (Delta Sync requires explicit update)
            if counts.get("ip_mismatch", 0) > 0:
                total_sec += SYNC_DURATION_WRITE
            if lp_c > 0:
                total_sec += lp_c * SYNC_DURATION_FUNCTION_PLAN_PLAN
            total_sec += lp_full_wiring_eta_sec
            if kb_c > 0:
                total_sec += kb_c * SYNC_DURATION_WRITE
            if kb_lb_c > 0:
                total_sec += kb_lb_c * SYNC_DURATION_WRITE

            t_full = format_time(total_sec)

            options = {}
            if _offers_full_sync(specific_options, counts):
                label = f"{ICON_SYNC} Full Sync ({'Alles korrigieren' if is_de else 'Fix everything'}, {t_full})"
                options["full_sync"] = label
                default_action = "full_sync"
            else:
                default_action = next(iter(specific_options)) if specific_options else "full_sync"

            options.update(specific_options)

            # Fallback
            if not options:
                label = (
                    f"{ICON_SYNC} Full Sync (Alles korrigieren)" if is_de else f"{ICON_SYNC} Full Sync (Fix everything)"
                )
                options["full_sync"] = label
                default_action = "full_sync"

        return self.async_show_form(
            step_id="select_action",
            description_placeholders=placeholders,
            data_schema=vol.Schema({vol.Required("action", default=default_action): vol.In(options)}),
        )

    async def async_step_uninstall_cleanup(self, user_input=None):
        """Handle the uninstall/cleanup repair flow (cleanup button + KNX pre-release cleanup issue).

        Tears down what the integration created in Comexio for the chosen scope
        (full / marker / io / knx / quickbus, see cleanup_scope): HA-managed Function Plans, then the
        Web-IO device instances, then the Web-IO device classes; knx/full also reset the
        KNX bridge markers. This is destructive and not reversible, so — unlike the other
        fix flows — the default choice is 'ignore' unless the issue names a default scope
        (the KNX pre-release cleanup issue preselects 'knx').
        """
        entry_id = self.issue_data.get("entry_id")
        if _sync_running(self.hass, entry_id):
            # Tearing down plans/devices a running sync is still writing into would leave
            # both half-done. Checked before the pending hint is dismissed: nothing happened.
            return self.async_abort(reason=ABORT_SYNC_RUNNING)

        if user_input is not None:
            action = user_input["action"]

            self._dismiss_pending_notification(entry_id)
            if action == ACTION_IGNORE:
                ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
                return self.async_create_entry(title="Cancelled", data={})
            # vol.In below only lets through ACTION_IGNORE or one of CLEANUP_SCOPES.
            scope = action

            if not entry_id:
                return self.async_abort(reason="missing_entry_id")

            # Several sequential Comexio round-trips (one per plan, device, class and
            # marker) can add up past the repair dialog's UI timeout — same reasoning as
            # the sync button's press_action, which also runs non-blocking instead of
            # being awaited inline here.
            entry = self.hass.config_entries.async_get_entry(entry_id)
            coordinator = self.hass.data[DOMAIN].get(entry_id)
            if not coordinator or not entry:
                return self.async_abort(reason="entry_not_found")

            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            self.hass.async_create_task(self._async_run_cleanup(coordinator, entry, scope))

            return self.async_create_entry(title="Cleanup started in background", data={})

        options = _uninstall_cleanup_options(self.issue_data)
        default = self.issue_data.get("default_scope", ACTION_IGNORE)
        if default not in options:
            default = ACTION_IGNORE

        return self.async_show_form(
            step_id="uninstall_cleanup",
            description_placeholders={
                "plan_count": str(self.issue_data.get("plan_count", 0)),
                "device_count": str(self.issue_data.get("device_count", 0)),
                "class_count": str(self.issue_data.get("class_count", 0)),
            },
            data_schema=vol.Schema({vol.Required("action", default=default): vol.In(options)}),
        )

    def _dismiss_pending_notification(self, entry_id: str | None) -> None:
        """The button's "repair issue waiting for confirmation" hint is answered once the
        dialog is submitted — whether the cleanup starts, is cancelled or aborts."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(entry_id) if entry_id else None
        if coordinator is not None:
            persistent_notification.async_dismiss(
                self.hass, uninstall_cleanup_pending_notification_id(coordinator.server_id)
            )

    def _reraise_cleanup_issue(self, coordinator, scope: str) -> None:
        """The issue was deleted when the dialog was confirmed (and for the pre-release issue
        its trigger flag is long gone) — re-raise it so the retry the result message asks for
        (or a retry after a crash) is one click away. An import_disabled cleanup gets the
        uninstall-cleanup issue preset to its scope: its leftovers (a class whose device is gone,
        trigger pairs, KNX bridge markers) can be invisible to the import_disabled counters."""
        translation_key = self.issue_id.removesuffix(f"_{coordinator.server_id}")
        if translation_key.startswith(f"{ISSUE_IMPORT_DISABLED}_"):
            translation_key = ISSUE_UNINSTALL_CLEANUP
        coordinator.create_uninstall_cleanup_issue(
            translation_key,
            default_scope=scope,
            persistent=translation_key == ISSUE_KNX_PRERELEASE_CLEANUP,
        )

    def _cleanup_blocked_by_sync(self, coordinator, scope: str, notif_id: str, notify_enabled: bool) -> bool:
        """Whether a sync, range check or reload holds _sync_lock, or a restore runs, so the cleanup must not start.

        Covers a sync pressed between the dialog's submit and the cleanup task starting; reports
        it and re-raises the issue so the user can run the cleanup again afterwards. Split out of
        _async_run_cleanup to keep its cognitive complexity within SonarQube S3776's limit.
        """
        # A restore or a plan edit (sort, connect, …) changes function plans the cleanup deletes.
        if not (
            coordinator._sync_lock.locked() or coordinator._restore_lock.locked() or coordinator.plan_edits_running
        ):
            return False
        _LOGGER.warning(
            "[%s] Uninstall cleanup not started — a sync, restore or plan edit is running", coordinator.server_id
        )
        if notify_enabled:
            _post_result_notification(
                self.hass,
                notif_id,
                "A sync, Web-IO range check, function plan restore, function plan edit or reload started before the "
                "cleanup could begin — nothing was removed. Run the cleanup again once it has finished.",
                f"Comexio Uninstall Cleanup ({coordinator.server_id})",
            )
        self._reraise_cleanup_issue(coordinator, scope)
        return True

    async def _async_run_cleanup(self, coordinator, entry: ConfigEntry, scope: str = CLEANUP_SCOPE_FULL) -> None:
        """Background task: run the actual teardown, reload the integration so it
        picks up a clean state, and report the result.

        Split out of async_step_uninstall_cleanup so the repair dialog can close
        immediately instead of blocking on multiple sequential Comexio calls. The
        reload only runs on success — the plans/devices/classes deleted in Comexio
        would otherwise leave stale entities and a stale plan_map behind until the
        next scheduled poll or manual reload. On failure we skip the reload so the
        integration keeps running against its last-known-good state instead of
        masking the failure behind a fresh reload.
        """
        conf = {**entry.data, **entry.options}
        notify_enabled = conf.get(CONF_ENABLE_NOTIFICATIONS, DEFAULT_ENABLE_NOTIFICATIONS)
        notif_id = uninstall_cleanup_notification_id(coordinator.server_id)
        t0 = time.monotonic()

        def _progress(text: str) -> None:
            if not notify_enabled:
                return
            elapsed = int(time.monotonic() - t0)
            persistent_notification.async_create(
                self.hass,
                f"Cleanup running (scope: {scope}) — elapsed {elapsed} s\n\n{text}",
                title=f"Comexio Uninstall Cleanup ({coordinator.server_id})",
                notification_id=notif_id,
            )

        if self._cleanup_blocked_by_sync(coordinator, scope, notif_id, notify_enabled):
            return

        # Held for the whole teardown AND the reload after it: a sync pressed meanwhile is
        # rejected as concurrent instead of writing into plans/devices this is deleting, and
        # none can start in the gap before the reload and have its API session closed by it
        # (same reasoning as button._finalize_sync). The reload built a new coordinator with
        # its own lock, so releasing this (old) one afterwards is safe.
        async with coordinator._sync_lock:
            await self._async_cleanup_then_reload(coordinator, entry, scope, notif_id, notify_enabled, _progress)

    async def _async_cleanup_then_reload(
        self, coordinator, entry: ConfigEntry, scope: str, notif_id: str, notify_enabled: bool, progress_cb
    ) -> None:
        """Run the teardown, report it, and reload on success — the caller holds _sync_lock.

        Reloads via config_entries.async_reload directly: coordinator.async_reload_entry takes
        _sync_lock itself and would deadlock against the caller's hold.
        """
        result = None
        succeeded = False
        try:
            result = await coordinator.async_uninstall_cleanup(scope, progress_cb=progress_cb)
            succeeded = True
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("[%s] Uninstall cleanup failed", coordinator.server_id)
            if notify_enabled:
                _post_result_notification(
                    self.hass,
                    notif_id,
                    "The cleanup task failed unexpectedly. Check the log for details.",
                    f"Comexio Uninstall Cleanup Failed ({coordinator.server_id})",
                )

        if not succeeded or _cleanup_incomplete(result):
            self._reraise_cleanup_issue(coordinator, scope)

        if succeeded and notify_enabled:
            if result:
                msg = _cleanup_result_message(result, scope)
            else:
                msg = "Cleanup finished, but returned no result data. Check the log for details."
            _post_result_notification(self.hass, notif_id, msg, f"Comexio Uninstall Cleanup ({coordinator.server_id})")

        if not succeeded:
            _LOGGER.warning(
                "[%s] Uninstall cleanup failed — skipping reload to keep the integration on its last-known-good state.",
                coordinator.server_id,
            )
            return

        # Give a listener-triggered reload from _persist_plan_map's options write (R2) a
        # moment to see the skip flag and return before we force our own explicit reload.
        await asyncio.sleep(0.5)
        _LOGGER.info("[%s] Reloading integration after uninstall cleanup...", coordinator.server_id)
        try:
            # The caller holds _sync_lock, which comes first in the lock order (restores_held_off).
            async with coordinator.restores_held_off():
                mark_full_setup(self.hass, entry.entry_id)
                reloaded = await self.hass.config_entries.async_reload(entry.entry_id)
        except Exception:
            _LOGGER.exception(
                "[%s] Reload after uninstall cleanup failed — reload the integration manually",
                coordinator.server_id,
            )
            reloaded = False
        if not reloaded:
            # Posted regardless of notify_enabled: the flow has already closed, and without a
            # reload the entities keep reflecting the pre-cleanup state.
            persistent_notification.async_create(
                self.hass,
                "The cleanup finished, but reloading the integration afterwards failed (see the log). "
                "Reload the Comexio integration manually so its entities reflect the cleaned-up state.",
                title="Comexio: reload after uninstall cleanup failed",
                notification_id=f"comexio_cleanup_reload_{coordinator.server_id}",
            )

    async def async_step_import_disabled(self, user_input=None):
        """A category's import is switched off, but its Web-IO commands, plans or device remain.

        Clean up runs that category's partial uninstall cleanup (see cleanup_scope), ignore
        keeps everything until the import is switched on again, enable switches the import
        back on. Defaults to ignore: the cleanup cannot be undone.
        """
        category = source_category(self.issue_data["webio_class"])
        if user_input is None:
            return self._import_disabled_form(category)

        entry_id = self.issue_data["entry_id"]
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_found")
        if category.key in active_webio_classes({**entry.data, **entry.options}):
            # A dialog opened before the import was switched on again: cleaning up would delete an
            # active category's artifacts, ignoring would re-add the choice the options flow pruned.
            # Checked before the coordinator: the reload that switch triggers may still be running.
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason=ABORT_IMPORT_ENABLED)
        coordinator = self.hass.data.get(DOMAIN, {}).get(entry_id)
        if coordinator is None:
            return self.async_abort(reason="entry_not_found")
        action = user_input["action"]
        if action != ACTION_IGNORE and _sync_running(self.hass, entry_id):
            # Deleting what a running sync writes into, or reloading under it, leaves both half-done.
            return self.async_abort(reason=ABORT_SYNC_RUNNING)

        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        if action == ACTION_CLEANUP:
            self.hass.async_create_task(self._async_run_cleanup(coordinator, entry, scope_of_class(category.key)))
        elif action == ACTION_ENABLE:
            self._import_disabled_enable(entry, category)
        else:
            self._import_disabled_ignore(entry, coordinator, category)
        title = _import_disabled_title(action, category.label, self.hass.config.language == "de")
        return self.async_create_entry(title=title, data={})

    def _import_disabled_form(self, category):
        """The import_disabled dialog: what is left on the server, and the three actions."""
        counts = self.issue_data["counts"]
        return self.async_show_form(
            step_id="import_disabled",
            description_placeholders={
                "category": category.label,
                **{
                    key: count_placeholder(counts.get(key, 0))
                    for key in ("commands", "plans", "trigger_pairs", "devices", "classes", "bridge_markers")
                },
            },
            data_schema=vol.Schema(
                {
                    vol.Required("action", default=ACTION_IGNORE): SelectSelector(
                        SelectSelectorConfig(
                            options=[ACTION_CLEANUP, ACTION_IGNORE, ACTION_ENABLE],
                            mode=SelectSelectorMode.LIST,
                            translation_key="import_disabled_action",
                        )
                    )
                }
            ),
        )

    def _import_disabled_enable(self, entry: ConfigEntry, category) -> None:
        """Switch the category's import back on; the reload this options write triggers
        creates its entities again."""
        new_options = {**entry.options, category.import_conf_key: True}
        self.hass.config_entries.async_update_entry(
            entry, options=prune_import_disabled_ignored(new_options, entry.data)
        )

    @staticmethod
    def _import_disabled_ignore(entry: ConfigEntry, coordinator, category) -> None:
        """Remember the ignore until the import is switched on again (prune_import_disabled_ignored)."""
        new_options = dict(entry.options)
        ignored = list(new_options.get(CONF_IMPORT_DISABLED_IGNORED) or [])
        if category.key.value not in ignored:
            ignored.append(category.key.value)
        new_options[CONF_IMPORT_DISABLED_IGNORED] = ignored
        # Nothing on the server or in HA changes, so no reload is needed (R2).
        coordinator.request_options_update_without_reload(new_options)

    async def async_step_knx_dpt_suffix(self, user_input=None):
        """Handle the KNX DPT1.x ambiguous-classification repair flow.

        One item at a time (rather than one combined form with a per-item field) because
        the dynamic per-K-id field names a combined form would need have no static
        translation entries — HA's selector translations only cover fixed field/step names.
        self._knx_dpt_all_items/_knx_dpt_items/_knx_dpt_resolved are flow-instance state that
        persists across the repeated calls to this same step as the user works through the list.
        """
        if not hasattr(self, "_knx_dpt_items"):
            if _sync_running(self.hass, self.issue_data.get("entry_id")):
                # Refused before the first form, so no classification gets typed in for nothing.
                return self.async_abort(reason=ABORT_SYNC_RUNNING)
            self._knx_dpt_all_items: dict[str, dict] = {
                str(item["id"]): item for item in self.issue_data.get("items", [])
            }
            self._knx_dpt_items: list[dict] = list(self.issue_data.get("items", []))
            self._knx_dpt_resolved: dict[str, str] = {}

        if user_input is not None and self._knx_dpt_items:
            current = self._knx_dpt_items.pop(0)
            self._knx_dpt_resolved[str(current["id"])] = user_input["action"]

        if self._knx_dpt_items:
            current = self._knx_dpt_items[0]
            return self.async_show_form(
                step_id="knx_dpt_suffix",
                description_placeholders={
                    "name": one_line(current["name"]),
                    "remaining": str(len(self._knx_dpt_items) - 1),
                },
                data_schema=vol.Schema(
                    {
                        # Defaults to "ignore" (skip), not a rename action: this form pops
                        # to the next K-id immediately after submit, so a default that
                        # commits a rename (RO/Trigger) risks misclassifying an object if
                        # the user clicks/confirms through the list too quickly. Skipping
                        # is the safe no-op — it can be revisited later, a wrong suffix
                        # rename cannot be undone by this flow.
                        vol.Required("action", default=ACTION_IGNORE): SelectSelector(
                            SelectSelectorConfig(
                                options=[ACTION_KNX_RO, ACTION_KNX_TRIG, ACTION_IGNORE],
                                mode=SelectSelectorMode.LIST,
                                translation_key="knx_dpt_suffix_action",
                            )
                        )
                    }
                ),
            )

        return await self._async_apply_knx_dpt_suffix()

    async def _async_apply_knx_dpt_suffix(self):
        """Apply every classification collected by async_step_knx_dpt_suffix and close the issue."""
        entry_id = self.issue_data.get("entry_id")
        entry = self.hass.config_entries.async_get_entry(entry_id)
        coordinator = self.hass.data[DOMAIN].get(entry_id)
        if not entry or not coordinator:
            return self.async_abort(reason="entry_not_found")
        if _sync_running(self.hass, entry_id):
            # Last-moment re-check: a sync pressed while the user worked through the list.
            # Renaming KNX objects under it would change titles it has already read.
            return self.async_abort(reason=ABORT_SYNC_RUNNING)

        # Held for the renames so a sync or range check can't start while titles are changing.
        # No await between the check above and the acquire: an unlocked asyncio.Lock is taken
        # without yielding, so nothing can slip in between. Released before the reload below,
        # which takes the lock itself (async_reload_entry) and would deadlock under it.
        async with coordinator._sync_lock:
            renamed_count, failed, newly_ignored = await self._apply_knx_dpt_classifications(coordinator.api)

        if newly_ignored:
            # R2: request_options_update_without_reload (not a plain async_update_entry) so
            # the listener-triggered reload it schedules doesn't race the explicit reload
            # below (renamed_count case) or fire redundantly (ignore-only case, where the
            # coordinator picks up the new option on its next regular poll without one).
            new_options = dict(entry.options)
            new_options[CONF_KNX_DPT_SUFFIX_IGNORED] = _add_knx_dpt_suffix_ignored_ids(
                new_options.get(CONF_KNX_DPT_SUFFIX_IGNORED, ""), newly_ignored
            )
            coordinator.request_options_update_without_reload(new_options)

        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        if renamed_count:
            # A rename flips the item's MarkerKind, which changes which entity platform it
            # belongs to (e.g. switch -> sensor) — entities are only built once, in each
            # platform's async_setup_entry, so a reload (not just a coordinator refresh) is
            # required for it to actually appear correctly. Mirrors button.py's sync-button
            # reload (R2): give the listener a moment to see the skip flag before forcing our
            # own explicit reload.
            # In the background: async_reload_entry waits for _sync_lock, and a sync or range
            # check taking it after the renames must not stall this dialog step for minutes.
            await asyncio.sleep(0.5)
            self.hass.async_create_task(_async_reload_after_knx_classification(self.hass, coordinator))
        elif newly_ignored:
            await coordinator.async_refresh()

        title = self._knx_dpt_suffix_result_title(renamed_count, newly_ignored, failed)
        return self.async_create_entry(title=title, data={})

    async def _apply_knx_dpt_classifications(self, api):
        """Rename or ignore every K-element per its collected classification.

        Split out of _async_apply_knx_dpt_suffix to keep its own cognitive complexity within
        SonarQube S3776's limit. Returns (renamed_count, failed item names, newly-ignored K ids).
        """
        suffix_by_action = {ACTION_KNX_RO: MARKER_READ_ONLY_SUFFIX, ACTION_KNX_TRIG: MARKER_TRIGGER_SUFFIXES[0]}
        renamed_count = 0
        failed: list[str] = []
        newly_ignored: set[int] = set()
        for k_id, action in self._knx_dpt_resolved.items():
            if action == ACTION_IGNORE:
                newly_ignored.add(int(k_id))
                continue
            item = self._knx_dpt_all_items[k_id]
            new_title = f"{item['title']} {suffix_by_action[action]}"
            if await api.rename_knx_object(k_id, new_title):
                renamed_count += 1
            else:
                failed.append(one_line(item["name"]))
        return renamed_count, failed, newly_ignored

    def _knx_dpt_suffix_result_title(self, renamed_count: int, newly_ignored: set[int], failed: list[str]) -> str:
        """Build the localized repair-result title.

        Split out of _async_apply_knx_dpt_suffix to keep its own cognitive complexity within
        SonarQube S3776's limit.
        """
        is_de = self.hass.config.language == "de"
        if is_de:
            title = f"{renamed_count} umbenannt, {len(newly_ignored)} unverändert gelassen"
        else:
            title = f"{renamed_count} renamed, {len(newly_ignored)} left unchanged"
        if failed:
            # Name each failed item, not just a count — otherwise, in a multi-item batch, the
            # user has no way to tell which one still needs attention short of grepping the
            # log for rename_knx_object's error line. A failed item stays dpt_ambiguous and
            # reappears in the next poll's audit, so nothing is silently lost — just re-open
            # the issue and classify it again.
            names = ", ".join(failed)
            title += f" ({len(failed)} fehlgeschlagen: {names})" if is_de else f" ({len(failed)} failed: {names})"
        return title

    async def async_step_certificate_changed(self, user_input=None):
        """Show pinned and presented fingerprint; on confirmation pin the presented one if Comexio still shows it.

        Never pins anything the user has not seen: see certificate.async_accept_certificate, which the push's
        button goes through as well.
        """
        entry = self.hass.config_entries.async_get_entry(str(self.issue_data.get("entry_id")))
        if entry is None or CONF_CERTIFICATE_FINGERPRINT not in entry.data:
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="entry_not_found")
        shown = str(self.issue_data.get("actual"))
        placeholders = certificate_placeholders(entry, shown)
        if user_input is None:
            return self.async_show_form(step_id="certificate_changed", description_placeholders=placeholders)
        outcome, current = await async_accept_certificate(self.hass, entry, shown)
        if outcome == ACCEPT_PINNED:
            newer = presented_fingerprint(self.hass, entry.entry_id)
            if newer is not None and newer != shown:
                # Confirmed late: `shown` is pinned already and the repair now shows yet another certificate. An
                # entry result would make the flow manager delete that newer repair; an abort leaves it up.
                return self.async_abort(
                    reason="certificate_changed_again", description_placeholders=certificate_placeholders(entry, newer)
                )
            return self.async_create_entry(data={})
        if outcome == ACCEPT_RESTORED:
            return self.async_abort(reason="certificate_restored", description_placeholders=placeholders)
        if outcome == ACCEPT_ENTRY_GONE:
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="entry_not_found")
        if outcome == ACCEPT_ENTRY_CHANGED:
            return self.async_abort(reason="certificate_entry_changed")
        if outcome == ACCEPT_CHANGED_AGAIN and current is not None:
            return self.async_abort(
                reason="certificate_changed_again", description_placeholders=certificate_placeholders(entry, current)
            )
        return self.async_abort(reason="cannot_connect", description_placeholders=placeholders)

    async def async_step_orphaned_backups(self, user_input=None):
        """Delete or keep the backups of a deleted plan whose retention has passed, or look at them first."""
        if user_input is None:
            return self.async_show_form(
                step_id="orphaned_backups",
                description_placeholders=repair_placeholders(self.issue_data),
                data_schema=vol.Schema(
                    {
                        # Defaults to keep: deleting is the one choice that cannot be undone.
                        vol.Required("action", default=ACTION_KEEP): SelectSelector(
                            SelectSelectorConfig(
                                options=[ACTION_PREVIEW, ACTION_KEEP, ACTION_DELETE],
                                mode=SelectSelectorMode.LIST,
                                translation_key="orphaned_backups_action",
                            )
                        )
                    }
                ),
            )

        coordinator = self.hass.data.get(DOMAIN, {}).get(self.issue_data.get("entry_id"))
        if coordinator is None:
            return self.async_abort(reason="entry_not_found")
        fub_id = int(self.issue_data["fub_id"])
        plan_name = str(self.issue_data["plan_name"])
        fub_data = coordinator.live_plan_list()
        if fub_data is None:
            # Without the live plan list a plan that exists again can't be told apart.
            return self.async_abort(reason="plans_unavailable")
        if not is_orphaned_identity(fub_data, fub_id, plan_name):
            # Restored or recreated meanwhile: its backups belong to a live plan again.
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="plan_exists_again")

        manager = coordinator.function_plan_backup
        await manager.async_load()
        if not manager.plan_backups_for_identity_sync(fub_id, plan_name):
            # Deleted meanwhile by an action — reporting "deleted"/"kept" would claim a change.
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="already_deleted")
        if user_input["action"] == ACTION_PREVIEW:
            # Only a look: the issue stays open for the actual decision (a created entry
            # would delete it).
            loaded = await coordinator.async_load_orphaned_plan_into_preview(fub_id, plan_name)
            return self.async_abort(reason="loaded_in_preview" if loaded else "preview_failed")
        if coordinator.unloading or coordinator._restore_lock.locked():
            # A restore moves and marks backups; after the unload's wait a write would hit a torn-down entry.
            return self.async_abort(reason="backups_busy")
        # No await since the check: a restore starting from here on refuses until the change ends.
        with coordinator.plan_edit():
            title = await self._async_apply_orphaned_backups_action(manager, user_input["action"], fub_id, plan_name)
        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        if title is None:
            return self.async_abort(reason="already_deleted")
        coordinator.async_update_listeners()  # backup-summary diagnostic sensor
        await coordinator._async_refresh_service_descriptions()
        return self.async_create_entry(title=title, data={})

    async def async_step_function_plan_stopped(self, user_input=None):
        """Start a stopped watched function plan again, ignore its repair, or stop watching it (user plans)."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(self.issue_data.get("entry_id"))
        if coordinator is None:
            return self.async_abort(reason="entry_not_found")
        placeholders = one_line_values(
            {key: self.issue_data.get(key, "?") for key in ("plan_name", "fub_id", "attempts", "gave_up_at")}
        )
        # Read when the dialog opens, so it is current without rewriting the issue on every check.
        placeholders["last_check"] = coordinator.plan_watchdog.last_check_text()
        fub_id = int(self.issue_data["fub_id"])
        if user_input is None:
            actions = [ACTION_START_PLAN, ACTION_IGNORE]
            # Read from the options, not the watchdog: its user plans are known only after its first check.
            if coordinator.is_watched_user_plan(fub_id):
                # HA's own plans are always watched: only a user plan can be taken off the list.
                actions.append(ACTION_UNWATCH)
            return self.async_show_form(
                step_id="function_plan_stopped",
                description_placeholders=placeholders,
                data_schema=_action_schema(actions, "function_plan_stopped_action"),
            )
        if not coordinator.watches_plan_raised_for(fub_id, lambda name: name == self.issue_data.get("plan_name")):
            # Unselected, deleted or its ID reused while the dialog was open — also by another watched
            # plan, so the name is compared, not only whether the ID is watched: not this repair's plan to start.
            # The issue goes too, also while a sync keeps the watchdog's own clean-up waiting.
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="plan_not_watched", description_placeholders=placeholders)
        action = user_input.get("action", ACTION_START_PLAN)
        if action == ACTION_UNWATCH:
            if not await coordinator.async_unwatch_user_plan(fub_id, str(self.issue_data["plan_name"])):
                # Its pick names only the ID, which another plan holds now (a notification says so): the
                # repair stays, as the plan stays watched.
                return self.async_abort(reason="still_watched", description_placeholders=placeholders)
            is_de = self.hass.config.language == "de"
            return self.async_create_entry(title="Nicht mehr überwacht" if is_de else "No longer watched", data={})
        if coordinator.api.get_fub_active(fub_id):
            # Started meanwhile (in Comexio, by the auto-start or another repair).
            await coordinator.plan_watchdog.async_plan_started(fub_id)
            coordinator.async_update_listeners()
            return self.async_abort(reason="already_running", description_placeholders=placeholders)
        if action == ACTION_IGNORE:
            # An abort, not an entry: a finished repair flow deletes its issue, and with it the ignore.
            if not await coordinator.plan_watchdog.async_ignore_stopped(fub_id):
                # Its repair was cleared meanwhile: the plan ran again since the dialog opened.
                return self.async_abort(reason="already_running", description_placeholders=placeholders)
            return self.async_abort(reason="ignored", description_placeholders=placeholders)
        return await self._async_start_stopped_plan(coordinator, fub_id, placeholders)

    async def _async_start_stopped_plan(self, coordinator, fub_id: int, placeholders: dict[str, str]):
        if coordinator.managed_plan_start_blocked:
            return self.async_abort(reason="busy")
        started = await coordinator.async_start_managed_plan(fub_id)
        if started is None:
            # An edit, sync or restore started while the login awaited Comexio: nothing was sent.
            return self.async_abort(reason="busy")
        if not started:
            return self.async_abort(reason="start_failed", description_placeholders=placeholders)
        title = "Plan gestartet" if self.hass.config.language == "de" else "Plan started"
        return self.async_create_entry(title=title, data={})

    async def async_step_function_plan_vanished(self, user_input=None):
        """Restore a deleted watched user plan from its newest backup, or stop watching it.

        While another plan holds its ID (issue data current_name: renamed, or the ID reused) also: watch
        that plan instead, or, its content matching the plan's last backup, take it over as the plan renamed.
        """
        holder = None if (raw_holder := self.issue_data.get("current_name")) is None else str(raw_holder)
        keys = ("plan_name", "fub_id") if holder is None else ("plan_name", "fub_id", "current_name")
        placeholders = one_line_values({key: self.issue_data.get(key, "?") for key in keys})
        fub_id = int(self.issue_data["fub_id"])
        name = str(self.issue_data.get("plan_name", ""))
        coordinator = self.hass.data.get(DOMAIN, {}).get(self.issue_data.get("entry_id"))
        if user_input is None:
            actions = await self._async_vanished_plan_actions(coordinator, fub_id, name, holder)
            return self.async_show_form(
                step_id="function_plan_vanished",
                description_placeholders=placeholders,
                data_schema=_action_schema(actions, "function_plan_vanished_action"),
            )
        if coordinator is None:
            return self.async_abort(reason="entry_not_found")
        if coordinator.plan_watchdog.vanished is None:
            # Not checked since setup (no plan list read yet): unknown, so the repair stays.
            return self.async_abort(reason="check_pending", description_placeholders=placeholders)
        if (fub_id, name) not in coordinator.plan_watchdog.vanished:
            # Restored, unpicked or back meanwhile.
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="plan_not_missing", description_placeholders=placeholders)
        is_de = self.hass.config.language == "de"
        if user_input["action"] == ACTION_UNWATCH:
            await coordinator.async_unwatch_user_plan(fub_id, name)
            return self.async_create_entry(title="Nicht mehr überwacht" if is_de else "No longer watched", data={})
        if user_input["action"] in (ACTION_WATCH_HOLDER, ACTION_TAKE_OVER_RENAME) and holder is not None:
            rename = user_input["action"] == ACTION_TAKE_OVER_RENAME
            return await self._async_watch_vanished_plan_holder(coordinator, fub_id, name, holder, rename=rename)
        try:
            has_backup = await coordinator.async_newest_backup_field(fub_id, name) is not None
        except Exception:
            # The backups failed to load: the restore below reads them again and reports a failure itself.
            _LOGGER.warning(
                "Function plan '%s' (ID %s): backups not readable for the repair", one_line(name), fub_id, exc_info=True
            )
            has_backup = True
        if not has_backup:
            return self.async_abort(reason="no_backup", description_placeholders=placeholders)
        # A background task: a restore can outlast the repair dialog; it reports through its notifications.
        self.hass.async_create_background_task(
            coordinator.async_restore_vanished_plan(fub_id, name),
            name=f"{DOMAIN}_{coordinator.server_id}_restore_plan_{fub_id}",
        )
        return self.async_create_entry(title="Wiederherstellung gestartet" if is_de else "Restore started", data={})

    async def _async_vanished_plan_actions(self, coordinator, fub_id: int, name: str, holder: str | None) -> list[str]:
        """The vanished plan dialog's choices, the most likely first.

        With another plan on the ID: "take over the rename" when its content matches the plan's last
        backup (plan_rename_suspected), else "watch it instead". "Restore" only for a plan its backups
        can be found by (a bare-ID pick its backups name ambiguously has no backup identity), and not
        for a suspected rename: the restored copy would run beside the renamed original.
        """
        if holder is None or coordinator is None:
            holder_actions = []
        elif await self._async_rename_suspected(coordinator, fub_id, name, holder):
            return [ACTION_TAKE_OVER_RENAME, ACTION_UNWATCH]
        else:
            holder_actions = [ACTION_WATCH_HOLDER]
        restore = [ACTION_RESTORE] if vanished_plan_restorable(fub_id, name) else []
        return [*restore, *holder_actions, ACTION_UNWATCH]

    @staticmethod
    async def _async_rename_suspected(coordinator, fub_id: int, name: str, holder: str) -> bool | None:
        """plan_rename_suspected after loading the backups; None when they fail to load (no rename offered)."""
        try:
            await coordinator.function_plan_backup.async_load()
        except Exception:
            _LOGGER.warning(
                "Function plan '%s' (ID %s): backups not readable, no rename offered",
                one_line(name),
                fub_id,
                exc_info=True,
            )
            return None
        return coordinator.plan_rename_suspected(fub_id, name, holder)

    async def _async_watch_vanished_plan_holder(
        self, coordinator, fub_id: int, name: str, holder: str, *, rename: bool
    ):
        """Watch the plan holding a vanished plan's ID instead; as a rename, with the plan's backups moved to it."""
        placeholders = one_line_values({"plan_name": name, "fub_id": str(fub_id), "current_name": holder})
        if rename:
            suspected = await self._async_rename_suspected(coordinator, fub_id, name, holder)
            if suspected is None:
                return self.async_abort(reason="backups_not_moved", description_placeholders=placeholders)
            if not suspected:
                # Its content changed since the dialog opened: no longer recognisable as the same plan.
                return self.async_abort(reason="rename_not_confirmed", description_placeholders=placeholders)
        if (
            coordinator.unloading
            or (rename and coordinator._restore_lock.locked())
            or coordinator.vanished_restore_running(fub_id, name)
        ):
            # A restore moves the same backups; after the unload's wait a write would hit a torn-down entry.
            # This plan's own Restore would build it anew beside the holder, its pick swapped away from it.
            return self.async_abort(reason="backups_busy")
        try:
            # No await since the check: a restore starting from here on refuses until the move ends.
            with coordinator.plan_edit():
                done = await coordinator.async_watch_id_holder(fub_id, name, holder, rename=rename)
        except PlanBackupsNotMovedError:
            _LOGGER.exception("Function plan '%s' (ID %s): its backups could not be moved", one_line(name), fub_id)
            return self.async_abort(reason="backups_not_moved", description_placeholders=placeholders)
        if not done:
            # Another plan holds the ID by now, or the pick was changed in the options meanwhile.
            _LOGGER.warning(
                "Function plan '%s' (ID %s): not switched to '%s', the ID or the pick changed meanwhile",
                one_line(name),
                fub_id,
                one_line(holder),
            )
            return self.async_abort(reason="holder_changed", description_placeholders=placeholders)
        is_de = self.hass.config.language == "de"
        if rename:
            return self.async_create_entry(title="Umbenennung übernommen" if is_de else "Rename taken over", data={})
        return self.async_create_entry(title="Überwachung umgestellt" if is_de else "Now watching it", data={})

    async def _async_apply_orphaned_backups_action(
        self, manager, action: str, fub_id: int, plan_name: str
    ) -> str | None:
        """Delete or keep an orphaned plan's backups; the entry title, or None if nothing was left to delete."""
        is_de = self.hass.config.language == "de"
        if action == ACTION_DELETE:
            removed = await manager.async_delete_plan_backups(fub_id, plan_name)
            if not removed:
                return None
            return f"{removed} Backups gelöscht" if is_de else f"{removed} backups deleted"
        await manager.async_keep_orphaned(fub_id, plan_name)
        return "Backups werden behalten" if is_de else "Backups kept"
