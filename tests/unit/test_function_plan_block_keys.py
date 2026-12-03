"""Backups stay correct after Comexio shifted its logic-block ids (function_plan_block_keys.py)."""

import asyncio
from collections.abc import Callable
import copy
from datetime import UTC, datetime
import logging
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

from aiocomexio import ComexioConnectionError
from aiocomexio.function_plan import plan_hash
from aiocomexio.reference_catalog import KIND_FUB_BASE, ReferenceCatalog, fub_base_key
import aiohttp
import pytest

from custom_components.comexio import (
    function_plan_backup as backup_module,
    function_plan_catalog as catalog_module,
    select as select_module,
)
from custom_components.comexio.const import DOMAIN
from custom_components.comexio.function_plan_backup import SNAPSHOT_COMEXIO_VERSION, FunctionPlanBackupManager
from custom_components.comexio.function_plan_block_keys import (
    BLOCK_IDS_UNCHECKED,
    CHECK_PLAUSIBLE,
    CHECK_UNRESOLVED,
    CHECK_UNVERIFIED,
    OMITTED_BLOCKS,
    REASON_AMBIGUOUS,
    REASON_MISSING,
    REASON_NO_KEY,
    SNAPSHOT_KEYS,
    SNAPSHOT_KEYS_SOURCE,
    SOURCE_BACKFILLED,
    SOURCE_BACKFILLED_PLAUSIBLE,
    SOURCE_BACKFILLED_UNVERIFIED,
    SOURCE_CAPTURED,
    UNCHECKED_NO_CATALOG,
    UNCHECKED_NO_KEYS,
    UNRESOLVED_BLOCKS,
    UNRESOLVED_REF_PREFIX,
    UNVERIFIED_BLOCK_PROBLEMS,
    backfill_block_keys,
    block_check,
    block_ids_changed,
    capture_block_keys,
    catalog_entry_key,
    implausible_block_wiring,
    omitted_block_lines,
    resolve_block_ids,
    snapshot_identity,
)
from custom_components.comexio.function_plan_block_settings import SNAPSHOT_BLOCK_SETTINGS
from custom_components.comexio.function_plan_catalog import FunctionPlanCatalogManager
from custom_components.comexio.function_plan_module_configs import SNAPSHOT_MODULE_CONFIGS
from custom_components.comexio.function_plan_module_restore import ModuleConfigRestore
from custom_components.comexio.services import backup as backup_service
from tests.common import load_json_fixture

SERVER_ID = "cx1"
OR_KEY = "or/dd/d"
NOT_KEY = "not/d/d"
ADD_KEY = "add/aa/a"


def _block(name: str, key: str | None, in_types: list[int], out_types: list[int], autogrow: int = 0) -> dict:
    block = {
        "name": name,
        "n_in": len(in_types),
        "n_out": len(out_types),
        "autogrow": autogrow,
        "in_types": in_types,
        "out_types": out_types,
    }
    if key:
        block["key"] = key
    return block


OR = _block("or", OR_KEY, [0, 0], [0], autogrow=16)
NOT = _block("not", NOT_KEY, [0], [0])
ADD = _block("add", ADD_KEY, [1, 1], [1])
# The catalog the fixture plan was captured with: element 4 is an Oder (id 5), element 7 a Nicht (id 23).
FUB_BASE = {"5": OR, "23": NOT, "40": ADD}
# The same blocks after an app install shifted them; id 5 now names the analog adder.
SHIFTED = {"6": OR, "24": NOT, "5": ADD}
CHANGED_AT = "2026-09-01T00:00:00+00:00"


@pytest.fixture
def snapshot() -> dict[str, Any]:
    fixture = load_json_fixture("function_plan.json")
    plan = {"elements": fixture["elements"], "connections": fixture["connections"]}
    return {
        **plan,
        "hash": plan_hash(plan),
        "captured_at": "2026-09-10T08:00:00+00:00",
        "plan_name": "Lights",
        SNAPSHOT_KEYS: capture_block_keys(plan["elements"], FUB_BASE),
        SNAPSHOT_KEYS_SOURCE: SOURCE_CAPTURED,
    }


def _ref_id(snap: dict[str, Any], elem_id: str) -> Any:
    return snap["elements"][elem_id]["reference"]["ref_id"]


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def test_derived_key_matches_the_library_key() -> None:
    """Catalog entries cached before keys existed must derive the key the library computes."""
    raw = load_json_fixture("reference_catalog_raw.json")["FubModules"]["5"]["6"]  # 3-input Oder, Pos unordered

    assert catalog_entry_key({"name": "or", "in_types": [0, 0, 0], "out_types": [0]}) == fub_base_key(raw)


def test_stored_key_wins_over_the_derived_one() -> None:
    assert catalog_entry_key({**NOT, "key": "not/a/a"}) == "not/a/a"


def test_capture_freezes_the_keys_of_the_blocks_the_plan_uses(snapshot: dict[str, Any]) -> None:
    assert snapshot[SNAPSHOT_KEYS] == {"23": NOT_KEY, "5": OR_KEY}


@pytest.mark.parametrize(
    ("new_base", "changed"),
    [
        ({"5": {**OR, "display_name": "Oder-Baustein"}, "23": NOT, "40": ADD}, False),  # text only
        ({"5": {**OR, "key": None}, "23": NOT, "40": ADD}, False),  # cached before keys existed
        (SHIFTED, True),
        ({"5": OR, "23": NOT}, True),  # a block disappeared
    ],
)
def test_block_ids_changed_only_when_an_id_names_another_block(new_base: dict, changed: bool) -> None:
    assert block_ids_changed(FUB_BASE, new_base) is changed


# ---------------------------------------------------------------------------
# Use: translation to today's ids
# ---------------------------------------------------------------------------


def test_shifted_block_ids_are_translated(snapshot: dict[str, Any]) -> None:
    stored = copy.deepcopy(snapshot)

    resolved = resolve_block_ids(snapshot, SHIFTED)

    assert (_ref_id(resolved, "4"), _ref_id(resolved, "7")) == (6, 24)
    assert resolved[UNRESOLVED_BLOCKS] == []
    # A restore verifies against the translated plan, not the stored ids.
    assert resolved["hash"] == plan_hash(resolved)
    assert resolved["hash"] != stored["hash"]
    assert snapshot == stored  # the stored backup is never rewritten


def test_unchanged_block_ids_return_the_snapshot_itself(snapshot: dict[str, Any]) -> None:
    assert resolve_block_ids(snapshot, FUB_BASE) is snapshot


def test_swapped_block_ids_are_translated_at_once(snapshot: dict[str, Any]) -> None:
    resolved = resolve_block_ids(snapshot, {"23": OR, "5": NOT})

    assert (_ref_id(resolved, "4"), _ref_id(resolved, "7")) == (23, 5)


@pytest.mark.parametrize(
    ("fub_base", "reason"),
    [({"6": OR, "40": ADD}, REASON_MISSING), ({"6": OR, "24": NOT, "25": NOT}, REASON_AMBIGUOUS)],
)
def test_a_block_without_a_unique_live_counterpart_is_marked(
    snapshot: dict[str, Any], fub_base: dict, reason: str
) -> None:
    resolved = resolve_block_ids(snapshot, fub_base)

    assert resolved[UNRESOLVED_BLOCKS] == [{"element": "7", "ref_id": 23, "key": NOT_KEY, "reason": reason}]
    element = resolved["elements"]["7"]
    assert element["reference"]["ref_id"] == f"{UNRESOLVED_REF_PREFIX}23"
    assert element["name"].startswith("⚠ ")
    assert _ref_id(resolved, "4") == 6


def test_an_ambiguous_key_keeps_the_stored_id_while_it_still_fits(snapshot: dict[str, Any]) -> None:
    assert resolve_block_ids(snapshot, {**FUB_BASE, "24": NOT}) is snapshot


def test_a_block_unknown_at_capture_keeps_its_stored_id_and_is_listed(snapshot: dict[str, Any]) -> None:
    snapshot[SNAPSHOT_KEYS] = {"5": OR_KEY}

    resolved = resolve_block_ids(snapshot, SHIFTED)

    assert resolved[UNRESOLVED_BLOCKS] == [{"element": "7", "ref_id": 23, "key": None, "reason": REASON_NO_KEY}]
    # Kept unmarked: with the opt-in, a restore writes it exactly as stored.
    assert resolved["elements"]["7"] == snapshot["elements"]["7"]
    assert _ref_id(resolved, "4") == 6


@pytest.mark.parametrize(
    ("keys", "fub_base", "unchecked"),
    [(None, SHIFTED, UNCHECKED_NO_KEYS), ({"5": OR_KEY, "23": NOT_KEY}, {}, UNCHECKED_NO_CATALOG)],
)
def test_without_keys_or_catalog_the_stored_ids_are_kept_but_flagged(
    snapshot: dict[str, Any], keys: Any, fub_base: dict, unchecked: str
) -> None:
    if keys is None:
        del snapshot[SNAPSHOT_KEYS]

    resolved = resolve_block_ids(snapshot, fub_base)

    assert resolved[BLOCK_IDS_UNCHECKED] == unchecked
    assert resolved["elements"] is snapshot["elements"]


def test_a_plan_without_blocks_needs_no_check(snapshot: dict[str, Any]) -> None:
    snapshot["elements"] = {k: v for k, v in snapshot["elements"].items() if v["reference"]["type"] != 5}
    del snapshot[SNAPSHOT_KEYS]

    assert resolve_block_ids(snapshot, {}) is snapshot


# ---------------------------------------------------------------------------
# Wiring plausibility and backfill
# ---------------------------------------------------------------------------


def _wire(source: tuple[int, int], sink: tuple[int, int]) -> dict[str, Any]:
    return {
        "input": {"FubElementId": source[0], "IOPos": source[1], "Inverted": False},
        "output": [{"FubElementId": sink[0], "IOPos": sink[1], "Inverted": False}],
    }


def test_the_captured_wiring_fits_its_own_catalog(snapshot: dict[str, Any]) -> None:
    assert implausible_block_wiring(snapshot["elements"], snapshot["connections"], FUB_BASE) == []


@pytest.mark.parametrize(
    ("fub_base", "problem"),
    [
        (FUB_BASE, "element 7: no wire to check the block against"),
        ({"5": OR}, "element 7: block id 23 unknown today"),
    ],
)
def test_a_block_the_wiring_cannot_vouch_for_is_reported(
    snapshot: dict[str, Any], fub_base: dict, problem: str
) -> None:
    """Regression: an unwired block passed as plausible although nothing about it was checked."""
    del snapshot["connections"]["13"]  # the Nicht's only wire

    assert problem in implausible_block_wiring(snapshot["elements"], snapshot["connections"], fub_base)


def test_inputs_up_to_the_autogrow_limit_fit(snapshot: dict[str, Any]) -> None:
    snapshot["connections"]["90"] = _wire((2, 0), (4, 5))  # Oder grown to 6 inputs

    assert implausible_block_wiring(snapshot["elements"], snapshot["connections"], FUB_BASE) == []


@pytest.mark.parametrize(
    ("wire", "fub_base", "problem"),
    [
        (_wire((2, 0), (7, 1)), FUB_BASE, "input 1 beyond the not block's inputs"),
        (_wire((4, 1), (5, 0)), FUB_BASE, "output 1 beyond the or block's outputs"),
        (_wire((4, 0), (7, 0)), {**FUB_BASE, "23": ADD}, "input 0 wired to an output of another data type"),
    ],
)
def test_wiring_that_does_not_fit_todays_blocks_is_reported(
    snapshot: dict[str, Any], wire: dict, fub_base: dict, problem: str
) -> None:
    snapshot["connections"]["90"] = wire

    problems = implausible_block_wiring(snapshot["elements"], snapshot["connections"], fub_base)

    assert [p for p in problems if problem in p]


@pytest.mark.parametrize(
    ("captured_at", "fub_base", "source"),
    [
        ("2026-09-10T08:00:00+00:00", FUB_BASE, SOURCE_BACKFILLED),  # after the last id change
        ("2026-08-01T08:00:00+00:00", FUB_BASE, SOURCE_BACKFILLED_PLAUSIBLE),
        # Before the change, and today's id 5 is a one-input Nicht: the Oder's second input doesn't fit.
        ("2026-08-01T08:00:00+00:00", {"5": NOT, "23": OR}, SOURCE_BACKFILLED_UNVERIFIED),
    ],
)
def test_backfill_trusts_todays_catalog_only_as_far_as_it_can(
    snapshot: dict[str, Any], captured_at: str, fub_base: dict, source: str
) -> None:
    del snapshot[SNAPSHOT_KEYS], snapshot[SNAPSHOT_KEYS_SOURCE]
    snapshot["captured_at"] = captured_at

    assert backfill_block_keys(snapshot, fub_base, CHANGED_AT) == source
    assert snapshot[SNAPSHOT_KEYS_SOURCE] == source
    assert snapshot[SNAPSHOT_KEYS] == capture_block_keys(snapshot["elements"], fub_base)


def test_backfill_leaves_captured_keys_alone(snapshot: dict[str, Any]) -> None:
    stored = copy.deepcopy(snapshot)

    assert backfill_block_keys(snapshot, SHIFTED, CHANGED_AT) is None
    assert snapshot == stored


# ---------------------------------------------------------------------------
# Catalog: when did the block ids last change?
# ---------------------------------------------------------------------------


class FakeStore:
    """In-memory stand-in for homeassistant.helpers.storage.Store, keyed by storage key."""

    saved: dict[str, Any] = {}

    def __init__(self, _hass: Any, _version: int, key: str) -> None:
        self.key = key

    async def async_load(self) -> Any:
        return FakeStore.saved.get(self.key)

    async def async_save(self, data: Any) -> None:
        FakeStore.saved[self.key] = data


