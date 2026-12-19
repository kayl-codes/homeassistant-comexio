"""Entity naming rules: stable entity_ids and the config entry schema migration.

The rule behind all of these: ids carry only the technical address (server, extension, IO /
marker / KNX id), only the display name carries the Comexio description.
"""

import asyncio
import inspect
from typing import Any
from unittest.mock import MagicMock

from homeassistant.helpers.entity import Entity
import pytest

from custom_components.comexio.const import (
    CONF_ENTITY_ID_MIGRATION_IGNORED,
    CONF_KNX_PRERELEASE_CLEANUP_PENDING,
    CONF_SCHEMA_IO,
    CONFIG_ENTRY_MINOR_VERSION,
    DEFAULT_SCHEMA_IO,
    LEGACY_DEFAULT_SCHEMA_IO,
    entity_id_migration_target,
    extension_device_name,
    extension_firmware_object_id,
    hub_era_object_id,
    marker_device_name,
    migrate_entry_options,
    onewire_device_name,
    quickbus_device_name,
    stable_object_id,
)
from custom_components.comexio.entity import ComexioFunctionPlanEntityMixin, ComexioStableEntityIdMixin


@pytest.mark.parametrize(
    ("unique_id", "expected"),
    [
        ("comexio_iosrv1_iox1_ai7", "iosrv1_iox1_ai7"),
        ("comexio_iosrv1_m12", "iosrv1_m12"),
        ("comexio_iosrv1_k5", "iosrv1_k5"),
        ("comexio_iosrv1_k1_k2", "iosrv1_k1_k2"),
        ("comexio_iosrv1_qb211", "iosrv1_qb211"),
        ("comexio_iosrv1_onewire_ot1", "iosrv1_onewire_ot1"),
        ("comexio_iosrv1_onewire_problem", "iosrv1_onewire_problem"),
        ("comexio_iosrv1_doorstation2_camera", "iosrv1_doorstation2_camera"),
        ("comexio_iosrv1_doorstation2_di1_doorbell", "iosrv1_doorstation2_di1_doorbell"),
        ("comexio_iosrv1_fub19", "iosrv1_fub19"),
        ("comexio_iosrv1_orphaned_backups", "iosrv1_orphaned_backups"),
        ("comexio_iosrv1_api_write_errors", "iosrv1_api_write_errors"),
        ("comexio_iosrv1_config_backup", "iosrv1_config_backup"),
        ("comexio_iosrv1_managed_plans_problem", "iosrv1_managed_plans_problem"),
        ("comexio_iosrv1_function_plan_auto_start", "iosrv1_function_plan_auto_start"),
        ("comexio_iosrv1_function_plan_auto_start_user", "iosrv1_function_plan_auto_start_user"),
        ("comexio_io-srv_ext 2_ei1_win", "io_srv_ext_2_ei1_win"),
    ],
)
def test_stable_object_id_is_the_unique_id_address(unique_id: str, expected: str) -> None:
    assert stable_object_id(unique_id) == expected


def _stable_id_entity_classes() -> list[type]:
    from custom_components.comexio import binary_sensor, sensor, switch

    return [
        sensor.ComexioOrphanedBackupsSensor,
        sensor.ComexioFunctionPlanRunStateSensor,
        binary_sensor.ComexioManagedPlansProblemSensor,
        switch.ComexioPlanAutoStartSwitch,
        switch.ComexioUserPlanAutoStartSwitch,
    ]


@pytest.mark.parametrize("cls", _stable_id_entity_classes(), ids=lambda cls: cls.__name__)
def test_function_plan_entities_without_hub_era_request_a_stable_entity_id(cls: type) -> None:
    """Review (Copilot, #132): without the mixin the entity_id follows the translated name and language."""
    assert issubclass(cls, ComexioStableEntityIdMixin)


class _FakeEntity:
    """Stands in for homeassistant Entity: records that the base hook ran."""

    prepared = False

    async def async_prepare_to_add_to_hass(self) -> None:
        self.prepared = True


