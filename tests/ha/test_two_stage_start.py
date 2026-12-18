"""The two-stage setup: at a start and at a reload by the user, the entities come first, then the full poll."""

import asyncio
from collections.abc import Generator
import copy
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from aiocomexio import ComexioConnectionError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.comexio import _first_poll_may_wait, coordinator as coordinator_module
from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.button import ComexioSyncButton
from custom_components.comexio.const import (
    CONF_HOST,
    CONF_KNX_PRERELEASE_CLEANUP_PENDING,
    DOMAIN,
    FIRST_POLL_RUNNING_MSG,
    FULL_SETUP_ENTRIES,
    UNLOADED_ENTRY_HOSTS,
    WEBHOOK_MIGRATION_SKIPPED,
)
from custom_components.comexio.coordinator import ComexioCoordinator, mark_full_setup
from custom_components.comexio.repairs import ComexioRepairFlow
from custom_components.comexio.sensor import ComexioFunctionPlanCountSensor, ComexioPlanChangedSensor
from custom_components.comexio.services._context import refuse_while_plans_busy
from custom_components.comexio.services.misc import _upload_class_under_sync_lock
from tests.ha.conftest import SERVER_ID

MARKER_SWITCH = f"switch.{SERVER_ID}_m1"
ORPHANED_MARKER = f"switch.{SERVER_ID}_m999"


@pytest.fixture
def first_poll_gate() -> Generator[asyncio.Event]:
    """Holds the background poll back until the test has looked at the first stage."""
    gate = asyncio.Event()
    run = ComexioCoordinator.async_run_first_poll

    async def gated(coordinator: ComexioCoordinator) -> bool:
        await gate.wait()
        return await run(coordinator)

    with patch.object(ComexioCoordinator, "async_run_first_poll", gated):
        yield gate


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> ComexioCoordinator:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return hass.data[DOMAIN][entry.entry_id]


@pytest.fixture
async def saved_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> MockConfigEntry:
    """An entry whose config a full poll saved, unloaded, with Home Assistant about to start."""
    mock_config_entry.add_to_hass(hass)
    await _setup(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    hass.set_state(CoreState.starting)
    return mock_config_entry


async def _finish(hass: HomeAssistant, gate: asyncio.Event) -> None:
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_the_entities_have_their_values_before_the_first_full_poll(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    first_poll_gate: asyncio.Event,
) -> None:
    api_returns["get_live_states"] = ({"1": "1"}, {})
    coordinator = await _setup(hass, saved_entry)
    api = mock_comexio_api[-1]

    assert coordinator.first_poll_pending
    api.get_raw_config.assert_not_awaited()
    api.get_live_states.assert_awaited_once()
    assert hass.states.get(MARKER_SWITCH).state == "on"

    await _finish(hass, first_poll_gate)

    api.get_raw_config.assert_awaited()
    assert not coordinator.first_poll_pending
    assert hass.data[DOMAIN][saved_entry.entry_id] is coordinator  # the config is the saved one: no reload


async def test_the_cleanup_waits_for_the_first_full_poll(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event
) -> None:
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "switch",
        DOMAIN,
        f"comexio_{SERVER_ID}_m999",
        config_entry=saved_entry,
        suggested_object_id=f"{SERVER_ID}_m999",
    )

    await _setup(hass, saved_entry)
    assert registry.async_get(ORPHANED_MARKER) is not None

    await _finish(hass, first_poll_gate)
    assert registry.async_get(ORPHANED_MARKER) is None


async def test_the_checks_and_the_rename_migration_wait_for_the_first_full_poll(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event
) -> None:
    calls = SimpleNamespace(checks=0, renames=0)

    def checks(*_args: Any) -> None:
        calls.checks += 1

    async def renames(_coordinator: ComexioCoordinator) -> list[dict[str, Any]]:
        calls.renames += 1
        return []

    with (
        patch("custom_components.comexio._start_comexio_checks", checks),
        patch.object(ComexioCoordinator, "async_detect_and_migrate_extension_renames", renames),
    ):
        await _setup(hass, saved_entry)
        assert (calls.checks, calls.renames) == (0, 0)

        await _finish(hass, first_poll_gate)
        assert (calls.checks, calls.renames) == (1, 1)