def _raw_config(ids: dict[str, str], or_text: str = "Oder") -> dict[str, Any]:
    """Admin config with an Oder and a Nicht block under the given ids ({"or": id, "not": id})."""
    ports = {"or": ([0, 0], [0]), "not": ([0], [0])}
    modules = {
        block_id: {
            "Id": int(block_id),
            "Name": name,
            "input": [{"Pos": pos, "Type": t} for pos, t in enumerate(ports[name][0])],
            "output": [{"Pos": pos, "Type": t} for pos, t in enumerate(ports[name][1])],
        }
        for name, block_id in ids.items()
    }
    return {
        "FubTypes": {"5": "fubBase"},
        "FubModules": {"5": modules},
        "FubBaseI18N": {"or": {"name": or_text}, "not": {"name": "Nicht"}},
    }


def _at(day: int) -> datetime:
    return datetime(2026, 9, day, tzinfo=UTC)


async def _update(manager: FunctionPlanCatalogManager, raw: dict[str, Any], day: int) -> tuple[str | None, str]:
    with patch.object(catalog_module.dt_util, "utcnow", return_value=_at(day)):
        await manager.async_update_from_raw_config(raw, "11.1.4")
    _fub_base, changed_at = await manager.async_get_fub_base()
    return changed_at, (await manager.async_get_catalog())["fetched_at"]


def _legacy_catalog() -> dict[str, Any]:
    """A catalog cached before keys and the block-id stamp existed."""
    return {
        "fetched_at": _at(1).isoformat(),
        "comexio_version": "11.1.4",
        "fub_types": {"5": "fubBase"},
        "fub_base": {"5": {**OR, "key": None}, "23": {**NOT, "key": None}},
    }


def _synthetic_reference() -> dict[str, ReferenceCatalog]:
    """The firmware blocks of _raw_config, as aiocomexio's reference would list them, and one no catalog here has."""
    return {KIND_FUB_BASE: ReferenceCatalog(KIND_FUB_BASE, "11.1.4", {"or/dd/d": 5, "not/d/d": 23, "xor/dd/d": 24})}


def _executor_hass() -> MagicMock:
    return MagicMock(async_add_executor_job=AsyncMock(side_effect=lambda job, *args: job(*args)))


@pytest.fixture
def catalog_manager(monkeypatch: pytest.MonkeyPatch) -> FunctionPlanCatalogManager:
    FakeStore.saved = {}
    monkeypatch.setattr(catalog_module, "Store", FakeStore)
    monkeypatch.setattr(catalog_module, "load_reference_catalogs", _synthetic_reference)
    return FunctionPlanCatalogManager(_executor_hass(), SERVER_ID)


def test_catalog_stamps_only_block_id_changes(catalog_manager: FunctionPlanCatalogManager) -> None:
    ids = {"or": "5", "not": "23"}

    async def run() -> list[tuple[str | None, str]]:
        return [
            await _update(catalog_manager, _raw_config(ids), 1),
            await _update(catalog_manager, _raw_config(ids, or_text="ODER"), 2),  # UI text only
            await _update(catalog_manager, _raw_config({"or": "6", "not": "24"}), 3),  # app install
        ]

    first, text_change, shift = asyncio.run(run())

    assert first == (_at(1).isoformat(), _at(1).isoformat())
    assert text_change == (_at(1).isoformat(), _at(2).isoformat())
    assert shift == (_at(3).isoformat(), _at(3).isoformat())


def test_catalog_cached_before_the_stamp_falls_back_to_its_fetched_at(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    FakeStore.saved[f"{DOMAIN}_logikplan_catalog_{SERVER_ID}"] = _legacy_catalog()

    changed_at, fetched_at = asyncio.run(_update(catalog_manager, _raw_config({"or": "5", "not": "23"}), 5))

    # Re-saved for the new key field, but no id moved: still the old (conservative) moment.
    assert (changed_at, fetched_at) == (_at(1).isoformat(), _at(5).isoformat())


def test_catalog_cached_before_the_stamp_sees_a_real_shift(catalog_manager: FunctionPlanCatalogManager) -> None:
    FakeStore.saved[f"{DOMAIN}_logikplan_catalog_{SERVER_ID}"] = _legacy_catalog()

    changed_at, _fetched_at = asyncio.run(_update(catalog_manager, _raw_config({"or": "6", "not": "24"}), 5))

    assert changed_at == _at(5).isoformat()


def test_catalog_stores_the_library_key(catalog_manager: FunctionPlanCatalogManager) -> None:
    raw = _raw_config({"or": "5", "not": "23"})

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, raw, 1)
        return (await catalog_manager.async_get_fub_base())[0]

    fub_base = asyncio.run(run())

    assert {ref_id: entry["key"] for ref_id, entry in fub_base.items()} == {
        ref_id: fub_base_key(entry) for ref_id, entry in raw["FubModules"]["5"].items()
    }


def test_a_catalog_not_verified_in_the_last_poll_is_not_offered(catalog_manager: FunctionPlanCatalogManager) -> None:
    """A kept catalog may name shifted ids: backups must neither freeze nor translate with it."""

    async def state() -> tuple[tuple[dict[str, Any], str | None], dict[str, Any]]:
        return await catalog_manager.async_get_fub_base(), catalog_manager.fub_base_sync()

    async def run() -> list[tuple[tuple[dict[str, Any], str | None], dict[str, Any]]]:
        states = [await state()]  # loaded from disk, not compared yet
        await _update(catalog_manager, _raw_config({"or": "5", "not": "23"}), 1)
        states.append(await state())
        await _update(catalog_manager, _raw_config({"or": "5"}), 2)  # shrink-guarded: catalog kept
        states.append(await state())
        await _update(catalog_manager, {}, 3)  # admin page without the Fub* vars
        states.append(await state())
        return states

    before, verified, shrunk, missing = asyncio.run(run())

    assert before == (({}, None), {})
    assert shrunk == (({}, None), {})
    assert missing == (({}, None), {})
    # One stable object: the selector's memo keeps hitting.
    assert before[1] is shrunk[1]
    assert shrunk[1] is missing[1]
    assert set(verified[0][0]) == {"5", "23"}
    assert set(verified[1]) == {"5", "23"}


APP_A = "appa_fub1"  # the names differ, so do the keys: fub_base_key is the name plus the port types
APP_B = "appb_fub2"
APP_C = "appc_fub3"
CATALOG_KEY = f"{DOMAIN}_logikplan_catalog_{SERVER_ID}"
CATALOG_LOGGER = "custom_components.comexio.function_plan_catalog"


def _raw_config_with_apps(
    apps: dict[str, str], types: dict[str, str] | None = None, variants: dict[str, str] | None = None
) -> dict[str, Any]:
    """_raw_config plus user-built in-app blocks ({block id: name}), which Comexio lists as category inapp,
    and extra one-input variants ({block id: "or"}) of the Oder block, which can grow.
    """
    raw = _raw_config({"or": "5", "not": "23"})
    raw["FubModules"]["5"]["5"]["Autogrow"] = 16
    for block_id, name in (variants or {}).items():
        raw["FubModules"]["5"][block_id] = {
            "Id": int(block_id),
            "Name": name,
            "Autogrow": 16,
            "input": [{"Pos": 0, "Type": 0}],
            "output": [{"Pos": 0, "Type": 0}],
        }
    for block_id, name in apps.items():
        raw["FubModules"]["5"][block_id] = {
            "Id": int(block_id),
            "Name": name,
            "categories": ["inapp"],
            "input": [{"Pos": 0, "Type": 0}],
            "output": [{"Pos": 0, "Type": 0}],
        }
        raw["FubBaseI18N"][name] = {"name": name}
    raw["FubTypes"] = {"5": "fubBase", **(types or {})}
    return raw


def _without_not(raw: dict[str, Any]) -> dict[str, Any]:
    del raw["FubModules"]["5"]["23"]  # the Nicht block is firmware: that is no deleted app block
    return raw


def _stored_ids() -> set[str]:
    return set(FakeStore.saved[CATALOG_KEY]["fub_base"])


def test_deleting_an_in_app_block_keeps_the_catalog_verified(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    """A user deletes a block he built: the shorter list is real, not a partial scrape."""
    caplog.set_level(logging.DEBUG, logger=CATALOG_LOGGER)

    async def run() -> tuple[tuple[str | None, str], dict[str, Any], tuple[str | None, str]]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        shrunk = await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 2)
        verified = catalog_manager.fub_base_sync()
        # The same list again: nothing to write, still verified.
        again = await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 3)
        return shrunk, verified, again

    shrunk, verified, again = asyncio.run(run())

    assert set(verified) == {"5", "23", "140"}
    assert _stored_ids() == {"5", "23", "140"}  # the shorter catalog is the baseline now
    assert shrunk == (_at(2).isoformat(), _at(2).isoformat())  # B's id is gone: stamped like any id change
    assert again == shrunk
    assert [record.levelno for record in caplog.records if "in-app" in record.message] == [logging.INFO]
    assert APP_B in caplog.text
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_an_in_app_block_is_told_by_its_key_when_the_ids_shift(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=CATALOG_LOGGER)

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_B}), 2)  # A deleted, B moved up
        return catalog_manager.fub_base_sync()

    fub_base = asyncio.run(run())

    assert {ref_id: entry["name"] for ref_id, entry in fub_base.items()} == {"5": "or", "23": "not", "140": APP_B}
    accepted = [record.getMessage() for record in caplog.records if "gone from Comexio" in record.message]
    assert len(accepted) == 1
    assert accepted[0].endswith(f"but unreadable: {APP_A}/d/d)")  # by id it would be B, whose id 141 is gone


def test_a_shorter_list_with_a_new_in_app_block_is_a_deletion_too(catalog_manager: FunctionPlanCatalogManager) -> None:
    """A and B deleted, C built: four in-app blocks become one, the list is shorter."""

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_C}), 2)
        return catalog_manager.fub_base_sync()

    assert {entry["name"] for entry in asyncio.run(run()).values()} == {"or", "not", APP_C}


def test_a_lost_firmware_block_is_still_guarded_with_an_in_app_one(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=CATALOG_LOGGER)
    raw = _without_not(_raw_config_with_apps({"140": APP_A}))

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, raw, 2)
        return catalog_manager.fub_base_sync(), (await catalog_manager.async_get_catalog())

    verified, kept = asyncio.run(run())

    assert verified == {}
    assert set(kept["fub_base"]) == {"5", "23", "140", "141"}
    assert _stored_ids() == {"5", "23", "140", "141"}
    assert kept["fetched_at"] == _at(1).isoformat()  # nothing was written for the rejected list
    assert [record.levelno for record in caplog.records if "keeping previous catalog" in record.message] == [
        logging.WARNING
    ]
    assert not [record for record in caplog.records if "gone from Comexio" in record.message]


def test_a_lost_block_type_stays_guarded_with_an_in_app_block_gone(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}, {"6": "fubExtra"}), 1)
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 2)
        return catalog_manager.fub_base_sync(), (await catalog_manager.async_get_catalog())

    verified, kept = asyncio.run(run())

    assert verified == {}
    assert set(kept["fub_types"]) == {"5", "6"}
    assert kept["fetched_at"] == _at(1).isoformat()


def test_the_guard_comes_back_after_an_accepted_deletion(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    """Guarded, accepted, guarded: the baseline of the third list is the shorter one, and it warns again."""
    caplog.set_level(logging.DEBUG, logger=CATALOG_LOGGER)

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, _without_not(_raw_config_with_apps({"140": APP_A, "141": APP_B})), 2)  # guarded
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 3)  # accepted
        await _update(catalog_manager, _without_not(_raw_config_with_apps({"140": APP_A})), 4)  # guarded again
        return catalog_manager.fub_base_sync(), (await catalog_manager.async_get_catalog())

    verified, kept = asyncio.run(run())

    assert verified == {}
    assert set(kept["fub_base"]) == {"5", "23", "140"}  # the accepted list, not the first one
    assert [record.levelno for record in caplog.records if "keeping previous catalog" in record.message] == [
        logging.WARNING,
        logging.WARNING,
    ]


def test_a_new_firmware_version_still_lets_a_shrink_through(catalog_manager: FunctionPlanCatalogManager) -> None:
    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await catalog_manager.async_update_from_raw_config(
            _without_not(_raw_config_with_apps({"140": APP_A})), "11.1.5"
        )
        return catalog_manager.fub_base_sync()

    assert set(asyncio.run(run())) == {"5", "140"}


def test_an_in_app_block_still_listed_but_without_its_text_is_no_deletion(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    """The extraction skips a block without FubBaseI18N text: a partial read, not a deleted block."""
    raw = _raw_config_with_apps({"140": APP_A, "141": APP_B})
    del raw["FubBaseI18N"][APP_B]

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, raw, 2)
        return catalog_manager.fub_base_sync(), (await catalog_manager.async_get_catalog())

    verified, kept = asyncio.run(run())

    assert verified == {}
    assert set(kept["fub_base"]) == {"5", "23", "140", "141"}


def test_the_guard_warning_names_what_is_missing(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    raw = _raw_config_with_apps({"140": APP_A, "141": APP_B})
    del raw["FubBaseI18N"][APP_B]  # listed, but without its text: skipped by the extraction
    del raw["FubModules"]["5"]["23"]  # a firmware block gone

    async def run() -> None:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, raw, 2)

    asyncio.run(run())

    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "(missing: 1 firmware, 1 in-app, 0 variant, of these 1 still listed but unreadable: " in warnings[0]
    assert f"{APP_B}/d/d" in warnings[0]
    assert "not/d/d" in warnings[0]


