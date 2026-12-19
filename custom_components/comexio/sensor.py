# Version: 0.7.5
import asyncio
from datetime import datetime, timedelta
import logging
from typing import Any, SupportsFloat, cast

from aiocomexio import ComexioError, fetch_certificate, format_fingerprint
from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTemperature,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api_write import ATTR_LAST_FAILURES
from .certificate import (
    CONNECTION_CERTIFICATE_CHANGED,
    CONNECTION_HTTP,
    CONNECTION_STATES,
    certificate_issue_id,
    connection_state,
    presented_fingerprint,
)
from .certificate_auto_accept import certificate_in_check
from .const import (
    CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC,
    CERTIFICATE_EXPIRY_UNIQUE_ID_SUFFIX,
    COMEXIO_UNIT_TO_HA_UNIT,
    CONF_CERTIFICATE_FINGERPRINT,
    CONF_CERTIFICATE_PINNED_AT,
    CONF_HOST,
    CONF_INCLUDE_OFFLINE_EXTENSIONS,
    DOMAIN,
    MARKER_TYPE_INTERVAL,
    ONEWIRE_PREFIX_HUMIDITY,
    ONEWIRE_PREFIX_TEMPERATURE,
    PLAN_RUN_STATE_RUNNING,
    PLAN_RUN_STATE_STOPPED,
    PLAN_RUN_STATES,
    PLAN_TRANSITION_STARTING,
    PLAN_TRANSITION_STOPPING,
    SYNC_STATE_ERROR,
    SYNC_STATE_IDLE,
    SYNC_STATE_PARTIAL,
    SYNC_STATE_SYNCING,
    SYNC_STATES,
    MarkerKind,
    bus_load_signal,
    certificate_check_signal,
    config_backup_signal,
    function_plan_ids,
    function_plan_info,
    function_plan_run_state_unique_id,
    is_temperature_marker_name,
    offline_io_skipped,
    system_info_signal,
)
from .coordinator import ComexioCoordinator
from .entity import (
    ComexioFunctionPlanEntityMixin,
    ComexioIOEntity,
    ComexioKnxEntity,
    ComexioMarkerEntity,
    ComexioOneWireEntity,
    ComexioQuickbusIOEntity,
    ComexioStableEntityIdMixin,
    function_plan_device_info,
    hub_device_info,
    onewire_sensors_for_platform,
    quickbus_ios_for_platform,
)
from .function_plan_backup import summarize_orphaned_backups

_LOGGER = logging.getLogger(__name__)

# Attributes of ComexioConnectionSensor: the pinned certificate, when it was pinned and, while the repair is open,
# the presented one.
ATTR_PINNED_FINGERPRINT = "pinned_fingerprint"
ATTR_PINNED_AT = "pinned_at"
ATTR_PRESENTED_FINGERPRINT = "presented_fingerprint"
# Attribute of ComexioCertificateExpirySensor: the start of the pinned certificate's validity period.
ATTR_VALID_FROM = "valid_from"
ATTR_BACKUP_PATH = "path"
ATTR_BACKUP_SIZE = "size"
ATTR_BACKUP_VERSION = "version"
# The keys of the dates kept over a restart (extra_restore_state_data and _restore); old data in the restore cache.
STORED_FINGERPRINT = "fingerprint"
STORED_VALID_FROM = "not_valid_before"
STORED_VALID_UNTIL = "not_valid_after"

