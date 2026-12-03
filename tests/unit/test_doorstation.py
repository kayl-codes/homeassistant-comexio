"""Doorstation cameras: what the tracker keeps, how the camera fetches its image, how the poll reads the page."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiocomexio import ComexioCertificateMismatchError, ComexioConnectionError, ComexioDataError
from aiocomexio.doorstation import Doorstation
from aiocomexio.extension import ExtensionInfo
from homeassistant.exceptions import ConfigEntryAuthFailed
import pytest

from custom_components.comexio import _doorstation_entity_uids
from custom_components.comexio.api import SYSTEM_INFO_CERTIFICATE_CHANGED, ComexioAPI
from custom_components.comexio.camera import ComexioDoorstationCamera, _DoorstationCameraSync
from custom_components.comexio.const import (
    DOORSTATION_EMPTY_POLLS_BEFORE_DROP,
    DOORSTATION_SNAPSHOT_MIN_INTERVAL_SEC,
    doorstation_camera_unique_id,
    doorstation_doorbell_unique_id,
)
from custom_components.comexio.coordinator import ComexioCoordinator
from custom_components.comexio.doorstation import DoorstationTracker, doorstation_ext_name

SERVER = "iosrv1"
FRAME = b"\xff\xd8frame\xff\xd9"


def _doorstation(ext_id: int = 14, camera_id: int = 1, name: str | None = "Tuer") -> Doorstation:
    return Doorstation(ext_id=ext_id, camera_id=camera_id, name=name)


# --- the tracker --------------------------------------------------------------------------------------------------


def test_a_found_doorstation_becomes_known_and_reports_the_change() -> None:
    tracker = DoorstationTracker()

    assert tracker.update({14: _doorstation()}) is True
    assert tracker.known == {14: _doorstation()}
    assert tracker.update({14: _doorstation()}) is False


def test_empty_polls_keep_the_known_doorstations_until_the_limit() -> None:
    tracker = DoorstationTracker()
    tracker.update({14: _doorstation()})

    for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP - 1):
        assert tracker.update({}) is False
        assert 14 in tracker.known

    assert tracker.update({}) is True
    assert tracker.known == {}


def test_a_poll_that_finds_the_doorstation_again_restarts_the_count() -> None:
    tracker = DoorstationTracker()
    tracker.update({14: _doorstation()})
    for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP - 1):
        tracker.update({})

    tracker.update({14: _doorstation()})
    for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP - 1):
        tracker.update({})

    assert 14 in tracker.known


def test_empty_polls_without_known_doorstations_change_nothing() -> None:
    tracker = DoorstationTracker()

    assert [tracker.update({}) for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP + 1)] == [False] * (
        DOORSTATION_EMPTY_POLLS_BEFORE_DROP + 1
    )
    assert tracker.known == {}


def test_the_tracker_has_answered_after_a_read_that_found_a_doorstation() -> None:
    tracker = DoorstationTracker()
    assert tracker.answered is False

    tracker.update({14: _doorstation()})

    assert tracker.answered is True


def test_empty_reads_answer_only_after_as_many_as_drop_known_doorstations() -> None:
    # A single empty read may be a page that changed: it proves no more than it would drop.
    tracker = DoorstationTracker()

    for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP - 1):
        tracker.update({})
        assert tracker.answered is False
    tracker.update({})

    assert tracker.answered is True


def test_a_failed_doorstation_read_does_not_answer() -> None:
    coordinator = SimpleNamespace(
        server_id=SERVER,
        api=SimpleNamespace(get_doorstations=AsyncMock(return_value=(None, "timed out"))),
        doorstations=DoorstationTracker(),
        _doorstations_warned=False,
    )

    # As many failures as empty reads it takes to answer: a failure must not count as an empty read.
    for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP):
        asyncio.run(ComexioCoordinator._async_refresh_doorstations(coordinator))

    # Each refresh really read and failed: a refresh that returned early would leave answered False too.
    assert coordinator.api.get_doorstations.await_count == DOORSTATION_EMPTY_POLLS_BEFORE_DROP
    assert coordinator.doorstations.answered is False


# --- the extension name -------------------------------------------------------------------------------------------


def test_the_extension_name_comes_from_the_ios_of_the_same_extension() -> None:
    ios = [{"ext_id": "3", "ext_name": "OTHER"}, {"ext_id": "14", "ext_name": "DOOR"}]

    assert doorstation_ext_name(_doorstation(name="From page"), ios) == "DOOR"


def test_the_extension_name_falls_back_to_the_name_on_the_page_then_to_none() -> None:
    assert doorstation_ext_name(_doorstation(name="From page"), [{"ext_id": "3", "ext_name": "OTHER"}]) == "From page"
    assert doorstation_ext_name(_doorstation(name=None), []) is None


# --- the camera ---------------------------------------------------------------------------------------------------


def _camera(
    tracker: DoorstationTracker | None = None, snapshot: AsyncMock | None = None
) -> tuple[ComexioDoorstationCamera, MagicMock]:
    coordinator = MagicMock(spec=ComexioCoordinator)
    coordinator.server_id = SERVER
    coordinator.data = {"io": [{"ext_id": "14", "ext_name": "DOOR"}]}
    coordinator.offline_extensions = set()
    coordinator.unloading = False
    coordinator.doorstations = tracker or DoorstationTracker()
    if tracker is None:
        coordinator.doorstations.update({14: _doorstation()})
    # No address of its own: these tests are about the way over the IO-Server (the direct way is in tests/ha).
    coordinator.api = MagicMock(
        get_doorstation_snapshot=snapshot or AsyncMock(return_value=(FRAME, None)),
        get_doorstation_address=AsyncMock(return_value=(None, None)),
    )
    with patch("custom_components.comexio.camera.Camera.__init__", autospec=True, return_value=None):
        camera = ComexioDoorstationCamera(coordinator, 14)
    camera.hass = MagicMock(is_stopping=False)  # what `_is_current` asks (an entity gets its hass when it is added)
    return camera, coordinator


def test_the_camera_id_is_the_extension_id_only() -> None:
    camera, _ = _camera()

    assert camera.unique_id == "comexio_iosrv1_doorstation14_camera"
    assert doorstation_camera_unique_id(SERVER, 14) == "comexio_iosrv1_doorstation14_camera"


def test_the_camera_joins_the_device_of_its_extension() -> None:
    camera, _ = _camera()

    with patch("custom_components.comexio.camera.build_device_info", side_effect=lambda *_a, **kw: kw) as build:
        info = camera.device_info

    assert info["identifiers"] == {("comexio", "iosrv1_door")}
    assert info["name"] == "iosrv1 EXT - DOOR"
    assert build.call_count == 1


def test_a_camera_whose_extension_is_unknown_gets_a_device_of_its_own() -> None:
    coordinator_less, _ = _camera()
    coordinator_less.coordinator.data = {"io": []}
    coordinator_less.coordinator.doorstations.update({14: _doorstation(name=None)})

    assert coordinator_less._ext_name == "Doorstation 14"


def test_the_camera_is_unavailable_once_its_doorstation_is_dropped() -> None:
    tracker = DoorstationTracker()
    tracker.update({14: _doorstation()})
    camera, coordinator = _camera(tracker)
    coordinator.last_update_success = True

    with patch("custom_components.comexio.camera.CoordinatorEntity.available", True):
        assert camera.available is True
        for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP):
            tracker.update({})
        assert camera.available is False


def test_the_camera_is_unavailable_while_its_extension_is_offline() -> None:
    camera, coordinator = _camera()
    coordinator.last_update_success = True

    with patch("custom_components.comexio.camera.CoordinatorEntity.available", True):
        assert camera.available is True
        coordinator.offline_extensions = {"DOOR"}
        assert camera.available is False


def test_nothing_asked_of_a_camera_is_current_while_home_assistant_stops() -> None:
    camera, _ = _camera()
    asked = camera._doorstation  # the one the tracker knows
    assert asked is not None
    assert camera._is_current(asked) is True

    camera.hass.is_stopping = True

    assert camera._is_current(asked) is False


def test_the_image_is_read_with_the_camera_id_of_the_doorstation() -> None:
    snapshot = AsyncMock(return_value=(FRAME, None))
    camera, _ = _camera(snapshot=snapshot)

    assert asyncio.run(camera.async_camera_image()) == FRAME
    snapshot.assert_awaited_once_with(1)


def test_a_young_frame_is_handed_out_again_without_a_new_read() -> None:
    snapshot = AsyncMock(return_value=(FRAME, None))
    camera, _ = _camera(snapshot=snapshot)

    async def _twice() -> tuple[bytes | None, bytes | None]:
        return await camera.async_camera_image(), await camera.async_camera_image()

    assert asyncio.run(_twice()) == (FRAME, FRAME)
    assert snapshot.await_count == 1


def test_an_old_frame_is_read_again() -> None:
    snapshot = AsyncMock(return_value=(FRAME, None))
    camera, _ = _camera(snapshot=snapshot)

    async def _later() -> None:
        await camera.async_camera_image()
        camera._frame_at -= DOORSTATION_SNAPSHOT_MIN_INTERVAL_SEC + 1
        await camera.async_camera_image()

    asyncio.run(_later())

    assert snapshot.await_count == 2


def test_requests_that_arrive_together_share_one_read() -> None:
    async def _slow(_camera_id: int) -> tuple[bytes, None]:
        await asyncio.sleep(0.01)
        return FRAME, None

    snapshot = AsyncMock(side_effect=_slow)
    camera, _ = _camera(snapshot=snapshot)

    async def _together() -> list[bytes | None]:
        return list(await asyncio.gather(*(camera.async_camera_image() for _ in range(3))))

    assert asyncio.run(_together()) == [FRAME] * 3
    assert snapshot.await_count == 1


def test_a_failed_read_gives_no_image_and_drops_the_old_frame(caplog: pytest.LogCaptureFixture) -> None:
    snapshot = AsyncMock(side_effect=[(FRAME, None), (None, "no frame within 10 s")])
    camera, _ = _camera(snapshot=snapshot)

    async def _fail() -> bytes | None:
        await camera.async_camera_image()
        camera._frame_at -= DOORSTATION_SNAPSHOT_MIN_INTERVAL_SEC + 1
        return await camera.async_camera_image()

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(_fail()) is None

    assert camera._frame is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "no frame within 10 s" in caplog.records[0].getMessage()


def test_a_failing_camera_warns_once_per_streak_and_says_when_it_works_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    snapshot = AsyncMock(side_effect=[(None, "timeout"), (None, "timeout"), (FRAME, None), (None, "timeout")])
    camera, _ = _camera(snapshot=snapshot)

    async def _run() -> None:
        for _ in range(4):
            camera._frame_at = -DOORSTATION_SNAPSHOT_MIN_INTERVAL_SEC - 1
            camera._failed_at = None
            await camera.async_camera_image()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(_run())

    levels = [r.levelno for r in caplog.records if "camera" in r.getMessage().lower()]
    assert levels == [logging.WARNING, logging.DEBUG, logging.INFO, logging.WARNING]


def test_requests_queued_behind_a_failed_read_do_not_read_again() -> None:
    async def _slow_failure(_camera_id: int) -> tuple[None, str]:
        await asyncio.sleep(0.01)
        return None, "no frame within 10 s"

    snapshot = AsyncMock(side_effect=_slow_failure)
    camera, _ = _camera(snapshot=snapshot)

    async def _together() -> list[bytes | None]:
        return list(await asyncio.gather(*(camera.async_camera_image() for _ in range(3))))

    assert asyncio.run(_together()) == [None] * 3
    assert snapshot.await_count == 1


def test_a_failed_read_is_repeated_once_the_interval_has_passed() -> None:
    snapshot = AsyncMock(side_effect=[(None, "timeout"), (FRAME, None)])
    camera, _ = _camera(snapshot=snapshot)

    async def _later() -> bytes | None:
        await camera.async_camera_image()
        assert camera._failed_at is not None
        camera._failed_at -= DOORSTATION_SNAPSHOT_MIN_INTERVAL_SEC + 1
        return await camera.async_camera_image()

    assert asyncio.run(_later()) == FRAME
    assert camera._failed_at is None


def test_no_read_goes_out_for_a_doorstation_that_is_gone() -> None:
    snapshot = AsyncMock(return_value=(FRAME, None))
    tracker = DoorstationTracker()
    camera, _ = _camera(tracker, snapshot)

    assert asyncio.run(camera.async_camera_image()) is None
    snapshot.assert_not_awaited()


def test_no_read_goes_out_for_an_extension_that_reports_offline() -> None:
    snapshot = AsyncMock(return_value=(FRAME, None))
    camera, coordinator = _camera(snapshot=snapshot)
    coordinator.offline_extensions = {"DOOR"}

    assert asyncio.run(camera.async_camera_image()) is None
    snapshot.assert_not_awaited()


def test_an_empty_frame_is_a_failed_read_not_an_image() -> None:
    snapshot = AsyncMock(return_value=(b"", None))
    camera, _ = _camera(snapshot=snapshot)

    assert asyncio.run(camera.async_camera_image()) is None
    assert camera._frame is None
    assert camera._failed_at is not None


def test_a_young_frame_is_not_handed_out_for_a_doorstation_that_is_gone() -> None:
    snapshot = AsyncMock(return_value=(FRAME, None))
    camera, coordinator = _camera(snapshot=snapshot)

    async def _drop_then_ask() -> bytes | None:
        await camera.async_camera_image()
        for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP):
            coordinator.doorstations.update({})
        return await camera.async_camera_image()

    assert asyncio.run(_drop_then_ask()) is None
    assert snapshot.await_count == 1


def test_a_young_frame_of_another_camera_is_not_handed_out() -> None:
    frames = {1: b"old", 2: b"new"}
    snapshot = AsyncMock(side_effect=lambda camera_id: (frames[camera_id], None))
    camera, coordinator = _camera(snapshot=snapshot)

    async def _change_camera_then_ask() -> bytes | None:
        await camera.async_camera_image()
        coordinator.doorstations.update({14: _doorstation(camera_id=2)})
        return await camera.async_camera_image()

    assert asyncio.run(_change_camera_then_ask()) == b"new"
    assert [call.args for call in snapshot.await_args_list] == [(1,), (2,)]


def test_a_failed_read_does_not_hold_back_the_first_read_of_a_new_camera() -> None:
    snapshot = AsyncMock(side_effect=lambda camera_id: (None, "boom") if camera_id == 1 else (FRAME, None))
    camera, coordinator = _camera(snapshot=snapshot)

    async def _fail_change_ask() -> tuple[bytes | None, bytes | None]:
        first = await camera.async_camera_image()
        coordinator.doorstations.update({14: _doorstation(camera_id=2)})
        return first, await camera.async_camera_image()

    assert asyncio.run(_fail_change_ask()) == (None, FRAME)


def test_a_doorstation_found_again_is_read_afresh_not_served_from_before_it_went() -> None:
    frames = iter([b"before", b"after"])
    snapshot = AsyncMock(side_effect=lambda _camera_id: (next(frames), None))
    camera, coordinator = _camera(snapshot=snapshot)
    same_camera = {14: _doorstation()}

    async def _drop_ask_and_find_again() -> tuple[bytes | None, bytes | None, bytes | None]:
        first = await camera.async_camera_image()
        for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP):
            coordinator.doorstations.update({})
        while_gone = await camera.async_camera_image()
        coordinator.doorstations.update(same_camera)
        return first, while_gone, await camera.async_camera_image()

    assert asyncio.run(_drop_ask_and_find_again()) == (b"before", None, b"after")
    assert snapshot.await_count == 2


def test_an_extension_back_online_is_read_afresh_not_served_from_before_it_went_offline() -> None:
    frames = iter([b"before", b"after"])
    snapshot = AsyncMock(side_effect=lambda _camera_id: (next(frames), None))
    camera, coordinator = _camera(snapshot=snapshot)

    async def _offline_ask_and_online() -> tuple[bytes | None, bytes | None, bytes | None]:
        first = await camera.async_camera_image()
        coordinator.offline_extensions = {"DOOR"}
        while_offline = await camera.async_camera_image()
        coordinator.offline_extensions = set()
        return first, while_offline, await camera.async_camera_image()

    assert asyncio.run(_offline_ask_and_online()) == (b"before", None, b"after")
    assert snapshot.await_count == 2


def test_a_camera_that_works_again_after_a_change_says_so_and_warns_again_later(
    caplog: pytest.LogCaptureFixture,
) -> None:
    results = {1: (None, "boom"), 2: (FRAME, None)}
    snapshot = AsyncMock(side_effect=lambda camera_id: results[camera_id])
    camera, coordinator = _camera(snapshot=snapshot)

    async def _fail_change_work_fail() -> None:
        await camera.async_camera_image()
        coordinator.doorstations.update({14: _doorstation(camera_id=2)})
        await camera.async_camera_image()
        camera._frame_at -= DOORSTATION_SNAPSHOT_MIN_INTERVAL_SEC + 1
        results[2] = (None, "boom")
        await camera.async_camera_image()

    with caplog.at_level(logging.DEBUG, logger="custom_components.comexio.camera"):
        asyncio.run(_fail_change_work_fail())

    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.INFO, logging.WARNING]
    assert "delivers images again" in caplog.records[1].getMessage()


def test_a_replacement_camera_that_fails_too_is_warned_about_on_its_own(caplog: pytest.LogCaptureFixture) -> None:
    snapshot = AsyncMock(return_value=(None, "boom"))
    camera, coordinator = _camera(snapshot=snapshot)

    async def _fail_change_fail() -> None:
        await camera.async_camera_image()
        coordinator.doorstations.update({14: _doorstation(camera_id=2)})
        await camera.async_camera_image()

    with caplog.at_level(logging.DEBUG, logger="custom_components.comexio.camera"):
        asyncio.run(_fail_change_fail())

    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.WARNING]
    assert "(camera 1)" in caplog.records[0].getMessage()
    assert "(camera 2)" in caplog.records[1].getMessage()


def test_an_answer_for_a_doorstation_that_went_meanwhile_is_not_handed_out_or_kept() -> None:
    camera, coordinator = _camera()

    async def _drop_during_read(_camera_id: int) -> tuple[bytes, None]:
        for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP):
            coordinator.doorstations.update({})
        return FRAME, None

    coordinator.api.get_doorstation_snapshot = AsyncMock(side_effect=_drop_during_read)

    assert asyncio.run(camera.async_camera_image()) is None
    assert camera._frame is None


def test_an_answer_for_a_camera_that_changed_meanwhile_is_not_handed_out_or_kept() -> None:
    camera, coordinator = _camera()

    async def _change_during_the_first_read(_camera_id: int) -> tuple[bytes, None]:
        if _camera_id == 1:
            coordinator.doorstations.update({14: _doorstation(camera_id=2)})
        return FRAME, None

    coordinator.api.get_doorstation_snapshot = AsyncMock(side_effect=_change_during_the_first_read)

    async def _ask_twice() -> tuple[bytes | None, bytes | None]:
        return await camera.async_camera_image(), await camera.async_camera_image()

    assert asyncio.run(_ask_twice()) == (None, FRAME)
    assert camera._failed_at is None
    assert camera._warned_camera_id is None


def test_a_failed_read_that_is_stale_is_neither_a_failure_nor_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    camera, coordinator = _camera()

    async def _change_during_a_failed_read(_camera_id: int) -> tuple[None, str]:
        coordinator.doorstations.update({14: _doorstation(camera_id=2)})
        return None, "boom"

    coordinator.api.get_doorstation_snapshot = AsyncMock(side_effect=_change_during_a_failed_read)

    with caplog.at_level(logging.DEBUG, logger="custom_components.comexio.camera"):
        assert asyncio.run(camera.async_camera_image()) is None

    assert camera._failed_at is None
    assert camera._warned_camera_id is None
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]


def test_the_extension_name_last_seen_stays_when_the_name_is_lost_later() -> None:
    camera, coordinator = _camera(snapshot=AsyncMock(return_value=(FRAME, None)))
    assert camera._ext_name == "DOOR"

    coordinator.data = {"io": []}
    coordinator.doorstations.update({14: _doorstation(name=None)})
    coordinator.offline_extensions = {"DOOR"}

    coordinator.last_update_success = True
    assert camera._ext_name == "DOOR"
    assert asyncio.run(camera.async_camera_image()) is None
    with patch("custom_components.comexio.camera.CoordinatorEntity.available", True):
        assert camera.available is False


def test_an_answer_for_an_extension_that_went_offline_meanwhile_is_not_handed_out() -> None:
    camera, coordinator = _camera()

    async def _offline_during_read(_camera_id: int) -> tuple[bytes, None]:
        coordinator.offline_extensions = {"DOOR"}
        return FRAME, None

    coordinator.api.get_doorstation_snapshot = AsyncMock(side_effect=_offline_during_read)

    assert asyncio.run(camera.async_camera_image()) is None
    assert camera._frame is None


# --- the platform listener ----------------------------------------------------------------------------------------


def test_a_camera_is_added_once_per_doorstation_also_when_it_comes_later() -> None:
    coordinator = MagicMock(spec=ComexioCoordinator)
    coordinator.server_id = SERVER
    coordinator.data = {"io": []}
    coordinator.doorstations = DoorstationTracker()
    added: list[ComexioDoorstationCamera] = []
    sync = _DoorstationCameraSync(coordinator, added.extend)

    with patch("custom_components.comexio.camera.Camera.__init__", autospec=True, return_value=None):
        sync()
        assert not added
        coordinator.doorstations.update({14: _doorstation()})
        sync()
        sync()
        coordinator.doorstations.update({14: _doorstation(), 15: _doorstation(15, 2)})
        sync()
        for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP):
            coordinator.doorstations.update({})
        assert not coordinator.doorstations.known
        sync()
        coordinator.doorstations.update({14: _doorstation()})
        sync()

    assert [camera.unique_id for camera in added] == [
        doorstation_camera_unique_id(SERVER, 14),
        doorstation_camera_unique_id(SERVER, 15),
    ]


def test_a_camera_waits_for_the_extension_name_and_the_wait_is_warned_about_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator = MagicMock(spec=ComexioCoordinator)
    coordinator.server_id = SERVER
    coordinator.data = {"io": []}
    coordinator.doorstations = DoorstationTracker()
    coordinator.doorstations.update({14: _doorstation(name=None)})
    added: list[ComexioDoorstationCamera] = []
    sync = _DoorstationCameraSync(coordinator, added.extend)

    with caplog.at_level(logging.WARNING, logger="custom_components.comexio.camera"):
        sync()
        sync()
    assert not added
    assert [r.getMessage() for r in caplog.records].count(
        f"[{SERVER}] Doorstation 14 has no extension name on the IO home page and no IO to take it from: "
        "its camera is added once a name is known"
    ) == 1

    coordinator.data = {"io": [{"ext_id": "14", "ext_name": "DOOR"}]}
    with (
        caplog.at_level(logging.INFO, logger="custom_components.comexio.camera"),
        patch("custom_components.comexio.camera.Camera.__init__", autospec=True, return_value=None),
    ):
        sync()

    assert [camera.unique_id for camera in added] == [doorstation_camera_unique_id(SERVER, 14)]
    assert f"[{SERVER}] Doorstation 14 has an extension name now, adding its camera" in caplog.messages


def test_only_the_named_doorstation_gets_a_camera_and_no_data_yet_is_no_failure() -> None:
    coordinator = MagicMock(spec=ComexioCoordinator)
    coordinator.server_id = SERVER
    coordinator.data = None
    coordinator.doorstations = DoorstationTracker()
    coordinator.doorstations.update({14: _doorstation(name="Tuer"), 15: _doorstation(15, 2, name=None)})
    added: list[ComexioDoorstationCamera] = []
    sync = _DoorstationCameraSync(coordinator, added.extend)

    with patch("custom_components.comexio.camera.Camera.__init__", autospec=True, return_value=None):
        sync()

    assert [camera.unique_id for camera in added] == [doorstation_camera_unique_id(SERVER, 14)]


@pytest.mark.parametrize("server_id", [SERVER, "IOSrv1"])
def test_the_orphan_cleanup_keeps_every_registered_camera_and_doorbell_of_the_server(server_id: str) -> None:
    cameras = [
        SimpleNamespace(domain="camera", unique_id=doorstation_camera_unique_id(server_id, ext_id))
        for ext_id in (14, 15)
    ]
    bells = [
        SimpleNamespace(domain="event", unique_id=doorstation_doorbell_unique_id(server_id, 14, identifier))
        for identifier in ("DI1", "DI2")
    ]
    others = [
        SimpleNamespace(domain="sensor", unique_id=f"comexio_{server_id}_doorstation14_other".lower()),
        SimpleNamespace(domain="camera", unique_id="comexio_other_doorstation14_camera"),
        SimpleNamespace(domain="event", unique_id="comexio_other_doorstation14_di1_doorbell"),
    ]

    with patch("custom_components.comexio.er.async_entries_for_config_entry", return_value=[*cameras, *bells, *others]):
        uids = _doorstation_entity_uids(MagicMock(), MagicMock(entry_id="entry"), server_id, import_ios=True)

    assert uids == {entity.unique_id for entity in (*cameras, *bells)}


def test_the_orphan_cleanup_lets_the_doorbells_go_once_the_io_import_is_off_but_keeps_the_cameras() -> None:
    """event.py creates no doorbell without the IO import: their entries would stay as dead entities for good."""
    camera = SimpleNamespace(domain="camera", unique_id=doorstation_camera_unique_id(SERVER, 14))
    bell = SimpleNamespace(domain="event", unique_id=doorstation_doorbell_unique_id(SERVER, 14, "DI1"))

    with patch("custom_components.comexio.er.async_entries_for_config_entry", return_value=[camera, bell]):
        uids = _doorstation_entity_uids(MagicMock(), MagicMock(entry_id="entry"), SERVER, import_ios=False)

    assert uids == {camera.unique_id}


def test_the_orphan_cleanup_lets_the_doorbell_of_an_ignored_io_type_go_but_keeps_the_other_entities() -> None:
    """event.py creates no doorbell for a bell button whose type is left out (#317): its entry must not stay."""
    camera = SimpleNamespace(domain="camera", unique_id=doorstation_camera_unique_id(SERVER, 14))
    bell = SimpleNamespace(domain="event", unique_id=doorstation_doorbell_unique_id(SERVER, 14, "DI1"))
    second_bell = SimpleNamespace(domain="event", unique_id=doorstation_doorbell_unique_id(SERVER, 14, "DI2"))

    with patch("custom_components.comexio.er.async_entries_for_config_entry", return_value=[camera, bell, second_bell]):
        left_out = _doorstation_entity_uids(
            MagicMock(), MagicMock(entry_id="entry"), SERVER, import_ios=True, ignored_types=frozenset({"DI"})
        )
        kept = _doorstation_entity_uids(
            MagicMock(), MagicMock(entry_id="entry"), SERVER, import_ios=True, ignored_types=frozenset({"QI"})
        )

    assert left_out == {camera.unique_id}
    assert kept == {camera.unique_id, bell.unique_id, second_bell.unique_id}


# --- api and poll -------------------------------------------------------------------------------------------------


def test_the_doorstation_fetch_returns_what_the_client_read(comexio_api: ComexioAPI) -> None:
    found = {14: _doorstation()}
    comexio_api._client = MagicMock(get_doorstations=AsyncMock(return_value=found))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstations()) == (found, None)