def test_an_in_app_block_listed_without_its_name_is_no_deletion(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    """The entry is still there under its id, only without a Name: a partial read, not a deleted block."""
    raw = _raw_config_with_apps({"140": APP_A, "141": APP_B})
    del raw["FubModules"]["5"]["141"]["Name"]

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, raw, 2)
        return catalog_manager.fub_base_sync(), (await catalog_manager.async_get_catalog())

    verified, kept = asyncio.run(run())

    assert verified == {}
    assert set(kept["fub_base"]) == {"5", "23", "140", "141"}
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert f"of these 1 still listed but unreadable: {APP_B}/d/d" in warnings[0]


def test_a_nameless_entry_the_cache_never_held_does_not_hold_a_deletion_back(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    raw = _raw_config_with_apps({"140": APP_A})
    raw["FubModules"]["5"]["999"] = {"Id": 999}

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, raw, 2)
        return catalog_manager.fub_base_sync()

    assert set(asyncio.run(run())) == {"5", "23", "140"}


def test_a_skipped_key_keeps_a_dropped_in_app_block_guarded() -> None:
    dropped = [{"name": APP_B, "key": "k", "categories": ["inapp"]}]

    assert catalog_module._only_on_demand(dropped, set(), {}, frozenset()) is True
    assert catalog_module._only_on_demand(dropped, {"k"}, {}, frozenset()) is False


def test_an_in_app_twin_that_survives_does_not_hold_the_deletion_back(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    """Two blocks of one name and layout, one deleted: the survivor, with its text, is no skipped block."""

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_A}), 1)
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 2)
        return catalog_manager.fub_base_sync()

    assert set(asyncio.run(run())) == {"5", "23", "140"}


def test_generated_variants_that_vanish_keep_the_catalog_verified(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    """Comexio lists an extra one-input Oder variant for a while and drops it again."""
    caplog.set_level(logging.DEBUG, logger=CATALOG_LOGGER)

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({}, variants={"140": "or"}), 1)
        await _update(catalog_manager, _raw_config_with_apps({}), 2)
        return catalog_manager.fub_base_sync()

    assert set(asyncio.run(run())) == {"5", "23"}
    accepted = [record for record in caplog.records if "gone from Comexio" in record.message]
    assert [record.levelno for record in accepted] == [logging.INFO]
    assert "(fubBase 3 -> 2; 0 firmware, 0 in-app, 1 variant, of these 0 " in accepted[0].getMessage()
    assert accepted[0].getMessage().endswith("but unreadable: or/d/d)")
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_a_variant_goes_but_a_whole_family_going_is_still_guarded(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    """The Oder entries vanish altogether (the variant's family is not listed any more): no deletion."""
    raw = _raw_config_with_apps({})
    del raw["FubModules"]["5"]["5"]

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({}, variants={"140": "or"}), 1)
        await _update(catalog_manager, raw, 2)
        return catalog_manager.fub_base_sync()

    assert asyncio.run(run()) == {}


def test_a_block_that_cannot_grow_is_no_variant(catalog_manager: FunctionPlanCatalogManager) -> None:
    """Nicht has no autogrow: a lost second Nicht entry is a lost firmware block."""
    raw = _raw_config_with_apps({})
    raw["FubModules"]["5"]["24"] = {
        "Id": 24,
        "Name": "not",
        "input": [{"Pos": 0, "Type": 1}],
        "output": [{"Pos": 0, "Type": 1}],
    }

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, raw, 1)
        await _update(catalog_manager, _raw_config_with_apps({}), 2)
        return catalog_manager.fub_base_sync()

    assert asyncio.run(run()) == {}


def test_a_variant_gone_together_with_a_firmware_block_is_still_guarded(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({}, variants={"140": "or"}), 1)
        await _update(catalog_manager, _without_not(_raw_config_with_apps({})), 2)
        return catalog_manager.fub_base_sync()

    assert asyncio.run(run()) == {}
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "(missing: 1 firmware, 0 in-app, 1 variant, " in warnings[0]
    assert warnings[0].endswith("but unreadable: not/d/d, or/d/d)")  # the blocking key first


def _swapped_not_for_an_app() -> dict[str, Any]:
    """The Nicht block gone and an in-app block more: as many blocks as _raw_config_with_apps({"140": APP_A})."""
    return _without_not(_raw_config_with_apps({"140": APP_A, "141": APP_B}))


@pytest.mark.parametrize(
    ("apps", "counts"),
    [
        pytest.param({"140": APP_A, "141": APP_B}, "3 blocks, cached 3", id="as long as before"),
        pytest.param({"140": APP_A, "141": APP_B, "142": APP_C}, "4 blocks, cached 3", id="longer than before"),
    ],
)
def test_a_listed_block_swapped_for_others_is_guarded(
    catalog_manager: FunctionPlanCatalogManager,
    caplog: pytest.LogCaptureFixture,
    apps: dict[str, str],
    counts: str,
) -> None:
    caplog.set_level(logging.DEBUG, logger=CATALOG_LOGGER)

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 1)
        await _update(catalog_manager, _without_not(_raw_config_with_apps(apps)), 2)
        return catalog_manager.fub_base_sync()

    assert asyncio.run(run()) == {}
    assert _stored_ids() == {"5", "23", "140"}
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert f"new fubBase ({counts}) lacks blocks" in warnings[0]
    assert "backups get no block keys" in warnings[0]
    assert warnings[0].endswith(
        "(missing: 1 firmware, 0 in-app, 0 variant, of these 0 still listed but unreadable: not/d/d)"
    )


def test_one_listed_block_among_unlisted_losses_is_enough(catalog_manager: FunctionPlanCatalogManager) -> None:
    """A is deleted and B and C are built, so the list grows; Nicht going with it still blocks."""

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 1)
        await _update(catalog_manager, _without_not(_raw_config_with_apps({"141": APP_B, "142": APP_C})), 2)
        return catalog_manager.fub_base_sync()

    assert asyncio.run(run()) == {}
    assert _stored_ids() == {"5", "23", "140"}


def test_a_listed_one_input_block_is_not_taken_for_a_variant(
    catalog_manager: FunctionPlanCatalogManager, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Shaped like a variant, but the reference lists it: losing it blocks a shorter list, named first."""
    caplog.set_level(logging.DEBUG, logger=CATALOG_LOGGER)
    listed = {KIND_FUB_BASE: ReferenceCatalog(KIND_FUB_BASE, "11.1.4", {"or/d/d": 140})}
    monkeypatch.setattr(catalog_module, "load_reference_catalogs", lambda: listed)

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"141": APP_A}, variants={"140": "or"}), 1)
        await _update(catalog_manager, _raw_config_with_apps({}), 2)
        return catalog_manager.fub_base_sync()

    assert asyncio.run(run()) == {}
    assert not [record for record in caplog.records if "gone from Comexio" in record.message]
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "(missing: 1 firmware, 1 in-app, 0 variant, " in warnings[0]
    assert warnings[0].endswith(f"but unreadable: or/d/d, {APP_A}/d/d)")


def test_a_swap_of_unlisted_blocks_passes_without_a_word(
    catalog_manager: FunctionPlanCatalogManager, caplog: pytest.LogCaptureFixture
) -> None:
    """One in-app block deleted, another built: as long as before, and the reference lists neither."""
    caplog.set_level(logging.INFO, logger=CATALOG_LOGGER)

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 1)
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_B}), 2)
        return catalog_manager.fub_base_sync()

    assert {entry["name"] for entry in asyncio.run(run()).values()} == {"or", "not", APP_B}
    assert not [record for record in caplog.records if record.name == CATALOG_LOGGER]


def test_a_new_firmware_version_lets_a_swap_of_a_listed_block_through(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 1)
        await catalog_manager.async_update_from_raw_config(_swapped_not_for_an_app(), "11.1.5")
        return catalog_manager.fub_base_sync()

    assert set(asyncio.run(run())) == {"5", "140", "141"}


def test_without_a_usable_reference_the_count_alone_guards(
    catalog_manager: FunctionPlanCatalogManager, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    loader = MagicMock(return_value={})
    monkeypatch.setattr(catalog_module, "load_reference_catalogs", loader)

    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A}), 1)
        await _update(catalog_manager, _swapped_not_for_an_app(), 2)
        return catalog_manager.fub_base_sync()

    assert set(asyncio.run(run())) == {"5", "140", "141"}
    loader.assert_called_once_with()
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "no usable reference list of firmware blocks" in warnings[0]


def test_the_packaged_reference_knows_the_cached_keys_and_is_loaded_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """With aiocomexio's own file: its keys and the cached catalog's are the same kind of key."""
    FakeStore.saved = {}
    monkeypatch.setattr(catalog_module, "Store", FakeStore)
    hass = _executor_hass()
    manager = FunctionPlanCatalogManager(hass, SERVER_ID)

    async def run() -> dict[str, Any]:
        await _update(manager, _raw_config_with_apps({"140": APP_A}), 1)
        await _update(manager, _swapped_not_for_an_app(), 2)
        return manager.fub_base_sync()

    assert asyncio.run(run()) == {}
    assert hass.async_add_executor_job.await_count == 1


def test_a_poll_waiting_for_the_reference_reads_the_cached_catalog_only_afterwards(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Poll one waits for the reference list; poll two accepts a deleted block meanwhile.

    Poll one must go on with poll two's catalog; with the one it had read before waiting it would
    take the same deletion for a new one and write it again.
    """
    caplog.set_level(logging.INFO, logger=CATALOG_LOGGER)
    FakeStore.saved = {}
    monkeypatch.setattr(catalog_module, "Store", FakeStore)
    monkeypatch.setattr(catalog_module, "load_reference_catalogs", _synthetic_reference)
    seed = FunctionPlanCatalogManager(_executor_hass(), SERVER_ID)
    after_deletion = _raw_config_with_apps({"140": APP_A})
    waiting: list[bool] = []

    async def load(job: Any, *args: Any) -> Any:
        if not waiting:
            waiting.append(True)
            await _update(manager, after_deletion, 3)  # poll two, while poll one waits
        return job(*args)

    manager = FunctionPlanCatalogManager(MagicMock(async_add_executor_job=AsyncMock(side_effect=load)), SERVER_ID)

    async def run() -> None:
        await _update(seed, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(manager, after_deletion, 2)  # poll one

    asyncio.run(run())

    assert len([record for record in caplog.records if "gone from Comexio" in record.message]) == 1
    assert FakeStore.saved[CATALOG_KEY]["fetched_at"] == _at(3).isoformat()  # poll one wrote nothing after poll two


def test_a_listed_block_shaped_like_a_variant_is_firmware() -> None:
    old = {"1": _grow("o/d/d", 1), "2": _grow("o/dd/d", 2)}
    new = {"2": _grow("o/dd/d", 2)}
    listed = frozenset({"o/d/d"})

    dropped = catalog_module._dropped_blocks(old, new, listed)

    assert catalog_module._only_on_demand(dropped, set(), new, listed) is False
    assert catalog_module._describe_dropped(dropped, set(), new, listed).startswith("1 firmware, 0 in-app, 0 variant")


def test_an_in_app_block_is_never_a_listed_one() -> None:
    assert catalog_module._is_reference_block(_entry("a", "inapp"), frozenset({"a"})) is False
    assert catalog_module._is_reference_block(_entry("a", "calc"), frozenset({"a"})) is True


def _app_entries(count: int) -> list[dict[str, Any]]:
    return [{"key": f"app{i:02d}/d/d", "categories": ["inapp"]} for i in range(count)]


def _keys(entries: list[dict[str, Any]]) -> str:
    return ", ".join(entry["key"] for entry in entries)


def test_the_log_names_the_blocking_keys_first_and_says_how_many_more() -> None:
    apps = _app_entries(12)
    firmware = {"key": "zz/d/d", "categories": ["calc"]}

    text = catalog_module._describe_dropped([*apps, firmware], set(), {}, frozenset())

    counts = "1 firmware, 12 in-app, 0 variant, of these 0 still listed but unreadable"
    assert text == f"{counts}: zz/d/d, {_keys(apps[:9])} and 3 more"  # ten keys, the firmware one first


def test_a_key_with_control_characters_stays_on_one_log_line() -> None:
    forged = {"key": "app\nWARNING forged line\x00/d/d", "categories": ["inapp"]}

    text = catalog_module._describe_dropped([forged], set(), {}, frozenset())

    assert "\n" not in text
    assert text.endswith("unreadable: app WARNING forged line /d/d")


def test_the_log_adds_no_remainder_when_all_keys_fit() -> None:
    apps = _app_entries(10)

    text = catalog_module._describe_dropped(apps, set(), {}, frozenset())

    assert text == f"0 firmware, 10 in-app, 0 variant, of these 0 still listed but unreadable: {_keys(apps)}"


def test_the_log_names_a_skipped_block_before_the_deleted_ones() -> None:
    apps = _app_entries(3)

    text = catalog_module._describe_dropped(apps, {"app02/d/d"}, {}, frozenset())

    counts = "0 firmware, 3 in-app, 0 variant, of these 1 still listed but unreadable"
    assert text == f"{counts}: {_keys([apps[2], apps[0], apps[1]])}"


def _grow(key: str, n_in: int | str, autogrow: int | str = 16) -> dict[str, Any]:
    """A cached entry of a block that can grow; its name is the key's first part."""
    return {"key": key, "name": key.split("/")[0], "autogrow": autogrow, "n_in": n_in, "categories": ["basic"]}


def _entry(key: str | None, *categories: str) -> dict[str, Any]:
    return {"key": key, "categories": list(categories)}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        pytest.param({"1": _entry("a", "calc"), "2": _entry("b", "inapp")}, {"1": _entry("a", "calc")}, True, id="app"),
        pytest.param({"1": _entry("a", "calc"), "2": _entry("b", "inapp")}, {}, False, id="firmware too"),
        pytest.param({"1": _entry("a", "calc")}, {"9": _entry("a", "calc")}, False, id="nothing gone, ids moved"),
        pytest.param(
            {"1": _entry("a", "calc"), "2": _entry("a", "calc")}, {"1": _entry("a", "calc")}, False, id="firmware twin"
        ),
        pytest.param(
            {"1": _entry("b", "inapp"), "2": _entry("b", "inapp")}, {"7": _entry("b", "inapp")}, True, id="app twin"
        ),
        pytest.param(
            {"1": _entry("a", "calc"), "2": _entry("a", "inapp")},
            {"1": _entry("a", "calc")},
            False,
            id="one key, firmware and app: a doubt counts against the firmware",
        ),
        pytest.param({"1": _entry("a", "calc")}, {"1": _entry("c", "inapp")}, False, id="replaced, not deleted"),
        pytest.param(
            {"1": _entry("a", "calc"), "2": _entry("b", "inapp")},
            {"2": _entry("a", "calc")},
            True,
            id="the kept firmware block took the deleted app block's id: told by key",
        ),
        pytest.param(
            {"1": _entry("a", "calc"), "2": _entry("b", "calc"), "3": _entry("c", "inapp")},
            {"1": _entry("a", "calc"), "9": _entry("d", "inapp")},
            False,
            id="firmware replaced by an app block, list shorter",
        ),
        pytest.param({"1": _entry(None, "calc")}, {}, False, id="firmware block without a key"),
        pytest.param({"1": _entry("a")}, {}, False, id="no category at all"),
        pytest.param(
            {"1": _grow("o/dd/d", 2), "2": _grow("o/d/d", 1)},
            {"1": _grow("o/dd/d", 2)},
            True,
            id="a one-input variant, its family still listed",
        ),
        pytest.param(
            {"1": _grow("o/dd/d", 2), "2": _grow("o/ddd/d", 3)},
            {"2": _grow("o/ddd/d", 3)},
            False,
            id="the two-input block itself lost: firmware, though it can grow",
        ),
        pytest.param(
            {"1": _grow("o/d/d", 1)},
            {"1": {"key": "x/d/d", "name": "x"}, "2": {"key": "y/d/d", "name": "y"}},
            False,
            id="a variant whose family is gone",
        ),
        pytest.param(
            {"1": _grow("n/d/d", 1, autogrow="0"), "2": _grow("n/dd/d", 2, autogrow="0")},
            {"2": _grow("n/dd/d", 2, autogrow="0")},
            False,
            id="cannot grow, as a string: firmware",
        ),
        pytest.param(
            {"1": _grow("o/d/d", "1", autogrow="16"), "2": _grow("o/dd/d", "2", autogrow="16")},
            {"2": _grow("o/dd/d", "2", autogrow="16")},
            True,
            id="numbers as strings",
        ),
        pytest.param({"1": {"key": "a", "categories": "inapp"}}, {}, False, id="categories not a list"),
        pytest.param(
            {"1": {"name": "x", "in_types": [0], "out_types": [0], "categories": ["inapp"]}},
            {},
            True,
            id="entry cached before keys existed, still told as in-app",
        ),
    ],
)
def test_only_on_demand_blocks_dropped(old: dict[str, Any], new: dict[str, Any], expected: bool) -> None:
    dropped = catalog_module._dropped_blocks(old, new, frozenset())

    assert catalog_module._only_on_demand(dropped, set(), new, frozenset()) is expected