# Mapping Comexio units to HA Device Classes
UNIT_TO_DEVICE_CLASS = {
    "W": SensorDeviceClass.POWER,
    "A": SensorDeviceClass.CURRENT,
    "°C": SensorDeviceClass.TEMPERATURE,
    "V": SensorDeviceClass.VOLTAGE,
    "Hz": SensorDeviceClass.FREQUENCY,
    "lx": SensorDeviceClass.ILLUMINANCE,
    "Pa": SensorDeviceClass.PRESSURE,
    "m/s": SensorDeviceClass.WIND_SPEED,
    "km/h": SensorDeviceClass.WIND_SPEED,
    # Smart Meter readings (#249)
    "Wh": SensorDeviceClass.ENERGY,
    "kWh": SensorDeviceClass.ENERGY,
    "VA": SensorDeviceClass.APPARENT_POWER,
    "var": SensorDeviceClass.REACTIVE_POWER,
}
# A meter counter can run backwards (Smart Meter E1-E3 net energy), so "total", not
# "total_increasing", which would read every decrease as a meter reset.
DEVICE_CLASS_TO_STATE_CLASS = {SensorDeviceClass.ENERGY: SensorStateClass.TOTAL}
# "%" alone says nothing: it is also a dimmer's current input (QI), a volume or an RGB channel.
# Only the identifier tells humidity apart (HUM on the Quickbus devices).
HUMIDITY_IDENTIFIER_PREFIX = "hum"
# Device class and unit of a 1-Wire sensor by its address prefix; any other prefix shows the bare number.
ONEWIRE_PREFIX_DEVICE_CLASS = {
    ONEWIRE_PREFIX_TEMPERATURE: (SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
    ONEWIRE_PREFIX_HUMIDITY: (SensorDeviceClass.HUMIDITY, PERCENTAGE),
}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    """Set up Comexio sensors based on dynamic type mapping."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    conf = {**entry.data, **entry.options}

    entities: list[SensorEntity] = []
    if conf.get("import_ios", True):
        include_offline = conf.get(CONF_INCLUDE_OFFLINE_EXTENSIONS, False)
        entities.extend(
            ComexioIOSensor(coordinator, coordinator.server_id, io)
            for io in coordinator.data.get("io", [])
            if not io.get("is_binary") and io.get("is_input", True) and not offline_io_skipped(io, include_offline)
        )

    # Quickbus IOs (multitouch, motion detectors, ...) are read-only, outputs included
    entities.extend(
        ComexioQuickbusSensor(coordinator, coordinator.server_id, io)
        for io in quickbus_ios_for_platform(coordinator, conf, "sensor")
    )
    entities.extend(_onewire_sensors(coordinator))

    if conf.get("import_markers", True):
        ignored_ids = coordinator.ignored_marker_ids
        entities.extend(
            ComexioMarkerSensor(coordinator, coordinator.server_id, marker)
            for marker in coordinator.data.get("markers", [])
            if marker["type"] == "analog"
            and marker.get("kind") == MarkerKind.READ_ONLY
            and int(marker["id"]) not in ignored_ids
        )

    # Read-only ("[RO]") analog KNX objects (blind implementation, see project_knx_objects memory) — opt-in, default OFF
    # DPT3.x composite members are skipped here — cover.py/light.py expose the pair as one
    # composite entity instead (see project_knx_write_path_design memory, "Punkt 4, Hälfte (b)").
    if conf.get("import_knx", False):
        ignored_knx = coordinator.ignored_knx_ids
        entities.extend(
            ComexioKnxSensor(coordinator, coordinator.server_id, knx)
            for knx in coordinator.data.get("knx", [])
            if knx["type"] == "analog"
            and knx.get("kind") == MarkerKind.READ_ONLY
            and int(knx["id"]) not in ignored_knx
            and knx.get("knx_composite") is None
        )

    entities.extend(_server_sensors(coordinator, entry))

    async_add_entities(entities)

    sync_plan_sensors = _PlanRunStateSensorSync(hass, coordinator, async_add_entities)
    sync_plan_sensors()
    entry.async_on_unload(coordinator.async_add_listener(sync_plan_sensors))


def _server_sensors(coordinator: ComexioCoordinator, entry: ConfigEntry) -> list[SensorEntity]:
    """The server-level sensors: always present, plus the certificate expiry sensor on a pinned entry."""
    server_id = coordinator.server_id
    sensors: list[SensorEntity] = [
        ComexioSyncStatusSensor(coordinator, server_id),
        ComexioOfflineExtensionsSensor(coordinator, server_id),
        ComexioFunctionPlanBackupSensor(coordinator, server_id),
        ComexioOrphanedBackupsSensor(coordinator, server_id),
        ComexioVersionSensor(coordinator, server_id),
        ComexioPlanChangedSensor(coordinator, server_id),
        ComexioBusLoadSensor(coordinator, server_id),
        ComexioPlanPreviewSensor(coordinator, server_id),
        ComexioExtensionCountSensor(coordinator, server_id),
        ComexioActiveMarkerCountSensor(coordinator, server_id),
        ComexioFunctionPlanCountSensor(coordinator, server_id),
        ComexioWebioCommandCountSensor(coordinator, server_id),
        ComexioWatchdogEventSensor(coordinator, server_id),
        ComexioFreeStorageSensor(coordinator, server_id),
        ComexioLastBootSensor(coordinator, server_id),
        ComexioConnectionSensor(coordinator, server_id),
        ComexioApiWriteErrorsSensor(coordinator, server_id),
        ComexioConfigBackupSensor(coordinator, server_id),
    ]
    if CONF_CERTIFICATE_FINGERPRINT in entry.data:
        sensors.append(ComexioCertificateExpirySensor(coordinator, server_id))
    return sensors


def _onewire_sensors(coordinator: ComexioCoordinator) -> list["ComexioOneWireSensor"]:
    """The analog 1-Wire sensors' entities; the data carries only the imported sensors (import_onewire)."""
    return [ComexioOneWireSensor(coordinator, s) for s in onewire_sensors_for_platform(coordinator, "sensor")]


class _PlanRunStateSensorSync:
    """Coordinator listener: a run-state sensor per new plan, removal of those of deleted plans."""

    def __init__(
        self, hass: HomeAssistant, coordinator: ComexioCoordinator, async_add_entities: AddEntitiesCallback
    ) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._async_add_entities = async_add_entities
        self._known_plans: set[int] = set()
        # The plan_scrape_generation last pruned against: every full poll that read $Fubs prunes
        # once. fub_data alone proves nothing — a failed scrape elsewhere (e.g. a config reload
        # during a sync) leaves it empty while the plans still exist.
        self._pruned_generation = coordinator.plan_scrape_generation - 1

    @callback
    def __call__(self) -> None:
        coordinator = self._coordinator
        current = function_plan_ids(coordinator.api.fub_data)
        if new := current - self._known_plans:
            self._known_plans.update(new)
            self._async_add_entities(
                ComexioFunctionPlanRunStateSensor(coordinator, coordinator.server_id, fub_id) for fub_id in sorted(new)
            )
        scraped = coordinator.scraped_plan_ids
        if scraped is None or self._pruned_generation == coordinator.plan_scrape_generation:
            return
        self._pruned_generation = coordinator.plan_scrape_generation
        ent_reg = er.async_get(self._hass)
        # A plan HA created after the scrape (create_fup during a poll) is in fub_data, not in scraped.
        for fub_id in sorted(self._known_plans - scraped - current):
            self._known_plans.discard(fub_id)
            uid = function_plan_run_state_unique_id(coordinator.server_id, fub_id)
            if entity_id := ent_reg.async_get_entity_id("sensor", DOMAIN, uid):
                _LOGGER.info("Removing %s: function plan %s no longer exists in Comexio", entity_id, fub_id)
                ent_reg.async_remove(entity_id)


def _io_device_class(unit: str, identifier: str) -> SensorDeviceClass | None:
    """The device class of an analog IO, from its unit and, for a percentage, its identifier."""
    if unit == PERCENTAGE and identifier.casefold().startswith(HUMIDITY_IDENTIFIER_PREFIX):
        return SensorDeviceClass.HUMIDITY
    return UNIT_TO_DEVICE_CLASS.get(unit)


class ComexioIOSensor(ComexioIOEntity, SensorEntity):
    """Representation of an analog Comexio Input/Output."""

    def __init__(self, coordinator: ComexioCoordinator, server_id: str, io: dict[str, Any]) -> None:
        super().__init__(coordinator, server_id, io)
        unit = io.get("unit", "")
        unit = COMEXIO_UNIT_TO_HA_UNIT.get(unit, unit)
        self._attr_native_unit_of_measurement = unit
        device_class = _io_device_class(unit, str(io.get("identifier", "")))
        self._attr_device_class = device_class
        self._attr_state_class = (
            SensorStateClass.MEASUREMENT
            if device_class is None
            else DEVICE_CLASS_TO_STATE_CLASS.get(device_class, SensorStateClass.MEASUREMENT)
        )

    @property
    def state_class(self) -> SensorStateClass | None:
        """Suppress long-term statistics while extension is offline to avoid unit-mismatch warnings."""
        if self._ext_name in (self.coordinator.offline_extensions or ()):
            return None
        return self._attr_state_class

    @property
    def native_value(self) -> float | int | str | None:
        val = self.coordinator.io_states.get(self._io_id)
        if val is None:
            return None
        try:
            f = float(val)
            return int(f) if f == int(f) else f
        except (ValueError, TypeError):
            return val


class ComexioQuickbusSensor(ComexioQuickbusIOEntity, ComexioIOSensor):
    """An analog IO of a Quickbus device (brightness, temperature, ...), read-only."""


class ComexioOneWireSensor(ComexioOneWireEntity, RestoreSensor):
    """An analog 1-Wire sensor (temperature OT, humidity OH, ...), read-only, its reading pushed by Web-IO.

    Comexio pushes on change only, so after a restart the last state seeds the reading (restore_onewire_value):
    a steady sensor would otherwise read unknown until its value moves.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ComexioCoordinator, sensor: dict[str, Any]) -> None:
        super().__init__(coordinator, sensor)
        if device_class := ONEWIRE_PREFIX_DEVICE_CLASS.get(sensor.get("prefix", "")):
            self._attr_device_class, self._attr_native_unit_of_measurement = device_class

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is None or last.native_value is None:
            return
        try:
            value = float(cast("SupportsFloat | str", last.native_value))  # a date or other type raises, as before
        except (TypeError, ValueError):
            _LOGGER.debug("%s: last state %r is no reading, not restored", self.entity_id, last.native_value)
            return
        self.coordinator.restore_onewire_value(self._address, value)

    @property
    def native_value(self) -> float | None:
        return self._reading


class ComexioMarkerSensor(ComexioMarkerEntity, SensorEntity):
    """Representation of a read-only ("[RO]"-suffixed) analog Comexio Marker.

    Same unique_id as ComexioMarkerNumber would use for a normal analog marker — HA's
    stale-platform cleanup (__init__.py) removes the writable number entity if a marker
    is renamed to add/drop the [RO] suffix.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ComexioCoordinator, server_id: str, marker: dict[str, Any]) -> None:
        super().__init__(coordinator, server_id, marker)

        if marker.get("type_raw") == MARKER_TYPE_INTERVAL:
            self._attr_icon = "mdi:timer-outline"
        else:
            name_lower = marker["name"].lower()
            is_cover = any(x in name_lower for x in coordinator.cover_keywords)

            if "%" in name_lower or is_cover or "dimmer" in name_lower:
                self._attr_native_unit_of_measurement = PERCENTAGE
                self._attr_icon = "mdi:window-shutter" if is_cover else "mdi:percent"
            elif is_temperature_marker_name(name_lower):
                self._attr_device_class = SensorDeviceClass.TEMPERATURE
                self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            else:
                self._attr_icon = "mdi:gauge"

    @property
    def native_value(self) -> float | None:
        """Return the current value from coordinator cache."""
        val = self._source_value
        if val is None:
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None


