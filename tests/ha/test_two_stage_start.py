"""The two-stage setup: at a start and at a reload by the user, the entities come first, then the full poll."""

import asyncio
from collections.abc import Generator
import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from aiocomexio import ComexioConnectionError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.comexio import coordinator as coordinator_module
from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.button import ComexioSyncButton
from custom_components.comexio.const import (
    CONF_HOST,
    DOMAIN,
    FIRST_POLL_RUNNING_MSG,
    FULL_SETUP_ENTRIES,
    UNLOADED_ENTRY_HOSTS,
)
from custom_components.comexio.coordinator import ComexioCoordinator, mark_full_setup
from custom_components.comexio.services._context import refuse_while_plans_busy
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
