"""The Comexio OS update entity: what it shows of the hint, and how its install answers."""

import asyncio
from collections.abc import Callable, Coroutine
import functools
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.comexio import (
    _server_level_unique_ids,
    os_update_hint as hint_module,
    os_update_install as install,
    update as update_module,
)
from custom_components.comexio.const import OS_UPDATE_MESSAGE_ATTRIBUTE, OS_UPDATE_PROGRESS_STARTED, os_update_signal
from custom_components.comexio.os_update_hint import OsUpdateHint
from custom_components.comexio.os_update_install import (
    START_ALREADY_RUNNING,
    START_BACKUP_FAILED,
    START_BUSY,
    START_CHANGED,
    START_FAILURES,
    START_NOT_OFFERED,
    START_NOT_SENT,
    START_REFUSED,
    START_SENT,
    START_UNCONFIRMED,
)
from custom_components.comexio.update import ComexioOsUpdate


def _sync[**P](test: Callable[P, Coroutine[Any, Any, None]]) -> Callable[P, None]:
    """Run an async test to its end (the unit tests have no asyncio plugin)."""

    @functools.wraps(test)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(test(*args, **kwargs))

    return wrapper


SERVER = "iosrv1"
OLD = "11.1.5"
NEW = "11.1.6"


@pytest.fixture(autouse=True)
def _no_dispatch() -> Any:
    with patch.object(hint_module, "async_dispatcher_send"):
        yield


def _entity() -> tuple[ComexioOsUpdate, OsUpdateHint]:
    hint = OsUpdateHint(MagicMock(), SERVER)
    entity = ComexioOsUpdate(SimpleNamespace(os_update_hint=hint, server_id=SERVER), SERVER)  # type: ignore[arg-type]
    entity.hass = MagicMock()
    return entity, hint


async def _check(hint: OsUpdateHint, offered: str, installed: str = OLD) -> None:
    await hint.async_update(offered, installed, AsyncMock(return_value=("Notes",)))


def test_nothing_is_known_before_the_first_check() -> None:
    entity, _hint = _entity()

    assert (entity.installed_version, entity.latest_version) == (None, None)
    assert (entity.in_progress, entity.update_percentage) == (False, None)


@_sync
async def test_without_an_offer_the_installed_version_is_the_latest() -> None:
    entity, hint = _entity()
    await _check(hint, OLD)

    assert (entity.installed_version, entity.latest_version) == (OLD, OLD)


@_sync
async def test_an_offer_is_the_latest_version() -> None:
    entity, hint = _entity()
    await _check(hint, NEW)

    assert (entity.installed_version, entity.latest_version) == (OLD, NEW)
    assert await entity.async_release_notes() == "- Notes"


@_sync
async def test_the_progress_is_shown_only_while_installing() -> None:
    entity, hint = _entity()
    await _check(hint, NEW)
    hint.begin_install()
    hint.show_progress(OS_UPDATE_PROGRESS_STARTED)

    assert (entity.in_progress, entity.update_percentage) == (True, OS_UPDATE_PROGRESS_STARTED)

    hint.end_install(keep_offer=True)

    assert (entity.in_progress, entity.update_percentage) == (False, None)


def test_the_entity_can_install_show_progress_and_notes() -> None:
    entity, _hint = _entity()

    assert entity.supported_features == (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.BACKUP
        | UpdateEntityFeature.RELEASE_NOTES
    )
    assert len(entity._attr_release_summary) <= 255


def test_the_unique_id_is_one_the_orphan_cleanup_keeps() -> None:
    entity, _hint = _entity()
    config_entry = MagicMock()
    config_entry.options = {}
    config_entry.data = {}

    assert entity.unique_id == f"comexio_{SERVER}_os_update"
    assert entity.unique_id in _server_level_unique_ids(config_entry, SERVER)


@pytest.mark.parametrize(
    ("reason", "fails"),
    [
        (START_SENT, False),
        (START_UNCONFIRMED, False),
        (START_ALREADY_RUNNING, False),
        (START_NOT_OFFERED, True),
        (START_NOT_SENT, True),
        (START_REFUSED, True),
        (START_BUSY, True),
        (START_CHANGED, True),
    ],
)
@_sync
async def test_install_answers_every_reason(reason: str, fails: bool) -> None:
    entity, hint = _entity()
    await _check(hint, NEW)
    start = AsyncMock(return_value=reason)

    with patch.object(update_module, "async_start_os_update", start):
        if fails:
            with pytest.raises(HomeAssistantError, match=re.escape(START_FAILURES[reason])):
                await entity.async_install(None, False)
        else:
            await entity.async_install(None, False)

    start.assert_awaited_once_with(entity.hass, entity.coordinator, NEW, backup=False)