class ComexioKnxSensor(ComexioKnxEntity, ComexioMarkerSensor):
    """A read-only ("[RO]") analog Comexio KNX object (blind implementation, see project_knx_objects memory)."""

    def __init__(self, coordinator: ComexioCoordinator, server_id: str, knx: dict[str, Any]) -> None:
        super().__init__(coordinator, server_id, knx)

        # Same DPT-over-name-heuristic precedence as ComexioKnxNumber (see its own comment,
        # number.py) — a read-only KNX object must not inherit ComexioMarkerSensor's
        # temperature name guess (is_temperature_marker_name) when the resolved DPT says otherwise (or says
        # nothing at all, e.g. an unresolved/unmapped DPT keeps the name heuristic instead).
        if knx.get("dpt_min") is not None and knx.get("dpt_max") is not None:
            self._attr_native_unit_of_measurement = knx.get("dpt_unit") or None
            self._attr_device_class = None
            if dpt_device_class := knx.get("dpt_device_class"):
                try:
                    self._attr_device_class = SensorDeviceClass(dpt_device_class)
                except ValueError:
                    # Defensive only — see ComexioKnxNumber's identical guard for why.
                    _LOGGER.debug(
                        "KNX item %s: dpt_device_class '%s' is not a valid SensorDeviceClass, ignoring",
                        self._marker_id,
                        dpt_device_class,
                    )
            self._attr_icon = "mdi:knx"