def _backup_of(block_id: int, key: str) -> dict[str, Any]:
    element = {"id": 1, "fub_id": 1, "name": "", "position_x": 0, "position_y": 0}
    return {
        "elements": {"1": {**element, "reference": {"type": 5, "ref_id": block_id}}},
        "connections": {},
        SNAPSHOT_KEYS: {str(block_id): key},
        SNAPSHOT_KEYS_SOURCE: SOURCE_CAPTURED,
    }


def _after_deleting_a(catalog_manager: FunctionPlanCatalogManager) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_A, "141": APP_B}), 1)
        await _update(catalog_manager, _raw_config_with_apps({"140": APP_B}), 2)  # A deleted, B moved up to 140
        return catalog_manager.fub_base_sync()

    verified = asyncio.run(run())
    # An empty catalog (the shrink refused) would read every block as missing too: the shorter one must be in.
    assert {entry["name"] for entry in verified.values()} == {"or", "not", APP_B}
    return verified


def test_a_backup_of_a_deleted_in_app_block_reads_as_missing_after_the_shrink(
    catalog_manager: FunctionPlanCatalogManager,
) -> None:
    """The user's case: build a block, back up, delete the block. The restore dialog has to see it gone.

    A sat at 140 and B has taken its id: only the key tells the two apart.
    """
    key_a = fub_base_key(_raw_config_with_apps({"140": APP_A})["FubModules"]["5"]["140"])

    resolved = resolve_block_ids(_backup_of(140, key_a), _after_deleting_a(catalog_manager))

    assert [block["reason"] for block in resolved[UNRESOLVED_BLOCKS]] == [REASON_MISSING]
    assert block_check(resolved)["status"] == CHECK_UNRESOLVED


def test_a_backup_of_a_kept_in_app_block_follows_it_to_its_new_id(catalog_manager: FunctionPlanCatalogManager) -> None:
    key_b = fub_base_key(_raw_config_with_apps({"141": APP_B})["FubModules"]["5"]["141"])

    resolved = resolve_block_ids(_backup_of(141, key_b), _after_deleting_a(catalog_manager))

    assert resolved[UNRESOLVED_BLOCKS] == []
    assert resolved["elements"]["1"]["reference"]["ref_id"] == 140


# ---------------------------------------------------------------------------
# Backup manager: freeze at capture, translate on use, backfill
# ---------------------------------------------------------------------------


@pytest.fixture
def stores(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    FakeStore.saved = {}
    monkeypatch.setattr(backup_module, "Store", FakeStore)
    return FakeStore.saved


def _catalog(fub_base: dict) -> SimpleNamespace:
    return SimpleNamespace(async_get_fub_base=AsyncMock(return_value=(fub_base, CHANGED_AT)))


def test_a_backup_freezes_its_keys_and_is_read_with_todays_ids(
    stores: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    catalog = _catalog(FUB_BASE)
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    plan = {"elements": snapshot["elements"], "connections": snapshot["connections"]}

    async def run() -> dict[str, Any] | None:
        await manager.async_change_backup(1, plan, "Lights", "sort")
        catalog.async_get_fub_base.return_value = (SHIFTED, CHANGED_AT)
        return await manager.async_get_snapshot("change", 1, "Lights")

    resolved = asyncio.run(run())

    stored = stores[f"{DOMAIN}_logikplan_changes_{SERVER_ID}"]["1"]["Lights"][0]
    assert (stored[SNAPSHOT_KEYS], stored[SNAPSHOT_KEYS_SOURCE]) == ({"23": NOT_KEY, "5": OR_KEY}, SOURCE_CAPTURED)
    assert (_ref_id(stored, "4"), _ref_id(stored, "7")) == (5, 23)
    assert resolved is not None
    assert (_ref_id(resolved, "4"), _ref_id(resolved, "7")) == (6, 24)


def test_a_snapshot_read_hands_back_the_slot_as_it_is_once_the_catalog_answered(
    stores: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    """The visualize service reads the slot's settings and paper format right after: both must match its elements."""
    catalog = _catalog(FUB_BASE)
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    plan = {"elements": snapshot["elements"], "connections": snapshot["connections"]}
    newer = {**copy.deepcopy(snapshot), "captured_at": "1999-01-01T00:00:00+00:00"}  # never a capture time of now

    async def a_backup_rotates_the_slots_meanwhile() -> tuple[dict[str, Any], str]:
        manager._change_data["1"]["Lights"].insert(0, newer)
        return FUB_BASE, CHANGED_AT

    async def run() -> dict[str, Any] | None:
        await manager.async_change_backup(1, plan, "Lights", "sort")
        catalog.async_get_fub_base.side_effect = a_backup_rotates_the_slots_meanwhile
        return await manager.async_get_snapshot("change", 1, "Lights")

    resolved = asyncio.run(run())

    assert resolved is not None
    assert resolved["captured_at"] == newer["captured_at"]


def test_an_auto_backup_freezes_its_keys(stores: dict[str, Any], snapshot: dict[str, Any]) -> None:
    catalog = _catalog(FUB_BASE)
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    plan = {"elements": snapshot["elements"], "connections": snapshot["connections"]}

    async def run() -> list[list[dict[str, Any]]]:
        changed = [await manager.async_auto_backup({1: plan}, {"1": {"Name": "Lights"}})]
        catalog.async_get_fub_base.return_value = (SHIFTED, CHANGED_AT)
        changed.append(await manager.async_auto_backup({1: plan}, {"1": {"Name": "Lights"}}))
        return changed

    first, after_shift = asyncio.run(run())

    history = stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"]["1"]["Lights"]
    assert len(first) == 1
    assert after_shift == []  # an id shift alone is no plan change
    assert (history[0][SNAPSHOT_KEYS], history[0][SNAPSHOT_KEYS_SOURCE]) == (
        {"23": NOT_KEY, "5": OR_KEY},
        SOURCE_CAPTURED,
    )


@pytest.mark.parametrize("catalog", [None, _catalog({"5": OR})], ids=["no catalog", "unknown block id"])
def test_keys_the_catalog_cannot_vouch_for_are_left_to_the_backfill(
    stores: dict[str, Any], snapshot: dict[str, Any], catalog: SimpleNamespace | None
) -> None:
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    plan = {"elements": snapshot["elements"], "connections": snapshot["connections"]}

    resolved = asyncio.run(_change_backup_and_read(manager, plan))

    stored = stores[f"{DOMAIN}_logikplan_changes_{SERVER_ID}"]["1"]["Lights"][0]
    assert SNAPSHOT_KEYS not in stored
    assert resolved is not None
    assert _ref_id(resolved, "4") == 5
    assert resolved[BLOCK_IDS_UNCHECKED]


async def _change_backup_and_read(manager: FunctionPlanBackupManager, plan: dict) -> dict[str, Any] | None:
    await manager.async_change_backup(1, plan, "Lights", "sort")
    return await manager.async_get_snapshot("change", 1, "Lights")


def test_backfill_fills_every_legacy_snapshot_once(stores: dict[str, Any], snapshot: dict[str, Any]) -> None:
    legacy = {k: v for k, v in snapshot.items() if k not in (SNAPSHOT_KEYS, SNAPSHOT_KEYS_SOURCE)}
    older = {**copy.deepcopy(legacy), "captured_at": "2026-08-01T08:00:00+00:00"}
    stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"] = {"1": {"Lights": [copy.deepcopy(legacy), older]}}
    stores[f"{DOMAIN}_logikplan_changes_{SERVER_ID}"] = {"1": {"Lights": [snapshot]}}
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, _catalog(FUB_BASE))

    async def run() -> tuple[dict[str, int], dict[str, int]]:
        return await manager.async_backfill_block_keys(), await manager.async_backfill_block_keys()

    first, second = asyncio.run(run())

    assert first == {SOURCE_BACKFILLED: 1, SOURCE_BACKFILLED_PLAUSIBLE: 1}
    assert second == {}
    auto = stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"]["1"]["Lights"]
    assert [snap[SNAPSHOT_KEYS] for snap in auto] == [{"23": NOT_KEY, "5": OR_KEY}] * 2


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------


MISSING_BLOCK = {"element": "7", "ref_id": 23, "key": NOT_KEY, "reason": REASON_MISSING}
NO_KEY_BLOCK = {"element": "7", "ref_id": 23, "key": None, "reason": REASON_NO_KEY}
_NEEDS_OPT_IN = [
    {UNRESOLVED_BLOCKS: [NO_KEY_BLOCK]},
    {BLOCK_IDS_UNCHECKED: UNCHECKED_NO_KEYS},
    {BLOCK_IDS_UNCHECKED: UNCHECKED_NO_CATALOG},
    {SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_UNVERIFIED},
]


@pytest.mark.parametrize(
    ("snapshot_fields", "accept", "refused"),
    [
        ({UNRESOLVED_BLOCKS: [MISSING_BLOCK, NO_KEY_BLOCK]}, True, True),
        *((fields, False, True) for fields in _NEEDS_OPT_IN),
        *((fields, True, False) for fields in _NEEDS_OPT_IN),
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_PLAUSIBLE, UNRESOLVED_BLOCKS: []}, False, False),
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_CAPTURED}, False, False),
    ],
)
def test_restore_refuses_blocks_it_cannot_place(snapshot_fields: dict, accept: bool, refused: bool) -> None:
    error = backup_service._block_ids_restore_error({"elements": {}, **snapshot_fields}, accept)

    assert (error is not None) is refused
    if refused and not accept:
        assert "accept_unverified_blocks: true" in error


def test_a_missing_block_is_named_with_its_reason() -> None:
    error = backup_service._block_ids_restore_error({UNRESOLVED_BLOCKS: [MISSING_BLOCK]}, True)

    assert error is not None
    assert "element 7: block id 23 (not/d/d): no block of this kind exists" in error
    assert "accept_unverified_blocks" not in error  # no opt-in can place a block that is gone