async def test_sync_and_plan_edits_are_refused_until_the_first_full_poll(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event
) -> None:
    coordinator = await _setup(hass, saved_entry)
    button = SimpleNamespace(coordinator=coordinator, server_id=SERVER_ID, hass=hass, told=[])
    button._notify_sync_blocked = lambda _enabled, reason: button.told.append(reason)

    assert not await ComexioSyncButton._async_acquire_sync_lock(button, True)
    assert button.told == [FIRST_POLL_RUNNING_MSG]
    assert not coordinator._sync_lock.locked()
    assert refuse_while_plans_busy(hass, coordinator, "Plan edit")

    await _finish(hass, first_poll_gate)

    assert not refuse_while_plans_busy(hass, coordinator, "Plan edit")
    assert await ComexioSyncButton._async_acquire_sync_lock(button, True)
    coordinator._sync_lock.release()


async def test_a_config_changed_since_it_was_saved_sets_the_entry_up_again(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    first_poll_gate: asyncio.Event,
) -> None:
    config = copy.deepcopy(api_returns["get_raw_config"])
    config["FubModules"]["2"]["8"] = {"Id": 8, "Name": "Neu", "Type": 1}
    api_returns["get_raw_config"] = config
    first = await _setup(hass, saved_entry)
    assert er.async_get(hass).async_get(f"switch.{SERVER_ID}_m8") is None

    await _finish(hass, first_poll_gate)
    await hass.async_block_till_done(wait_background_tasks=True)

    full = hass.data[DOMAIN][saved_entry.entry_id]
    assert full is not first
    assert not full.first_poll_pending
    assert saved_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(f"switch.{SERVER_ID}_m8") is not None
    # The second setup took the mark; it must not survive for a later start.
    assert saved_entry.entry_id not in hass.data[FULL_SETUP_ENTRIES]


@pytest.mark.parametrize(
    "failure",
    [
        {},
        pytest.param(ComexioConnectionError("down"), marks=pytest.mark.logged_exception),
    ],  # {}: Comexio answered, the scrape failed
    ids=["no-config", "outage"],
)
async def test_a_first_poll_that_fails_is_tried_again(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    first_poll_gate: asyncio.Event,
    failure: dict[str, Any] | Exception,
) -> None:
    coordinator = await _setup(hass, saved_entry)
    api = mock_comexio_api[-1]
    api.get_raw_config.side_effect = [failure, api_returns["get_raw_config"]]

    with patch.object(coordinator_module, "FIRST_POLL_RETRY_SEC", 0):
        await _finish(hass, first_poll_gate)

    assert api.get_raw_config.await_count == 2
    assert not coordinator.first_poll_pending


async def test_an_unload_before_the_first_full_poll_ends_the_second_stage(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    first_poll_gate: asyncio.Event,
) -> None:
    await _setup(hass, saved_entry)
    api = mock_comexio_api[-1]

    assert await hass.config_entries.async_unload(saved_entry.entry_id)
    await _finish(hass, first_poll_gate)

    api.get_raw_config.assert_not_awaited()


async def test_a_reload_by_the_user_has_the_values_before_the_full_poll(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    first_poll_gate: asyncio.Event,
) -> None:
    hass.set_state(CoreState.running)
    api_returns["get_live_states"] = ({"1": "1"}, {})
    await _setup(hass, saved_entry)
    await _finish(hass, first_poll_gate)
    first_poll_gate.clear()

    assert await hass.config_entries.async_reload(saved_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][saved_entry.entry_id]
    api = mock_comexio_api[-1]
    assert coordinator.first_poll_pending
    api.get_raw_config.assert_not_awaited()
    assert hass.states.get(MARKER_SWITCH).state == "on"

    await _finish(hass, first_poll_gate)
    api.get_raw_config.assert_awaited()
    assert not coordinator.first_poll_pending