ATTR_FAILED_WRITES = "failed_writes"
ATTR_PROGRESS_DETAILS = "progress_details"


class ComexioSyncStatusSensor(CoordinatorEntity[ComexioCoordinator], RestoreEntity, SensorEntity):
    """Representation of the integration's sync status."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SYNC_STATES

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_webio_sync_status_sensor"
        self._attr_translation_key = "sync_status"
        self._attr_icon = "mdi:cloud-sync"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._restore_last_outcome(await self.async_get_last_state())

    def _restore_last_outcome(self, last_state: State | None) -> None:
        """Carry an aborted or partial sync's outcome over a reload or HA restart.

        Every sync ends with a reload, which builds a new coordinator whose sync_error and
        sync_failed_writes start empty — without this the sensor read "idle" right after every
        failed sync. A coordinator that already has an outcome of its own keeps it.
        """
        coordinator = self.coordinator
        if last_state is None or coordinator.in_sync or coordinator.sync_error or coordinator.sync_failed_writes:
            return
        failed = last_state.attributes.get(ATTR_FAILED_WRITES)
        if isinstance(failed, str):
            failed = [failed]
        restored = [str(name) for name in failed] if isinstance(failed, list) else []
        if last_state.state == SYNC_STATE_ERROR:
            coordinator.sync_error = True
            coordinator.sync_failed_writes = restored
        elif last_state.state == SYNC_STATE_PARTIAL:
            if not restored:
                # The list is always written with the state; this only keeps a damaged restore
                # entry from silently turning "partial" into "idle".
                _LOGGER.warning("Restored a partial sync state without its failed_writes list")
                restored = ["(names not restored)"]
            coordinator.sync_failed_writes = restored
        else:
            return
        details = last_state.attributes.get(ATTR_PROGRESS_DETAILS)
        if isinstance(details, str):
            coordinator.sync_progress_text = details

    @property
    def native_value(self) -> str:
        if getattr(self.coordinator, "in_sync", False):
            return SYNC_STATE_SYNCING
        if getattr(self.coordinator, "sync_error", False):
            return SYNC_STATE_ERROR
        return SYNC_STATE_PARTIAL if getattr(self.coordinator, "sync_failed_writes", None) else SYNC_STATE_IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {ATTR_PROGRESS_DETAILS: getattr(self.coordinator, "sync_progress_text", "Idle")}
        if failed_writes := getattr(self.coordinator, "sync_failed_writes", None):
            attrs[ATTR_FAILED_WRITES] = list(failed_writes)
        if getattr(self.coordinator, "sync_progress_pct", None) is not None:
            attrs["progress"] = self.coordinator.sync_progress_pct
        if getattr(self.coordinator, "sync_current_step", None) is not None:
            attrs["current_step"] = self.coordinator.sync_current_step
        return attrs


class ComexioFunctionPlanBackupSensor(
    ComexioFunctionPlanEntityMixin, CoordinatorEntity[ComexioCoordinator], SensorEntity
):
    """Diagnostic sensor summarizing stored function plan backup snapshots."""

    _attr_has_entity_name = True
    _hub_era_name = "Function Plan Backups"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Backups"
    _attr_icon = "mdi:backup-restore"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_function_plan_backups_sensor"

    async def async_added_to_hass(self) -> None:
        """Load the backup stores so the summary is available right after startup."""
        await super().async_added_to_hass()
        await self.coordinator.function_plan_backup.async_load()
        self.async_write_ha_state()

    @property
    def native_value(self) -> int:
        summary = self.coordinator.function_plan_backup.summary()
        return summary["auto_snapshots"] + summary["change_snapshots"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.coordinator.function_plan_backup.summary()


class ComexioOrphanedBackupsSensor(ComexioStableEntityIdMixin, CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic count of the stored snapshots of deleted function plans — next to 'Backups'.

    Above 0 there is something to restore or delete in the 'Plan' selector's orphaned-plans view;
    counted from the same source, so the two never disagree. Unknown without a live plan list
    (a failed $Fubs fetch), where every plan would look deleted. The total stays in 'Backups'.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:file-question-outline"
    _attr_translation_key = "orphaned_backups"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_orphaned_backups"

    @property
    def device_info(self) -> DeviceInfo:
        return function_plan_device_info(self.coordinator)

    async def async_added_to_hass(self) -> None:
        """Load the backup stores so the count is available right after startup."""
        await super().async_added_to_hass()
        await self.coordinator.function_plan_backup.async_load()
        self.async_write_ha_state()

    def _summary(self) -> tuple[int, list[dict[str, Any]]] | None:
        fub_data = self.coordinator.live_plan_list()
        if fub_data is None:
            return None
        return summarize_orphaned_backups(self.coordinator.function_plan_backup.orphaned_plans_sync(fub_data))

    @property
    def native_value(self) -> int | None:
        summary = self._summary()
        return None if summary is None else summary[0]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        summary = self._summary()
        return {"plans": [] if summary is None else summary[1]}


class ComexioOfflineExtensionsSensor(CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor listing extension modules currently offline."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:lan-disconnect"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_offline_extensions_sensor"
        self._attr_translation_key = "offline_extensions"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    @property
    def native_value(self) -> int:
        return len(self.coordinator.offline_extensions or ())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"extensions": sorted(self.coordinator.offline_extensions or ())}


class ComexioVersionSensor(CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor exposing Comexio's own firmware/frontend version (e.g. "11.0.2").

    Also stamped onto the hub device's sw_version so it shows on the device info page —
    HA merges device_info fields from every entity that shares the device identifier.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:chip"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_version_sensor"
        self._attr_translation_key = "comexio_version"

    @property
    def device_info(self) -> DeviceInfo:
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }
        if version := self.coordinator.api.comexio_version:
            info["sw_version"] = version
        return info

    @property
    def native_value(self) -> str | None:
        return self.coordinator.api.comexio_version


class ComexioPlanChangedSensor(ComexioFunctionPlanEntityMixin, CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor listing plans whose auto-backup got a new snapshot this poll cycle.

    Pure last-cycle control aid (does not accumulate across polls): right after making an
    intentional plan edit, this sensor lets you confirm that exactly the expected plan(s)
    changed and no others — a quick way to catch unexpected wiring changes in plans that
    were not meant to be touched.
    """

    _attr_has_entity_name = True
    _hub_era_name = "Plan Changed"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:file-compare"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_plan_changed_sensor"
        self._attr_translation_key = "plan_changed"

    @property
    def native_value(self) -> int | None:
        # A setup from the saved config (#250) checks no plan backups: unknown, not 0.
        if self.coordinator.awaiting_poll:
            return None
        return len(self.coordinator.last_changed_plans)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"plans": self.coordinator.last_changed_plans}


