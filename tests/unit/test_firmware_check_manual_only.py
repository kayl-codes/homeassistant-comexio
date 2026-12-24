"""The extension firmware check runs only on the user's request (#378).

Comexio warns the check can interrupt extension outputs. Its nightly run after a Comexio OS update switched off all
outputs of an actuator module at 04:05, and a plan output driven by an unchanged marker stayed off for 17 hours.
"""

import ast
import asyncio
from collections.abc import Callable, Coroutine
import functools
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components import comexio as comexio_integration
from custom_components.comexio import button as button_module, const, coordinator as coordinator_module
from custom_components.comexio.button import ComexioFirmwareCheckButton
from custom_components.comexio.coordinator import ComexioCoordinator

SERVER = "iosrv1"
FIRMWARE = [{"name": "BASE", "version": "1.8"}, {"name": "MT1", "version": "2.6"}, {"serial": "no name"}]


def _sync[**P](test: Callable[P, Coroutine[Any, Any, None]]) -> Callable[P, None]:
    @functools.wraps(test)
    def run(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(test(*args, **kwargs))

    return run


def _coordinator(api_answer: list[dict[str, Any]], *, installing: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        hass=MagicMock(),
        server_id=SERVER,
        os_update_hint=SimpleNamespace(installing=installing),
        api=SimpleNamespace(check_extension_firmware=AsyncMock(return_value=api_answer)),
        extension_firmware={},
        _firmware_store=SimpleNamespace(async_save=AsyncMock(), async_load=AsyncMock()),
    )


def test_the_entry_setup_starts_no_firmware_check() -> None:
    entry, coordinator = MagicMock(), MagicMock()

    comexio_integration._start_comexio_checks(MagicMock(), entry, coordinator)

    assert [call for call in coordinator.mock_calls if "firmware" in str(call).lower()] == []


@_sync
async def test_the_button_check_stores_and_announces_the_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    send = MagicMock()
    monkeypatch.setattr(coordinator_module, "async_dispatcher_send", send)
    coordinator = _coordinator(FIRMWARE)

    assert await ComexioCoordinator.async_force_firmware_check(coordinator) is True

    assert set(coordinator.extension_firmware) == {"BASE", "MT1"}
    # no version gate any more: the stored snapshot holds the modules only
    coordinator._firmware_store.async_save.assert_awaited_once_with(
        {"extension_firmware": coordinator.extension_firmware}
    )
    send.assert_called_once()


@pytest.mark.parametrize(("installing", "answer"), [(True, FIRMWARE), (False, [])], ids=["installing", "no answer"])
@_sync
async def test_no_snapshot_without_a_check_that_ran_and_answered(
    monkeypatch: pytest.MonkeyPatch, installing: bool, answer: list[dict[str, Any]]
) -> None:
    send = MagicMock()
    monkeypatch.setattr(coordinator_module, "async_dispatcher_send", send)
    coordinator = _coordinator(answer, installing=installing)

    assert await ComexioCoordinator.async_force_firmware_check(coordinator) is False

    assert coordinator.extension_firmware == {}
    coordinator._firmware_store.async_save.assert_not_awaited()
    send.assert_not_called()
    assert coordinator.api.check_extension_firmware.await_count == (0 if installing else 1)


@_sync
async def test_a_store_written_with_the_former_version_gate_still_loads() -> None:
    coordinator = _coordinator([])
    coordinator._firmware_store.async_load.return_value = {
        "extension_firmware": {"BASE": {"name": "BASE"}},
        "last_checked_fw_version": "11.1.6",
    }

    await ComexioCoordinator.async_load_extension_firmware(coordinator)

    assert coordinator.extension_firmware == {"BASE": {"name": "BASE"}}


def _pressed_button(*, ran: bool, installing: bool = False, notifications: bool = True) -> SimpleNamespace:
    """What `async_press` reads from the button: the coordinator's answer, its modules and the notification option."""
    return SimpleNamespace(
        server_id=SERVER,
        hass=MagicMock(),
        coordinator=SimpleNamespace(
            async_force_firmware_check=AsyncMock(return_value=ran),
            extension_firmware={"MT1": {}, "BASE": {}} if ran else {},
            os_update_hint=SimpleNamespace(installing=installing),
            config_entry=SimpleNamespace(data={const.CONF_ENABLE_NOTIFICATIONS: notifications}, options={}),
        ),
    )


@pytest.mark.parametrize(
    ("ran", "installing", "expected"),
    [
        (True, False, ["Firmware check finished in", "Checked modules: BASE, MT1"]),
        (False, True, ["Firmware check skipped", "OS update is being installed"]),
        (False, False, ["Firmware check returned no data"]),
    ],
    ids=["ran", "installing", "no data"],
)
@_sync
async def test_the_button_tells_how_the_check_ended(
    monkeypatch: pytest.MonkeyPatch, ran: bool, installing: bool, expected: list[str]
) -> None:
    create = MagicMock()
    monkeypatch.setattr(button_module.persistent_notification, "async_create", create)
    button = _pressed_button(ran=ran, installing=installing)

    await ComexioFirmwareCheckButton.async_press(button)

    button.coordinator.async_force_firmware_check.assert_awaited_once()
    create.assert_called_once()
    _hass, message = create.call_args.args
    assert all(part in message for part in expected)
    assert create.call_args.kwargs["notification_id"] == f"comexio_fw_check_{SERVER}"


@_sync
async def test_the_button_stays_quiet_with_notifications_off(monkeypatch: pytest.MonkeyPatch) -> None:
    create = MagicMock()
    monkeypatch.setattr(button_module.persistent_notification, "async_create", create)
    button = _pressed_button(ran=True, notifications=False)

    await ComexioFirmwareCheckButton.async_press(button)

    button.coordinator.async_force_firmware_check.assert_awaited_once()
    create.assert_not_called()


def _renaming_coordinator(firmware: dict[str, dict[str, Any]]) -> SimpleNamespace:
    return SimpleNamespace(
        hass=MagicMock(),
        server_id=SERVER,
        config_entry=SimpleNamespace(entry_id="entry"),
        extension_firmware=firmware,
        _firmware_store=SimpleNamespace(async_save=AsyncMock()),
    )


@_sync
async def test_a_renamed_extension_keeps_its_firmware_result_and_stores_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the immediate save a restart before the next check would load the stale old-name key from disk."""
    monkeypatch.setattr(coordinator_module.er, "async_get", MagicMock())
    monkeypatch.setattr(coordinator_module.er, "async_entries_for_config_entry", MagicMock(return_value=[]))
    monkeypatch.setattr(coordinator_module.dr, "async_get", MagicMock())
    coordinator = _renaming_coordinator({"MT1": {"name": "MT1", "version": "2.6"}, "BASE": {"name": "BASE"}})

    await ComexioCoordinator._migrate_extension_entities(coordinator, "MT1", "Kitchen")

    assert coordinator.extension_firmware == {"Kitchen": {"name": "MT1", "version": "2.6"}, "BASE": {"name": "BASE"}}
    coordinator._firmware_store.async_save.assert_awaited_once_with(
        {"extension_firmware": coordinator.extension_firmware}
    )


@_sync
async def test_a_rename_without_a_firmware_result_saves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coordinator_module.er, "async_get", MagicMock())
    monkeypatch.setattr(coordinator_module.er, "async_entries_for_config_entry", MagicMock(return_value=[]))
    monkeypatch.setattr(coordinator_module.dr, "async_get", MagicMock())
    coordinator = _renaming_coordinator({"BASE": {"name": "BASE"}})

    await ComexioCoordinator._migrate_extension_entities(coordinator, "MT1", "Kitchen")

    assert coordinator.extension_firmware == {"BASE": {"name": "BASE"}}
    coordinator._firmware_store.async_save.assert_not_awaited()


def _calls_by_file(name: str) -> set[tuple[str, str]]:
    """(file, enclosing function) of every call of an attribute or function called `name` in the integration."""
    root = Path(comexio_integration.__file__).parent
    found: set[tuple[str, str]] = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(func):
                if isinstance(node, ast.Call) and (
                    getattr(node.func, "attr", None) == name or getattr(node.func, "id", None) == name
                ):
                    found.add((path.name, func.name))
    return found


def test_the_firmware_check_is_reached_only_from_its_button() -> None:
    """Whatever it is called, a timer or tick that runs the check again has to pass one of these two doors."""
    assert _calls_by_file("check_extension_firmware") == {
        ("api.py", "check_extension_firmware"),  # ComexioAPI's wrapper of the client call
        ("coordinator.py", "async_force_firmware_check"),
    }
    assert _calls_by_file("async_force_firmware_check") == {("button.py", "async_press")}


def test_the_former_schedule_and_version_gate_are_gone() -> None:
    assert not hasattr(const, "FIRMWARE_CHECK_HOUR")
    assert not hasattr(const, "FIRMWARE_CHECK_MINUTE")
    assert not hasattr(ComexioCoordinator, "async_start_firmware_update_check")
    assert not hasattr(ComexioCoordinator, "_async_firmware_check_tick")