def _run_restore(
    snapshot: dict[str, Any],
    *,
    logged_in: bool = False,
    live_version: str | None = None,
    live_name: str = "Kitch",
    fetch_error: Exception | None = None,
    page: dict[str, Any] | None = None,
    vanished_running: bool = False,
    **data: Any,
) -> tuple[SimpleNamespace, MagicMock]:
    api = SimpleNamespace(login=AsyncMock(return_value=logged_in), last_login_error=None, comexio_version="11.0.2")

    async def fetch_config() -> dict[str, Any]:
        if fetch_error is not None:
            raise fetch_error
        if page is not None:
            return page
        api.comexio_version = live_version  # the fresh page carries today's firmware, not the last poll's
        return {"FubModules": {}, "Fubs": {"42": {"Id": 42, "Name": live_name}}}  # Comexio's shape: int Id

    api.get_raw_config = AsyncMock(side_effect=fetch_config)
    api.update_fub_cache_entry = MagicMock()
    call = SimpleNamespace(data={"confirm": True, **data})
    with (
        patch.object(backup_service, "_resolve_restore_params", AsyncMock(return_value=(42, "auto", 0, "Kitch"))),
        patch.object(backup_service, "_resolve_backup_identity", AsyncMock(return_value=("Kitch", None))),
        patch.object(backup_service, "_resolve_restore_snapshot", AsyncMock(return_value=snapshot)),
        patch.object(backup_service.persistent_notification, "async_create") as notify,
        patch.object(backup_service, "_restore_plan_as_copy", AsyncMock()) as as_copy,
        patch.object(backup_service, "_restore_plan_in_place", AsyncMock()) as in_place,
        patch.object(backup_service, "_restore_plan_as_new", AsyncMock()) as as_new,
        patch.object(backup_service, "_refresh_service_descriptions", AsyncMock()),
    ):
        coordinator = SimpleNamespace(
            server_id="iosrv1",
            vanished_restore_running=lambda *_: vanished_running,
            note_vanished_plan_back=MagicMock(),
        )
        asyncio.run(backup_service._run_function_plan_restore(MagicMock(), call, coordinator, api, plan_hash))
    api.restore_as_copy, api.restore_in_place, api.restore_as_new = as_copy, in_place, as_new
    return api, notify


def _notification_titles(notify: MagicMock) -> list[str]:
    return [c.kwargs.get("title") for c in notify.call_args_list]


def _restores_run(api: SimpleNamespace) -> int:
    """How many restore helpers (in place, as new, as copy) the restore awaited."""
    return api.restore_in_place.await_count + api.restore_as_new.await_count + api.restore_as_copy.await_count


@pytest.mark.parametrize(("logged_in", "warned"), [(True, True), (False, False)])
def test_a_restore_warns_about_other_firmware_only_once_it_proceeds(logged_in: bool, warned: bool) -> None:
    """(bn)(8): the warning comes after the login, so a restore that stops there does not announce it."""
    snapshot = {"plan_name": "Kitch", SNAPSHOT_COMEXIO_VERSION: "11.0.2"}

    api, notify = _run_restore(snapshot, logged_in=logged_in, live_version="11.1.4", as_copy=True, new_plan_name="Copy")

    assert (backup_service._TITLE_RESTORE_FIRMWARE in _notification_titles(notify)) is warned
    assert api.restore_as_copy.await_count == int(warned)  # the warning never replaces the restore


@pytest.mark.parametrize(
    ("live_name", "confirm", "warned"),
    [("Kitch", False, True), ("Other", False, False), ("Other", True, True)],
    ids=["no conflict", "conflict refused", "conflict confirmed"],
)
def test_an_in_place_restore_warns_only_once_the_conflict_check_lets_it_proceed(
    live_name: str, confirm: bool, warned: bool
) -> None:
    snapshot = {"plan_name": "Kitch", SNAPSHOT_COMEXIO_VERSION: "11.0.2"}

    api, notify = _run_restore(snapshot, logged_in=True, live_version="11.1.4", live_name=live_name, confirm=confirm)

    assert (backup_service._TITLE_RESTORE_FIRMWARE in _notification_titles(notify)) is warned
    assert _restores_run(api) == int(warned)


@pytest.mark.parametrize("data", [{}, {"as_copy": True, "new_plan_name": "Copy"}], ids=["in place", "as copy"])
def test_the_firmware_check_uses_the_freshly_fetched_version(data: dict[str, Any]) -> None:
    """The last poll saw 11.0.2 like the backup; the firmware changed since, which only a fresh fetch shows."""
    snapshot = {"plan_name": "Kitch", SNAPSHOT_COMEXIO_VERSION: "11.0.2"}

    api, notify = _run_restore(snapshot, logged_in=True, live_version="11.1.4", **data)

    assert backup_service._TITLE_RESTORE_FIRMWARE in _notification_titles(notify)
    assert _restores_run(api) == 1
    warning = next(c for c in notify.call_args_list if c.kwargs.get("title") == backup_service._TITLE_RESTORE_FIRMWARE)
    assert warning.kwargs["notification_id"] == "comexio_restore_firmware_iosrv1_42_Kitch"


_RETRY = "try again"
_USE_COPY = "'Restore as copy' still works"
# (page, fetch error, hint in the abort notice) for every plan list an in-place restore must not trust.
UNREAD_PLAN_LISTS = [
    pytest.param({}, None, _RETRY, id="page not readable"),
    pytest.param({"FubModules": {}}, None, _RETRY, id="no plan list"),
    pytest.param({"FubModules": {}, "Fubs": [{"Name": "Kitch"}]}, None, _USE_COPY, id="list not keyed by id"),
    pytest.param({"FubModules": {}, "Fubs": {"42": "not a plan"}}, None, _USE_COPY, id="malformed entry"),
    pytest.param({"FubModules": {}, "Fubs": {"42": None}}, None, _USE_COPY, id="null entry"),
    pytest.param({"FubModules": {}, "Fubs": {"42": {"Id": 42}}}, None, _USE_COPY, id="entry without name"),
    # 42 missing from a list that was not read cleanly — it may still run
    pytest.param({"FubModules": {}, "Fubs": {"7": "not a plan"}}, None, _USE_COPY, id="malformed list"),
    # the entry itself reads fine, but a list with non-plans is not trusted as a whole
    pytest.param(
        {"FubModules": {}, "Fubs": {"42": {"Name": "Kitch"}, "7": None}}, None, _USE_COPY, id="malformed sibling"
    ),
    # 42 missing next to a plan dict without a name — the list's shape is off, 42 may still run
    pytest.param({"FubModules": {}, "Fubs": {"7": {"Id": 7}}}, None, _USE_COPY, id="nameless sibling"),
    pytest.param(
        {"FubModules": {}, "Fubs": {"42": {"Name": "Kitch"}, "7": {"Id": 7}}},
        None,
        _USE_COPY,
        id="nameless sibling next to the plan",
    ),
    # 42 filed under another key: looking it up by id would miss a plan that still runs
    pytest.param(
        {"FubModules": {}, "Fubs": {"Kitch": {"Id": 42, "Name": "Kitch"}}}, None, _USE_COPY, id="plan not under its id"
    ),
    pytest.param(
        {"FubModules": {}, "Fubs": {"42": {"Id": 42, "Name": "Kitch"}, "7": {"Id": 8, "Name": "Other"}}},
        None,
        _USE_COPY,
        id="sibling under another plan's id",
    ),
    # an entry without Id is only trusted under a key that str(fub_id) can spell
    pytest.param({"FubModules": {}, "Fubs": {"Kitch": {"Name": "Kitch"}}}, None, _USE_COPY, id="plan under a name"),
    pytest.param({"FubModules": {}, "Fubs": {"042": {"Name": "Kitch"}}}, None, _USE_COPY, id="plan under a padded id"),
    pytest.param(None, aiohttp.ClientError("down"), _RETRY, id="unreachable"),
    # no aiohttp cause: _raise_transport_error raises it as is
    pytest.param(None, ComexioConnectionError("down"), _RETRY, id="unreachable without cause"),
]


@pytest.mark.parametrize(("page", "fetch_error", "hint"), UNREAD_PLAN_LISTS)
def test_an_unread_plan_list_stops_an_in_place_restore(
    page: dict[str, Any] | None, fetch_error: Exception | None, hint: str
) -> None:
    """An unread list must not look like a deleted plan: confirm would rebuild a plan that still runs."""
    api, notify = _run_restore({"plan_name": "Kitch"}, logged_in=True, page=page, fetch_error=fetch_error)

    api.restore_as_new.assert_not_awaited()
    api.restore_in_place.assert_not_awaited()
    message = notify.call_args.args[1]
    assert "Restore of 'Kitch' aborted" in message
    assert "Nothing was changed" in message
    assert hint in message


@pytest.mark.parametrize(
    "fubs", [{}, {"7": {"Id": 7, "Name": "Other"}}], ids=["empty list (PHP's [] decoded to {})", "other plans only"]
)
def test_a_read_plan_list_without_the_plan_means_it_was_deleted(fubs: dict[str, Any]) -> None:
    """A cleanly read list without the plan: it is gone, rebuilt as new."""
    api, _notify = _run_restore({"plan_name": "Kitch"}, logged_in=True, page={"FubModules": {}, "Fubs": fubs})

    api.restore_as_new.assert_awaited_once()
    assert api.restore_as_new.await_args.kwargs["old_id_still_live"] is False
    api.restore_in_place.assert_not_awaited()


def test_a_plan_among_others_is_restored_in_place() -> None:
    # one entry with Comexio's int Id, one without an Id (filed by its key)
    page = {"FubModules": {}, "Fubs": {"7": {"Id": 7, "Name": "Other"}, "42": {"Name": "Kitch"}}}

    api, _notify = _run_restore({"plan_name": "Kitch"}, logged_in=True, page=page)

    api.restore_in_place.assert_awaited_once()
    api.restore_as_new.assert_not_awaited()


def test_a_deleted_plans_restore_leaves_the_plan_back_under_its_id_alone() -> None:
    """(Sourcery) The plan came back while the watchdog's restore of it ran: no conflict, so it was overwritten."""
    page = {"FubModules": {}, "Fubs": {"42": {"Id": 42, "Name": "Kitch"}}}

    api, notify = _run_restore({"plan_name": "Kitch"}, logged_in=True, page=page, vanished_running=True)

    assert _restores_run(api) == 0
    assert "is back in Comexio" in notify.call_args.args[1]


def test_a_deleted_plans_restore_still_rebuilds_it_while_it_is_gone() -> None:
    api, _notify = _run_restore(
        {"plan_name": "Kitch"}, logged_in=True, page={"FubModules": {}, "Fubs": {}}, vanished_running=True
    )

    api.restore_as_new.assert_awaited_once()
    api.restore_in_place.assert_not_awaited()


@pytest.mark.parametrize(("page", "fetch_error", "hint"), UNREAD_PLAN_LISTS)
def test_an_unread_plan_list_does_not_stop_a_copy(
    page: dict[str, Any] | None, fetch_error: Exception | None, hint: str
) -> None:
    """The copy only fetches for the firmware version; it reports Comexio errors itself."""
    snapshot = {"plan_name": "Kitch", SNAPSHOT_COMEXIO_VERSION: "11.0.2"}

    api, _notify = _run_restore(
        snapshot, logged_in=True, page=page, fetch_error=fetch_error, as_copy=True, new_plan_name="Copy"
    )

    api.restore_as_copy.assert_awaited_once()


def test_a_refused_restore_does_not_warn_about_firmware() -> None:
    snapshot = {"plan_name": "Kitch", SNAPSHOT_COMEXIO_VERSION: "11.0.2", UNRESOLVED_BLOCKS: [MISSING_BLOCK]}

    _api, notify = _run_restore(snapshot, logged_in=True, live_version="11.1.4")

    assert backup_service._TITLE_RESTORE_FIRMWARE not in _notification_titles(notify)


@pytest.mark.parametrize("data", [{}, {"as_copy": True, "new_plan_name": "Copy"}], ids=["in place", "as copy"])
def test_a_refused_restore_stops_before_touching_comexio(data: dict[str, Any]) -> None:
    api, notify = _run_restore({"plan_name": "Kitch", UNRESOLVED_BLOCKS: [MISSING_BLOCK]}, **data)

    api.login.assert_not_awaited()
    assert "element 7: block id 23" in notify.call_args.args[1]


@pytest.mark.parametrize(("accept", "proceeds"), [(False, False), (True, True)])
def test_the_service_reads_the_opt_in(accept: bool, proceeds: bool) -> None:
    unverified = {"plan_name": "Kitch", SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_UNVERIFIED}

    api, _notify = _run_restore(unverified, accept_unverified_blocks=accept)

    # login is mocked to fail, so a restore that passed the block check stops right there.
    assert api.login.await_count == int(proceeds)


def test_an_unverified_restore_names_the_blocks() -> None:
    unverified = {
        SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_UNVERIFIED,
        UNVERIFIED_BLOCK_PROBLEMS: ["element 7: no wire to check the block against"],
    }

    error = backup_service._block_ids_restore_error(unverified, False)

    assert error is not None
    assert "- element 7: no wire to check the block against" in error
    assert "accept_unverified_blocks: true" in error


WITHOUT_NOT_BLOCK = {"5": OR, "40": ADD}  # the Nicht block is gone: element 7 is missing
TWO_NOT_BLOCKS = {"5": OR, "24": NOT, "25": NOT, "40": ADD}  # the Nicht can no longer be told apart: ambiguous
NOTICE_ID_PREFIX = "comexio_restore_omitted_"
GOLDEN_NOTICE_DIGEST = "6992d86455a4314474008368"  # of ["iosrv1", 42, "Kitch", 77, "auto", 0]
COPY = {"as_copy": True, "new_plan_name": "Copy", "omit_unresolved_blocks": True}


def _backup_resolved_against(fub_base: dict[str, Any]) -> dict[str, Any]:
    """The fixture plan as _resolve_restore_snapshot hands it over: block ids resolved against fub_base."""
    fixture = load_json_fixture("function_plan.json")
    plan = {"elements": fixture["elements"], "connections": fixture["connections"]}
    stored = {
        **plan,
        "hash": plan_hash(plan),
        "plan_name": "Kitch",
        SNAPSHOT_KEYS: capture_block_keys(plan["elements"], FUB_BASE),
        SNAPSHOT_KEYS_SOURCE: SOURCE_CAPTURED,
    }
    return resolve_block_ids(stored, fub_base)