class ComexioBusLoadSensor(SensorEntity):
    """Comexio internal bus/CPU workload (%), polled on its own fast cadence.

    Deliberately NOT a CoordinatorEntity: the reading changes every ~10s (see
    const.BUS_LOAD_POLL_INTERVAL_SEC) via a dedicated dispatcher signal — routing it
    through the main coordinator would notify every other entity on each tick for no
    benefit.

    Sustained-rise/overload detection lives in the Bus-Load-Watchdog
    (coordinator._evaluate_bus_load_watchdog); this sensor just exposes the raw reading.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:chip"
    _attr_name = "Bus Workload"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        self.coordinator = coordinator
        self.server_id = server_id
        self._attr_unique_id = f"comexio_{server_id}_bus_load_sensor"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    @property
    def native_value(self) -> int | None:
        return self.coordinator.bus_workload

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, bus_load_signal(self.server_id), self._handle_bus_load_update)
        )

    @callback
    def _handle_bus_load_update(self) -> None:
        self.async_write_ha_state()


class _ComexioSystemInfoSensor(ComexioStableEntityIdMixin, SensorEntity):
    """Base of the system info sensors: fed by the coordinator's own system info poll.

    Not a CoordinatorEntity, like ComexioBusLoadSensor: the readings arrive via system_info_signal, from
    the config poll (free storage) and the uptime tick (boot time), not from the entity's own update.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unique_id_suffix: str

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        self.coordinator = coordinator
        self.server_id = server_id
        self._attr_unique_id = f"comexio_{server_id}_{self._unique_id_suffix}"

    @property
    def device_info(self) -> DeviceInfo:
        return hub_device_info(self.coordinator)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, system_info_signal(self.server_id), self.async_write_ha_state)
        )


class ComexioFreeStorageSensor(_ComexioSystemInfoSensor):
    """Free space of the Comexio's internal storage (%), from the system dashboard."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:harddisk"
    _attr_translation_key = "free_storage"
    _unique_id_suffix = "free_storage_sensor"

    @property
    def native_value(self) -> float | None:
        return self.coordinator.system_info.free_storage_percent


class ComexioLastBootSensor(_ComexioSystemInfoSensor):
    """When the Comexio system last started: now - its uptime, held steady between polls (see system_info)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "last_boot"
    _unique_id_suffix = "last_boot_sensor"

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.system_info.boot_time


