"""The configuration backup before an OS update: file name, rights, pruning, the record and the options check."""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.comexio import config_backup
from custom_components.comexio.config_backup import (
    PROBLEM_NOT_ABSOLUTE,
    PROBLEM_NOT_ALLOWED,
    PROBLEM_PUBLIC,
    ConfigBackup,
    StoredBackup,
    backup_file_name,
    backup_taken_at,
    configured_directory,
    configured_max_count,
    default_directory,
    directory_problem,
    name_part,
)
from custom_components.comexio.const import (
    CONF_CONFIG_BACKUP_DIRECTORY,
    CONF_CONFIG_BACKUP_MAX_COUNT,
    CONFIG_BACKUP_MAX_COUNT_DEFAULT,
    config_backup_signal,
)

SERVER = "iosrv1"
MOMENT = datetime(2026, 12, 19, 8, 30, 15, tzinfo=UTC)
SECRET = b"password=hunter2-this-must-never-be-logged"
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


@pytest.fixture(autouse=True)
def no_dispatcher() -> Any:
    """The fake hass has no event loop to send on; the one test that looks at the signal patches it itself."""
    with patch.object(config_backup, "async_dispatcher_send"):
        yield


def _hass(tmp_path: Path, *, allowed: bool = True) -> Any:
    async def run(function: Any, *args: Any) -> Any:
        return function(*args)

    return SimpleNamespace(
        config=SimpleNamespace(
            path=lambda *parts: str(tmp_path.joinpath(*parts)),
            is_allowed_path=lambda _path: allowed,
        ),
        async_add_executor_job=run,
    )


def _backup(hass: Any, store: Any = None) -> ConfigBackup:
    with patch.object(config_backup, "config_backup_store", return_value=store or MagicMock()):
        return ConfigBackup(hass, "entry1", SERVER)


def _take(backup: ConfigBackup, directory: Path, *, now: datetime = MOMENT, max_count: int = 3, data: bytes = SECRET):
    return asyncio.run(
        backup.async_take(data, directory=str(directory), max_count=max_count, version="11.1.5", now=now)
    )


def _store() -> MagicMock:
    return MagicMock(async_load=AsyncMock(return_value=None), async_save=AsyncMock(), async_remove=AsyncMock())


# --- the file name ---


def test_the_file_name_follows_the_pattern() -> None:
    assert backup_file_name(SERVER, "11.1.5", MOMENT) == "Konfiguration_iosrv1_11.1.5_2026-12-19_083015.cfg"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("../../etc/passwd", "etc-passwd"),
        ("a/b\\c", "a-b-c"),
        ("11.1.5 beta", "11.1.5-beta"),
        ("", "fallback"),
        ("///", "fallback"),
        ("snake_case", "snake-case"),
        ("x" * 100, "x" * 40),
    ],
)
def test_a_name_part_has_no_path_character_and_no_separator(text: str, expected: str) -> None:
    assert name_part(text, "fallback") == expected


def test_a_hostile_version_cannot_leave_the_directory() -> None:
    file_name = backup_file_name(SERVER, "../../evil", MOMENT)

    assert "/" not in file_name
    assert "\\" not in file_name
    assert not file_name.startswith(".")


def test_a_missing_version_is_named_unknown() -> None:
    assert "_unknown_" in backup_file_name(SERVER, None, MOMENT)


def test_only_files_of_this_server_match_the_pattern() -> None:
    mine = backup_file_name(SERVER, "11.1.5", MOMENT)

    assert backup_taken_at(mine, SERVER) is not None
    assert backup_taken_at(mine, "iosrv") is None  # a server whose id starts the same
    assert backup_taken_at(backup_file_name("iosrv", "11.1.5", MOMENT), SERVER) is None
    assert backup_taken_at("notes.txt", SERVER) is None
    assert backup_taken_at(mine + ".bak", SERVER) is None


# --- the options ---


def test_the_directory_defaults_to_the_config_subfolder(tmp_path: Path) -> None:
    hass = _hass(tmp_path)

    assert default_directory(hass) == str(tmp_path / "comexio_backups")
    assert configured_directory(hass, {}) == default_directory(hass)
    assert configured_directory(hass, {CONF_CONFIG_BACKUP_DIRECTORY: "   "}) == default_directory(hass)
    assert configured_directory(hass, {CONF_CONFIG_BACKUP_DIRECTORY: " /data/x "}) == "/data/x"