class _Entity(ComexioStableEntityIdMixin, _FakeEntity):
    def __init__(self, unique_id: str | None, domain: str = "binary_sensor") -> None:
        self.unique_id = unique_id
        self.entity_id = None  # type: ignore[assignment]
        self.platform = MagicMock(domain=domain)  # type: ignore[assignment]


def test_entity_requests_stable_entity_id_for_its_platform_domain() -> None:
    entity = _Entity("comexio_iosrv1_iox1_ai7")

    asyncio.run(entity.async_prepare_to_add_to_hass())

    assert entity.prepared
    assert entity.entity_id == "binary_sensor.iosrv1_iox1_ai7"


def test_entity_without_unique_id_leaves_entity_id_to_ha() -> None:
    entity = _Entity(None, domain="switch")

    asyncio.run(entity.async_prepare_to_add_to_hass())

    assert entity.prepared
    assert entity.entity_id is None


def test_new_default_io_schema_has_no_extension_name() -> None:
    assert DEFAULT_SCHEMA_IO == "{IoId} {IoTitle}"


def test_migration_pins_legacy_io_schema_when_never_saved() -> None:
    options = migrate_entry_options(2, {}, {"scan_interval": 600})

    assert options == {"scan_interval": 600, CONF_SCHEMA_IO: LEGACY_DEFAULT_SCHEMA_IO}


@pytest.mark.parametrize(
    ("data", "options"),
    [({}, {CONF_SCHEMA_IO: "{IoTitle}"}), ({CONF_SCHEMA_IO: "{IoTitle}"}, {})],
)
def test_migration_keeps_a_saved_io_schema(data: dict[str, Any], options: dict[str, Any]) -> None:
    assert migrate_entry_options(2, data, options) == options


def test_migration_from_1_1_sets_knx_flag_and_pins_schema() -> None:
    options = migrate_entry_options(1, {}, {})

    assert options == {CONF_KNX_PRERELEASE_CLEANUP_PENDING: True, CONF_SCHEMA_IO: LEGACY_DEFAULT_SCHEMA_IO}


def test_migration_is_a_no_op_at_current_version() -> None:
    assert migrate_entry_options(CONFIG_ENTRY_MINOR_VERSION, {}, {"a": 1}) == {"a": 1}


@pytest.mark.parametrize(
    ("entity_id", "unique_id", "suggested", "expected"),
    [
        # Name-derived entity_id of a stable-id entity converges on the technical address.
        (
            "binary_sensor.iosrv1_iox1_iox1_ai7_p5_1_flur_pm_bewegung_ws",
            "comexio_iosrv1_iox1_ai7",
            "iosrv1_iox1_ai7",
            "binary_sensor.iosrv1_iox1_ai7",
        ),
        ("switch.iosrv1_markers_m12_licht", "comexio_iosrv1_m12", "iosrv1_m12", "switch.iosrv1_m12"),
        # Already stable: nothing to do.
        ("binary_sensor.iosrv1_iox1_ai7", "comexio_iosrv1_iox1_ai7", "iosrv1_iox1_ai7", None),
        # Not yet re-added since the stable-id change (no suggested_object_id): left alone.
        ("binary_sensor.iosrv1_iox1_iox1_ai7_x", "comexio_iosrv1_iox1_ai7", None, None),
        # A suggested_object_id that is not ours (e.g. set by something else) is not trusted.
        ("sensor.iosrv1_x", "comexio_iosrv1_iox1_ai7", "something_else", None),
        # Legacy doubled server prefix on diagnostic entities is still corrected.
        (
            "button.comexio_iosrv1_iosrv1_sync",
            "comexio_iosrv1_webio_sync_start_btn",
            None,
            "button.comexio_iosrv1_sync",
        ),
        ("sensor.iosrv1_sync_status", "comexio_iosrv1_webio_sync_status_sensor", None, None),
    ],
)
def test_entity_id_migration_target(
    entity_id: str, unique_id: str, suggested: str | None, expected: str | None
) -> None:
    assert entity_id_migration_target(entity_id, unique_id, suggested, "iosrv1") == expected