class ComexioConnectionSensor(ComexioStableEntityIdMixin, SensorEntity):
    """How HA talks to Comexio: HTTPS with the pinned certificate, plain HTTP, or stopped on a changed certificate.

    Not a CoordinatorEntity: while the entry is loaded it stays available when the polls fail on a changed
    certificate, which is just when an automation wants to see it. A setup that meets a changed certificate
    loads the entry read only from the saved config (#250), so the sensor shows it after a restart too; only
    without a saved config the entry does not load, the sensor is unavailable and the repair alone remains.
    Follows the certificate_changed repair through the issue registry, and the rule's check of a changed
    certificate (#294) through its dispatcher signal: HA sends nothing to Comexio during that check either, so it
    shows certificate_changed too. A new pin changes the entry data, which reloads the entry and so this sensor.
    The fingerprints are public certificate hashes, kept out of the recorder only because they never
    change between states. pinned_at is when the pin was written (None for a pin from before it was
    recorded); HA's own "last changed" restarts with every restart and so cannot tell. The presented
    fingerprint is there only while the repair is open or the rule checks a certificate.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CONNECTION_STATES
    _attr_translation_key = "connection"
    _unrecorded_attributes = frozenset({ATTR_PINNED_FINGERPRINT, ATTR_PINNED_AT, ATTR_PRESENTED_FINGERPRINT})

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"comexio_{server_id}_connection"

    @property
    def device_info(self) -> DeviceInfo:
        return hub_device_info(self.coordinator)

    @property
    def native_value(self) -> str:
        state = connection_state(self.hass, self.coordinator.config_entry)
        if state == CONNECTION_HTTP or self._presented() is None:
            return state
        return CONNECTION_CERTIFICATE_CHANGED

    def _presented(self) -> str | None:
        """The certificate Comexio presents instead of the pin: the repair's, else the one the rule checks."""
        entry = self.coordinator.config_entry
        return presented_fingerprint(self.hass, entry.entry_id) or certificate_in_check(self.hass, entry)

    @property
    def icon(self) -> str:
        state = self.native_value
        if state == CONNECTION_HTTP:
            return "mdi:lock-open-variant"
        return "mdi:lock-alert" if state == CONNECTION_CERTIFICATE_CHANGED else "mdi:lock"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        entry = self.coordinator.config_entry
        pinned = entry.data.get(CONF_CERTIFICATE_FINGERPRINT)
        attributes: dict[str, Any] = {
            ATTR_PINNED_FINGERPRINT: format_fingerprint(pinned) if pinned is not None else None,
            ATTR_PINNED_AT: entry.data.get(CONF_CERTIFICATE_PINNED_AT) if pinned is not None else None,
        }
        if (presented := self._presented()) is not None:
            attributes[ATTR_PRESENTED_FINGERPRINT] = format_fingerprint(presented)
        return attributes

    async def async_added_to_hass(self) -> None:
        issue_id = certificate_issue_id(self.coordinator.config_entry.entry_id)

        @callback
        def _is_this_issue(data: ir.EventIssueRegistryUpdatedData) -> bool:
            return data["domain"] == DOMAIN and data["issue_id"] == issue_id

        @callback
        def _issue_updated(_event: Event[ir.EventIssueRegistryUpdatedData]) -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            self.hass.bus.async_listen(
                ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, _issue_updated, event_filter=_is_this_issue
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                certificate_check_signal(self.coordinator.config_entry.entry_id),
                self.async_write_ha_state,
            )
        )


def _stored_utc_date(text: object) -> datetime | None:
    """A date the expiry sensor stored, in UTC; None when it is missing or cannot be one (stored data edited by hand).

    Every state write of a timestamp converts it to UTC, so a date that cannot be converted would make each
    write fail: one without a zone, or one with a zone at the edge of the calendar (0001-01-01T00:00:00+05:00).
    """
    try:
        # parse_datetime gives None for text that is no date, but raises for a well-formed impossible one.
        date = dt_util.parse_datetime(str(text))
        if date is None or date.utcoffset() is None:
            return None
        return dt_util.as_utc(date)
    except (ValueError, OverflowError):
        return None