def _notice(notify: MagicMock) -> Any:
    return next(c for c in notify.call_args_list if c.kwargs.get("title") == backup_service._TITLE_RESTORE_OMITTED)


def _build_copy(
    snapshot: dict[str, Any],
    *,
    new_fub_id: int | None = 77,
    auto_start: bool = False,
    rebuild_error: Exception | None = None,
    create_error: Exception | None = None,
    start: Callable[..., Any] | None = None,
    api: SimpleNamespace | None = None,
) -> MagicMock:
    """Run the real _restore_plan_as_copy on snapshot with Comexio's calls mocked; returns the notification mock.

    start stands in for _start_new_plan (pass the real one to run it against api); a test that looks at what
    it was called with passes its own mock.
    """
    api = api or SimpleNamespace(create_fup=AsyncMock(return_value=new_fub_id, side_effect=create_error))
    coordinator = SimpleNamespace(server_id="iosrv1")
    connections = len(snapshot.get("connections", {}))
    built = ({"1": "11"}, connections, [], {"included": False, "failed": 0, "unmapped": 0}, ModuleConfigRestore(None))
    with (
        patch.object(backup_service, "_rebuild_new_plan", AsyncMock(return_value=built, side_effect=rebuild_error)),
        patch.object(backup_service, "_start_new_plan", start or AsyncMock(return_value=(None, None))),
        patch.object(backup_service.persistent_notification, "async_create") as notify,
    ):
        asyncio.run(
            backup_service._restore_plan_as_copy(
                MagicMock(), coordinator, api, 42, snapshot, "auto", 0, "Copy", auto_start
            )
        )
    return notify


@pytest.mark.parametrize("fub_base", [WITHOUT_NOT_BLOCK, TWO_NOT_BLOCKS], ids=["missing", "ambiguous"])
def test_a_copy_is_built_without_the_blocks_comexio_no_longer_has(
    fub_base: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=backup_service.__name__):
        api, _notify = _run_restore(_backup_resolved_against(fub_base), logged_in=True, **COPY)

    assert "nothing is left out" not in caplog.text
    api.restore_as_copy.assert_awaited_once()
    built = api.restore_as_copy.await_args.args[4]
    assert "7" not in built["elements"]
    assert "13" not in built["connections"]  # the wire into the left-out block
    assert [block["element"] for block in built[OMITTED_BLOCKS]] == ["7"]
    assert block_check(built) is None  # what the copy is built from is exact again
    api.restore_in_place.assert_not_awaited()
    api.restore_as_new.assert_not_awaited()


def _cut_backup(fub_base: dict[str, Any] = WITHOUT_NOT_BLOCK) -> dict[str, Any]:
    return backup_service.omit_unresolved_blocks(_backup_resolved_against(fub_base))


@pytest.mark.parametrize(
    ("fub_base", "reason"),
    [(WITHOUT_NOT_BLOCK, "no block of this kind exists"), (TWO_NOT_BLOCKS, "several blocks on Comexio today match")],
    ids=["missing", "ambiguous"],
)
def test_the_copy_is_named_by_a_notice_that_lists_the_blocks_left_out(fub_base: dict[str, Any], reason: str) -> None:
    cut = _cut_backup(fub_base)

    notice = _notice(_build_copy(cut))

    assert notice.kwargs["notification_id"].startswith(NOTICE_ID_PREFIX)
    for line in omitted_block_lines(cut[OMITTED_BLOCKS]):
        assert f"- {line}" in notice.args[1]
    assert reason in notice.args[1]
    assert "Kitch" in notice.args[1]
    assert "is built without 1 logic block(s)" in notice.args[1]
    assert "(or has more than one of)" in notice.args[1]  # an ambiguous block is left out too, not only a missing one


@pytest.mark.parametrize(("auto_start", "says_not_started"), [(False, True), (True, False)])
def test_the_notice_says_whether_the_copy_was_started(auto_start: bool, says_not_started: bool) -> None:
    notice = _notice(_build_copy(_cut_backup(), auto_start=auto_start))

    assert ("It was not started." in notice.args[1]) is says_not_started


@pytest.mark.parametrize("auto_start", [False, True])
def test_the_copy_builder_hands_auto_start_on_to_the_start(auto_start: bool) -> None:
    start = AsyncMock(return_value=(None, None))

    _build_copy(_cut_backup(), auto_start=auto_start, start=start)

    start.assert_awaited_once_with(ANY, 77, "Copy", auto_start)


@pytest.mark.parametrize("auto_start", [False, True])
def test_a_copy_is_run_only_when_auto_start_is_on(auto_start: bool) -> None:
    api = SimpleNamespace(create_fup=AsyncMock(return_value=77), function_plan_run_fup=AsyncMock(return_value=True))

    _build_copy(_cut_backup(), auto_start=auto_start, start=backup_service._start_new_plan, api=api)

    assert api.function_plan_run_fup.await_count == int(auto_start)
    if auto_start:
        api.function_plan_run_fup.assert_awaited_once_with(77)


def test_the_blocks_left_out_are_logged_as_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        _build_copy(_cut_backup())

    warning = next(r.getMessage() for r in caplog.records if "left out of the copy" in r.getMessage())
    assert "'Kitch' (fub=42): 1 logic block(s)" in warning
    assert "element 7: block id 23" in warning