def test_migration_resets_the_old_entity_id_ignore_flag() -> None:
    options = migrate_entry_options(2, {}, {CONF_SCHEMA_IO: "{IoTitle}", CONF_ENTITY_ID_MIGRATION_IGNORED: True})

    assert options == {CONF_SCHEMA_IO: "{IoTitle}"}


def test_function_plan_device_sorts_right_below_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    """The plan sub-device keeps its own identifier and its '#' name sorts before every extension."""
    from custom_components.comexio import entity

    monkeypatch.setattr(entity, "hub_device_id", lambda _coordinator: "hub-device")
    coordinator = MagicMock(server_id="iosrv1")

    info = entity.function_plan_device_info(coordinator)

    assert info["identifiers"] == {("comexio", "iosrv1_function_plans")}
    assert info["via_device_id"] == "hub-device"
    device_names = [
        extension_device_name("iosrv1", "IOX1"),
        extension_device_name("iosrv1", "BASE"),
        quickbus_device_name("iosrv1", "MT1"),
        info["name"],
        marker_device_name("iosrv1"),
        onewire_device_name("iosrv1"),
        "iosrv1 KNX",
        "iosrv1",
    ]
    # Letter tags without brackets: HA's frontend (ICU) sorts '[' before '#', which would push the plan device down.
    assert sorted(device_names, key=str.casefold) == [
        "iosrv1",
        "iosrv1 # Function plans",
        "iosrv1 1-Wire",
        "iosrv1 BASE",
        "iosrv1 EXT - IOX1",
        "iosrv1 KNX",
        "iosrv1 Markers",
        "iosrv1 QB - MT1",
    ]


def _function_plan_entity_classes() -> list[type]:
    from custom_components.comexio import button, image, select, sensor

    return [
        select.ComexioPlanSelectEntity,
        select.ComexioPlanBackupSelectEntity,
        image.ComexioPlanPreviewImage,
        sensor.ComexioFunctionPlanBackupSensor,
        sensor.ComexioPlanChangedSensor,
        sensor.ComexioFunctionPlanCountSensor,
        sensor.ComexioPlanPreviewSensor,
        button.ComexioPlanToggleButton,
    ]


@pytest.mark.parametrize(
    ("class_name", "expected"),
    [
        # Object ids of the entity_ids the plan card docs (docs/FUNCTION_PLAN_PREVIEW.md) and existing installs use.
        ("ComexioPlanSelectEntity", "iosrv1_function_plans"),
        ("ComexioPlanBackupSelectEntity", "iosrv1_function_plan_backup"),
        ("ComexioPlanPreviewImage", "iosrv1_plan_preview"),
        ("ComexioFunctionPlanBackupSensor", "iosrv1_function_plan_backups"),
        ("ComexioPlanChangedSensor", "iosrv1_plan_changed"),
        ("ComexioFunctionPlanCountSensor", "iosrv1_function_plan_count"),
        ("ComexioPlanPreviewSensor", "iosrv1_plan_preview_info"),
        ("ComexioPlanToggleButton", "iosrv1_function_plan_toggle"),
    ],
)
def test_function_plan_entities_keep_their_hub_era_entity_id(class_name: str, expected: str) -> None:
    """Moving to the function plan sub-device must not change the entity_id a new install gets."""
    cls = next(c for c in _function_plan_entity_classes() if c.__name__ == class_name)

    assert issubclass(cls, ComexioFunctionPlanEntityMixin)
    assert hub_era_object_id("iosrv1", cls._hub_era_name) == expected


class _PlanEntity(ComexioFunctionPlanEntityMixin, _FakeEntity):
    _hub_era_name = "Plan Preview"

    def __init__(self, server_id: str) -> None:
        self.coordinator = MagicMock(server_id=server_id)
        self.entity_id = None  # type: ignore[assignment]
        self.platform = MagicMock(domain="image")  # type: ignore[assignment]


@pytest.mark.parametrize(
    ("server_id", "expected"),
    [("iosrv1", "image.iosrv1_plan_preview"), ("io-srv 2", "image.io_srv_2_plan_preview")],
)
def test_function_plan_mixin_requests_the_hub_era_entity_id(server_id: str, expected: str) -> None:
    entity = _PlanEntity(server_id)

    asyncio.run(entity.async_prepare_to_add_to_hass())

    assert entity.prepared
    assert entity.entity_id == expected


