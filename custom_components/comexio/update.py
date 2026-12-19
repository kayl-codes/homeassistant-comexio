# Version: 0.2.0
from typing import Any

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    BASE_EXTENSION_NAME,
    CONF_INCLUDE_OFFLINE_EXTENSIONS,
    DOMAIN,
    OS_UPDATE_MESSAGE_ATTRIBUTE,
    OS_UPDATE_RELEASE_URL,
    extension_device_name,
    extension_firmware_object_id,
    extension_firmware_update_unique_id,
    fw_update_signal,
    is_base_extension,
    known_extension_names,
    os_update_signal,
)
from .coordinator import ComexioCoordinator
from .entity import ComexioStableEntityIdMixin, build_device_info, extension_device_identifier
from .os_update_install import START_FAILURES, async_start_os_update


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    """Set up the Comexio OS update entity and the extension firmware update entities (BASE + one per extension)."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    conf = {**entry.data, **entry.options}

    include_offline = conf.get(CONF_INCLUDE_OFFLINE_EXTENSIONS, False)
    # "BASE" is not a separate physical extension — it's Comexio's own name for the IO-Server's
    # own built-in IOs, i.e. the same unit ComexioBaseFirmwareUpdate already represents. Creating
    # a second entity for it would collide on unique_id (both lower-case to "..._base_...").
    ext_names = sorted(
        name for name in known_extension_names(coordinator.data, include_offline) if not is_base_extension(name)
    )
    entities: list[UpdateEntity] = [
        ComexioOsUpdate(coordinator, coordinator.server_id),
        ComexioBaseFirmwareUpdate(coordinator, coordinator.server_id),
    ]
    entities.extend(
        ComexioExtensionFirmwareUpdate(coordinator, coordinator.server_id, ext_name) for ext_name in ext_names
    )

    async_add_entities(entities)


class ComexioFirmwareUpdateBase(UpdateEntity):
    """Shared base for the extension firmware entities.

    Deliberately NOT a CoordinatorEntity: firmware data changes only after the version-gated
    nightly check (see coordinator._async_firmware_check_tick), which fires a dedicated
    dispatcher signal — coordinator-wide refreshes are irrelevant here.

    Read-only on purpose: Comexio's install call hasn't been captured yet, so no
    UpdateEntityFeature.INSTALL is declared. FIRMWARE device class matches the data (module
    firmware versions, not the separate comexio_version software string tracked elsewhere).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_name = "Firmware"

    def __init__(self, coordinator: ComexioCoordinator, server_id: str, catalog_name: str) -> None:
        self.coordinator = coordinator
        self.server_id = server_id
        self._catalog_name = catalog_name

    @property
    def _entry(self) -> dict[str, Any] | None:
        return self.coordinator.extension_firmware.get(self._catalog_name)

    @property
    def installed_version(self) -> str | None:
        entry = self._entry
        return entry.get("version") if entry else None

    @property
    def latest_version(self) -> str | None:
        entry = self._entry
        if not entry:
            return None
        # Comexio reports "-" (not "-1" or null) when no update target is known — treat that
        # as "up to date" rather than surfacing the literal dash as a version string.
        update = entry.get("update")
        return entry.get("version") if update in (None, "-") else update

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, fw_update_signal(self.server_id), self._handle_fw_update)
        )

    @callback
    def _handle_fw_update(self) -> None:
        self.async_write_ha_state()


class ComexioBaseFirmwareUpdate(ComexioFirmwareUpdateBase):
    """Firmware status of the IO-Server base module itself.

    Attached to the "BASE" extension sub-device (not the hub/instance device) — "BASE" is
    Comexio's own name for the IO-Server's onboard IOs, and its firmware version is a property
    of that physical module, grouped there together with its IOs like any other extension.
    """

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        super().__init__(coordinator, server_id, catalog_name="BASE")
        self._attr_unique_id = f"comexio_{server_id}_base_firmware_update"

    @property
    def device_info(self) -> DeviceInfo:
        return build_device_info(
            self.coordinator,
            identifiers={(DOMAIN, f"{self.coordinator.server_id}_BASE".lower())},
            name=extension_device_name(self.coordinator.server_id, BASE_EXTENSION_NAME),
            model="Extension Module",
        )