class ComexioCertificateExpirySensor(ComexioStableEntityIdMixin, RestoreEntity, SensorEntity):
    """When the pinned certificate stops being valid (attribute valid_from: when it started); only on a pinned entry.

    Read from a bare TLS handshake (no request, no credentials) at setup and every
    CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC. The dates are taken only from the pinned certificate itself: a
    handshake that presents another one (the certificate_changed repair's business, raised by the polls)
    changes nothing here. A failed read keeps the last value, which survives a restart as long as the pin
    stays the same; unknown means not read yet or a certificate whose dates cannot be read, never one that
    does not expire. Not a CoordinatorEntity: it does not depend on the polls, and a new pin reloads the
    entry and so this sensor.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:certificate-outline"
    _attr_translation_key = "certificate_expiry"
    _unrecorded_attributes = frozenset({ATTR_VALID_FROM})

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"comexio_{server_id}_{CERTIFICATE_EXPIRY_UNIQUE_ID_SUFFIX}"
        data = coordinator.config_entry.data
        self._host: str = data[CONF_HOST]
        self._pin: str = data[CONF_CERTIFICATE_FINGERPRINT]
        self._attr_native_value: datetime | None = None
        self._valid_from: datetime | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._read_failed = False

    @property
    def device_info(self) -> DeviceInfo:
        return hub_device_info(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {ATTR_VALID_FROM: self._valid_from}

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        if self._attr_native_value is None or self._valid_from is None:
            return None
        return RestoredExtraData(
            {
                STORED_FINGERPRINT: self._pin,
                STORED_VALID_FROM: self._valid_from.isoformat(),
                STORED_VALID_UNTIL: self._attr_native_value.isoformat(),
            }
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_extra_data()) is not None:
            self._restore(last.as_dict())
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._start_read, timedelta(seconds=CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC)
            )
        )
        self._start_read()

    async def async_will_remove_from_hass(self) -> None:
        if self._read_task is not None:
            self._read_task.cancel()

    def _restore(self, stored: dict[str, Any]) -> None:
        """Take the dates stored at the last stop, if they belong to the pin of this setup."""
        if stored.get(STORED_FINGERPRINT) != self._pin:
            return
        valid_from = _stored_utc_date(stored.get(STORED_VALID_FROM))
        valid_until = _stored_utc_date(stored.get(STORED_VALID_UNTIL))
        if valid_from is not None and valid_until is not None and valid_from <= valid_until:
            self._valid_from, self._attr_native_value = valid_from, valid_until
        else:
            _LOGGER.debug(
                "Comexio at %s: stored certificate dates missing, unreadable or in reverse order, "
                "waiting for the next read",
                self._host,
            )

    @callback
    def _start_read(self, _now: datetime | None = None) -> None:
        if self._read_task is not None and not self._read_task.done():
            return
        self._read_task = self.coordinator.config_entry.async_create_background_task(
            self.hass, self._async_read(), f"comexio certificate expiry {self._host}"
        )

    async def _async_read(self) -> None:
        try:
            info = await fetch_certificate(self._host)
        except (ComexioError, ValueError) as err:
            # Once per outage at INFO: the value shown stays right until Comexio replaces the certificate.
            level = logging.DEBUG if self._read_failed else logging.INFO
            self._read_failed = True
            _LOGGER.log(
                level, "Comexio at %s: certificate validity not read, keeping the last one: %s", self._host, err
            )
            return
        except Exception:
            # Logged here: the task is held until the next read, so asyncio would report it a day late if at all.
            _LOGGER.exception("Comexio at %s: certificate validity read failed unexpectedly", self._host)
            return
        self._read_failed = False
        if info.fingerprint != self._pin:
            _LOGGER.debug(
                "Comexio at %s presents certificate %s, not the pinned one: its validity is not shown",
                self._host,
                format_fingerprint(info.fingerprint),
            )
            return
        valid_from, valid_until = info.not_valid_before, info.not_valid_after
        if valid_from is not None and valid_until is not None and valid_from > valid_until:
            # Unknown, like the restore: an expiry before the start would read as an expired certificate.
            _LOGGER.debug("Comexio at %s: certificate validity dates are in reverse order, not shown", self._host)
            valid_from = valid_until = None
        self._valid_from, self._attr_native_value = valid_from, valid_until
        self.async_write_ha_state()


class ComexioApiWriteErrorsSensor(ComexioStableEntityIdMixin, SensorEntity):
    """Diagnostic counter of the value writes that failed since HA started (#289).

    Counts every failed write of ComexioAPI.set_value (marker, KNX object, IO) whatever the cause and whichever
    way it goes: /api/, or the admin session for an IO like AO*. The attributes name the sends repeated after a
    dropped connection, the writes that repetition saved, and the latest three failures with time, target and
    error class. Kept in memory: HA restarting or the entry reloading starts at 0. Not a
    CoordinatorEntity: a write fails between polls, so it follows the counters themselves.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:alert-circle-outline"
    _attr_translation_key = "api_write_errors"
    _unrecorded_attributes = frozenset({ATTR_LAST_FAILURES})

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"comexio_{server_id}_api_write_errors"

    @property
    def device_info(self) -> DeviceInfo:
        return hub_device_info(self.coordinator)

    @property
    def native_value(self) -> int:
        return self.coordinator.api.write_stats.failed

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.coordinator.api.write_stats.attributes()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.api.write_stats.add_listener(self.async_write_ha_state))