def test_hook_name_exists_on_home_assistant_entity() -> None:
    """Pins the hook name against the real Entity: a renamed or removed hook would otherwise pass the fakes above."""
    assert inspect.iscoroutinefunction(Entity.async_prepare_to_add_to_hass)


def test_extension_firmware_entity_requests_its_pre_tag_entity_id() -> None:
    from custom_components.comexio.update import ComexioExtensionFirmwareUpdate

    entity = object.__new__(ComexioExtensionFirmwareUpdate)
    entity.server_id = "iosrv1"  # type: ignore[attr-defined]
    entity._ext_name = "UD 1"
    entity.platform = MagicMock(domain="update")  # type: ignore[assignment]

    asyncio.run(entity.async_prepare_to_add_to_hass())

    assert entity.entity_id == "update.iosrv1_ud_1_firmware"


# Entity classes whose entity_id HA derives from the device name + translated entity name (see the
# "HA-derived" rows of the unique_id table in CLAUDE.md). Existing installs already carry these ids;
# a new entity class must not be added here by default — give it ComexioStableEntityIdMixin (or
# ComexioFunctionPlanEntityMixin on the function plan device) unless HA-derived is a deliberate choice.
HA_DERIVED_ENTITY_ID_CLASSES = frozenset(
    {
        "binary_sensor.ComexioSdCardSensor",
        "button.ComexioCancelSyncButton",
        "button.ComexioCleanupButton",
        "button.ComexioEntityIdMigrationButton",
        "button.ComexioFirmwareCheckButton",
        "button.ComexioStatisticsCleanupButton",
        "button.ComexioSyncButton",
        "button.ComexioWebioRangeCheckButton",
        "sensor.ComexioActiveMarkerCountSensor",
        "sensor.ComexioBusLoadSensor",
        "sensor.ComexioExtensionCountSensor",
        "sensor.ComexioOfflineExtensionsSensor",
        "sensor.ComexioSyncStatusSensor",
        "sensor.ComexioVersionSensor",
        "sensor.ComexioWatchdogEventSensor",
        "sensor.ComexioWebioCommandCountSensor",
        "update.ComexioBaseFirmwareUpdate",
        "update.ComexioFirmwareUpdateBase",
    }
)


def _integration_entity_classes() -> dict[str, type]:
    """Every Entity subclass defined in the integration (package root and subpackages), keyed "module.Class"."""
    import importlib
    import inspect
    import pkgutil

    import custom_components.comexio as package

    prefix = f"{package.__name__}."
    classes: dict[str, type] = {}
    # walk_packages yields only the children, so the package root (__init__) is added explicitly.
    modules = [
        package,
        *(importlib.import_module(info.name) for info in pkgutil.walk_packages(package.__path__, prefix)),
    ]
    for module in modules:
        relative = "__init__" if module is package else module.__name__.removeprefix(prefix)
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == module.__name__ and issubclass(cls, Entity):
                classes[f"{relative}.{name}"] = cls
    return classes


# Classes that set their entity_id in their own async_prepare_to_add_to_hass instead of a mixin. A method
# being present proves nothing (a no-op hook passes), so each one is listed here and pinned by its own unit test.
OWN_ID_HOOK_CLASSES = frozenset({"update.ComexioExtensionFirmwareUpdate"})


def _requests_its_entity_id(cls: type) -> bool:
    """True when the first class in the MRO that defines the hook is an id mixin.

    Only that class's hook runs: a no-op inherited from a base listed before the mixin shadows the mixin.
    A class that overrides the hook itself does not count either (its override may skip the id); such
    classes must be listed in OWN_ID_HOOK_CLASSES instead.
    """
    owner = next((base for base in cls.__mro__ if "async_prepare_to_add_to_hass" in vars(base)), None)
    return owner in (ComexioStableEntityIdMixin, ComexioFunctionPlanEntityMixin)