@_sync
async def test_install_passes_the_backup_choice_on() -> None:
    entity, hint = _entity()
    await _check(hint, NEW)
    start = AsyncMock(return_value=START_SENT)

    with patch.object(update_module, "async_start_os_update", start):
        await entity.async_install(None, True)

    start.assert_awaited_once_with(entity.hass, entity.coordinator, NEW, backup=True)


@_sync
async def test_a_failed_backup_is_an_error_of_the_install() -> None:
    entity, hint = _entity()
    await _check(hint, NEW)
    start = AsyncMock(return_value=START_BACKUP_FAILED)

    with patch.object(update_module, "async_start_os_update", start), pytest.raises(HomeAssistantError) as raised:
        await entity.async_install(None, True)

    assert str(raised.value) == START_FAILURES[START_BACKUP_FAILED]


@_sync
async def test_install_starts_the_version_it_was_asked_for() -> None:
    entity, hint = _entity()
    await _check(hint, NEW)
    start = AsyncMock(return_value=START_CHANGED)

    with patch.object(update_module, "async_start_os_update", start), pytest.raises(HomeAssistantError):
        await entity.async_install("11.1.4", False)

    start.assert_awaited_once_with(entity.hass, entity.coordinator, "11.1.4", backup=False)


@_sync
async def test_a_change_of_the_hint_writes_the_state() -> None:
    entity, _hint = _entity()
    entity.async_write_ha_state = MagicMock()  # type: ignore[method-assign]

    entity._handle_os_update()

    entity.async_write_ha_state.assert_called_once_with()


def test_the_signal_names_the_server() -> None:
    assert SERVER in os_update_signal(SERVER)


def test_every_start_reason_is_followed_or_has_an_error_text() -> None:
    """A reason in neither set would be taken for a started installation by the entity."""
    reasons = {value for name, value in vars(install).items() if name.startswith("START_") and isinstance(value, str)}

    assert reasons - install._FOLLOWED == set(START_FAILURES)


def test_the_signal_differs_per_server() -> None:
    assert os_update_signal("a") != os_update_signal("b")


@_sync
async def test_the_entity_listens_to_its_signal_and_stops_with_its_removal() -> None:
    entity, _hint = _entity()
    entity.async_on_remove = MagicMock()  # type: ignore[method-assign]
    unsubscribe = MagicMock()

    with (
        patch.object(update_module, "async_dispatcher_connect", return_value=unsubscribe) as connect,
        patch.object(UpdateEntity, "async_added_to_hass", AsyncMock()),
    ):
        await entity.async_added_to_hass()

    connect.assert_called_once_with(entity.hass, os_update_signal(SERVER), entity._handle_os_update)
    entity.async_on_remove.assert_called_once_with(unsubscribe)


@_sync
async def test_the_versions_stay_while_installing_and_meet_when_done() -> None:
    entity, hint = _entity()
    await _check(hint, NEW)
    hint.begin_install()

    assert (entity.installed_version, entity.latest_version) == (OLD, NEW)

    hint.end_install(keep_offer=False, done=True)

    assert (entity.installed_version, entity.latest_version) == (NEW, NEW)


@_sync
async def test_comexios_progress_text_is_an_attribute_only_while_installing() -> None:
    entity, hint = _entity()
    await _check(hint, NEW)

    assert entity.extra_state_attributes is None

    hint.begin_install()

    assert entity.extra_state_attributes is None  # nothing said yet

    hint.show_message("Unpacking")

    assert entity.extra_state_attributes == {OS_UPDATE_MESSAGE_ATTRIBUTE: "Unpacking"}

    hint.end_install(keep_offer=True)

    assert entity.extra_state_attributes is None
    assert hint.message is None

    hint.show_message("Late")  # the following may still report after the end

    assert entity.extra_state_attributes is None


@_sync
async def test_a_new_installation_does_not_show_the_text_of_the_one_before() -> None:
    _entity_, hint = _entity()
    await _check(hint, NEW)
    hint.begin_install()
    hint.show_message("Unpacking")
    hint.begin_install()

    assert hint.message is None


@_sync
async def test_the_state_is_written_only_when_the_text_changes() -> None:
    _entity_, hint = _entity()
    await _check(hint, NEW)
    hint.begin_install()
    with patch.object(hint_module, "async_dispatcher_send") as send:
        hint.show_message("Unpacking")
        hint.show_message("Unpacking")
        hint.show_message("Installing")

    assert send.call_count == 2