async def test_a_reload_of_the_integrations_own_polls_up_front(
    hass: HomeAssistant, saved_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> None:
    hass.set_state(CoreState.running)
    first = await _setup(hass, saved_entry)

    assert await first.async_reload_entry("test")
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinator = hass.data[DOMAIN][saved_entry.entry_id]
    assert coordinator is not first
    assert not coordinator.first_poll_pending
    mock_comexio_api[-1].get_raw_config.assert_awaited_once()
    assert saved_entry.entry_id not in hass.data[FULL_SETUP_ENTRIES]


async def test_a_marked_reload_polls_up_front_once(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event
) -> None:
    hass.set_state(CoreState.running)
    await _setup(hass, saved_entry)
    await _finish(hass, first_poll_gate)

    mark_full_setup(hass, saved_entry.entry_id)
    assert await hass.config_entries.async_reload(saved_entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.data[DOMAIN][saved_entry.entry_id].first_poll_pending

    first_poll_gate.clear()
    assert await hass.config_entries.async_reload(saved_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.data[DOMAIN][saved_entry.entry_id].first_poll_pending
    await _finish(hass, first_poll_gate)


async def test_a_reload_to_another_host_polls_up_front(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event
) -> None:
    hass.set_state(CoreState.running)
    await _setup(hass, saved_entry)
    await _finish(hass, first_poll_gate)

    assert await hass.config_entries.async_unload(saved_entry.entry_id)
    hass.config_entries.async_update_entry(saved_entry, data={**saved_entry.data, CONF_HOST: "192.0.2.99"})
    coordinator = await _setup(hass, saved_entry)

    assert not coordinator.first_poll_pending


async def test_a_setup_of_an_entry_not_loaded_before_polls_up_front(
    hass: HomeAssistant, saved_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> None:
    hass.set_state(CoreState.running)
    hass.data.pop(UNLOADED_ENTRY_HOSTS)

    coordinator = await _setup(hass, saved_entry)

    assert not coordinator.first_poll_pending
    mock_comexio_api[-1].get_raw_config.assert_awaited_once()


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_start_without_a_saved_config_polls_up_front(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> None:
    mock_config_entry.add_to_hass(hass)
    hass.set_state(CoreState.starting)

    coordinator = await _setup(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    assert not coordinator.first_poll_pending
    mock_comexio_api[-1].get_raw_config.assert_awaited_once()


async def test_the_cleanup_after_the_first_poll_keeps_the_active_entities(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event
) -> None:
    registry = er.async_get(hass)
    await _setup(hass, saved_entry)
    assert registry.async_get(MARKER_SWITCH) is not None

    await _finish(hass, first_poll_gate)

    assert registry.async_get(MARKER_SWITCH) is not None
    assert hass.states.get(MARKER_SWITCH) is not None


async def test_a_config_changed_since_it_was_saved_runs_neither_checks_nor_renames_of_the_first_setup(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    first_poll_gate: asyncio.Event,
) -> None:
    config = copy.deepcopy(api_returns["get_raw_config"])
    config["FubModules"]["2"]["8"] = {"Id": 8, "Name": "Neu", "Type": 1}
    api_returns["get_raw_config"] = config
    calls = SimpleNamespace(checks=0, renames=0)

    def checks(*_args: Any) -> None:
        calls.checks += 1

    async def renames(_coordinator: ComexioCoordinator) -> list[dict[str, Any]]:
        calls.renames += 1
        return []

    with (
        patch("custom_components.comexio._start_comexio_checks", checks),
        patch.object(ComexioCoordinator, "async_detect_and_migrate_extension_renames", renames),
    ):
        first = await _setup(hass, saved_entry)
        await _finish(hass, first_poll_gate)
        await hass.async_block_till_done(wait_background_tasks=True)

    # One poll of the first setup, one up front of the second (a new client).
    assert first.api.get_raw_config.await_count == 1
    assert mock_comexio_api[-1].get_raw_config.await_count == 1
    assert mock_comexio_api[-1] is not first.api
    assert hass.data[DOMAIN][saved_entry.entry_id] is not first
    # The second, polled setup's own; the first setup's second stage ran none.
    assert (calls.checks, calls.renames) == (1, 1)


@pytest.mark.logged_exception
async def test_a_failing_rename_step_still_starts_the_checks_but_skips_the_cleanup(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    first_poll_gate: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "switch",
        DOMAIN,
        f"comexio_{SERVER_ID}_m999",
        config_entry=saved_entry,
        suggested_object_id=f"{SERVER_ID}_m999",
    )
    calls = SimpleNamespace(checks=0)

    def checks(*_args: Any) -> None:
        calls.checks += 1

    async def failing_renames(_coordinator: ComexioCoordinator) -> list[dict[str, Any]]:
        raise RuntimeError("rename migration broke")

    with (
        patch("custom_components.comexio._start_comexio_checks", checks),
        patch.object(ComexioCoordinator, "async_detect_and_migrate_extension_renames", failing_renames),
    ):
        await _setup(hass, saved_entry)
        await _finish(hass, first_poll_gate)

    assert calls.checks == 1
    # Without its renames the entities of a renamed extension are not migrated: the cleanup would take them for orphans.
    assert registry.async_get(ORPHANED_MARKER) is not None
    assert saved_entry.state is ConfigEntryState.LOADED
    assert "Following the extension renames after the first poll failed" in caplog.text
    assert "are not cleaned up until the next reload" in caplog.text


@pytest.mark.parametrize("fetch", ["markers", "ios"])
async def test_a_first_stage_without_live_values_polls_up_front(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    fetch: str,
) -> None:
    api_returns["get_live_states" if fetch == "markers" else "get_io_live_states"] = (
        (None, None) if fetch == "markers" else None
    )

    coordinator = await _setup(hass, saved_entry)

    assert not coordinator.first_poll_pending
    mock_comexio_api[-1].get_raw_config.assert_awaited_once()
    assert "gave no live values for the saved config" in caplog.text


@pytest.mark.parametrize("answer", [(None, None), ValueError("not a number")], ids=["no-values", "unreadable-answer"])
async def test_a_first_stage_that_gives_up_leaves_no_offline_extensions_behind(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    answer: tuple[None, None] | Exception,
) -> None:
    seen: list[set[str] | None] = []
    reads: list[None] = []
    first_refresh = ComexioCoordinator.async_config_entry_first_refresh
    live_states = api_returns["get_live_states"]

    async def looking(coordinator: ComexioCoordinator) -> None:
        seen.append(coordinator.offline_extensions)
        mock_comexio_api[-1].get_live_states.side_effect = None
        mock_comexio_api[-1].get_live_states.return_value = live_states
        await first_refresh(coordinator)

    start = ComexioCoordinator.async_start_from_saved_states

    async def failing_read(coordinator: ComexioCoordinator) -> bool:
        if isinstance(answer, Exception):
            mock_comexio_api[-1].get_live_states.side_effect = answer
        else:
            mock_comexio_api[-1].get_live_states.return_value = answer
        reads.append(None)
        return await start(coordinator)

    with (
        patch.object(ComexioCoordinator, "async_start_from_saved_states", failing_read),
        patch.object(ComexioCoordinator, "async_config_entry_first_refresh", looking),
    ):
        await _setup(hass, saved_entry)

    assert len(reads) == 1  # the first stage was tried and gave up
    assert seen == [None]


@pytest.mark.logged_exception
async def test_a_refused_login_ends_the_second_stage_and_asks_for_new_credentials(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    first_poll_gate: asyncio.Event,
) -> None:
    coordinator = await _setup(hass, saved_entry)
    api = mock_comexio_api[-1]
    api.config_relogin_rejected = True

    await _finish(hass, first_poll_gate)

    assert api.get_raw_config.await_count == 1  # not tried again: the credentials are wrong
    assert coordinator.first_poll_pending
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())


async def test_the_second_stage_does_not_poll_for_an_unloading_entry(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    first_poll_gate: asyncio.Event,  # keeps the background poll from finishing before the unload
) -> None:
    coordinator = await _setup(hass, saved_entry)
    api = mock_comexio_api[-1]
    assert await hass.config_entries.async_unload(saved_entry.entry_id)
    assert coordinator.unloading
    assert coordinator.first_poll_pending
    first_poll_gate.set()

    assert not await coordinator.async_run_first_poll()

    api.get_raw_config.assert_not_awaited()


@pytest.mark.parametrize(
    ("state", "options", "expected"),
    [
        (CoreState.starting, {}, True),
        (CoreState.not_running, {}, True),
        (CoreState.starting, {CONF_KNX_PRERELEASE_CLEANUP_PENDING: True}, False),
        (CoreState.stopping, {}, False),
        (CoreState.running, {}, False),  # an entry that was not unloaded before in this run
    ],
    ids=["starting", "not-running", "knx-prerelease-cleanup", "stopping", "running-never-unloaded"],
)
async def test_which_setups_may_leave_the_first_poll_to_the_background(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, state: CoreState, options: dict[str, Any], expected: bool
) -> None:
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options=options)
    hass.set_state(state)

    assert _first_poll_may_wait(hass, mock_config_entry) is expected


async def test_the_webhook_migration_waits_for_the_first_full_poll(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = await _setup(hass, saved_entry)
    caplog.set_level(logging.INFO, logger="custom_components.comexio")

    with patch.object(coordinator, "_async_resolve_webhook_target_for_nightly_run", AsyncMock()) as resolve:
        assert await coordinator._async_webhook_migration_tick() == WEBHOOK_MIGRATION_SKIPPED
        assert await coordinator.async_force_webhook_migration() == WEBHOOK_MIGRATION_SKIPPED

    resolve.assert_not_called()
    assert caplog.text.count("The first poll has not finished: skipping the webhook migration") == 2
    await _finish(hass, first_poll_gate)


@pytest.mark.parametrize(
    "pending",
    [True, pytest.param(False, marks=pytest.mark.logged_exception)],  # False: the upload goes on to the patched target
)
async def test_the_repair_and_the_class_upload_wait_for_the_first_full_poll(
    hass: HomeAssistant, saved_entry: MockConfigEntry, first_poll_gate: asyncio.Event, pending: bool
) -> None:
    coordinator = await _setup(hass, saved_entry)
    coordinator.first_poll_pending = pending
    flow = ComexioRepairFlow("webio_audit", None)
    flow.hass = hass

    abort = flow._sync_press_refused(saved_entry, coordinator, "full_sync")
    with patch.object(coordinator, "async_webhook_target", AsyncMock(side_effect=RuntimeError("stop here"))) as target:
        line = await _upload_class_under_sync_lock(coordinator, "IOSRV [M]", "M")

    assert (abort is not None and abort["reason"] == "sync_blocked") is pending
    assert ("skipped — Comexio is still being read after the start" in line) is pending
    assert target.await_count == (0 if pending else 1)
    coordinator.first_poll_pending = True
    await _finish(hass, first_poll_gate)


@pytest.mark.logged_exception
@pytest.mark.parametrize("outcome", [RuntimeError("reload broke"), False], ids=["raises", "refused"])
async def test_a_reload_after_the_first_poll_that_does_not_happen_is_said_in_the_log(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    api_returns: dict[str, Any],
    first_poll_gate: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    outcome: Exception | bool,
) -> None:
    config = copy.deepcopy(api_returns["get_raw_config"])
    config["FubModules"]["2"]["8"] = {"Id": 8, "Name": "Neu", "Type": 1}
    api_returns["get_raw_config"] = config
    await _setup(hass, saved_entry)

    mocked = AsyncMock(side_effect=outcome) if isinstance(outcome, Exception) else AsyncMock(return_value=outcome)
    with patch.object(ComexioCoordinator, "async_reload_entry", mocked):
        await _finish(hass, first_poll_gate)

    mocked.assert_awaited_once()
    expected = "Reloading after the first poll failed" if isinstance(outcome, Exception) else "did not reload"
    assert expected in caplog.text


@pytest.mark.logged_exception
async def test_a_comparison_with_the_saved_config_that_fails_reloads_the_entry(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    first_poll_gate: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first = await _setup(hass, saved_entry)

    with patch.object(ComexioCoordinator, "changed_entity_sources", side_effect=TypeError("unexpected shape")):
        await _finish(hass, first_poll_gate)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert "Comparing the config with the saved one failed" in caplog.text
    assert hass.data[DOMAIN][saved_entry.entry_id] is not first
    assert not hass.data[DOMAIN][saved_entry.entry_id].first_poll_pending


@pytest.mark.logged_exception
@pytest.mark.parametrize(
    ("target", "step", "cleaned_up"),
    [
        ("custom_components.comexio._start_comexio_checks", "Starting the checks", True),
        ("custom_components.comexio._async_cleanup_entities", "Cleaning up the entities", False),
    ],
    ids=["checks", "cleanup"],
)
async def test_a_failing_later_step_is_said_in_the_log_and_the_entry_stays_loaded(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    first_poll_gate: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    target: str,
    step: str,
    cleaned_up: bool,
) -> None:
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "switch",
        DOMAIN,
        f"comexio_{SERVER_ID}_m999",
        config_entry=saved_entry,
        suggested_object_id=f"{SERVER_ID}_m999",
    )
    await _setup(hass, saved_entry)

    with patch(target, side_effect=RuntimeError("step broke")):
        await _finish(hass, first_poll_gate)

    assert f"{step} after the first poll failed" in caplog.text
    assert saved_entry.state is ConfigEntryState.LOADED
    assert (registry.async_get(ORPHANED_MARKER) is None) is cleaned_up


async def test_a_failing_first_poll_warns_once_for_the_whole_streak(
    hass: HomeAssistant,
    saved_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict[str, Any],
    first_poll_gate: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _setup(hass, saved_entry)
    api = mock_comexio_api[-1]
    api.get_raw_config.side_effect = [{}, {}, {}, api_returns["get_raw_config"]]
    caplog.set_level(logging.DEBUG, logger="custom_components.comexio")

    with patch.object(coordinator_module, "FIRST_POLL_RETRY_SEC", 0):
        await _finish(hass, first_poll_gate)

    levels = [r.levelno for r in caplog.records if r.getMessage().count("The first poll failed")]
    assert levels == [logging.WARNING, logging.DEBUG, logging.DEBUG]


@pytest.mark.parametrize("sensor", [ComexioPlanChangedSensor, ComexioFunctionPlanCountSensor])
def test_a_count_read_only_by_the_full_poll_is_unknown_until_then(sensor: type) -> None:
    coordinator = SimpleNamespace(awaiting_poll=True, last_changed_plans=[], api=SimpleNamespace(fub_data={}))
    entity = SimpleNamespace(coordinator=coordinator)

    assert sensor.native_value.fget(entity) is None
    coordinator.awaiting_poll = False
    assert sensor.native_value.fget(entity) == 0