class ComexioConfigBackupSensor(ComexioStableEntityIdMixin, SensorEntity):
    """Diagnostic sensor: when Comexio's configuration was last saved from the OS update dialog, and where.

    The state is the moment of the backup; the attributes name the file (`path`), its `size` in bytes and the
    Comexio OS `version` that ran when it was taken. The record is kept across restarts (config_backup.py), the
    files themselves belong to the user. Unknown until the first backup. Not a CoordinatorEntity: a backup is taken
    between polls, so it follows the dispatcher signal of the record.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:content-save-outline"
    _attr_translation_key = "config_backup"
    _unrecorded_attributes = frozenset({ATTR_BACKUP_PATH})

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"comexio_{server_id}_config_backup"

    @property
    def device_info(self) -> DeviceInfo:
        return hub_device_info(self.coordinator)

    @property
    def native_value(self) -> datetime | None:
        last = self.coordinator.config_backup.last
        return last.taken_at if last else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if (last := self.coordinator.config_backup.last) is None:
            return None
        return {ATTR_BACKUP_PATH: last.path, ATTR_BACKUP_SIZE: last.size, ATTR_BACKUP_VERSION: last.version}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self.coordinator.config_backup.async_load()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, config_backup_signal(self.coordinator.server_id), self.async_write_ha_state
            )
        )


class ComexioExtensionCountSensor(CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor: number of Comexio extension modules known to HA (online + offline)."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:expansion-card"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_extension_count_sensor"
        self._attr_translation_key = "extension_count"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.get("extensions", {}))


class ComexioActiveMarkerCountSensor(CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor: number of active (non-ignored) markers known to HA."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:map-marker-multiple"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_active_marker_count_sensor"
        self._attr_translation_key = "active_marker_count"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    @property
    def native_value(self) -> int:
        ignored = self.coordinator.ignored_marker_ids
        return sum(int(m["id"]) not in ignored for m in self.coordinator.data.get("markers", []))


class ComexioFunctionPlanCountSensor(
    ComexioFunctionPlanEntityMixin, CoordinatorEntity[ComexioCoordinator], SensorEntity
):
    """Diagnostic sensor: total number of function plans on the Comexio server (managed + others)."""

    _attr_has_entity_name = True
    _hub_era_name = "Function Plan Count"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:sitemap"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_function_plan_count_sensor"
        self._attr_translation_key = "function_plan_count"

    @property
    def native_value(self) -> int | None:
        # A setup from the saved config (#250) has read no plan list: unknown, not 0.
        if self.coordinator.awaiting_poll:
            return None
        return len(self.coordinator.api.fub_data)


class ComexioWebioCommandCountSensor(CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor: number of Web-IO commands HA has registered on the Comexio server."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:swap-horizontal"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_webio_command_count_sensor"
        self._attr_translation_key = "webio_command_count"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.get("webio_commands", {}))


class ComexioWatchdogEventSensor(CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor exposing the most recent Bus-Load-Watchdog event, if any.

    Ties the statistics sensors together with the watchdog for exactly the diagnosis
    context a Repair/Issue investigation needs: last trigger time, culprit plan, outcome.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:pulse"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_watchdog_event_sensor"
        self._attr_translation_key = "watchdog_event"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    @property
    def _last_event(self) -> dict[str, Any] | None:
        history = self.coordinator.watchdog_history
        return history[-1] if history else None

    @property
    def native_value(self) -> datetime | None:
        event = self._last_event
        return dt_util.parse_datetime(event["timestamp"]) if event else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not (event := self._last_event):
            return {}
        return {
            "trigger_type": event.get("trigger_type"),
            "culprit_plan": event.get("culprit_plan"),
            "outcome": event.get("outcome"),
        }


class ComexioPlanPreviewSensor(ComexioFunctionPlanEntityMixin, CoordinatorEntity[ComexioCoordinator], SensorEntity):
    """Diagnostic sensor naming the last generated Function Plan preview (plan, source, time).

    Fed by coordinator.async_generate_plan_preview, called either from plan_preview (plan card,
    'Plan'/'Backup' selection) or a function_plan_visualize service call with format=svg (live or a stored
    backup snapshot) — both paths update the same coordinator.last_plan_preview, so this
    sensor always reflects whatever was last generated, regardless of the trigger.
    Like the preview image, it survives a restart: coordinator.async_load_plan_preview restores
    last_plan_preview from .storage before the platforms are set up. No entity_picture: the
    picture is the preview image, served only through HA's authenticated image proxy — a
    /local/ file would be readable by anyone reaching HA.
    """

    _attr_has_entity_name = True
    _hub_era_name = "Plan Preview Info"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:image-outline"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"comexio_{server_id}_plan_preview_sensor"
        self._attr_translation_key = "plan_preview"

    @property
    def native_value(self) -> str | None:
        preview = self.coordinator.last_plan_preview
        return preview.get("plan_name") if preview else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        preview = self.coordinator.last_plan_preview or {}
        return {
            "fub_id": preview.get("fub_id"),
            "source": preview.get("source"),
            "generated_at": preview.get("generated_at"),
        }


_PLAN_RUN_STATE_ICONS = {
    PLAN_RUN_STATE_RUNNING: "mdi:play-circle-outline",
    PLAN_RUN_STATE_STOPPED: "mdi:stop-circle-outline",
    PLAN_TRANSITION_STARTING: "mdi:progress-clock",
    PLAN_TRANSITION_STOPPING: "mdi:progress-clock",
}


class ComexioFunctionPlanRunStateSensor(
    ComexioStableEntityIdMixin, CoordinatorEntity[ComexioCoordinator], SensorEntity
):
    """Whether one function plan runs in Comexio — on the function plan sub-device.

    Reads the plan's Active flag from api.fub_data: a full poll that decodes $Fubs refreshes it
    (one that cannot keeps the cached plans and their flags), the run-state poll in between (see
    coordinator.async_start_plan_run_state_poll), and HA's own start/stop right away. While HA
    itself starts or stops the plan, the state is starting/stopping (coordinator.async_plan_transition).
    The id carries only the plan id; the plan name is the display name alone.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = PLAN_RUN_STATES
    _attr_translation_key = "function_plan_run_state"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str, fub_id: int) -> None:
        super().__init__(coordinator)
        self._fub_id = fub_id
        self._attr_unique_id = function_plan_run_state_unique_id(server_id, fub_id)

    @property
    def _fub(self) -> dict[str, Any] | None:
        return function_plan_info(self.coordinator.api.fub_data, self._fub_id) or None

    @property
    def name(self) -> str:
        fub = self._fub
        # The device is already called "<server> # Function plans", so the plan name alone reads well.
        return (fub or {}).get("Name") or f"Plan {self._fub_id}"

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.plan_run_state_available(self._fub_id) and self._fub is not None

    @property
    def native_value(self) -> str | None:
        if transition := self.coordinator.plan_transition(self._fub_id):
            return transition
        active = self.coordinator.api.get_fub_active(self._fub_id) if self._fub is not None else None
        if active is None:
            return None
        return PLAN_RUN_STATE_RUNNING if active else PLAN_RUN_STATE_STOPPED

    @property
    def icon(self) -> str:
        state = self.native_value
        if state is None:
            return "mdi:help-circle-outline"
        return _PLAN_RUN_STATE_ICONS.get(state, "mdi:help-circle-outline")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"fub_id": self._fub_id}

    @property
    def device_info(self) -> DeviceInfo:
        return function_plan_device_info(self.coordinator)
