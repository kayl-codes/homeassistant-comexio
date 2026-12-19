# Version: 0.8.1
from collections.abc import Awaitable, Callable, Iterable
from datetime import timedelta
from enum import Enum, auto
from functools import partial
import logging
import re
from typing import Any

from aiocomexio import __version__ as AIOCOMEXIO_VERSION
from homeassistant.components import persistent_notification, webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from .api import ComexioAPI, forget_doorstation_read_lock
from .certificate import (
    async_clear_certificate_changed,
    async_create_api,
    async_handle_certificate_action,
    async_learn_pin_authority,
    async_remove_certificate_pushes,
    async_replaced_fingerprint,
)
from .certificate_auto_accept import async_certificate_changed, async_remove_auto_accept
from .config_backup import config_backup_store
from .const import (
    CERTIFICATE_EXPIRY_UNIQUE_ID_SUFFIX,
    CONF_CERTIFICATE_FINGERPRINT,
    CONF_HOST,
    CONF_INCLUDE_OFFLINE_EXTENSIONS,
    CONF_KNX_PRERELEASE_CLEANUP_PENDING,
    CONF_SERVER_ID,
    CONFIG_ENTRY_MINOR_VERSION,
    DOMAIN,
    FULL_SETUP_ENTRIES,
    ISSUE_KNX_PRERELEASE_CLEANUP,
    ISSUE_WEBHOOK_COMMANDS_STUCK,
    ISSUE_WEBHOOK_RESTART,
    LOGIN_ERROR_CONNECTION,
    MOBILE_APP_NOTIFICATION_ACTION_EVENT,
    ONEWIRE_DATA_KEY,
    QUICKBUS_IO_DATA_KEY,
    SETUP_UNREACHABLE_ENTRIES,
    SOURCE_CATEGORIES,
    STATISTICS_UNIT_FIX_ATTEMPTS,
    STATISTICS_UNIT_FIX_COMMIT_WAIT_SEC,
    STATISTICS_UNIT_FIX_LOOKUP_TIMEOUT_SEC,
    STATISTICS_UNIT_FIX_RETRY_DELAY_SEC,
    STATISTICS_UNIT_FIX_START_DELAY_SEC,
    STATISTICS_UNITS_CHANGED_ISSUE_DOMAIN,
    STATISTICS_UNITS_CHANGED_ISSUE_PREFIX,
    UNLOADED_ENTRY_HOSTS,
    MarkerKind,
    WebioClass,
    extension_firmware_update_unique_id,
    function_plan_ids,
    function_plan_run_state_unique_id,
    ignored_io_types,
    io_unique_id,
    known_extension_names,
    migrate_entry_options,
    offline_io_skipped,
    onewire_platform,
    onewire_problem_unique_id,
    onewire_unique_id,
    onewire_unique_id_prefix,
    quickbus_io_platform,
    quickbus_io_unique_id,
    stable_object_id,
    webhook_restart_notification_id,
    webio_range_check_entity_id,
)
from .coordinator import (
    ComexioCoordinator,
    async_remove_legacy_plan_preview,
    plan_preview_store,
    saved_config_store,
)
from .doorstation_function_plan_hint import doorstation_function_plan_issue_id
from .entity import track_quickbus_devices
from .media_source import DoorstationPictureView, forget_gallery_read_slots
from .orphaned_statistics import find_unit_mismatches, legacy_statistic_prefixes
from .reference_monitor import async_integration_version
from .repairs import count_referencing_automations_and_scripts
from .services import async_setup_services
from .session_cookie import SessionKeeper, session_cookie_store
from .unsupported_ios import io_has_entity, io_platform, unsupported_io_issue_id
from .webhook_security import WebhookSecurity, legacy_webhook_id, webhook_security_store

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    "sensor",
    "switch",
    "number",
    "button",
    "binary_sensor",
    "select",
    "image",
    "camera",
    "event",
    "update",
    "cover",
    "light",
]


# The platforms whose entities belong to a Doorstation and are not removed as orphans (camera.py, event.py, and the
# picture entities of image.py); the events only while the IO import is on (see DOORBELL_ENTITY_DOMAIN).
DOORSTATION_ENTITY_DOMAINS = frozenset({"camera", "event", "image"})
# The doorbell events are made of IOs: with the IO import off none is created, so their entries are not kept.
DOORBELL_ENTITY_DOMAIN = "event"

# A pinned entry connects over HTTPS only; the reconfigure flow is the way back to plain HTTP.
_HTTPS_RETRY_HINT = " (over HTTPS — if Comexio no longer serves HTTPS, reconfigure the entry to go back to HTTP)"