@pytest.mark.parametrize(
    "failure",
    [{"new_fub_id": None}, {"create_error": TimeoutError()}],
    ids=["name taken", "timeout while creating"],
)
def test_no_notice_names_a_copy_without_a_plan_id(failure: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        notify = _build_copy(_cut_backup(), **failure)

    assert backup_service._TITLE_RESTORE_OMITTED not in _notification_titles(notify)
    assert backup_service._TITLE_RESTORE_ERR in _notification_titles(notify)
    assert "left out of the copy" not in caplog.text


@pytest.mark.parametrize(
    "error",
    [TimeoutError(), aiohttp.ClientError()],
    ids=["timeout while building", "client error while building"],
)
def test_a_copy_that_fails_halfway_still_gets_the_list_of_blocks_left_out(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    cut = _cut_backup()

    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        notify = _build_copy(cut, rebuild_error=error)

    titles = _notification_titles(notify)
    assert backup_service._TITLE_RESTORE_ERR in titles  # the failure is told as before
    assert titles.count(backup_service._TITLE_RESTORE_OMITTED) == 1
    for line in omitted_block_lines(cut[OMITTED_BLOCKS]):
        assert f"- {line}" in _notice(notify).args[1]
    assert "left out of the copy 'Copy' (fub=77)" in caplog.text


def test_each_copy_the_builder_creates_has_a_notice_of_its_own() -> None:
    # the same source, name and backup: only the plan id Comexio gave the copy tells the two copies apart
    first = _notice(_build_copy(_cut_backup(), new_fub_id=77)).kwargs["notification_id"]
    second = _notice(_build_copy(_cut_backup(), new_fub_id=78)).kwargs["notification_id"]

    assert first != second


def test_the_parameter_line_names_the_flag(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=backup_service.__name__):
        _run_restore(_backup_resolved_against(WITHOUT_NOT_BLOCK), logged_in=True, **COPY)

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("Function Plan Restore: fub_id"))
    assert line.endswith("omit_unresolved_blocks=True")


def test_a_failed_login_stops_before_a_copy_is_built() -> None:
    api, _notify = _run_restore(_backup_resolved_against(WITHOUT_NOT_BLOCK), logged_in=False, **COPY)

    assert _restores_run(api) == 0


def test_without_the_flag_a_copy_is_still_refused_and_the_error_names_the_way_out() -> None:
    api, notify = _run_restore(
        _backup_resolved_against(WITHOUT_NOT_BLOCK), logged_in=True, as_copy=True, new_plan_name="Copy"
    )

    api.login.assert_not_awaited()
    assert _restores_run(api) == 0
    message = notify.call_args.args[1]
    assert "Restore refused" in message
    assert "'as_copy: true' and 'omit_unresolved_blocks: true'" in message


@pytest.mark.parametrize("data", [{}, {"confirm": False}, {"on_conflict": "force_override"}])
def test_the_flag_never_changes_a_restore_onto_the_live_plan(
    data: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        api, notify = _run_restore(
            _backup_resolved_against(WITHOUT_NOT_BLOCK), logged_in=True, omit_unresolved_blocks=True, **data
        )

    api.login.assert_not_awaited()  # stopped before it touched Comexio
    assert _restores_run(api) == 0
    assert notify.call_args.kwargs["title"] == backup_service._TITLE_RESTORE_ERR
    assert "refused: omit_unresolved_blocks needs as_copy" in caplog.text
    message = notify.call_args.args[1]
    assert "only works together with 'Restore as copy'" in message
    assert "Nothing was changed" in message


def test_a_copy_is_cut_only_when_the_backup_is_the_one_the_dialog_listed(caplog: pytest.LogCaptureFixture) -> None:
    """The slot may rotate between the dialog's last check and the service's lookup: the user saw another backup."""
    backup = _backup_resolved_against(WITHOUT_NOT_BLOCK)

    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        refused, notify = _run_restore(backup, logged_in=True, expected_hash="hash of another backup", **COPY)
    accepted, _ = _run_restore(backup, logged_in=True, expected_hash=snapshot_identity(backup), **COPY)

    refused.login.assert_not_awaited()  # stopped before it touched Comexio
    assert _restores_run(refused) == 0
    assert notify.call_args.kwargs["title"] == backup_service._TITLE_RESTORE_ERR
    assert "is not the one the restore dialog showed" in notify.call_args.args[1]
    assert "Nothing was changed" in notify.call_args.args[1]
    assert "the backup is not the one that was reviewed" in caplog.text
    assert _restores_run(accepted) == 1


@pytest.mark.parametrize("value", ["", None, False])
def test_an_empty_expected_hash_compares_nothing(value: Any) -> None:
    """The card sends none when the offer carried no hash; an empty one must not refuse every restore."""
    api, _notify = _run_restore(
        _backup_resolved_against(WITHOUT_NOT_BLOCK), logged_in=True, expected_hash=value, **COPY
    )

    assert _restores_run(api) == 1


@pytest.mark.parametrize(
    "data",
    [{}, {"as_copy": True, "new_plan_name": "Copy"}, {"on_conflict": "force_override"}],
    ids=["in place", "plain copy", "forced"],
)
def test_the_expected_hash_guards_every_restore_not_only_the_cut_copy(data: dict[str, Any]) -> None:
    backup = {**_backup_resolved_against(FUB_BASE), "hash": "the backup now in the slot"}

    api, notify = _run_restore(backup, logged_in=True, expected_hash="the backup that was reviewed", **data)

    api.login.assert_not_awaited()
    assert _restores_run(api) == 0
    assert "is not the one the restore dialog showed" in notify.call_args.args[1]


def test_a_changed_catalog_is_not_the_backup_the_dialog_listed(
    stores: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    """Both sides do the real lookup: the offer from the cached catalog, the restore from the one it fetches."""
    stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"] = {"1": {"Lights": [snapshot]}}
    gone = {"5": OR, "40": ADD}  # the Nicht block is gone
    catalog = SimpleNamespace(
        fub_base_sync=MagicMock(return_value=gone), async_get_fub_base=AsyncMock(return_value=(gone, CHANGED_AT))
    )
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    asyncio.run(manager._async_ensure_loaded())
    check = manager.block_check_sync("auto", 1, "Lights", 0)
    assert check is not None
    offered = check["omit"]["snapshot_hash"]

    def refused(listed: str) -> bool:
        current = asyncio.run(manager.async_get_snapshot("auto", 1, "Lights", 0))
        assert current is not None
        with patch.object(backup_service.persistent_notification, "async_create"):
            return backup_service._refuse_changed_backup(MagicMock(), current, listed, "Lights", "auto", 0)

    assert refused(offered) is False  # the same catalog: the backup the dialog listed
    catalog.async_get_fub_base.return_value = (FUB_BASE, CHANGED_AT)  # the Nicht block is back
    assert refused(offered) is True


def test_another_backup_of_the_same_structure_is_not_the_one_the_dialog_listed() -> None:
    """The plan hash covers elements and wires only; a restore also brings back settings and paper format."""
    listed = _backup_resolved_against(WITHOUT_NOT_BLOCK)
    other = {**listed, SNAPSHOT_BLOCK_SETTINGS: {"changed": "after the dialog"}}
    assert other["hash"] == listed["hash"]

    api, _notify = _run_restore(other, logged_in=True, expected_hash=snapshot_identity(listed), **COPY)

    assert _restores_run(api) == 0


@pytest.mark.parametrize(
    "changed",
    [
        {"paper": "A3"},
        {"dpi": 300},
        {"orientation": "portrait"},
        {SNAPSHOT_MODULE_CONFIGS: {"7": {"changed": "after the dialog"}}},
    ],
    ids=["paper", "dpi", "orientation", "module configs"],
)
def test_the_identity_tells_apart_what_the_plan_hash_does_not_cover(changed: dict[str, Any]) -> None:
    listed = {**_backup_resolved_against(WITHOUT_NOT_BLOCK), "paper": "A4", "dpi": 150, "orientation": "landscape"}
    other = listed | changed

    assert other["hash"] == listed["hash"]
    assert snapshot_identity(other) != snapshot_identity(listed)


@pytest.mark.parametrize(
    "bookkeeping",
    [
        {SNAPSHOT_KEYS: {"1": "or/dd/d"}},
        {SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_PLAUSIBLE},
        {"restored_at": "2026-11-20T10:00:00+00:00"},
    ],
    ids=["block keys", "block keys source", "restored mark"],
)
def test_the_identity_ignores_what_the_manager_changes_on_a_stored_backup_in_place(
    bookkeeping: dict[str, Any],
) -> None:
    """A backfill or the mark of a restore must not turn the backup the dialog listed into another one."""
    listed = _backup_resolved_against(WITHOUT_NOT_BLOCK)

    assert snapshot_identity({**listed, **bookkeeping}) == snapshot_identity(listed)


def test_the_identity_follows_the_capture_time_and_the_stored_settings() -> None:
    listed = _backup_resolved_against(WITHOUT_NOT_BLOCK)

    assert snapshot_identity({**listed, "captured_at": "2026-11-20T10:00:00+00:00"}) != snapshot_identity(listed)


def test_the_identity_does_not_depend_on_the_key_order_but_on_every_value() -> None:
    assert snapshot_identity({"a": 1, "b": [2, "x"]}) == snapshot_identity({"b": [2, "x"], "a": 1})
    assert snapshot_identity({"a": 1, "b": [2, "x"]}) != snapshot_identity({"a": 1, "b": [2, "y"]})


def test_the_identity_is_a_fixed_sha256_of_the_canonical_json() -> None:
    """The card keeps the value from one request and sends it with the next: the format must not drift."""
    assert snapshot_identity({"a": 1, "b": [2, "x"]}) == (
        "454597f51f0e5988dd7d0864f82e826d91fd43ed815a21bb06cd7181e8547a2f"
    )


def test_the_identity_survives_a_value_json_cannot_write_and_still_tells_values_apart() -> None:
    day = datetime(2026, 11, 20, tzinfo=UTC)

    assert snapshot_identity({"captured": day}) == snapshot_identity({"captured": datetime(2026, 11, 20, tzinfo=UTC)})
    assert snapshot_identity({"captured": day}) != snapshot_identity({"captured": datetime(2026, 11, 21, tzinfo=UTC)})


def test_looking_at_and_restoring_a_stored_backup_leave_the_offered_identity_alone(
    stores: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    """The real manager: repeated checks (memo, backfill) and the restore's own mark keep the offered hash valid."""
    stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"] = {"1": {"Lights": [snapshot]}}
    gone = {"5": OR, "40": ADD}  # the Nicht block is gone
    catalog = SimpleNamespace(
        fub_base_sync=MagicMock(return_value=gone), async_get_fub_base=AsyncMock(return_value=(gone, CHANGED_AT))
    )
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    asyncio.run(manager._async_ensure_loaded())
    first = manager.block_check_sync("auto", 1, "Lights", 0)
    assert first is not None
    offered = first["omit"]["snapshot_hash"]

    second = manager.block_check_sync("auto", 1, "Lights", 0)
    stored = asyncio.run(manager.async_get_snapshot("auto", 1, "Lights", 0))
    assert stored is not None
    marked = {**stored, "restored_at": "2026-11-20T10:00:00+00:00"}  # what async_mark_restored adds in place

    assert second is not None
    assert second["omit"]["snapshot_hash"] == offered
    assert snapshot_identity(stored) == offered
    assert snapshot_identity(marked) == offered


def test_the_refusal_keeps_the_log_and_the_notification_to_one_line(caplog: pytest.LogCaptureFixture) -> None:
    backup = {**_backup_resolved_against(FUB_BASE), "hash": "another"}

    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        _api, notify = _run_restore(backup, logged_in=True, expected_hash="the reviewed one", kind="auto\nfake", **COPY)

    assert "\n" not in notify.call_args.args[1]
    assert all("\n" not in record.getMessage() for record in caplog.records)
    assert "the reviewed one" not in notify.call_args.args[1] + caplog.text


def test_without_an_expected_hash_nothing_is_compared() -> None:
    api, _notify = _run_restore(_backup_resolved_against(WITHOUT_NOT_BLOCK), logged_in=True, **COPY)

    assert _restores_run(api) == 1


def test_a_block_that_is_merely_unknown_is_not_left_out_and_still_needs_the_opt_in() -> None:
    backup = {"plan_name": "Kitch", UNRESOLVED_BLOCKS: [NO_KEY_BLOCK]}

    refused, notify = _run_restore(backup, logged_in=True, **COPY)
    accepted, _ = _run_restore(backup, logged_in=True, accept_unverified_blocks=True, **COPY)

    refused.login.assert_not_awaited()
    assert "accept_unverified_blocks" in notify.call_args.args[1]
    assert "omit_unresolved_blocks" not in notify.call_args.args[1]
    accepted.restore_as_copy.assert_awaited_once()
    assert accepted.restore_as_copy.await_args.args[4] is backup  # nothing to leave out: the very snapshot
    assert backup_service._TITLE_RESTORE_OMITTED not in _notification_titles(_build_copy(backup))


def test_a_backup_without_a_missing_block_is_restored_as_it_is() -> None:
    backup = {"plan_name": "Kitch"}

    api, _notify = _run_restore(backup, logged_in=True, **COPY)

    assert api.restore_as_copy.await_args.args[4] is backup


def _omitted_blocks(count: int) -> list[dict[str, Any]]:
    return [
        {"element": str(n), "name": "", "ref_id": 23, "key": None, "reason": "missing", "connections": 0, "unfed": []}
        for n in range(1, count + 1)
    ]


def _warn_omitted(omitted: list[dict[str, Any]], **kwargs: Any) -> MagicMock:
    values = {
        "server_id": "iosrv1",
        "fub_id": 42,
        "plan_name": "Kitch",
        "copy_name": "Copy",
        "copy_fub_id": 77,
        "backup": ("auto", 0),
        "auto_start": False,
        **kwargs,
    }
    with patch.object(backup_service.persistent_notification, "async_create") as notify:
        backup_service._warn_blocks_omitted(MagicMock(), {OMITTED_BLOCKS: omitted}, **values)
    return notify


def _notice_id(**identity: Any) -> str:
    return _warn_omitted(_omitted_blocks(1), **identity).call_args.kwargs["notification_id"]


def test_the_notice_names_the_first_blocks_and_the_log_all_of_them(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        notify = _warn_omitted(_omitted_blocks(12))

    message = notify.call_args.args[1]
    assert message.count("\n- element ") == backup_service._OMITTED_NOTICE_LINES
    assert "… and 2 more (see log)" in message
    assert "element 12:" in caplog.text
    assert "element 12:" not in message


@pytest.mark.parametrize(("count", "more"), [(10, None), (11, "… and 1 more (see log)")])
def test_the_notice_truncates_only_beyond_the_limit(count: int, more: str | None) -> None:
    message = _warn_omitted(_omitted_blocks(count)).call_args.args[1]

    assert message.count("\n- element ") == min(count, backup_service._OMITTED_NOTICE_LINES)
    assert (more in message) if more else ("more (see log)" not in message)


@pytest.mark.parametrize(
    "other",
    [
        {"server_id": "iosrv2"},
        {"fub_id": 43},
        {"plan_name": "Kitchen"},
        {"copy_fub_id": 78},
        {"backup": ("change", 0)},
        {"backup": ("auto", 1)},
    ],
    ids=["server", "plan id", "plan name", "copy", "kind", "slot"],
)
def test_the_notice_is_one_per_copy_of_a_backup(other: dict[str, Any]) -> None:
    assert _notice_id(**other) != _notice_id()


def test_a_copy_that_took_the_name_of_a_renamed_copy_has_a_notice_of_its_own() -> None:
    # copy 77 was renamed meanwhile, copy 78 got its old name: the name must not tie the notices together
    renamed = _notice_id(copy_name="Copy", copy_fub_id=77)

    assert _notice_id(copy_name="Copy", copy_fub_id=78) != renamed
    assert _notice_id(copy_name="Other name", copy_fub_id=77) == renamed  # the copy is its plan id


def test_the_notice_id_keeps_the_parts_of_a_backup_apart() -> None:
    # joined with underscores, both would be "iosrv_1_2_x_auto_0"
    first = _notice_id(server_id="iosrv", fub_id=1, plan_name="2_x")
    second = _notice_id(server_id="iosrv_1", fub_id=2, plan_name="x")

    assert first != second
    assert re.fullmatch(NOTICE_ID_PREFIX + "[0-9a-f]{24}", first)


def test_the_notice_id_of_a_backup_is_pinned() -> None:
    # A changed format would leave the notices of earlier restores standing next to the new ones.
    assert _notice_id() == NOTICE_ID_PREFIX + GOLDEN_NOTICE_DIGEST


def test_a_rerun_for_the_same_copy_replaces_its_notice() -> None:
    first = _warn_omitted(_omitted_blocks(1), auto_start=False)
    second = _warn_omitted(_omitted_blocks(2), auto_start=True)

    assert first.call_args.kwargs["notification_id"] == second.call_args.kwargs["notification_id"]
    assert first.call_args.args[1] != second.call_args.args[1]


def test_the_notice_names_the_copy_and_its_source() -> None:
    message = _warn_omitted(_omitted_blocks(1), copy_name="Kitch copy").call_args.args[1]

    assert "The copy 'Kitch copy' of 'Kitch' is built without" in message


def test_a_snapshot_that_left_nothing_out_warns_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=backup_service.__name__):
        notify = _warn_omitted([])

    notify.assert_not_called()
    assert not caplog.records


def test_a_copy_that_left_nothing_out_leaves_the_notice_of_an_earlier_copy_standing() -> None:
    # the earlier copy still lacks its blocks: the clean run neither posts nor takes anything down
    with (
        patch.object(backup_service.persistent_notification, "async_create") as notify,
        patch.object(backup_service.persistent_notification, "async_dismiss") as dismiss,
    ):
        backup_service._warn_blocks_omitted(
            MagicMock(), {OMITTED_BLOCKS: []}, "iosrv1", 42, "Kitch", "Copy 2", 78, ("auto", 0), False
        )

    notify.assert_not_called()
    dismiss.assert_not_called()


@pytest.mark.parametrize(("omitted", "status"), [([], "OK"), ([{"element": "7"}], "PARTIAL")])
def test_a_copy_without_blocks_is_reported_as_partial(omitted: list[dict[str, Any]], status: str) -> None:
    snapshot = {"elements": {"1": {}}, "connections": {}, OMITTED_BLOCKS: omitted}

    settings = {"included": False, "failed": 0, "unmapped": 0}

    assert backup_service._new_plan_status(snapshot, 1, 0, [], settings, ModuleConfigRestore(None)) == status


def test_the_result_of_a_copy_says_how_many_blocks_were_left_out() -> None:
    result = _build_copy(_cut_backup()).call_args

    assert "Left out: 1 logic block(s) that Comexio no longer has (or has more than one of), with" in result.args[1]


def test_the_result_of_a_copy_that_left_nothing_out_says_nothing_about_it() -> None:
    result = _build_copy({"plan_name": "Kitch", "elements": {"1": {}}, "connections": {}}).call_args

    assert result.kwargs["title"] == "Function Plan Restore — OK"
    assert "Left out" not in result.args[1]


@pytest.mark.parametrize(("cut", "count"), [(True, 1), (False, 0)], ids=["blocks left out", "nothing left out"])
def test_the_info_log_of_a_copy_counts_the_omitted_blocks(
    cut: bool, count: int, caplog: pytest.LogCaptureFixture
) -> None:
    snapshot = _cut_backup() if cut else {"plan_name": "Kitch"}

    with caplog.at_level(logging.INFO, logger=backup_service.__name__):
        _build_copy(snapshot)

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("Function Plan Restore (copy)"))
    assert f" omitted={count} " in line


@pytest.mark.parametrize(
    ("lacks_a_block", "data", "started"),
    [
        (True, {}, False),
        (True, {"auto_start": True}, True),
        (True, {"auto_start": False}, False),
        (True, {"auto_start": "true"}, True),
        (True, {"auto_start": "false"}, False),
        (False, {}, True),
    ],
    ids=[
        "held back",
        "asked for by name",
        "switched off",
        "asked for as text",
        "switched off as text",
        "nothing left out",
    ],
)
def test_a_copy_that_lacks_blocks_is_not_started_unless_the_call_says_so(
    lacks_a_block: bool, data: dict[str, Any], started: bool, caplog: pytest.LogCaptureFixture
) -> None:
    snapshot = _backup_resolved_against(WITHOUT_NOT_BLOCK) if lacks_a_block else {"plan_name": "Kitch"}

    with caplog.at_level(logging.INFO, logger=backup_service.__name__):
        api, _notify = _run_restore(snapshot, logged_in=True, **COPY, **data)

    assert api.restore_as_copy.await_args.args[-1] is started
    # only a copy that was held back says so in the log
    assert ("the copy lacks logic blocks, so it is not started" in caplog.text) is (lacks_a_block and not data)


def test_the_result_says_why_a_copy_that_lacks_blocks_was_not_started() -> None:
    held_back = _build_copy(_cut_backup(), auto_start=False).call_args.args[1]
    asked_for = _build_copy({"plan_name": "Kitch"}, auto_start=False).call_args.args[1]

    assert "the copy lacks logic blocks — check it" in held_back
    assert "auto-start disabled for this restore" not in held_back
    assert "auto-start disabled for this restore" in asked_for


def test_the_result_of_a_copy_that_lacks_blocks_names_the_off_switch_too() -> None:
    # a call that passed auto_start: false lands here as well as one that was held back
    line = backup_service._new_plan_activation_line(None, False, lacks_blocks=True)

    assert "auto-start is off and the copy lacks logic blocks" in line


def test_a_flag_that_changes_nothing_leaves_a_trace(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=backup_service.__name__):
        _run_restore({"plan_name": "Kitch"}, logged_in=True, **COPY)

    assert "no block of this backup was found missing or ambiguous — nothing is left out" in caplog.text
    assert "could not be checked" not in caplog.text


def test_a_flag_on_a_backup_that_could_not_be_checked_says_so(caplog: pytest.LogCaptureFixture) -> None:
    unchecked = {"plan_name": "Kitch", BLOCK_IDS_UNCHECKED: UNCHECKED_NO_CATALOG}

    with caplog.at_level(logging.INFO, logger=backup_service.__name__):
        _run_restore(unchecked, logged_in=True, **COPY)

    assert "could not be checked (keys or catalog unavailable) — nothing is left out" in caplog.text
    assert "found missing or ambiguous" not in caplog.text


def test_a_flag_sent_as_text_is_read_as_a_boolean() -> None:
    backup = _backup_resolved_against(WITHOUT_NOT_BLOCK)

    api, notify = _run_restore(
        backup, logged_in=True, as_copy=True, new_plan_name="Copy", omit_unresolved_blocks="false"
    )

    api.login.assert_not_awaited()
    assert "Restore refused" in notify.call_args.args[1]


def test_a_mix_of_a_missing_and_an_unknown_block_still_needs_the_opt_in() -> None:
    backup = _backup_resolved_against(WITHOUT_NOT_BLOCK)
    mixed = {**backup, UNRESOLVED_BLOCKS: [*backup[UNRESOLVED_BLOCKS], {**NO_KEY_BLOCK, "element": "5"}]}

    refused, notify = _run_restore(mixed, logged_in=True, **COPY)
    accepted, _ = _run_restore(mixed, logged_in=True, accept_unverified_blocks=True, **COPY)

    refused.login.assert_not_awaited()
    assert "accept_unverified_blocks" in notify.call_args.args[1]
    assert "omit_unresolved_blocks" not in notify.call_args.args[1]
    built = accepted.restore_as_copy.await_args.args[4]
    assert "7" not in built["elements"]  # the missing block is left out ...
    assert "5" in built["elements"]  # ... the unknown one stays


# ---------------------------------------------------------------------------
# block_check: what the plan card's restore dialog explains
# ---------------------------------------------------------------------------


def test_an_unverified_snapshot_is_read_with_its_problems(snapshot: dict[str, Any]) -> None:
    del snapshot["connections"]["13"]  # the Nicht's only wire
    snapshot[SNAPSHOT_KEYS_SOURCE] = SOURCE_BACKFILLED_UNVERIFIED

    resolved = resolve_block_ids(snapshot, FUB_BASE)

    check = block_check(resolved)
    assert check is not None
    assert check["status"] == CHECK_UNVERIFIED
    assert "element 7: no wire to check the block against" in check["problems"]
    assert UNVERIFIED_BLOCK_PROBLEMS not in snapshot  # the stored snapshot stays untouched
    assert resolved["hash"] == snapshot["hash"]  # no id moved


def test_an_unverified_snapshot_is_checked_with_todays_ids(snapshot: dict[str, Any]) -> None:
    snapshot[SNAPSHOT_KEYS_SOURCE] = SOURCE_BACKFILLED_UNVERIFIED
    snapshot["connections"]["90"] = _wire((2, 0), (7, 1))  # one input too many for the Nicht

    resolved = resolve_block_ids(snapshot, SHIFTED)

    assert _ref_id(resolved, "7") == 24
    assert resolved[UNVERIFIED_BLOCK_PROBLEMS] == implausible_block_wiring(
        resolved["elements"], snapshot["connections"], SHIFTED
    )
    assert any("input 1 beyond the not block's inputs" in p for p in resolved[UNVERIFIED_BLOCK_PROBLEMS])
    assert resolved["hash"] == plan_hash(resolved)


@pytest.mark.parametrize(
    ("snapshot_fields", "expected"),
    [
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_CAPTURED}, None),
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED}, None),
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_PLAUSIBLE}, {"status": CHECK_PLAUSIBLE, "problems": []}),
        (
            {UNRESOLVED_BLOCKS: [MISSING_BLOCK, NO_KEY_BLOCK]},
            {
                "status": CHECK_UNRESOLVED,
                "problems": [
                    "element 7: block id 23 (not/d/d): no block of this kind exists on Comexio today "
                    "(app or firmware removed it?)"
                ],
            },
        ),
        (
            {UNRESOLVED_BLOCKS: [NO_KEY_BLOCK]},
            {
                "status": CHECK_UNVERIFIED,
                "problems": [
                    "element 7: block id 23 (no key): the block was unknown to the block catalog when the "
                    "backup was taken"
                ],
            },
        ),
        (
            {BLOCK_IDS_UNCHECKED: UNCHECKED_NO_CATALOG},
            {
                "status": CHECK_UNVERIFIED,
                "problems": ["Comexio's block catalog could not be verified in the last poll"],
            },
        ),
        (
            # A plausible backup is unverified while it cannot be checked at all.
            {SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_PLAUSIBLE, BLOCK_IDS_UNCHECKED: UNCHECKED_NO_KEYS},
            {
                "status": CHECK_UNVERIFIED,
                "problems": ["the block ids of this backup have not been checked yet (wait for the next backup cycle)"],
            },
        ),
        (
            {UNRESOLVED_BLOCKS: [{**MISSING_BLOCK, "reason": REASON_AMBIGUOUS}]},
            {
                "status": CHECK_UNRESOLVED,
                "problems": ["element 7: block id 23 (not/d/d): several blocks on Comexio today match it"],
            },
        ),
        (
            # Today's catalog finds nothing wrong any more: the backfill verdict still needs a reason.
            {SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_UNVERIFIED, UNVERIFIED_BLOCK_PROBLEMS: []},
            {
                "status": CHECK_UNVERIFIED,
                "problems": ["the wiring of this backup did not fit the blocks when its block ids were derived"],
            },
        ),
    ],
    ids=[
        "captured",
        "backfilled",
        "plausible",
        "unresolved",
        "no key",
        "no catalog",
        "plausible but unchecked",
        "ambiguous",
        "unverified without problems",
    ],
)
def test_block_check_tells_how_far_the_block_ids_can_be_trusted(
    snapshot_fields: dict[str, Any], expected: dict[str, Any] | None
) -> None:
    assert block_check({"elements": {}, **snapshot_fields}) == expected