@pytest.mark.parametrize(
    ("conf", "expected"),
    [
        ({}, CONFIG_BACKUP_MAX_COUNT_DEFAULT),
        ({CONF_CONFIG_BACKUP_MAX_COUNT: "5"}, 5),
        ({CONF_CONFIG_BACKUP_MAX_COUNT: 10}, 10),
        ({CONF_CONFIG_BACKUP_MAX_COUNT: 0}, 1),
        ({CONF_CONFIG_BACKUP_MAX_COUNT: "many"}, CONFIG_BACKUP_MAX_COUNT_DEFAULT),
        ({CONF_CONFIG_BACKUP_MAX_COUNT: None}, CONFIG_BACKUP_MAX_COUNT_DEFAULT),
    ],
)
def test_the_count_is_at_least_one_and_defaults_to_three(conf: dict, expected: int) -> None:
    assert configured_max_count(conf) == expected


def test_the_default_count_is_three() -> None:
    assert CONFIG_BACKUP_MAX_COUNT_DEFAULT == 3


def test_a_directory_must_be_absolute_and_allowed(tmp_path: Path) -> None:
    config = tmp_path / "config"
    assert directory_problem(_hass(config), str(tmp_path / "elsewhere")) is None
    assert directory_problem(_hass(config), "relative/dir") == PROBLEM_NOT_ABSOLUTE
    assert directory_problem(_hass(config, allowed=False), str(tmp_path / "elsewhere")) == PROBLEM_NOT_ALLOWED


def test_the_configuration_directory_is_allowed_without_the_allowlist(tmp_path: Path) -> None:
    """Home Assistant's default allowlist holds only www and media: the start value must not be refused."""
    hass = _hass(tmp_path, allowed=False)

    assert directory_problem(hass, default_directory(hass)) is None
    assert directory_problem(hass, str(tmp_path / "deeper" / "still")) is None


def test_a_path_that_leaves_the_configuration_directory_is_not_allowed(tmp_path: Path) -> None:
    config = tmp_path / "config"
    hass = _hass(config, allowed=False)

    assert directory_problem(hass, str(config / ".." / "outside")) == PROBLEM_NOT_ALLOWED
    assert directory_problem(hass, str(tmp_path / "config_sibling")) == PROBLEM_NOT_ALLOWED


# --- writing ---


def test_the_backup_is_written_with_the_data_and_remembered(tmp_path: Path) -> None:
    backup = _backup(_hass(tmp_path), _store())
    target = tmp_path / "backups"

    stored = _take(backup, target)

    written = target / "Konfiguration_iosrv1_11.1.5_2026-12-19_083015.cfg"
    assert written.read_bytes() == SECRET
    assert stored.path == str(written)
    assert (stored.size, stored.version, stored.taken_at) == (len(SECRET), "11.1.5", MOMENT)
    assert backup.last == stored