# unique_id suffixes (after "comexio_{server_id}_") of the always-present server-level entities, kept by
# the orphan cleanup in async_setup_entry — an entity missing here is deleted from the registry on every setup.
SERVER_LEVEL_UNIQUE_ID_SUFFIXES = (
    "webio_sync_start_btn",
    "webio_sync_cancel_btn",
    "refresh_values_btn",
    "os_update",
    "config_backup",
    "webio_sync_status_sensor",
    "entity_id_fix_btn",
    "fw_check_btn",
    "webio_range_check_btn",
    "statistics_cleanup_btn",
    "uninstall_cleanup_btn",
    "offline_extensions_sensor",
    "logikplan_plan_selector",
    "function_plan_backups_sensor",
    "orphaned_backups",
    "version_sensor",
    "plan_changed_sensor",
    "plan_backup_selector",
    "bus_load_sensor",
    "sd_card_sensor",
    "free_storage_sensor",
    "last_boot_sensor",
    "connection",
    "api_write_errors",
    "time_server_problem",
    "plan_preview_sensor",
    "plan_preview_image",
    "function_plan_toggle_btn",
    "managed_plans_problem",
    "function_plan_auto_start",
    "function_plan_auto_start_user",
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:  # NOSONAR
    """Listen for the certificate push's "Accept certificate" button once, for every entry, and serve the gallery.

    Not per entry: an entry that met another certificate at setup waits for the repair without being loaded,
    and its push button must work all the same. The view that serves the stored Doorstation pictures to the media
    browser (media_source.py) is registered once for the same reason.
    """

    async def _certificate_action(event: Event) -> None:
        await async_handle_certificate_action(hass, event)

    hass.bus.async_listen(MOBILE_APP_NOTIFICATION_ACTION_EVENT, _certificate_action)
    hass.http.register_view(DoorstationPictureView())
    return True


_WEBHOOK_VALUE_KEY = "value"
_WEBHOOK_MISSING_VALUE_LOG_MSG = "[%s] Webhook %s event without a value refused"
_WEBHOOK_KIND_LABELS: dict[str, str] = {
    WebioClass.QUICKBUS: "Quickbus",
    WebioClass.KNX: "KNX",
    WebioClass.ONEWIRE: "1-Wire",
}


def _dispatch_push(coordinator: ComexioCoordinator, security: WebhookSecurity, data: dict[str, Any]) -> None:
    """Hand the value of one webhook payload to the coordinator, by the kind of item it names.

    A malformed push is logged throttled and without its payload: the old id is guessable while it is on, and
    the sender is anybody who can reach the endpoint.
    """
    # A push whose "value" key is missing is malformed, like one without its id, and is refused. An explicit null
    # is a message about a reading that is none: it goes on. The coordinator stores it as unknown for an IO, a
    # Quickbus IO and a 1-Wire sensor, as it does for "nan" or "" (an unreadable value must not leave the last one
    # standing as if it were current); a marker or KNX object keeps None, which its entity shows as unknown.
    val: Any = data.get(_WEBHOOK_VALUE_KEY)
    webhook_type = data.get("type")
    server_id = coordinator.server_id
    if webhook_type == WebioClass.IO:
        ext = data.get("ext")
        io_id = data.get("io")
        if not ext or not io_id:
            security.warn_refused("missing-io", "[%s] Webhook IO event missing ext/io", server_id)
        elif _WEBHOOK_VALUE_KEY not in data:
            security.warn_refused("missing-value-IO", _WEBHOOK_MISSING_VALUE_LOG_MSG, server_id, "IO")
        else:
            coordinator.update_io_by_name(ext, io_id, val)
        return
    item_id = data.get("id")
    label = _WEBHOOK_KIND_LABELS.get(str(webhook_type), "marker")
    if item_id is None:
        security.warn_refused(f"missing-id-{label}", "[%s] Webhook %s event missing id", server_id, label)
    elif _WEBHOOK_VALUE_KEY not in data:
        security.warn_refused(f"missing-value-{label}", _WEBHOOK_MISSING_VALUE_LOG_MSG, server_id, label)
    elif webhook_type == WebioClass.QUICKBUS:
        coordinator.update_quickbus_io(item_id, val)
    elif webhook_type == WebioClass.ONEWIRE:
        # The id of a 1-Wire push is the sensor's address (OT1), not its config id (aiocomexio.webio).
        coordinator.update_onewire(str(item_id), val)
    elif webhook_type == WebioClass.KNX:
        # Blind guess: KNX webhook payload shape assumed identical to markers
        # (no real KNX hardware/sample payload available — see project_knx_objects memory).
        coordinator.update_knx(item_id, val)
    else:
        coordinator.update_marker(item_id, val)


def _unregister_webhooks(hass: HomeAssistant, registered: set[str]) -> None:
    """Unregister every id in registered and empty it, so a second call (unload, then its callback) is a no-op."""
    for webhook_id in registered:
        webhook.async_unregister(hass, webhook_id)
    registered.clear()


def _restore_webhooks(coordinator: ComexioCoordinator) -> None:
    """Register the ids again after a failed unload; a failure here is logged, the unload's own error stays."""
    try:
        coordinator.sync_webhooks()
    except Exception:
        _LOGGER.exception(
            "[%s] The webhook ids could not be registered again after the failed unload", coordinator.server_id
        )


def _webhook_handler(coordinator: ComexioCoordinator, security: WebhookSecurity):
    """The handler every webhook id of the entry is registered with."""
    server_id = coordinator.server_id

    async def handle_webhook(hass, webhook_id, request):
        try:
            try:
                data = await request.json()
            except Exception:
                security.warn_refused("non-json", "[%s] Received non-JSON payload on a Comexio webhook", server_id)
                return
            if not isinstance(data, dict):
                security.warn_refused(
                    "not-object", "[%s] Webhook request refused: its payload is not a JSON object", server_id
                )
                return
            if not security.accepts(webhook_id, data):
                security.warn_refused(
                    "id-mismatch", "[%s] Webhook request refused: its id does not belong to its payload", server_id
                )
                return
            _dispatch_push(coordinator, security, data)
        except Exception as e:
            _LOGGER.exception("Webhook Error: %s", e)

    return handle_webhook


def _register_webhooks(
    hass: HomeAssistant, handler, server_id: str, registered: set[str], refused: set[str], wanted: set[str]
) -> None:
    """Bring the registered ids to wanted; an id another registration holds is skipped, never taken over.

    refused remembers the skipped ids, so the warning comes once per id and not with every coordinator update.
    """
    for webhook_id in registered - wanted:
        webhook.async_unregister(hass, webhook_id)
    registered.difference_update(registered - wanted)
    refused.intersection_update(wanted)
    for webhook_id in wanted - registered:
        try:
            webhook.async_register(hass, DOMAIN, f"Comexio {server_id}", webhook_id, handler)
        except ValueError:
            if webhook_id not in refused:
                # No part of the id in the log: it is the secret of its command.
                _LOGGER.warning("[%s] A webhook id is already registered by another registration, skipped", server_id)
                refused.add(webhook_id)
            continue
        refused.discard(webhook_id)
        registered.add(webhook_id)


def _setup_webhooks(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: ComexioCoordinator, security: WebhookSecurity
) -> None:
    """Register the webhook of every Web-IO command (dg), and keep the registrations in step with the items."""
    server_id = coordinator.server_id
    handler = _webhook_handler(coordinator, security)
    registered: set[str] = set()
    refused: set[str] = set()
    hass.data[DOMAIN][f"{entry.entry_id}_webhooks"] = registered

    @callback
    def sync_webhooks() -> None:
        """Register the webhook ids the commands use now, drop the ones no command can use any more."""
        if not coordinator.data:
            # No data yet: only the ids of the saved 1-Wire sensors' commands (webhook_command_ids), whose readings
            # the coordinator holds for the first refresh's merge. Not the old id: nothing could take its pushes
            # before the first data (no IO index, an IO push would warn of an unknown IO). So an install whose
            # commands still push to the old id (legacy_enabled, not synced yet) is heard from the first data on,
            # as before. The registered ids stay as they are (`refused` ids keep their one-time warning).
            keep = registered | refused
            _register_webhooks(hass, handler, server_id, registered, refused, keep | coordinator.webhook_command_ids())
            return
        wanted = coordinator.webhook_command_ids()
        if security.legacy_enabled:
            wanted.add(legacy_webhook_id(server_id))
        _register_webhooks(hass, handler, server_id, registered, refused, wanted)

    coordinator.sync_webhooks = sync_webhooks
    sync_webhooks()
    entry.async_on_unload(coordinator.async_add_listener(sync_webhooks))
    # HA runs these callbacks also when the setup fails after this point (a retry would otherwise meet the ids of
    # the failed attempt, registered with its stale handler).
    entry.async_on_unload(lambda: _unregister_webhooks(hass, registered))
    # A sync ends with a reload, which builds a new WebhookSecurity from the store: write what a delayed save still
    # holds (a lost last_write could switch the old id off before Comexio has restarted).
    entry.async_on_unload(security.async_save)


async def _async_load_webhook_security(
    hass: HomeAssistant, entry: ConfigEntry, api: ComexioAPI, server_id: str
) -> WebhookSecurity:
    """The webhook ledger of the entry; a store that refuses closes the session first (a retry would leak it)."""
    security = WebhookSecurity(hass, entry.entry_id, server_id, str(entry.data.get(CONF_HOST, "")))
    try:
        await security.async_load()
    except Exception:
        api.close()
        raise
    return security


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up Comexio from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    server_id = entry.data[CONF_SERVER_ID]
    # Versions first, so every shared debug log tells what it was recorded with (#196).
    _LOGGER.info(
        "Comexio__init__: Entered async_setup_entry for %s (integration %s, aiocomexio %s, Home Assistant %s)",
        server_id,
        await async_integration_version(hass) or "?",
        AIOCOMEXIO_VERSION,
        HA_VERSION,
    )
    # Before anything that can fail: the copy older releases left under /local/ is public (dh).
    await async_remove_legacy_plan_preview(hass, server_id)

    # Initialize API (an entry still on plain HTTP is switched to HTTPS here when Comexio serves it)
    try:
        api = await async_create_api(hass, entry)
    except (ConfigEntryNotReady, ConfigEntryAuthFailed):
        # Raised only once Comexio answered the HTTPS login (see async_create_api).
        _track_setup_outage(hass, entry.entry_id, False)
        raise

    # Every Web-IO command gets a webhook id of its own (dg); the builders need the secret before the first poll.
    security = await _async_load_webhook_security(hass, entry, api, server_id)
    api.webhook_security = security
    # The admin session of the last run: the first login asks Comexio whether it still holds (about 0.1 s) instead
    # of the full RSA login (about 4.7 s). A write the delayed save still holds is flushed at unload.
    keeper = SessionKeeper(hass, entry.entry_id)
    await keeper.async_load()
    api.session_keeper = keeper
    entry.async_on_unload(keeper.async_flush)

    # Initialize Coordinator (passes config_entry to base class, sets api.config_entry and server_id)
    coordinator = ComexioCoordinator(hass, api, entry)

    # Set custom update interval from config
    conf = {**entry.data, **entry.options}
    interval = conf.get("scan_interval", 15)
    coordinator.update_interval = timedelta(minutes=interval)

    # Seed the KNX DPT catalog from disk before the first refresh below — that first poll is
    # exactly the case api.seed_knx_dpt_catalog exists to protect: a freshly created api
    # instance has nothing cached yet, so if its very first live catalog fetch fails, this
    # restores last known-good data instead of leaving DPT3.x composite pairs untagged.
    await coordinator.async_load_knx_dpt_catalog()

    if entry.entry_id in _setup_unreachable_entries(hass):
        # The last attempt could not reach Comexio, which may still be booting: the first refresh starts the grace.
        coordinator.note_comexio_unreachable()

    # ---------------------------
    # Webhook Setup
    # ---------------------------
    # Before the login and the first refresh: a 1-Wire reading only comes by push, so one sent meanwhile would be
    # lost until the sensor changes again. Nothing is registered here yet (no data); _async_connect registers the
    # ids of the saved 1-Wire sensors, the first data those of every command (sync_webhooks).
    _setup_webhooks(hass, entry, coordinator, security)

    try:
        start = await _async_connect(hass, entry, api, coordinator)
    except Exception:
        # Close the session on any setup failure to prevent leaks on retry (ConfigEntryNotReady)
        api.close()
        # HA unregisters the ids (the unload callbacks of _setup_webhooks); their set must not outlive the attempt.
        hass.data[DOMAIN].pop(f"{entry.entry_id}_webhooks", None)
        # A rejected login proves Comexio answers, even with the flag carried over from the last attempt.
        _track_setup_outage(
            hass,
            entry.entry_id,
            api.last_login_error == LOGIN_ERROR_CONNECTION
            or (coordinator.comexio_unreachable and api.last_login_error is None),
        )
        raise
    _track_setup_outage(hass, entry.entry_id, False)

    hass.data[DOMAIN][entry.entry_id] = coordinator

    # The ids of every command, right after the first refresh told them (a saved config standing in for it tells
    # no listener) and before the awaited rest of the setup (stores, extension renames, platforms), so a push sent
    # meanwhile finds its webhook. The handlers write into coordinator.data, which the entities read once added; a
    # restored last state yields to a reading pushed since (restore_onewire_value).
    coordinator.sync_webhooks()

    # Restore the last checked extension-firmware snapshot before entities are created,
    # so update.* entities (update.py) don't start at Unknown after every restart.
    await coordinator.async_load_extension_firmware()

    # Restore the last known extension serial->name registry, then migrate any entity/device
    # whose extension was renamed in Comexio since the last setup. Must run before the entity
    # cleanup below, which would otherwise treat the old (pre-rename) unique_ids as orphaned
    # and delete them instead of letting them be renamed in place.
    # Not from the saved config: it tells nothing new about the extensions, the next full poll checks.
    await coordinator.async_load_extension_registry()
    if start is _Start.POLLED:
        await _async_follow_extension_renames(coordinator)

    # Restore the Bus-Load-Watchdog's persisted event history before its poll starts (below),
    # so an event written early after restart can't race the load and be lost.
    await coordinator.async_load_watchdog_history()
    # Before the platforms, so the preview image and its info sensor show the last preview right away.
    await coordinator.async_load_plan_preview()

    # One-time migration: the Web-IO range-check button's entity_id used to be derived from
    # its translated name at first registration, which could freeze in a nonsense object_id
    # (e.g. "button.system_iosrv1_2") if the translation file was momentarily out of sync at
    # setup time. The button now pins its own entity_id in code (button.py), but that only
    # applies to entities registered from now on — this renames an already-registered one in
    # place. Must run before the platform setup below, so the rename (and its state migration)
    # happens before button.py's entity attaches to its registry entry, not after.
    _migrate_webio_range_check_entity_id(hass, server_id)

    # ---------------------------
    # Explicit Device Registration
    # ---------------------------
    # Registers the device early to prevent frontend crashes during the first setup.
    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, server_id)},
        name=server_id,
        manufacturer="Comexio",
        model="IO-Server",
    )

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(track_quickbus_devices(coordinator))
    if start is _Start.POLLED:
        _start_comexio_checks(hass, entry, coordinator)

    # Set up services
    await async_setup_services(hass)

    # Auto-fix statistics unit mismatches (one-time migration: empty → correct unit)
    # A background task: its waits for the recorder (STATISTICS_UNIT_FIX_*) must not hold up
    # hass.async_block_till_done() (startup, tests); unload cancels it.
    entry.async_create_background_task(
        hass, _async_fix_statistics_units(hass, server_id, entry.entry_id), f"comexio_{server_id}_fix_statistics_units"
    )

    # One-shot check after an update from a KNX pre-release (flag set by async_migrate_entry).
    # Deliberately BEFORE the update listener is registered: clearing the flag writes the
    # options, which must not trigger a reload of the entry that is still being set up.
    coordinator.check_knx_prerelease_cleanup()

    # R2: an internal options write of the setup so far (first refresh, the check above) ran no
    # listener, so its skip snapshot was never consumed — left pending, it would swallow the
    # reload of the first unrelated listener run whose options happen to match.
    coordinator.take_pending_reload_skip_options()
    entry.async_on_unload(entry.add_update_listener(update_listener))

    if start is _Start.SAVED:
        entry.async_create_background_task(
            hass, _async_finish_setup(hass, entry, coordinator), f"comexio_{server_id}_first_poll"
        )
    elif start is _Start.POLLED:
        await _async_cleanup_entities(hass, entry, coordinator)
    # READ_ONLY: nothing new is known about Comexio, so no entity counts as gone. The full setup after the pinned
    # certificate answers again (accepted, or back) catches the cleanup up.
    return True