def test_the_doorstation_fetch_reports_a_changed_certificate_without_raising(comexio_api: ComexioAPI) -> None:
    err = ComexioCertificateMismatchError("changed", expected="a" * 64, actual="b" * 64)
    comexio_api._client = MagicMock(get_doorstations=AsyncMock(side_effect=err))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstations()) == (None, SYSTEM_INFO_CERTIFICATE_CHANGED)
    assert comexio_api.certificate_mismatch is err


def test_the_snapshot_fetch_returns_the_frame(comexio_api: ComexioAPI) -> None:
    comexio_api._client = MagicMock(get_doorstation_snapshot=AsyncMock(return_value=FRAME))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstation_snapshot(1)) == (FRAME, None)
    comexio_api._client.get_doorstation_snapshot.assert_awaited_once_with(1)


def test_reads_of_different_cameras_run_one_after_the_other(comexio_api: ComexioAPI) -> None:
    running = 0
    most = 0

    async def _read(_camera_id: int) -> bytes:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return FRAME

    comexio_api._client = MagicMock(get_doorstation_snapshot=AsyncMock(side_effect=_read))
    comexio_api._client_credentials = comexio_api._credentials()

    async def _together() -> list[tuple[bytes | None, str | None]]:
        return list(await asyncio.gather(*(comexio_api.get_doorstation_snapshot(i) for i in range(3))))

    assert asyncio.run(_together()) == [(FRAME, None)] * 3
    assert most == 1


