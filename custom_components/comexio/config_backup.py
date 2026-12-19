"""The configuration backup taken before an OS update, kept on the Home Assistant host.

The update entity's "Backup" choice (update.py, os_update_install.py) downloads Comexio's configuration with
``ComexioAPI.download_configuration`` and hands the bytes to ``ConfigBackup.async_take``. The file lands in a
directory of the Home Assistant host, never on the machine of the person who clicked: the integration itself
fetches it from Comexio. Restoring it is done in Comexio's own studio.

The file holds the passwords of the installation, so:

- its name is built here from the server id, the OS version and the time; nothing Comexio sends (the file name of
  its answer included) takes part, so a server cannot choose where the file goes;
- it is written under a temporary name that only the owner can read, then renamed, so it is never visible to
  others and never half written;
- the directory is checked against Home Assistant's ``allowlist_external_dirs`` (the config directory is always
  on it), at the options form and again at every write;
- neither its content nor a path taken from Comexio reaches a log or a message.

Only files of this Comexio that match the naming pattern are ever deleted when there are more than the option
allows, and only after the new one is on disk; a failed backup never costs an old one.

The last backup (time, path, size, OS version) is persisted in a store, so the sensor shows it after a restart.
"""

from __future__ import annotations

from collections.abc import Mapping
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import re
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CONFIG_BACKUP_DIRECTORY,
    CONF_CONFIG_BACKUP_MAX_COUNT,
    CONFIG_BACKUP_DEFAULT_SUBDIRECTORY,
    CONFIG_BACKUP_DIRECTORY_MODE,
    CONFIG_BACKUP_FILE_MODE,
    CONFIG_BACKUP_FILE_SUFFIX,
    CONFIG_BACKUP_MAX_COUNT_DEFAULT,
    DOMAIN,
    config_backup_signal,
    one_line,
)

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
UNKNOWN_VERSION = "unknown"
# Why a directory is refused (the keys of the options form's errors).
PROBLEM_NOT_ABSOLUTE = "backup_directory_not_absolute"
PROBLEM_NOT_ALLOWED = "backup_directory_not_allowed"
PROBLEM_PUBLIC = "backup_directory_public"

_FILE_PREFIX = "Konfiguration"
_TIMESTAMP_FORMAT = "%Y-%m-%d_%H%M%S"
_TIMESTAMP_PATTERN = r"\d{4}-\d{2}-\d{2}_\d{6}"
# A part of a file name: letters, digits, dot and dash. The underscore is left out because it separates the
# parts, so the name of one server never matches the pattern of another whose id starts the same.
_UNSAFE_NAME_CHARS = re.compile(r"[^0-9A-Za-z.-]+")
_NAME_PART_MAX = 40


def config_backup_store(hass: HomeAssistant, entry_id: str) -> Store:
    """The store of an entry's last configuration backup, keyed by the entry id like the saved config."""
    return Store(hass, STORE_VERSION, f"{DOMAIN}_config_backup_{entry_id}")


def name_part(text: object, fallback: str) -> str:
    """A server id or version as one safe part of a file name (no separator, no path character)."""
    cleaned = _UNSAFE_NAME_CHARS.sub("-", str(text)).strip("-.")[:_NAME_PART_MAX].strip("-.")
    return cleaned or fallback


def backup_file_name(server_id: str, version: str | None, taken_at: datetime) -> str:
    """``Konfiguration_<server id>_<OS version>_<date and time>.cfg``, built from our own values only."""
    return (
        f"{_FILE_PREFIX}_{name_part(server_id, 'comexio')}_{name_part(version or '', UNKNOWN_VERSION)}"
        f"_{taken_at.strftime(_TIMESTAMP_FORMAT)}{CONFIG_BACKUP_FILE_SUFFIX}"
    )


def _file_pattern(server_id: str) -> re.Pattern[str]:
    return re.compile(
        rf"^{_FILE_PREFIX}_{re.escape(name_part(server_id, 'comexio'))}_[0-9A-Za-z.-]+_(?P<taken>{_TIMESTAMP_PATTERN})"
        rf"{re.escape(CONFIG_BACKUP_FILE_SUFFIX)}$"
    )


def backup_taken_at(file_name: str, server_id: str) -> datetime | None:
    """The time in the name of a backup file of this server, None for any other file (which is never touched)."""
    if (found := _file_pattern(server_id).match(file_name)) is None:
        return None
    try:
        return datetime.strptime(found["taken"], _TIMESTAMP_FORMAT)  # local wall clock, only compared
    except ValueError:
        return None