class _Start(Enum):
    """Where a setup got its data from."""

    POLLED = auto()  # the first full poll ran during the setup
    READ_ONLY = auto()  # the saved config: Comexio presents another certificate than the pinned one (#250)
    SAVED = auto()  # the saved config and the live values; the first full poll follows in the background


def _first_poll_may_wait(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """True when this setup may leave the first full poll to the background.

    That is a setup while Home Assistant starts, and a reload by the user. A reload of the integration's own
    (mark_full_setup) polls up front, and so does a setup of an entry that was not loaded before in this run or
    points to another host since.
    """
    unloaded_host = hass.data.setdefault(UNLOADED_ENTRY_HOSTS, {}).pop(entry.entry_id, None)
    full_setup = hass.data.setdefault(FULL_SETUP_ENTRIES, set())
    if entry.entry_id in full_setup:
        full_setup.discard(entry.entry_id)
        return False
    # The one-shot KNX pre-release check of the first setup after that update reads the polled data.
    if entry.options.get(CONF_KNX_PRERELEASE_CLEANUP_PENDING):
        return False
    if hass.state in (CoreState.not_running, CoreState.starting):
        return True
    return hass.state is CoreState.running and unloaded_host is not None and unloaded_host == entry.data[CONF_HOST]


async def _async_finish_setup(hass: HomeAssistant, entry: ConfigEntry, coordinator: ComexioCoordinator) -> None:
    """Second stage of a two-stage setup: the first full poll, then what waits for it."""
    server_id = coordinator.server_id
    before = coordinator.saved_config_data
    if before is None or not await coordinator.async_run_first_poll():
        return
    try:
        changed = coordinator.changed_entity_sources(before)
    except Exception:
        # Unknown whether the entities are still right: the reload builds them from a fresh poll.
        _LOGGER.exception("[%s] Comparing the config with the saved one failed", server_id)
        changed = ["comparison failed"]
    if changed:
        # The platforms were set up from the old config: a second setup, with the poll up front this time
        # (async_reload_entry marks it).
        _LOGGER.info(
            "[%s] The Comexio config changed or could not be compared with the saved one (%s): reloading",
            server_id,
            ", ".join(changed),
        )
        # Not awaited: the unload of the reload cancels this task.
        hass.async_create_task(
            _async_reload_after_first_poll(coordinator), f"comexio_{server_id}_reload_after_first_poll"
        )
        return
    # Each step on its own: a failure of one must not keep the checks from starting or, worse, let the cleanup
    # run against entities the rename migration did not reach (it would remove them as orphans).
    renamed = await _async_finish_step(
        server_id, "Following the extension renames", _async_follow_extension_renames(coordinator)
    )
    _finish_step(server_id, "Starting the checks", partial(_start_comexio_checks, hass, entry, coordinator))
    if not renamed:
        _LOGGER.warning("[%s] Entities of removed Comexio items are not cleaned up until the next reload", server_id)
        return
    await _async_finish_step(server_id, "Cleaning up the entities", _async_cleanup_entities(hass, entry, coordinator))


async def _async_finish_step(server_id: str, step: str, work: Awaitable[None]) -> bool:
    """Await `work`; a failure is logged (the setup is over already: it would be a lost task) and reported."""
    try:
        await work
    except Exception:
        _log_failed_step(server_id, step)
        return False
    return True


def _finish_step(server_id: str, step: str, work: Callable[[], None]) -> None:
    """_async_finish_step for a step that does not await."""
    try:
        work()
    except Exception:
        _log_failed_step(server_id, step)


def _log_failed_step(server_id: str, step: str) -> None:
    """Log the failure of a step after the first poll; to be called from its `except` block."""
    _LOGGER.exception("[%s] %s after the first poll failed; reload the integration", server_id, step)


async def _async_reload_after_first_poll(coordinator: ComexioCoordinator) -> None:
    """The reload for a saved config that is outdated or could not be compared; a failure is said in the log."""
    try:
        reloaded = await coordinator.async_reload_entry("the saved config is outdated or could not be compared")
    except Exception:
        _LOGGER.exception("[%s] Reloading after the first poll failed; reload the integration", coordinator.server_id)
        return
    if not reloaded:
        _LOGGER.warning(
            "[%s] Home Assistant did not reload the integration after the first poll", coordinator.server_id
        )


async def _async_follow_extension_renames(coordinator: ComexioCoordinator) -> None:
    """Migrate the entities of extensions renamed in Comexio since the last setup, and say so."""
    for renamed in await coordinator.async_detect_and_migrate_extension_renames():
        _LOGGER.info(
            "[%s] Comexio extension renamed: '%s' -> '%s' — migrated HA entities/device in place",
            coordinator.server_id,
            renamed["old_name"],
            renamed["new_name"],
        )


def _source_entries(server_id: str, data: dict[str, Any]) -> Iterable[tuple[str, dict[str, Any]]]:
    """(unique_id, item) of every marker and KNX object (the id keyed SOURCE_CATEGORIES, "M{id}"/"K{id}")."""
    for category in (cat for cat in SOURCE_CATEGORIES.values() if cat.id_keyed_entities):
        for src in data.get(category.data_key, []):
            yield f"comexio_{server_id}_{category.unique_id_infix}{src['id']}".lower(), src


def _source_platform(src: dict[str, Any]) -> str:
    """The platform of a marker or KNX object that is no KNX bridge."""
    kind = src.get("kind")
    if kind == MarkerKind.READ_ONLY:
        return "binary_sensor" if src["type"] == "digital" else "sensor"
    if kind == MarkerKind.TRIGGER:
        return "button"
    return "switch" if src["type"] == "digital" else "number"


def _knx_composite_unique_ids(server_id: str, data: dict[str, Any]) -> set[str]:
    """unique_ids of the DPT3.x composite cover/light entities (two K elements each, see cover.py/light.py)."""
    infix = SOURCE_CATEGORIES[WebioClass.KNX].unique_id_infix
    return {
        f"comexio_{server_id}_{infix}{item['id']}_{infix}{composite['partner_id']}".lower()
        for item in data.get("knx", [])
        if (composite := item.get("knx_composite")) and composite["role"] == "direction"
    }


def _plan_run_state_unique_ids(
    ent_reg: er.EntityRegistry, entry: ConfigEntry, coordinator: ComexioCoordinator, server_id: str
) -> set[str]:
    """unique_ids of the function plan run-state sensors (sensor.py), one per plan in $Fubs.

    Without a scraped $Fubs the existing ones are kept; the platform removes those of plans that disappear
    while running, the ones of plans deleted while HA was down go with the next scraped setup.
    Like the platform, keep the plans in the cache too: a plan HA created after the scrape
    (create_fup via a service while the setup awaits) is in fub_data, not in scraped_plan_ids.
    """
    if coordinator.scraped_plan_ids is not None:
        return {
            function_plan_run_state_unique_id(server_id, fid)
            for fid in coordinator.scraped_plan_ids | function_plan_ids(coordinator.api.fub_data)
        }
    return {
        e.unique_id
        for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        if e.unique_id.startswith(function_plan_run_state_unique_id(server_id, ""))
    }


def _offline_statistic_ids(ent_reg: er.EntityRegistry, entry: ConfigEntry, offline_unique_ids: set[str]) -> set[str]:
    """The entity_ids of the offline IO entities, whose statistics are not orphaned."""
    return (
        {
            e.entity_id
            for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
            if e.unique_id in offline_unique_ids
        }
        | {
            deleted.entity_id
            for deleted in ent_reg.deleted_entities.values()
            if deleted.platform == DOMAIN and deleted.unique_id in offline_unique_ids
        }
        | {
            # Registry-independent: the stable entity_id follows from the unique_id alone, so the
            # protection survives HA purging the deleted registry entries.
            f"sensor.{stable_object_id(uid)}"
            for uid in offline_unique_ids
        }
    )


def _remove_inactive_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    active_unique_ids: set[str],
    expected_platform: dict[str, str],
    bridge_reclassified_uids: set[str],
) -> None:
    """Delete entities that are no longer active, or that migrated to a different HA domain."""
    ent_reg = er.async_get(hass)
    _LOGGER.debug("Comexio Cleanup: protecting %d active unique IDs", len(active_unique_ids))
    for entity_entry in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        uid = entity_entry.unique_id
        if uid not in active_unique_ids:
            if uid in bridge_reclassified_uids:
                _LOGGER.info(
                    "Removing entity %s: its Marker was renamed into a KNX write-path bridge "
                    "('[K<id>]' title suffix) and no longer gets an HA entity (Unique ID: %s)",
                    entity_entry.entity_id,
                    uid,
                )
            else:
                _LOGGER.debug("Cleaning up orphaned entity: %s (Unique ID: %s)", entity_entry.entity_id, uid)
            ent_reg.async_remove(entity_entry.entity_id)
        elif uid in expected_platform and entity_entry.domain != expected_platform[uid]:
            _remove_stale_platform_entity(hass, ent_reg, entity_entry, expected_platform[uid])