def test_a_failed_read_does_not_keep_the_next_camera_waiting_for_good(comexio_api: ComexioAPI) -> None:
    async def _read(camera_id: int) -> bytes:
        if camera_id == 0:
            raise ComexioConnectionError("timed out")
        return FRAME

    comexio_api._client = MagicMock(get_doorstation_snapshot=AsyncMock(side_effect=_read))
    comexio_api._client_credentials = comexio_api._credentials()

    async def _together() -> list[tuple[bytes | None, str | None]]:
        return list(await asyncio.gather(*(comexio_api.get_doorstation_snapshot(i) for i in range(3))))

    results = asyncio.run(_together())

    assert results[0][0] is None
    assert results[1:] == [(FRAME, None)] * 2


def test_the_snapshot_fetch_reports_a_changed_certificate_without_raising(comexio_api: ComexioAPI) -> None:
    err = ComexioCertificateMismatchError("changed", expected="a" * 64, actual="b" * 64)
    comexio_api._client = MagicMock(get_doorstation_snapshot=AsyncMock(side_effect=err))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstation_snapshot(1)) == (None, SYSTEM_INFO_CERTIFICATE_CHANGED)
    assert comexio_api.certificate_mismatch is err


def _extension(location: str | None) -> ExtensionInfo:
    return ExtensionInfo(ext_id=14, type_id=16, name="DOOR", serial=None, location=location)