def default_directory(hass: HomeAssistant) -> str:
    """``<config>/comexio_backups``."""
    return hass.config.path(CONFIG_BACKUP_DEFAULT_SUBDIRECTORY)


def configured_directory(hass: HomeAssistant, conf: Mapping[str, Any]) -> str:
    """The directory of the option, the default while it is unset or blank."""
    value = conf.get(CONF_CONFIG_BACKUP_DIRECTORY)
    return value.strip() if isinstance(value, str) and value.strip() else default_directory(hass)


def configured_max_count(conf: Mapping[str, Any]) -> int:
    """How many backups of this Comexio stay: the option, at least 1."""
    try:
        return max(1, int(conf.get(CONF_CONFIG_BACKUP_MAX_COUNT, CONFIG_BACKUP_MAX_COUNT_DEFAULT)))
    except (TypeError, ValueError):
        return CONFIG_BACKUP_MAX_COUNT_DEFAULT


def _inside_config_directory(hass: HomeAssistant, directory: str) -> bool:
    """Whether the directory lies in Home Assistant's own configuration directory (symlinks resolved)."""
    root = Path(hass.config.path()).resolve()
    return Path(directory).resolve().is_relative_to(root)


def _inside_public_directory(hass: HomeAssistant, directory: str) -> bool:
    """Whether the directory lies in ``<config>/www``, which Home Assistant serves as ``/local/`` without a login."""
    public = Path(hass.config.path("www")).resolve()
    return Path(directory).resolve().is_relative_to(public)


def directory_problem(hass: HomeAssistant, directory: str) -> str | None:
    """Why this directory may not hold backups, None when it may. Blocking (resolves the path): run in an executor.

    Allowed is what Home Assistant's ``allowlist_external_dirs`` allows and the configuration directory itself: the
    default allowlist holds only ``www`` and the media folders, so without the second rule the start value
    ``<config>/comexio_backups`` would be refused on every installation. Never ``<config>/www``, although it is on
    the allowlist: it is served without a login, and the file holds the installation's passwords under a name that
    can be guessed.
    """
    if not os.path.isabs(directory):
        return PROBLEM_NOT_ABSOLUTE
    if _inside_public_directory(hass, directory):
        return PROBLEM_PUBLIC
    if not (_inside_config_directory(hass, directory) or hass.config.is_allowed_path(directory)):
        return PROBLEM_NOT_ALLOWED
    return None


@dataclass(frozen=True)
class StoredBackup:
    """The last backup taken: where, when, how big and of which OS version."""

    path: str
    taken_at: datetime  # timezone-aware
    size: int
    version: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "taken_at": self.taken_at.astimezone(UTC).isoformat(),
            "size": self.size,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: object) -> StoredBackup | None:
        """The record as stored, None for anything that is not one (a damaged or foreign file)."""
        if not isinstance(data, dict):
            return None
        path, taken, size, version = (data.get(key) for key in ("path", "taken_at", "size", "version"))
        if not (isinstance(path, str) and isinstance(taken, str) and isinstance(version, str)):
            return None
        if not isinstance(size, int) or isinstance(size, bool):
            return None
        parsed = dt_util.parse_datetime(taken)
        if parsed is None or parsed.tzinfo is None:
            return None
        return cls(path, parsed, size, version)


@dataclass(frozen=True)
class _Written:
    path: str
    removed: int
    remove_failures: int


def _write_file(directory: Path, file_name: str, data: bytes) -> Path:
    """Write the bytes under a temporary name only the owner can read, then rename: never visible or half written."""
    final = directory / file_name
    temporary = directory / f".{file_name}.tmp"
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()  # a leftover of a crash; the exclusive create below must not meet it
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(temporary, flags, CONFIG_BACKUP_FILE_MODE)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(final)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
    return final


def _remove_stale_temporaries(directory: Path, server_id: str) -> None:
    """Delete the temporary files of this server a crash left behind: they hold the installation's passwords."""
    prefix = f".{_FILE_PREFIX}_{name_part(server_id, 'comexio')}_"
    try:
        with os.scandir(directory) as entries:
            stale = [e.name for e in entries if e.name.startswith(prefix) and e.name.endswith(".tmp")]
    except OSError:
        return
    failed = 0
    for name in stale:
        try:
            (directory / name).unlink()
        except OSError:
            failed += 1
    if failed:
        _LOGGER.warning("%d leftover temporary backup file(s) could not be deleted", failed)