def test_every_entity_class_requests_a_stable_entity_id() -> None:
    """A new entity class without an id mixin would get a language-dependent, name-derived entity_id."""
    classes = _integration_entity_classes()
    # Guards against a discovery that silently finds nothing: one class per id mixin and platform kind.
    assert {"sensor.ComexioMarkerSensor", "select.ComexioPlanSelectEntity", "light.ComexioKnxLight"} <= classes.keys()
    assert classes.keys() >= OWN_ID_HOOK_CLASSES, "OWN_ID_HOOK_CLASSES names a class that discovery no longer finds"
    assert all("async_prepare_to_add_to_hass" in vars(classes[key]) for key in OWN_ID_HOOK_CLASSES)
    unstable = sorted(
        key
        for key, cls in classes.items()
        if not _requests_its_entity_id(cls)
        and key not in HA_DERIVED_ENTITY_ID_CLASSES
        and key not in OWN_ID_HOOK_CLASSES
    )

    assert not unstable, (
        "Entity classes without ComexioStableEntityIdMixin / ComexioFunctionPlanEntityMixin "
        f"(add the mixin, or list them in HA_DERIVED_ENTITY_ID_CLASSES if that is deliberate): {unstable}"
    )


class _NoOpHookBase:
    async def async_prepare_to_add_to_hass(self) -> None:
        """Overrides the hook without requesting any entity_id."""


class _ShadowedByNoOpBase(_NoOpHookBase, ComexioStableEntityIdMixin, Entity):
    """The no-op base comes before the mixin in the MRO, so the mixin's hook never runs."""


class _PlainIdMixinEntity(ComexioStableEntityIdMixin, Entity):
    """Nothing shadows the mixin's hook."""


def test_inherited_no_op_hook_before_the_mixin_does_not_count_as_an_id_request() -> None:
    assert not _requests_its_entity_id(_ShadowedByNoOpBase)
    assert _requests_its_entity_id(_PlainIdMixinEntity)


def test_ha_derived_entity_id_allowlist_has_no_stale_entries() -> None:
    classes = _integration_entity_classes()

    assert sorted(HA_DERIVED_ENTITY_ID_CLASSES - classes.keys()) == []
    assert sorted(key for key in HA_DERIVED_ENTITY_ID_CLASSES if _requests_its_entity_id(classes[key])) == []


@pytest.mark.parametrize(
    ("device_name", "expected"),
    [
        (extension_device_name("iosrv1", "BASE"), "iosrv1 BASE"),  # the main unit keeps its plain name
        (extension_device_name("iosrv1", "IOX2"), "iosrv1 EXT - IOX2"),
        (extension_device_name("iosrv1", "Multibridge A6"), "iosrv1 EXT - Multibridge A6"),
        (extension_device_name("iosrv1", "Base"), "iosrv1 BASE"),  # same device as "BASE" (lower-cased identifier)
        (extension_device_name("iosrv1", "IO\nX2"), "iosrv1 EXT - IO X2"),
        (quickbus_device_name("iosrv1", "MT1"), "iosrv1 QB - MT1"),
        (quickbus_device_name("iosrv1", "MT\n1"), "iosrv1 QB - MT 1"),
        (marker_device_name("iosrv1"), "iosrv1 Markers"),
        (onewire_device_name("iosrv1"), "iosrv1 1-Wire"),
    ],
)
def test_sub_device_names_group_by_kind(device_name: str, expected: str) -> None:
    """Modules and Quickbus devices each list together under their "EXT - " / "QB - " tag."""
    assert device_name == expected


@pytest.mark.parametrize(
    ("ext_name", "expected"),
    [("IOX2", "iosrv1_iox2_firmware"), ("UD 1", "iosrv1_ud_1_firmware")],
)
def test_extension_firmware_entity_keeps_its_pre_tag_object_id(ext_name: str, expected: str) -> None:
    """The EXT device tag must not reach the firmware entity's id (HA would derive "iosrv1_ext_iox2_firmware")."""
    assert extension_firmware_object_id("iosrv1", ext_name) == expected