@pytest.mark.parametrize(
    ("location", "address"),
    [("192.0.2.10", "192.0.2.10"), ("local", None), (None, None), ("doorstation.lan", None), ("fe80::1", None)],
)
def test_the_address_of_a_doorstation_is_its_usable_ipv4_address_or_none(
    comexio_api: ComexioAPI, location: str | None, address: str | None
) -> None:
    comexio_api._client = MagicMock(get_extension=AsyncMock(return_value=_extension(location)))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstation_address(14)) == (address, None)
    comexio_api._client.get_extension.assert_awaited_once_with(14)


def test_a_failed_read_of_the_address_is_a_cause(comexio_api: ComexioAPI) -> None:
    comexio_api._client = MagicMock(get_extension=AsyncMock(side_effect=ComexioDataError("unknown extension")))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstation_address(14)) == (None, "unknown extension")


def test_a_connection_error_of_the_address_read_is_a_cause(comexio_api: ComexioAPI) -> None:
    comexio_api._client = MagicMock(get_extension=AsyncMock(side_effect=ComexioConnectionError("timed out")))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstation_address(14)) == (None, "timed out")


def test_no_address_is_asked_for_once_the_session_is_gone(
    comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At unload or while Home Assistant stops: no request, and no failure to report either."""
    get_extension = AsyncMock(return_value=_extension("192.0.2.10"))
    comexio_api._client = MagicMock(get_extension=get_extension)
    comexio_api._client_credentials = comexio_api._credentials()
    monkeypatch.setattr(comexio_api, "_closed", True)

    assert asyncio.run(comexio_api.get_doorstation_address(14)) == (None, None)
    get_extension.assert_not_called()


def test_a_session_closed_under_the_address_read_is_no_failure(
    comexio_api: ComexioAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    get_extension = AsyncMock(side_effect=RuntimeError("Session is closed"))
    comexio_api._client = MagicMock(get_extension=get_extension)
    comexio_api._client_credentials = comexio_api._credentials()
    # Open before the request, gone when the error is looked at.
    monkeypatch.setattr(comexio_api, "_session_gone_reason", MagicMock(side_effect=[None, "closed"]))

    assert asyncio.run(comexio_api.get_doorstation_address(14)) == (None, None)
    get_extension.assert_awaited_once()  # the request was made: this is not the skip of a session that was gone before


def test_another_runtime_error_of_the_address_read_is_a_bug_and_raised(comexio_api: ComexioAPI) -> None:
    comexio_api._client = MagicMock(get_extension=AsyncMock(side_effect=RuntimeError("something else")))
    comexio_api._client_credentials = comexio_api._credentials()

    read = comexio_api.get_doorstation_address(14)

    with pytest.raises(RuntimeError, match="something else"):
        asyncio.run(read)


def test_the_address_read_reports_a_changed_certificate_without_raising(comexio_api: ComexioAPI) -> None:
    err = ComexioCertificateMismatchError("changed", expected="a" * 64, actual="b" * 64)
    comexio_api._client = MagicMock(get_extension=AsyncMock(side_effect=err))
    comexio_api._client_credentials = comexio_api._credentials()

    assert asyncio.run(comexio_api.get_doorstation_address(14)) == (None, SYSTEM_INFO_CERTIFICATE_CHANGED)
    assert comexio_api.certificate_mismatch is err


def test_the_address_read_waits_for_the_snapshot_reads(comexio_api: ComexioAPI) -> None:
    """Comexio serves one request at a time: the form read does not run beside a stream read."""
    running = 0
    most = 0

    async def _slow(*_args: Any) -> Any:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return FRAME

    async def _form(_ext_id: int) -> ExtensionInfo:
        await _slow()
        return _extension("192.0.2.10")

    comexio_api._client = MagicMock(
        get_doorstation_snapshot=AsyncMock(side_effect=_slow), get_extension=AsyncMock(side_effect=_form)
    )
    comexio_api._client_credentials = comexio_api._credentials()

    async def _together() -> None:
        await asyncio.gather(comexio_api.get_doorstation_snapshot(1), comexio_api.get_doorstation_address(14))

    asyncio.run(_together())

    assert most == 1


@pytest.mark.parametrize("method", ["get_doorstations", "get_doorstation_snapshot"])
@pytest.mark.parametrize("error", [ComexioConnectionError("timed out"), ComexioDataError("timed out")])
def test_a_failed_read_is_a_cause_not_an_empty_result(comexio_api: ComexioAPI, method: str, error: Exception) -> None:
    client = MagicMock(**{method: AsyncMock(side_effect=error)})
    comexio_api._client = client
    comexio_api._client_credentials = comexio_api._credentials()
    call = getattr(comexio_api, method)

    result = asyncio.run(call() if method == "get_doorstations" else call(1))

    assert result == (None, "timed out")


def _poll_coordinator(fetch: AsyncMock) -> ComexioCoordinator:
    coordinator = ComexioCoordinator.__new__(ComexioCoordinator)
    coordinator.server_id = SERVER
    coordinator.doorstations = DoorstationTracker()
    coordinator._doorstations_warned = False
    coordinator.api = MagicMock(get_doorstations=fetch)
    return coordinator


def test_a_poll_hands_the_doorstations_to_the_tracker() -> None:
    coordinator = _poll_coordinator(AsyncMock(return_value=({14: _doorstation()}, None)))

    asyncio.run(coordinator._async_refresh_doorstations())

    assert 14 in coordinator.doorstations.known


def test_a_failed_poll_keeps_the_cameras_and_warns_once_until_it_works_again(caplog: pytest.LogCaptureFixture) -> None:
    fetch = AsyncMock(
        side_effect=[
            ({14: _doorstation()}, None),
            (None, "timeout"),
            (None, "timeout"),
            ({14: _doorstation()}, None),
        ]
    )
    coordinator = _poll_coordinator(fetch)

    with caplog.at_level(logging.INFO):
        for _ in range(4):
            asyncio.run(coordinator._async_refresh_doorstations())
            assert 14 in coordinator.doorstations.known

    messages = [(r.levelno, r.getMessage()) for r in caplog.records if "Doorstations" in r.getMessage()]
    assert [level for level, _ in messages] == [logging.WARNING, logging.INFO]
    assert "timeout" in messages[0][1]


def test_a_changed_certificate_keeps_the_cameras_without_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    coordinator = _poll_coordinator(AsyncMock(return_value=(None, SYSTEM_INFO_CERTIFICATE_CHANGED)))
    coordinator.doorstations.update({14: _doorstation()})

    with caplog.at_level(logging.WARNING):
        asyncio.run(coordinator._async_refresh_doorstations())

    assert 14 in coordinator.doorstations.known
    assert not caplog.records


def test_an_unexpected_error_does_not_break_the_poll(caplog: pytest.LogCaptureFixture) -> None:
    coordinator = _poll_coordinator(AsyncMock(side_effect=RuntimeError("boom")))
    coordinator.doorstations.update({14: _doorstation()})

    with caplog.at_level(logging.WARNING):
        asyncio.run(coordinator._async_refresh_doorstations())
        asyncio.run(coordinator._async_refresh_doorstations())

    assert coordinator._doorstations_warned is True
    assert 14 in coordinator.doorstations.known
    assert sum(1 for r in caplog.records if r.exc_info) == 2  # the traceback every time
    assert sum(1 for r in caplog.records if r.levelno == logging.WARNING and not r.exc_info) == 1  # the warning once


def test_empty_pages_drop_the_cameras_only_after_the_limit() -> None:
    coordinator = _poll_coordinator(AsyncMock(return_value=({}, None)))
    coordinator.doorstations.update({14: _doorstation()})

    for _ in range(DOORSTATION_EMPTY_POLLS_BEFORE_DROP - 1):
        asyncio.run(coordinator._async_refresh_doorstations())
        assert 14 in coordinator.doorstations.known

    asyncio.run(coordinator._async_refresh_doorstations())

    assert coordinator.doorstations.known == {}


def test_a_failed_read_neither_counts_as_an_empty_page_nor_interrupts_the_series() -> None:
    coordinator = _poll_coordinator(AsyncMock(side_effect=[({}, None), (None, "timeout"), ({}, None), ({}, None)]))
    coordinator.doorstations.update({14: _doorstation()})
    assert DOORSTATION_EMPTY_POLLS_BEFORE_DROP == 3

    for _ in range(3):
        asyncio.run(coordinator._async_refresh_doorstations())
    assert 14 in coordinator.doorstations.known  # two empty pages so far, the failed read counted for nothing

    asyncio.run(coordinator._async_refresh_doorstations())
    assert coordinator.doorstations.known == {}  # the third empty page, the failed read did not restart the count


def test_a_refused_login_ends_the_poll() -> None:
    coordinator = _poll_coordinator(AsyncMock(side_effect=ConfigEntryAuthFailed("refused")))

    refresh = coordinator._async_refresh_doorstations()

    with pytest.raises(ConfigEntryAuthFailed):
        asyncio.run(refresh)


def test_the_poll_reads_the_page_without_asking_the_caller_for_anything() -> None:
    fetch: Any = AsyncMock(return_value=({}, None))
    coordinator = _poll_coordinator(fetch)

    asyncio.run(coordinator._async_refresh_doorstations())

    fetch.assert_awaited_once_with()