def _remove_empty_sub_devices(hass: HomeAssistant, entry: ConfigEntry, server_id: str) -> None:
    """Remove sub-devices that have no entities left (e.g. offline extension modules)."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    hub_identifier = (DOMAIN, server_id)
    # Pre-index device_ids that still have entities to avoid a registry scan per device.
    devices_with_entities = {
        e.device_id for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id) if e.device_id
    }
    for dev_entry in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if hub_identifier in dev_entry.identifiers:
            continue
        if dev_entry.id not in devices_with_entities:
            _LOGGER.info("Removing empty sub-device: %s", dev_entry.name)
            dev_reg.async_remove_device(dev_entry.id)


async def _async_cleanup_entities(hass: HomeAssistant, entry: ConfigEntry, coordinator: ComexioCoordinator) -> None:
    """Remove the entities and sub-devices that the polled config no longer stands for."""
    server_id = entry.data[CONF_SERVER_ID]
    conf = {**entry.data, **entry.options}
    data = coordinator.data
    ent_reg = er.async_get(hass)

    # All IDs of objects currently recognized by the coordinator. Markers and KNX objects share the
    # "M{id}"/"K{id}" unique_id shape; IO, Quickbus IOs and 1-Wire sensors use their own shapes.
    active_unique_ids = set()
    # Bridge Markers (kind == KNX_BRIDGE, see MARKER_KNX_BRIDGE_SUFFIX_RE) get no HA entity on
    # any platform — their uid is excluded from active_unique_ids so the cleanup removes a stale
    # entity if an existing, previously-normal marker gets manually renamed to append the bridge
    # suffix. Tracked separately so that removal gets a specific, non-DEBUG log line — an admin
    # renaming a marker into a bridge is a deliberate, non-obvious cause for an entity to disappear.
    bridge_reclassified_uids: set[str] = set()
    expected_platform: dict[str, str] = {}
    for uid, src in _source_entries(server_id, data):
        if src.get("kind") == MarkerKind.KNX_BRIDGE:
            bridge_reclassified_uids.add(uid)
            continue
        # Markers and KNX objects share the same kind/type → platform rules.
        expected_platform[uid] = _source_platform(src)
        # DPT3.x composite members (cover.py/light.py) no longer get their own switch/number entity:
        # their old per-K-element uid must not stay active, or the stale pre-upgrade registry entry
        # lingers as a permanently unavailable duplicate of the composite entity.
        if src.get("knx_composite") is None:
            active_unique_ids.add(uid)
    active_unique_ids |= _knx_composite_unique_ids(server_id, data)

    include_offline = conf.get(CONF_INCLUDE_OFFLINE_EXTENSIONS, False)
    # An IO of an unsupported type has no entity: an earlier one (a writable number) goes (#196).
    ios_with_entity = [io for io in data.get("io", []) if io_has_entity(io, include_offline)]
    active_unique_ids |= {io_unique_id(server_id, io) for io in ios_with_entity}
    quickbus_platforms, quickbus_offline_uids = _quickbus_entity_uids(server_id, data, include_offline)
    active_unique_ids |= quickbus_platforms.keys()
    onewire_platforms = _onewire_entity_uids(
        server_id,
        data,
        coordinator.api.onewire_known,
        er.async_entries_for_config_entry(ent_reg, entry.entry_id),
    )
    active_unique_ids |= onewire_platforms.keys()

    # Server-level buttons and sensors (these are always active)
    active_unique_ids |= _server_level_unique_ids(entry, server_id)
    plan_uids = _plan_run_state_unique_ids(ent_reg, entry, coordinator, server_id)
    active_unique_ids |= plan_uids
    active_unique_ids |= _doorstation_entity_uids(
        ent_reg, entry, server_id, import_ios=conf.get("import_ios", True), ignored_types=ignored_io_types(conf)
    )

    # Bus-Load-Watchdog diagnostic sensors (always active, independent of extension/marker state)
    active_unique_ids.update(
        {
            f"comexio_{server_id}_extension_count_sensor",
            f"comexio_{server_id}_active_marker_count_sensor",
            f"comexio_{server_id}_function_plan_count_sensor",
            f"comexio_{server_id}_webio_command_count_sensor",
            f"comexio_{server_id}_watchdog_event_sensor",
        }
    )

    # Extension firmware updates (update.py): one entity per known extension + BASE. Built the
    # same way as the IO entities above, since extension existence is independent of the
    # firmware check ever having run — entities just stay "unknown" until the first check.
    active_unique_ids.add(f"comexio_{server_id}_base_firmware_update")
    for ext_name in known_extension_names(data, include_offline):
        active_unique_ids.add(extension_firmware_update_unique_id(server_id, ext_name))

    # The expected platforms so that entities which migrated to a different HA domain
    # (e.g. sensor → binary_sensor after firmware upgrade) get removed.
    expected_platform |= {
        io_unique_id(server_id, io): platform for io in ios_with_entity if (platform := io_platform(io))
    }
    expected_platform |= quickbus_platforms | onewire_platforms
    # The run-state sensors were binary sensors before they became enum sensors.
    expected_platform |= dict.fromkeys(plan_uids, "sensor")

    # Before removing offline IO entities from the registry, snapshot their entity_ids.
    # async_detect_orphaned_statistics uses this set to exclude "temporarily orphaned"
    # statistics (extension offline but still known) from the repair issue. Deleted registry
    # entries count too: after the first restart with the extension offline, its entities are
    # already gone from the live registry, but their statistics must stay protected.
    offline_unique_ids = {
        io_unique_id(server_id, io) for io in data.get("io", []) if offline_io_skipped(io, include_offline)
    } | quickbus_offline_uids
    coordinator.offline_entity_statistic_ids = _offline_statistic_ids(ent_reg, entry, offline_unique_ids)

    _remove_inactive_entities(hass, entry, active_unique_ids, expected_platform, bridge_reclassified_uids)
    # Skipped when include_offline_extensions is enabled — devices stay visible as unavailable.
    if not include_offline:
        _remove_empty_sub_devices(hass, entry, server_id)

    # Re-run orphaned-statistics check after entity cleanup so that entities removed
    # above (e.g. offline extension IOs) are immediately detected as orphaned statistics,
    # without waiting for the next scheduled poll.
    await coordinator.async_check_orphaned_statistics(conf)


async def _async_connect(
    hass: HomeAssistant, entry: ConfigEntry, api: ComexioAPI, coordinator: ComexioCoordinator
) -> _Start:
    """Log in and get the data the setup is built from.

    While Home Assistant starts and at a reload by the user, that is the saved config with the live values
    (_Start.SAVED); otherwise the first refresh. Another certificate than the pinned one gets no login, or fails
    the first poll after one: the setup goes on from the config the last scraped poll saved, so the entities stay
    and webhook pushes keep arriving. Without one it waits for the repair.
    """
    # The saved 1-Wire sensors first: a first poll that reads none keeps the last known ones (those, not none), and
    # the webhook ids of their commands are registered with them. A reading pushed during the login or the first
    # refresh then waits in the coordinator for that refresh's merge (update_onewire) instead of being refused.
    await coordinator.async_seed_saved_onewire_sensors()
    coordinator.sync_webhooks()
    if not await api.login():
        if (actual := await async_replaced_fingerprint(api)) is not None:
            # The rule of #294 takes it over where it applies (after its wait); otherwise the repair shows both
            # fingerprints and asks.
            async_certificate_changed(hass, entry, actual, coordinator.known_firmware)
            if await coordinator.async_start_from_saved_config():
                return _Start.READ_ONLY
            raise ConfigEntryNotReady(
                f"Comexio at {entry.data[CONF_HOST]} presents another certificate than the pinned one — see Repairs"
            )
        if api.last_login_error == LOGIN_ERROR_CONNECTION:
            hint = _HTTPS_RETRY_HINT if CONF_CERTIFICATE_FINGERPRINT in entry.data else ""
            _LOGGER.warning(
                "Comexio login failed due to a connection problem for %s — will retry%s",
                entry.data[CONF_HOST],
                hint,
            )
            raise ConfigEntryNotReady(f"Cannot connect to Comexio at {entry.data[CONF_HOST]}{hint}")
        _LOGGER.error("Comexio login rejected for %s — check credentials", entry.data[CONF_HOST])
        raise ConfigEntryAuthFailed
    async_clear_certificate_changed(hass, entry.entry_id)
    # Before the update listener is registered: recording the pin's issuer reloads nothing.
    await async_learn_pin_authority(hass, entry)
    if _first_poll_may_wait(hass, entry) and await coordinator.async_start_from_saved_states():
        return _Start.SAVED
    return await _async_first_refresh(entry, coordinator)


async def _async_first_refresh(entry: ConfigEntry, coordinator: ComexioCoordinator) -> _Start:
    """Run the first refresh after a login; READ_ONLY when it met another certificate and the saved config stands in."""
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # The login got through with the pinned certificate, a request of the first poll met another one.
        if not coordinator.last_poll_met_another_certificate:
            raise
        _LOGGER.debug("Comexio first poll for %s failed: %s", entry.data[CONF_HOST], coordinator.last_exception)
        if await coordinator.async_start_from_saved_config():
            return _Start.READ_ONLY
        raise
    return _Start.POLLED


def _start_comexio_checks(hass: HomeAssistant, entry: ConfigEntry, coordinator: ComexioCoordinator) -> None:
    """Start the timers and tasks that read from or write to Comexio beside the full poll."""
    server_id = coordinator.server_id
    # Extension firmware check: nightly window, version-gated (see
    # coordinator.async_start_firmware_update_check). Cancelled automatically on unload/reload.
    entry.async_on_unload(coordinator.async_start_firmware_update_check())

    # Update entity for a newer Comexio OS release: Monday to Friday at OS_UPDATE_CHECK_HOURS and once shortly after the
    # start (see coordinator.async_start_os_update_check). Cancelled automatically on unload/reload.
    entry.async_on_unload(coordinator.async_start_os_update_check())

    # Web-IO analog Min/Max range check: nightly window (see
    # coordinator.async_start_webio_range_check). Cancelled automatically on unload/reload.
    entry.async_on_unload(coordinator.async_start_webio_range_check())
    entry.async_on_unload(coordinator.async_start_webhook_migration())

    # Bus workload monitoring: independent fast poll (see const.BUS_LOAD_POLL_INTERVAL_SEC),
    # cancelled automatically on unload/reload.
    entry.async_on_unload(coordinator.async_start_bus_load_poll())
    # Uptime: own 5-minute poll (see const.UPTIME_POLL_INTERVAL_SEC). Free storage and time server ride the config poll.
    entry.async_on_unload(coordinator.async_start_system_info_poll())
    # Function plan run states between the full polls (see const.FUNCTION_PLAN_RUN_STATE_*).
    entry.async_on_unload(coordinator.async_start_plan_run_state_poll())
    # After the platforms: the auto-start switches have restored the user's choice by now.
    entry.async_create_background_task(
        hass, coordinator.async_initial_plan_watch(), f"comexio_{server_id}_initial_plan_watch"
    )
    # "Start plan" button of the managed-plan watchdog's phone push (see plan_watchdog).
    entry.async_on_unload(
        hass.bus.async_listen(MOBILE_APP_NOTIFICATION_ACTION_EVENT, coordinator.async_handle_notification_action)
    )


# The IO identifier inside a doorbell event's unique_id (const.doorstation_doorbell_unique_id, lower case).
_DOORBELL_UID_TYPE_RE = re.compile(r"_doorstation\d+_([a-z]+)\d*_doorbell$")


def _doorbell_type_ignored(unique_id: str, ignored_types: frozenset[str]) -> bool:
    """True for the doorbell event of a bell button whose IO type is left out of the import (#317)."""
    match = _DOORBELL_UID_TYPE_RE.search(unique_id)
    return match is not None and match.group(1).upper() in ignored_types


def _server_level_unique_ids(entry: ConfigEntry, server_id: str) -> set[str]:
    """unique_ids of the server-level entities the orphan cleanup keeps.

    The always-present ones (SERVER_LEVEL_UNIQUE_ID_SUFFIXES), plus the certificate expiry sensor on a pinned
    entry: one that went back to plain HTTP drops it.
    """
    suffixes = list(SERVER_LEVEL_UNIQUE_ID_SUFFIXES)
    if CONF_CERTIFICATE_FINGERPRINT in entry.data:
        suffixes.append(CERTIFICATE_EXPIRY_UNIQUE_ID_SUFFIX)
    return {f"comexio_{server_id}_{suffix}" for suffix in suffixes}


def _doorstation_entity_uids(
    ent_reg: er.EntityRegistry,
    entry: ConfigEntry,
    server_id: str,
    *,
    import_ios: bool,
    ignored_types: frozenset[str] = frozenset(),
) -> set[str]:
    """The unique_ids of the Doorstation cameras (camera.py), doorbell events (event.py) and pictures (image.py).

    The orphan cleanup keeps them. Such an entity turns unavailable while the IO home page shows no Doorstation (a
    changed page reads like that, and a page that is only partly understood would drop some), so its registry entry
    stays and it comes back with the page. The cleanup never decides that a Doorstation is gone for good: the
    entities of a removed one stay unavailable until they are deleted by hand, which costs nothing, where a wrong
    removal would cost their history. The exception is the doorbell events of an entry that no longer imports IOs
    and those of a bell button whose IO type is left out (ignored_types): event.py creates none then, like every
    other IO entity, so their entries go with the rest.
    """
    prefix = f"comexio_{server_id}_doorstation".lower()
    domains = DOORSTATION_ENTITY_DOMAINS if import_ios else DOORSTATION_ENTITY_DOMAINS - {DOORBELL_ENTITY_DOMAIN}
    return {
        e.unique_id
        for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        if e.domain in domains
        and e.unique_id.startswith(prefix)
        and not (e.domain == DOORBELL_ENTITY_DOMAIN and _doorbell_type_ignored(e.unique_id, ignored_types))
    }


def _quickbus_entity_uids(
    server_id: str, data: dict[str, Any], include_offline: bool
) -> tuple[dict[str, str], set[str]]:
    """(unique_id → platform of each active Quickbus IO entity, unique_ids of the offline ones).

    Quickbus IOs are read-only (binary_sensor/sensor, see quickbus_io_platform); an IO of a
    Quickbus device on an offline extension counts as offline like the extension's own IOs.
    """
    active: dict[str, str] = {}
    offline: set[str] = set()
    for io in data.get(QUICKBUS_IO_DATA_KEY, []):
        uid = quickbus_io_unique_id(server_id, io["id"])
        if io.get("offline") and not include_offline:
            offline.add(uid)
        else:
            active[uid] = quickbus_io_platform(io)
    return active, offline


def _onewire_entity_uids(
    server_id: str, data: dict[str, Any], onewire_known: bool, registry_entries: Iterable[er.RegistryEntry]
) -> dict[str, str]:
    """unique_id → platform of each 1-Wire entity to keep: the sensors of data and their problem sensor.

    While no config has told the 1-Wire sensors yet (api.onewire_known), the registered 1-Wire entities stay as they
    are: an unparsed group is no installation without sensors, and their history would go with the entities.
    """
    active = {
        onewire_unique_id(server_id, sensor["address"]): onewire_platform(sensor)
        for sensor in data.get(ONEWIRE_DATA_KEY, [])
    }
    problem_uid = onewire_problem_unique_id(server_id)
    if active:
        active[problem_uid] = "binary_sensor"
    if not onewire_known:
        prefix = onewire_unique_id_prefix(server_id)
        active |= {
            e.unique_id: e.domain
            for e in registry_entries
            if e.unique_id == problem_uid or e.unique_id.startswith(prefix)
        }
    return active


def _setup_unreachable_entries(hass: HomeAssistant) -> set[str]:
    """Entry ids whose last setup attempt could not reach Comexio (see SETUP_UNREACHABLE_ENTRIES)."""
    return hass.data.setdefault(SETUP_UNREACHABLE_ENTRIES, set())


def _track_setup_outage(hass: HomeAssistant, entry_id: str, unreachable: bool) -> None:
    """Remember for the next setup attempt whether this one could not reach Comexio."""
    if unreachable:
        _setup_unreachable_entries(hass).add(entry_id)
    else:
        _setup_unreachable_entries(hass).discard(entry_id)


def _migrate_webio_range_check_entity_id(hass: HomeAssistant, server_id: str) -> None:
    """One-time rename of the Web-IO range-check button to its pinned entity_id (see caller)."""
    ent_reg = er.async_get(hass)
    unique_id = f"comexio_{server_id}_webio_range_check_btn"
    old_entity_id = ent_reg.async_get_entity_id("button", DOMAIN, unique_id)
    target_entity_id = webio_range_check_entity_id(server_id)
    if not old_entity_id or old_entity_id == target_entity_id:
        return
    if ent_reg.async_get(target_entity_id) is not None:
        _LOGGER.warning(
            "[%s] Cannot migrate '%s' to '%s' — target entity_id already taken",
            server_id,
            old_entity_id,
            target_entity_id,
        )
        return
    try:
        ent_reg.async_update_entity(old_entity_id, new_entity_id=target_entity_id)
    except (ValueError, HomeAssistantError):
        _LOGGER.exception("[%s] Failed to migrate entity_id '%s' -> '%s'", server_id, old_entity_id, target_entity_id)
        return
    _LOGGER.info("[%s] Migrated entity_id '%s' -> '%s'", server_id, old_entity_id, target_entity_id)


def _remove_stale_platform_entity(
    hass: HomeAssistant, ent_reg: er.EntityRegistry, entity_entry: er.RegistryEntry, new_domain: str
) -> None:
    """Remove an entity whose IO now belongs to another domain and log who still refers to its old entity_id.

    The entity_id changes domain (a switch of a key-press IO becomes a button) and cannot keep its name, so an
    automation or script that still uses it stops resolving. Home Assistant does not rewrite those references; the
    line names how many there are (a lower bound: templates are not detected) so the user finds what to update.
    "?" means it could not be checked, which is reported like a hit.
    """
    references = count_referencing_automations_and_scripts(hass, [entity_entry.entity_id])
    _LOGGER.log(
        logging.INFO if references == "0" else logging.WARNING,
        "Removing stale-platform entity: %s (was %s, now %s); automations/scripts referencing it: %s "
        "(? = could not be checked)",
        entity_entry.entity_id,
        entity_entry.domain,
        new_domain,
        references,
    )
    ent_reg.async_remove(entity_entry.entity_id)


def _delete_stale_statistics_issues(hass: HomeAssistant, statistic_ids: Iterable[str]) -> int:
    """Remove the unit-change repair issues of the fixed statistics (exact ids: iosrv1 never hits iosrv10)."""
    issue_reg = ir.async_get(hass)
    stale = [
        issue_id
        for issue_id in (f"{STATISTICS_UNITS_CHANGED_ISSUE_PREFIX}{stat_id}" for stat_id in statistic_ids)
        if issue_reg.async_get_issue(STATISTICS_UNITS_CHANGED_ISSUE_DOMAIN, issue_id)
    ]
    for issue_id in stale:
        ir.async_delete_issue(hass, STATISTICS_UNITS_CHANGED_ISSUE_DOMAIN, issue_id)
    return len(stale)


async def _async_fix_statistics_units(hass: HomeAssistant, server_id: str, entry_id: str) -> None:
    """Fix statistics unit labels: empty from a firmware upgrade, or Comexio's spelling (lux → lx).

    Values stored in the recorder are already in the correct unit — only the
    statistics_meta.unit_of_measurement label was absent before Comexio OS 11.0.2
    introduced $IOTypesBinary. async_change_statistics_unit is wrong here because it
    attempts a numeric conversion (fails for "" → "V"). We use
    async_update_statistics_metadata (label-only update, no value conversion), wait
    for the recorder to commit, then explicitly delete stale repair issues that
    validate_statistics may have already created.

    Runs up to STATISTICS_UNIT_FIX_ATTEMPTS times: a recorder that is not ready yet, or an
    enabled entity without its first state, would otherwise leave the label wrong until the
    next restart. A lookup that times out ends the retries: it still holds a recorder worker,
    and another lookup would only queue behind it. A later setup or reload waits for that
    same lookup instead of submitting a new one.
    """
    import asyncio

    await asyncio.sleep(STATISTICS_UNIT_FIX_START_DELAY_SEC)
    pending: str | None = None
    attempt = 0
    for attempt in range(1, STATISTICS_UNIT_FIX_ATTEMPTS + 1):
        try:
            pending = await _async_fix_statistics_units_once(hass, server_id, entry_id)
        except _StatisticsLookupStuck as err:
            pending = str(err)
            break
        if pending is None:
            return
        if attempt < STATISTICS_UNIT_FIX_ATTEMPTS:
            _LOGGER.debug(
                "[%s] Statistics unit fix incomplete (%s); next check in %d s",
                server_id,
                pending,
                STATISTICS_UNIT_FIX_RETRY_DELAY_SEC,
            )
            await asyncio.sleep(STATISTICS_UNIT_FIX_RETRY_DELAY_SEC)
    _LOGGER.warning(
        "[%s] Statistics unit fix incomplete after %d attempt(s) (%s); the next restart or reload tries again",
        server_id,
        attempt,
        pending,
    )


class _StatisticsLookupStuck(Exception):
    """The recorder did not answer the statistics lookup in time; its reason is the message."""


# The statistics lookup in flight, shared by every entry and reload: a lookup stuck in the
# recorder is awaited again instead of queueing another job behind it. A caller that joins it
# gets that lookup's snapshot; statistics registered later are seen by the next attempt.
_STATISTICS_LOOKUP_KEY = f"{DOMAIN}_statistics_lookup"


def _shared_statistics_lookup(hass: HomeAssistant, instance: Any, list_statistic_ids: Callable[..., Any]) -> Any:
    """Return the lookup still in flight, or submit a new one once the last has finished."""
    import asyncio

    lookup = hass.data.get(_STATISTICS_LOOKUP_KEY)
    if lookup is not None and not lookup.done():
        return lookup

    def _finished(done: Any) -> None:
        if hass.data.get(_STATISTICS_LOOKUP_KEY) is done:
            del hass.data[_STATISTICS_LOOKUP_KEY]
        # Retrieved here, so a lookup nobody awaits any more is logged, not "exception never retrieved".
        if not done.cancelled() and (err := done.exception()) is not None:
            _LOGGER.debug("Statistics unit check: shared statistics lookup failed: %r", err)

    lookup = asyncio.ensure_future(instance.async_add_executor_job(list_statistic_ids, hass))
    lookup.add_done_callback(_finished)
    hass.data[_STATISTICS_LOOKUP_KEY] = lookup
    return lookup


async def _async_list_statistics(hass: HomeAssistant, instance: Any, list_statistic_ids: Callable[..., Any]) -> Any:
    """Look up the recorder's statistics, raising _StatisticsLookupStuck when our time limit expires.

    Our time limit only stops waiting: the shared lookup keeps running, and the next caller
    waits for that same lookup. A TimeoutError from the database itself is not ours and
    propagates as an ordinary failure.
    """
    import asyncio

    lookup = _shared_statistics_lookup(hass, instance, list_statistic_ids)
    try:
        async with asyncio.timeout(STATISTICS_UNIT_FIX_LOOKUP_TIMEOUT_SEC) as lookup_timeout:
            return await asyncio.shield(lookup)
    except TimeoutError as err:
        if not lookup_timeout.expired():
            raise
        reason = (
            f"statistics lookup timed out after {STATISTICS_UNIT_FIX_LOOKUP_TIMEOUT_SEC} s, recorder busy?"
            " No further attempt while it still runs"
        )
        raise _StatisticsLookupStuck(reason) from err


async def _async_fix_statistics_units_once(hass: HomeAssistant, server_id: str, entry_id: str) -> str | None:
    """One pass of the statistics unit fix. Returns why it is incomplete, or None when nothing is left."""

    if "recorder" not in hass.config.components:
        return None
    try:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import (
            async_update_statistics_metadata,
            list_statistic_ids,
        )
    except ImportError:
        _LOGGER.debug("[%s] Recorder API unavailable; skipping statistics unit fix", server_id)
        return None

    try:
        all_stats = await _async_list_statistics(hass, get_instance(hass), list_statistic_ids)
    except _StatisticsLookupStuck:
        raise
    except Exception as err:  # any other recorder failure means "try again later"
        _LOGGER.debug("[%s] Statistics unit check: statistics lookup failed: %r", server_id, err)
        return f"statistics lookup failed: {err!r}"

    server_slug = slugify(server_id)
    # Ownership via the entity registry: the stable entity_ids (sensor.iosrv1_base_ai2) carry
    # no comexio_ prefix, so a prefix test alone would never select them.
    entries = er.async_entries_for_config_entry(er.async_get(hass), entry_id)
    # A disabled entity never gets a state, so waiting for it would never end.
    enabled_ids = {e.entity_id for e in entries if e.disabled_by is None}
    waiting: list[str] = []

    def _current_unit(stat_id: str) -> str | None:
        state = hass.states.get(stat_id)
        if state is None:
            _LOGGER.debug("[%s] Skipping %s: entity state not available yet", server_id, stat_id)
            if stat_id in enabled_ids:
                waiting.append(stat_id)
            return None
        return state.attributes.get("unit_of_measurement") or ""

    mismatches = find_unit_mismatches(
        all_stats,
        owned_entity_ids={e.entity_id for e in entries},
        legacy_prefixes=legacy_statistic_prefixes(server_slug),
        current_unit=_current_unit,
    )
    pending = f"no state yet: {', '.join(sorted(set(waiting)))}" if waiting else None
    for stat_id, unit in mismatches:
        _LOGGER.debug("[%s] Unit mismatch: %s  entity=%r", server_id, stat_id, unit)

    if not mismatches:
        _LOGGER.debug("[%s] Statistics unit check: no mismatches found", server_id)
        return pending

    await _async_apply_statistics_unit_fixes(hass, server_id, mismatches, async_update_statistics_metadata)
    return pending


async def _async_apply_statistics_unit_fixes(
    hass: HomeAssistant,
    server_id: str,
    mismatches: list[tuple[str, str]],
    update_metadata: Callable[..., None],
) -> None:
    """Write the label-only metadata updates, then remove the unit-change repairs they settle."""
    import asyncio

    # Schedule label-only metadata updates (no value conversion needed).
    # new_unit_class=None is always valid; the per-unit mapping would require
    # knowing which unit_class strings this HA version accepts, and HA raises
    # HomeAssistantError for unknown values — None is the safe universal fallback.
    fixed_ids = [stat_id for stat_id, _ in mismatches]
    for stat_id, new_unit in mismatches:
        update_metadata(
            hass,
            stat_id,
            new_unit_of_measurement=new_unit,
            new_unit_class=None,
        )

    # Remove stale repair issues — validate_statistics creates them on every Statistics
    # page load whenever it detects a stored-vs-entity unit mismatch. Now that the DB
    # is corrected, future runs will find no mismatch and not recreate them.
    # Give the recorder queue time to commit — async_block_till_done() can deadlock
    # when HA is still starting up (new recorder tasks keep arriving), so a short
    # sleep is the safe alternative.
    try:
        await asyncio.sleep(STATISTICS_UNIT_FIX_COMMIT_WAIT_SEC)
    except asyncio.CancelledError:
        # Unload/reload during the wait: the metadata updates are queued already, so the next run
        # finds no mismatch and would never get here — remove the issues now or they stay for good.
        _delete_stale_statistics_issues(hass, fixed_ids)
        raise
    deleted = _delete_stale_statistics_issues(hass, fixed_ids)

    _LOGGER.info(
        "[%s] Fixed %d statistics unit mismatches; removed %d stale repair issues",
        server_id,
        len(mismatches),
        deleted,
    )


# HA awaits async_migrate_entry — the async signature is its contract, not an unused async.
async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:  # NOSONAR
    """Migrate an older config entry to the current (1, CONFIG_ENTRY_MINOR_VERSION) layout.

    1.1 -> 1.2 (v0.10.0): no data change; flags the entry for the one-shot KNX pre-release
    cleanup check (see coordinator.check_knx_prerelease_cleanup). Every pre-1.2 entry gets
    the flag — the check itself only raises the repair issue if KNX artifacts exist, so
    plain v0.9.x installs just clear it again.
    1.2 -> 1.3: pins the old IO naming schema into entries that never saved one, so the new
    DEFAULT_SCHEMA_IO only applies to new installs (see const.migrate_entry_options).
    1.3 -> 1.4: an entry that saved the old default cover keywords gets the new default
    (markise/awning added, #179); a customised list is kept.
    """
    if entry.version > 1:
        # Downgrade from a future major version: refuse rather than guess the layout.
        return False
    if entry.minor_version < CONFIG_ENTRY_MINOR_VERSION:
        hass.config_entries.async_update_entry(
            entry,
            options=migrate_entry_options(entry.minor_version, entry.data, entry.options),
            minor_version=CONFIG_ENTRY_MINOR_VERSION,
        )
        _LOGGER.info("Comexio: migrated config entry %s to version 1.%d", entry.entry_id, CONFIG_ENTRY_MINOR_VERSION)
    return True


async def update_listener(hass: HomeAssistant, entry: ConfigEntry):
    """Handle options update."""
    # R2: internal option writes (sync, ignored-marker cleanup, plan_map persist, ...) mark
    # the reload they trigger as redundant via request_options_update_without_reload(), which
    # records the exact options snapshot it wrote. Only skip if entry.options still matches
    # that snapshot — if a different write (e.g. a concurrent user options-flow save) landed
    # in between, entry.options has moved on and this reload must go through, or that write
    # would be silently lost.
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    expected_options = coordinator.take_pending_reload_skip_options() if coordinator else None
    if expected_options is not None:
        if entry.options == expected_options:
            _LOGGER.debug(
                "[%s] update_listener: skipping reload (explicit reload pending, or none needed)",
                coordinator.server_id,
            )
            return
        _LOGGER.debug(
            "[%s] update_listener: options changed since the internal write this skip was meant for — reloading anyway",
            coordinator.server_id,
        )
    if coordinator is None:
        await hass.config_entries.async_reload(entry.entry_id)
        return
    # e.g. a repair's "Ignore" or an options-flow save during a sync — see async_reload_entry
    await coordinator.async_reload_entry("options changed")


async def _async_drop_entry_leftovers(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the repairs, the notification and the certificate push an entry leaves behind.

    The repairs and the notification go first: they need no I/O, so a failing push or preview cleanup behind them
    cannot leave them standing after the entry is gone.
    """
    server_id = entry.data.get(CONF_SERVER_ID)
    if server_id is not None:
        ir.async_delete_issue(hass, DOMAIN, unsupported_io_issue_id(server_id))
        # The one persistent repair: raised once and kept across restarts, so one raised before the config entry
        # link existed (issue_owner) never gets it, and its dialog has no coordinator left to run on.
        ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_KNX_PRERELEASE_CLEANUP}_{server_id}")
        # Linked to the entry only from Home Assistant 2026.11: an older one keeps these until its restart.
        ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_WEBHOOK_COMMANDS_STUCK}_{server_id}")
        ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_WEBHOOK_RESTART}_{server_id}")
        ir.async_delete_issue(hass, DOMAIN, doorstation_function_plan_issue_id(server_id))
        persistent_notification.async_dismiss(hass, webhook_restart_notification_id(server_id))
    async_remove_auto_accept(hass, entry)  # first: a failure of the cleanup after it must not leave a wait
    async_remove_certificate_pushes(hass, entry)
    if server_id is not None:
        # An entry removed while disabled never ran the new setup, which deletes the public copy (dh).
        await async_remove_legacy_plan_preview(hass, server_id)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the entry's repairs with nothing left to fix, the certificate push on the phones, its saved config and
    its last plan preview."""
    # Removal normally follows the unload (Home Assistant may also remove after a failed one); an entry id is
    # never reused, so the pools of a removed entry have no reader left. Both are kept across a reload: a read
    # of the old instance still in flight shares them with the new one.
    forget_doorstation_read_lock(hass, entry.entry_id)
    forget_gallery_read_slots(hass, entry.entry_id)
    # Nothing else reads the stores once the entry is gone: a new entry gets a new entry id (#250).
    # finally: a failed delete of one must not keep the others, the webhook secret and the preview name the user's
    # wiring, and a failing cleanup above them must not keep any store either.
    try:
        await _async_drop_entry_leftovers(hass, entry)
    finally:
        try:
            try:
                try:
                    try:
                        await saved_config_store(hass, entry.entry_id).async_remove()
                    finally:
                        await webhook_security_store(hass, entry.entry_id).async_remove()
                finally:
                    await config_backup_store(hass, entry.entry_id).async_remove()
            finally:
                await session_cookie_store(hass, entry.entry_id).async_remove()
        finally:
            await plan_preview_store(hass, entry.entry_id).async_remove()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Unload and cleanup."""
    running = hass.data[DOMAIN].get(entry.entry_id)
    unload_ok = False
    try:
        if running is not None and hasattr(running, "api"):
            await running.async_wait_before_unload()
        _unregister_webhooks(hass, hass.data[DOMAIN].get(f"{entry.entry_id}_webhooks", set()))
        unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    finally:
        if not unload_ok and running is not None and hasattr(running, "api"):
            running.unloading = False  # the entry stays loaded: restores and plan edits may start again
            _restore_webhooks(running)  # its pushes must arrive again: the ids were unregistered above
    if unload_ok:
        # A default like the get() above: the config flow's fallback reload also reaches an entry whose coordinator
        # is missing, and a KeyError here would leave that entry failed to unload.
        coordinator = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinator and hasattr(coordinator, "api"):
            hass.data.setdefault(UNLOADED_ENTRY_HOSTS, {})[entry.entry_id] = entry.data.get(CONF_HOST)
            # Only now, not before the wait: the work it waited for still sends its pushes, and a failed unload
            # keeps them. The reloaded entry's watchdog takes the plans' pushes over (its first check alarms every
            # stopped and deleted plan); a check of this one still running sends nothing more (a push with buttons
            # on its way still arrives: the new watchdog's checks take it off for a plan they see running).
            coordinator.plan_watchdog.close()
            # Stop the connection-value poll timer (and any pending preview refresh) before
            # closing the sessions it polls through — otherwise the timer keeps firing on
            # this now-unloaded entry, each tick racing close() for the preview session.
            # finally: a raise out of async_shutdown() must not skip the session cleanup below.
            try:
                await coordinator.async_shutdown()
            finally:
                coordinator.api.close()
        hass.data[DOMAIN].pop(f"{entry.entry_id}_webhooks", None)

        # Remove global services when the last entry is unloaded
        if not hass.config_entries.async_entries(DOMAIN):
            hass.services.async_remove(DOMAIN, "generate_web_io")

    return unload_ok