def test_the_backup_selector_reads_the_check_from_the_caches(stores: dict[str, Any], snapshot: dict[str, Any]) -> None:
    unverified = {**copy.deepcopy(snapshot), SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_UNVERIFIED}
    del unverified["connections"]["13"]
    stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"] = {"1": {"Lights": [unverified, snapshot]}}
    catalog = SimpleNamespace(fub_base_sync=MagicMock(return_value=FUB_BASE))
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    asyncio.run(manager._async_ensure_loaded())

    check = manager.block_check_sync("auto", 1, "Lights", 0)

    assert check is not None
    assert check["status"] == CHECK_UNVERIFIED
    assert manager.block_check_sync("auto", 1, "Lights", 1) is None  # captured: exact
    assert manager.block_check_sync("auto", 1, "Lights", 2) is None  # no such slot
    catalog.fub_base_sync.return_value = {}  # no verified catalog right now
    assert manager.block_check_sync("auto", 1, "Lights", 1) == {
        "status": CHECK_UNVERIFIED,
        "problems": ["Comexio's block catalog could not be verified in the last poll"],
    }


def test_the_backup_selector_check_offers_to_leave_out_a_block_that_is_gone(
    stores: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"] = {"1": {"Lights": [snapshot]}}
    gone = {"5": OR, "40": ADD}  # the Nicht block is gone
    catalog = SimpleNamespace(
        fub_base_sync=MagicMock(return_value=gone), async_get_fub_base=AsyncMock(return_value=(gone, CHANGED_AT))
    )
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    asyncio.run(manager._async_ensure_loaded())

    check = manager.block_check_sync("auto", 1, "Lights", 0)

    assert check is not None
    assert check["status"] == CHECK_UNRESOLVED
    assert len(check["omit"]["blocks"]) == 1
    assert check["omit"]["then"] is None
    # what the card hands back as expected_hash is the hash the restore's own lookup sees
    restored_from = asyncio.run(manager.async_get_snapshot("auto", 1, "Lights", 0))
    assert restored_from is not None
    assert check["omit"]["snapshot_hash"] == snapshot_identity(restored_from)


def test_the_backup_selector_check_is_computed_once_per_state(stores: dict[str, Any], snapshot: dict[str, Any]) -> None:
    """The selector's attributes are read on every webhook push: the check must not be redone each time."""
    legacy = {k: v for k, v in snapshot.items() if k not in (SNAPSHOT_KEYS, SNAPSHOT_KEYS_SOURCE)}
    stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"] = {"1": {"Lights": [legacy]}}
    catalog = SimpleNamespace(fub_base_sync=MagicMock(return_value=FUB_BASE))
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, catalog)
    asyncio.run(manager._async_ensure_loaded())
    stored = manager._stored_snapshot("auto", 1, "Lights", 0)
    assert stored is not None

    with patch.object(backup_module, "resolve_block_ids", wraps=resolve_block_ids) as resolve:
        before_backfill = [manager.block_check_sync("auto", 1, "Lights", 0) for _ in range(3)]
        backfill_block_keys(stored, FUB_BASE, CHANGED_AT)  # the backup cycle fills the keys in place
        after_backfill = manager.block_check_sync("auto", 1, "Lights", 0)
        catalog.fub_base_sync.return_value = dict(FUB_BASE)  # a catalog update replaces the dict
        manager.block_check_sync("auto", 1, "Lights", 0)

    assert resolve.call_count == 3
    assert before_backfill[0] is not None
    assert before_backfill == [before_backfill[0]] * 3
    assert before_backfill[0]["status"] == CHECK_UNVERIFIED  # not backfilled yet
    assert after_backfill is None  # captured after the last id change: exact


def test_the_backup_selector_check_is_kept_without_a_catalog(stores: dict[str, Any], snapshot: dict[str, Any]) -> None:
    """No verified catalog is a lasting state too: the empty fallback must not defeat the memo."""
    stores[f"{DOMAIN}_logikplan_auto_{SERVER_ID}"] = {"1": {"Lights": [snapshot]}}
    manager = FunctionPlanBackupManager(MagicMock(), SERVER_ID, None)
    asyncio.run(manager._async_ensure_loaded())

    with patch.object(backup_module, "resolve_block_ids", wraps=resolve_block_ids) as resolve:
        checks = [manager.block_check_sync("auto", 1, "Lights", 0) for _ in range(3)]

    assert resolve.call_count == 1
    assert checks == [checks[0]] * 3


@pytest.mark.parametrize(
    ("snapshot_fields", "accept", "warning"),
    [
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_UNVERIFIED}, True, "restoring unverified block ids (accepted)"),
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_BACKFILLED_PLAUSIBLE}, False, "block ids derived from today's catalog"),
        ({SNAPSHOT_KEYS_SOURCE: SOURCE_CAPTURED}, True, None),
    ],
    ids=["accepted unverified", "plausible", "captured"],
)
def test_a_restore_on_inexact_block_ids_leaves_a_warning(
    caplog: pytest.LogCaptureFixture, snapshot_fields: dict[str, Any], accept: bool, warning: str | None
) -> None:
    with caplog.at_level("WARNING", logger=backup_service.__name__):
        backup_service._log_block_ids_trust({"elements": {}, **snapshot_fields}, "Kitch", accept)

    messages = [record.getMessage() for record in caplog.records]
    if warning is None:
        assert messages == []
    else:
        assert len(messages) == 1
        assert warning in messages[0]


AUTO_ENTRY = {"kind": "auto", "slot": 1, "captured_at": "2026-09-10T08:00:00+00:00"}
CHANGE_ENTRY = {"kind": "change", "slot": 1, "captured_at": "2026-09-11T08:00:00+00:00", "operation": "sort"}


def _backup_selector(selected: str, orphan_view: bool, block_check_sync: MagicMock) -> Any:
    entity = select_module.ComexioPlanBackupSelectEntity.__new__(select_module.ComexioPlanBackupSelectEntity)
    entity._selected = selected
    entity._last_orphan = None
    entity._orphan_plans = []
    orphan_row = ("Old (ID 9) — 1 backups", {"fub_id": 9, "plan_name": "Old", "kind": "change", "slot": 0})
    entity.coordinator = SimpleNamespace(
        _restore_lock=asyncio.Lock(),
        orphaned_plans_view_active=lambda: orphan_view,
        orphaned_backup_options=lambda: [orphan_row] if selected != "none" else [],
        orphaned_backup_choice=lambda label: orphan_row[1] if label == orphan_row[0] else None,
        get_active_function_plan_fub_id=lambda: 1,
        api=SimpleNamespace(fub_data={"1": {"Name": "Lights"}}),
        function_plan_backup=SimpleNamespace(
            plan_backups_for_identity_sync=lambda _fub_id, _name: [AUTO_ENTRY, CHANGE_ENTRY],
            block_check_sync=block_check_sync,
        ),
    )
    return entity


@pytest.mark.parametrize(
    ("orphan_view", "pick_backup", "expected_call"),
    [
        (False, True, ("change", 1, "Lights", 1)),
        (False, False, None),  # Live: nothing to restore
        (True, True, ("change", 9, "Old", 0)),
        (True, False, None),  # deleted-plans view without a chosen row
    ],
    ids=["plan backup", "live", "deleted plan", "deleted plans view, nothing chosen"],
)
def test_the_backup_selector_shows_the_chosen_backups_check(
    orphan_view: bool, pick_backup: bool, expected_call: tuple | None
) -> None:
    check = {"status": CHECK_UNVERIFIED, "problems": []}
    block_check_sync = MagicMock(return_value=check)
    label = "Old (ID 9) — 1 backups" if orphan_view else backup_module.format_backup_label(CHANGE_ENTRY)
    unpicked = "none" if orphan_view else select_module.LIVE_BACKUP_OPTION
    entity = _backup_selector(label if pick_backup else unpicked, orphan_view, block_check_sync)

    attrs = entity.extra_state_attributes

    if expected_call is None:
        assert attrs["block_check"] is None
        block_check_sync.assert_not_called()
    else:
        assert attrs["block_check"] == check
        block_check_sync.assert_called_once_with(*expected_call)