@_POSIX_ONLY
def test_the_file_and_the_directory_are_only_for_the_owner(tmp_path: Path) -> None:
    target = tmp_path / "backups"

    stored = _take(_backup(_hass(tmp_path), _store()), target)

    assert stat.S_IMODE(os.stat(stored.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o700


def test_no_temporary_file_is_left_behind(tmp_path: Path) -> None:
    target = tmp_path / "backups"

    _take(_backup(_hass(tmp_path), _store()), target)

    assert [entry.name for entry in target.iterdir() if entry.name.startswith(".")] == []


def test_a_leftover_temporary_file_of_a_crash_does_not_block_the_write(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    target.mkdir()
    (target / ".Konfiguration_iosrv1_11.1.5_2026-12-19_083015.cfg.tmp").write_bytes(b"half")

    written = config_backup._write_file(target, "Konfiguration_iosrv1_11.1.5_2026-12-19_083015.cfg", SECRET)

    assert written.read_bytes() == SECRET


def test_a_failed_write_leaves_no_temporary_file_and_no_record(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())

    with patch.object(Path, "replace", side_effect=OSError("disk full")), pytest.raises(OSError, match="disk full"):
        _take(backup, target)

    assert list(target.iterdir()) == []
    assert backup.last is None


def test_a_directory_that_is_not_allowed_is_not_written_to(tmp_path: Path) -> None:
    target = tmp_path / "outside" / "backups"
    backup = _backup(_hass(tmp_path / "config", allowed=False), _store())

    with pytest.raises(PermissionError, match=PROBLEM_NOT_ALLOWED):
        _take(backup, target)

    assert not target.exists()
    assert backup.last is None


def test_the_public_www_folder_is_never_a_backup_directory(tmp_path: Path) -> None:
    """Home Assistant serves config/www as /local/ without a login; the file holds the installation's passwords."""
    hass = _hass(tmp_path / "config")  # the allowlist lets everything through, www included
    www = tmp_path / "config" / "www"

    assert directory_problem(hass, str(www)) == PROBLEM_PUBLIC
    assert directory_problem(hass, str(www / "backups")) == PROBLEM_PUBLIC
    assert directory_problem(hass, str(tmp_path / "config" / "www_not" / "backups")) is None


@_POSIX_ONLY
def test_a_symlink_into_the_www_folder_is_still_the_public_folder(tmp_path: Path) -> None:
    config = tmp_path / "config"
    (config / "www").mkdir(parents=True)
    (config / "harmless").symlink_to(config / "www")

    assert directory_problem(_hass(config), str(config / "harmless" / "backups")) == PROBLEM_PUBLIC


@_POSIX_ONLY
def test_a_symlink_that_leaves_the_configuration_directory_is_not_allowed(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (config / "link").symlink_to(tmp_path / "elsewhere")

    assert directory_problem(_hass(config, allowed=False), str(config / "link")) == PROBLEM_NOT_ALLOWED


def test_an_empty_answer_is_no_backup(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())

    with pytest.raises(OSError, match="empty configuration"):
        _take(backup, target, data=b"")

    assert not target.exists()
    assert backup.last is None


def test_a_stale_temporary_file_of_a_crash_is_removed_but_only_of_this_server(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    target.mkdir()
    ours = target / f".Konfiguration_{SERVER}_11.1.4_2026-12-18_080000.cfg.tmp"
    foreign = target / ".Konfiguration_other_11.1.4_2026-12-18_080000.cfg.tmp"
    ours.write_bytes(b"half")
    foreign.write_bytes(b"half")

    _take(_backup(_hass(tmp_path), _store()), target)

    assert (ours.exists(), foreign.exists()) == (False, True)


def test_a_failed_prune_after_the_write_is_a_warning_and_the_backup_counts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())

    with patch.object(config_backup, "_prune", side_effect=OSError("listing failed")), caplog.at_level(logging.WARNING):
        stored = _take(backup, target)

    assert Path(stored.path).read_bytes() == SECRET
    assert backup.last == stored
    assert "1 old configuration backups could not be removed" in caplog.text


def test_a_record_that_fails_to_save_with_any_error_does_not_fail_the_backup(tmp_path: Path) -> None:
    store = _store()
    store.async_save = AsyncMock(side_effect=TypeError("not serialisable"))
    backup = _backup(_hass(tmp_path), store)

    with patch.object(config_backup, "async_dispatcher_send") as send:
        stored = _take(backup, tmp_path / "backups")

    assert Path(stored.path).exists()
    assert backup.last == stored
    send.assert_called_once()  # the sensor still hears of the backup


def test_a_backup_taken_while_the_record_loads_wins_over_the_old_record(tmp_path: Path) -> None:
    old = StoredBackup(str(tmp_path / "old.cfg"), MOMENT - timedelta(days=3), 5, "11.1.0")
    release = asyncio.Event()
    reading = asyncio.Event()

    async def slow_load() -> dict[str, Any]:
        reading.set()
        await release.wait()
        return old.as_dict()

    store = _store()
    store.async_load = AsyncMock(side_effect=slow_load)
    backup = _backup(_hass(tmp_path), store)

    async def scene() -> StoredBackup:
        loading = asyncio.create_task(backup.async_load())
        await reading.wait()  # the record is being read now
        stored = await backup.async_take(
            SECRET, directory=str(tmp_path / "backups"), max_count=3, version="11.1.5", now=MOMENT
        )
        release.set()
        await loading
        return stored

    stored = asyncio.run(scene())

    assert backup.last == stored


def test_a_failed_backup_does_not_hide_the_old_record(tmp_path: Path) -> None:
    old = StoredBackup(str(tmp_path / "old.cfg"), MOMENT - timedelta(days=3), 5, "11.1.0")
    store = _store()
    store.async_load = AsyncMock(return_value=old.as_dict())
    backup = _backup(_hass(tmp_path / "config", allowed=False), store)

    with pytest.raises(PermissionError):
        _take(backup, tmp_path / "outside" / "backups")
    asyncio.run(backup.async_load())

    assert backup.last == old


def test_a_record_that_cannot_be_read_is_not_read_again(tmp_path: Path) -> None:
    store = _store()
    store.async_load = AsyncMock(side_effect=ValueError("damaged"))
    backup = _backup(_hass(tmp_path), store)

    asyncio.run(backup.async_load())
    asyncio.run(backup.async_load())

    assert (backup.last, store.async_load.await_count) == (None, 1)


def test_the_public_folder_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    config = tmp_path / "config"
    backup = _backup(_hass(config), _store())  # the allowlist lets everything through, www included

    with pytest.raises(PermissionError, match=PROBLEM_PUBLIC):
        _take(backup, config / "www" / "backups")

    assert (config / "www" / "backups").exists() is False


def test_a_temporary_file_that_cannot_be_deleted_is_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    target = tmp_path / "backups"
    target.mkdir()
    (target / ".Konfiguration_iosrv1_11.1.5_2026-12-18_083015.cfg.tmp").write_bytes(b"half")

    with patch.object(Path, "unlink", side_effect=PermissionError("locked")), caplog.at_level(logging.WARNING):
        config_backup._remove_stale_temporaries(target, SERVER)

    assert "1 leftover temporary backup file(s) could not be deleted" in caplog.text


# --- pruning ---


def _names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


def test_the_oldest_backups_beyond_the_count_are_deleted(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())

    for day in range(5):
        _take(backup, target, now=MOMENT + timedelta(days=day), max_count=3)

    assert _names(target) == [
        "Konfiguration_iosrv1_11.1.5_2026-12-21_083015.cfg",
        "Konfiguration_iosrv1_11.1.5_2026-12-22_083015.cfg",
        "Konfiguration_iosrv1_11.1.5_2026-12-23_083015.cfg",
    ]


def test_a_lower_count_cuts_down_to_it_at_the_next_backup(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())
    for day in range(4):
        _take(backup, target, now=MOMENT + timedelta(days=day), max_count=10)

    _take(backup, target, now=MOMENT + timedelta(days=4), max_count=1)

    assert _names(target) == ["Konfiguration_iosrv1_11.1.5_2026-12-23_083015.cfg"]


def test_the_new_backup_is_never_deleted_even_when_it_looks_oldest(tmp_path: Path) -> None:
    """A clock that went back: the file just written has the oldest stamp and still stays."""
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())
    for day in range(1, 4):
        _take(backup, target, now=MOMENT + timedelta(days=day), max_count=3)

    stored = _take(backup, target, now=MOMENT, max_count=3)

    assert Path(stored.path).exists()


def test_only_own_backups_are_deleted(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    target.mkdir()
    foreign = [
        "Konfiguration_other_11.1.5_2020-01-01_000000.cfg",  # another server
        "Konfiguration_iosrv1_11.1.5_2020-01-01_000000.txt",  # another suffix
        "notes.cfg",
        "Konfiguration_iosrv1_11.1.5_2020-01-01.cfg",  # no time
    ]
    for file_name in foreign:
        (target / file_name).write_bytes(b"keep me")
    (target / "Konfiguration_iosrv1_11.1.5_2020-01-01_000000.cfg").mkdir()  # a directory of the same pattern
    backup = _backup(_hass(tmp_path), _store())

    for day in range(5):
        _take(backup, target, now=MOMENT + timedelta(days=day), max_count=1)

    assert set(foreign) <= set(_names(target))
    assert (target / "Konfiguration_iosrv1_11.1.5_2020-01-01_000000.cfg").is_dir()


def test_a_failed_backup_costs_no_old_one(tmp_path: Path) -> None:
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())
    for day in range(3):
        _take(backup, target, now=MOMENT + timedelta(days=day), max_count=3)
    before = _names(target)
    later = MOMENT + timedelta(days=3)

    with patch.object(Path, "replace", side_effect=OSError("disk full")), pytest.raises(OSError, match="disk full"):
        _take(backup, target, now=later, max_count=3)

    assert _names(target) == before


def test_a_file_that_cannot_be_deleted_is_a_warning_and_not_a_failed_backup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    target = tmp_path / "backups"
    backup = _backup(_hass(tmp_path), _store())
    for day in range(2):
        _take(backup, target, now=MOMENT + timedelta(days=day), max_count=5)

    real_unlink = Path.unlink

    def unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name.startswith("."):  # the temporary file of the write itself
            return real_unlink(self, *args, **kwargs)
        raise OSError("locked")

    with patch.object(Path, "unlink", unlink), caplog.at_level(logging.WARNING):
        stored = _take(backup, target, now=MOMENT + timedelta(days=2), max_count=1)

    assert Path(stored.path).exists()
    assert "could not be removed" in caplog.text


# --- the record ---


def test_the_record_survives_a_round_trip() -> None:
    stored = StoredBackup("/config/comexio_backups/x.cfg", MOMENT, 1234, "11.1.5")

    assert StoredBackup.from_dict(stored.as_dict()) == stored


@pytest.mark.parametrize(
    "damaged",
    [
        None,
        "text",
        {},
        {"path": 1, "taken_at": "2026-12-19T08:30:15+00:00", "size": 1, "version": "x"},
        {"path": "p", "taken_at": "not a date", "size": 1, "version": "x"},
        {"path": "p", "taken_at": "2026-12-19T08:30:15", "size": 1, "version": "x"},  # no time zone
        {"path": "p", "taken_at": "2026-12-19T08:30:15+00:00", "size": True, "version": "x"},
        {"path": "p", "taken_at": "2026-12-19T08:30:15+00:00", "size": "1", "version": "x"},
    ],
)
def test_a_damaged_record_is_no_backup(damaged: object) -> None:
    assert StoredBackup.from_dict(damaged) is None


def test_the_record_is_loaded_once_and_saved_after_a_backup(tmp_path: Path) -> None:
    store = _store()
    backup = _backup(_hass(tmp_path), store)
    asyncio.run(backup.async_load())
    asyncio.run(backup.async_load())

    stored = _take(backup, tmp_path / "backups")

    store.async_load.assert_awaited_once()
    store.async_save.assert_awaited_once_with(stored.as_dict())


def test_an_unreadable_record_is_no_backup_and_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    store = _store()
    store.async_load = AsyncMock(side_effect=ValueError("bad json"))
    backup = _backup(_hass(tmp_path), store)

    with caplog.at_level(logging.WARNING):
        asyncio.run(backup.async_load())

    assert backup.last is None
    assert "cannot be read" in caplog.text


def test_a_record_that_cannot_be_saved_does_not_fail_the_backup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _store()
    store.async_save = AsyncMock(side_effect=OSError("read-only"))
    backup = _backup(_hass(tmp_path), store)

    with caplog.at_level(logging.WARNING):
        stored = _take(backup, tmp_path / "backups")

    assert Path(stored.path).exists()
    assert backup.last == stored
    assert "was not saved" in caplog.text


def test_removing_the_entry_drops_the_record_but_not_the_files(tmp_path: Path) -> None:
    store = _store()
    backup = _backup(_hass(tmp_path), store)
    stored = _take(backup, tmp_path / "backups")

    asyncio.run(backup.async_remove())

    store.async_remove.assert_awaited_once()
    assert Path(stored.path).exists()


def test_the_sensor_is_told_about_a_new_backup(tmp_path: Path) -> None:
    with patch.object(config_backup, "async_dispatcher_send") as send:
        _take(_backup(_hass(tmp_path), _store()), tmp_path / "backups")

    send.assert_called_once()
    assert send.call_args.args[1] == config_backup_signal(SERVER)


# --- what never reaches the log ---


def test_neither_the_content_nor_the_directory_reaches_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    target = tmp_path / "secret-place"

    with caplog.at_level(logging.DEBUG):
        _take(_backup(_hass(tmp_path), _store()), target)

    assert "hunter2" not in caplog.text
    assert "secret-place" not in caplog.text
    assert "Configuration backup written" in caplog.text