class ComexioExtensionFirmwareUpdate(ComexioFirmwareUpdateBase):
    """Firmware status of one physical extension module."""

    def __init__(self, coordinator: ComexioCoordinator, server_id: str, ext_name: str) -> None:
        super().__init__(coordinator, server_id, catalog_name=ext_name)
        self._ext_name = ext_name
        self._attr_unique_id = extension_firmware_update_unique_id(server_id, ext_name)

    async def async_prepare_to_add_to_hass(self) -> None:
        # The device name carries an "EXT - " tag now; a new install keeps the id HA derived before it.
        await super().async_prepare_to_add_to_hass()
        self.entity_id = f"{self.platform.domain}.{extension_firmware_object_id(self.server_id, self._ext_name)}"

    @property
    def device_info(self) -> DeviceInfo:
        return build_device_info(
            self.coordinator,
            identifiers={(DOMAIN, extension_device_identifier(self.coordinator.server_id, self._ext_name))},
            name=extension_device_name(self.coordinator.server_id, self._ext_name),
            model="Extension Module",
        )


class ComexioOsUpdate(ComexioStableEntityIdMixin, UpdateEntity):
    """The Comexio OS of the IO-Server: the release on offer, its notes and the installation (os_update_hint.py).

    On the hub device. The offer comes from a check of its own (Monday to Friday, see
    coordinator.async_start_os_update_check), never from a poll; until the first check has run, the latest version
    is unknown. Installing starts only from the user's install of this entity (os_update_install.py) and shows the
    progress: 25 % once Comexio took the job, 50 % while it restarts. It is done when Comexio answers with the new
    version. The "back up" checkbox of the install dialog saves Comexio's configuration to the backup directory
    first (config_backup.py); when that fails nothing is started. The extension modules have their own firmware
    entities and are not updated with it.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_name = "Comexio OS"
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
        | UpdateEntityFeature.BACKUP
    )
    _attr_release_url = OS_UPDATE_RELEASE_URL
    # Under 255 characters, the limit of the summary.
    _attr_release_summary = (
        "Comexio restarts at the end and does not answer meanwhile. The extension modules are not updated with it. "
        'Tick "Backup" to save the configuration first.'
    )

    def __init__(self, coordinator: ComexioCoordinator, server_id: str) -> None:
        self.coordinator = coordinator
        self.server_id = server_id
        self._attr_unique_id = f"comexio_{server_id}_os_update"

    @property
    def device_info(self) -> DeviceInfo:
        return {
            "identifiers": {(DOMAIN, self.coordinator.server_id)},
            "name": self.coordinator.server_id,
            "manufacturer": "Comexio",
            "model": "IO-Server",
        }

    @property
    def installed_version(self) -> str | None:
        return self.coordinator.os_update_hint.installed

    @property
    def latest_version(self) -> str | None:
        hint = self.coordinator.os_update_hint
        if hint.offered is not None:
            return hint.offered
        # No offer is "up to date" only once a check has said so.
        return hint.installed if hint.checked else None

    @property
    def in_progress(self) -> bool:
        return self.coordinator.os_update_hint.installing

    @property
    def update_percentage(self) -> int | None:
        hint = self.coordinator.os_update_hint
        return hint.percentage if hint.installing else None

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        """Comexio's own progress text while it installs, once it has said anything."""
        hint = self.coordinator.os_update_hint
        if hint.installing and hint.message:
            return {OS_UPDATE_MESSAGE_ATTRIBUTE: hint.message}
        return None

    async def async_release_notes(self) -> str | None:
        return self.coordinator.os_update_hint.release_notes

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        """Start the installation of the offered release (after a backup, if asked for) and follow it."""
        shown = version or self.coordinator.os_update_hint.offered
        reason = await async_start_os_update(self.hass, self.coordinator, shown, backup=backup)
        if (message := START_FAILURES.get(reason)) is not None:
            raise HomeAssistantError(message)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, os_update_signal(self.server_id), self._handle_os_update)
        )

    @callback
    def _handle_os_update(self) -> None:
        self.async_write_ha_state()