def _prune(directory: Path, server_id: str, max_count: int, keep: str) -> tuple[int, int]:
    """Delete the oldest files of this server beyond max_count, never `keep`; returns (removed, failed)."""
    with os.scandir(directory) as entries:
        names = [entry.name for entry in entries if entry.is_file(follow_symlinks=False)]
    stamped = ((backup_taken_at(file_name, server_id), file_name) for file_name in names)
    found = sorted(((taken, file_name) for taken, file_name in stamped if taken is not None), reverse=True)
    removed = failed = 0
    for _taken, file_name in found[max_count:]:
        if file_name == keep:
            continue
        try:
            (directory / file_name).unlink()
        except OSError:
            failed += 1
        else:
            removed += 1
    return removed, failed


def _write_backup(
    hass: HomeAssistant, directory: str, file_name: str, data: bytes, server_id: str, max_count: int
) -> _Written:
    """The blocking part of a backup: check the directory, write the file, delete the surplus. Runs in an executor."""
    if (problem := directory_problem(hass, directory)) is not None:
        raise PermissionError(problem)
    target = Path(directory)
    target.mkdir(mode=CONFIG_BACKUP_DIRECTORY_MODE, parents=True, exist_ok=True)
    _remove_stale_temporaries(target, server_id)
    final = _write_file(target, file_name, data)
    # Only after the new file is on disk: a failed backup never costs an old one. A directory that cannot be read
    # back does not undo the backup that is written.
    try:
        removed, failed = _prune(target, server_id, max_count, final.name)
    except OSError:
        removed, failed = 0, 1
    return _Written(str(final), removed, failed)


class ConfigBackup:
    """Per-entry record of the last configuration backup and the way to take one."""

    def __init__(self, hass: HomeAssistant, entry_id: str, server_id: str) -> None:
        self._hass = hass
        self._server_id = server_id
        self._store: Store = config_backup_store(hass, entry_id)
        self._last: StoredBackup | None = None
        self._loaded = False

    @property
    def last(self) -> StoredBackup | None:
        """The last backup taken, None before the first one."""
        return self._last

    async def async_load(self) -> None:
        """Read the record of the last backup; once."""
        if self._loaded:
            return
        try:
            record = await self._store.async_load()
        except Exception as err:  # a damaged record only means "no backup known"
            _LOGGER.warning(
                "[%s] The record of the last configuration backup cannot be read (%s)",
                self._server_id,
                type(err).__name__,
            )
            record = None
        if self._loaded:  # a backup taken while the record was read is newer than the record
            return
        self._loaded = True
        self._last = StoredBackup.from_dict(record)

    async def async_remove(self) -> None:
        """Delete the record (the entry is removed). The backup files stay: they belong to the user."""
        await self._store.async_remove()

    async def async_take(
        self, data: bytes, *, directory: str, max_count: int, version: str | None, now: datetime | None = None
    ) -> StoredBackup:
        """Write the backup, delete the surplus and remember it. Raises OSError (or PermissionError) when it fails."""
        if not data:
            raise OSError("Comexio sent an empty configuration")
        taken = now or dt_util.now()
        file_name = backup_file_name(self._server_id, version, taken)
        written = await self._hass.async_add_executor_job(
            _write_backup, self._hass, directory, file_name, data, self._server_id, max_count
        )
        self._loaded = True  # what is taken now is newer than any record that is still to be read
        self._last = StoredBackup(written.path, taken, len(data), name_part(version or "", UNKNOWN_VERSION))
        _LOGGER.info(
            "[%s] Configuration backup written: %s (%d bytes), %d older removed",
            self._server_id,
            one_line(file_name),
            len(data),
            written.removed,
        )
        if written.remove_failures:
            _LOGGER.warning(
                "[%s] %d old configuration backups could not be removed", self._server_id, written.remove_failures
            )
        await self._async_save()
        async_dispatcher_send(self._hass, config_backup_signal(self._server_id))
        return self._last

    async def _async_save(self) -> None:
        """Persist the record. The file is on disk already, so a failure here is a warning, not a failed backup."""
        if self._last is None:
            return
        try:
            await self._store.async_save(self._last.as_dict())
        except Exception as err:
            _LOGGER.warning(
                "[%s] The record of the configuration backup was not saved (%s)", self._server_id, type(err).__name__
            )
