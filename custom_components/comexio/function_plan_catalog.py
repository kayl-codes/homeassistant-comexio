# Version: 0.8.1
"""Persistent cache of Comexio's Function Plan element/block-type catalog.

Comexio's admin config page ($FubTypes / $FubModules["5"] / $FubBaseI18N, already
scraped generically by ComexioAPI.get_raw_config()) exposes the full catalog of
element types and "fubBase" logic-block templates (Oder/Und/Nicht/+/-/:/*/...).
This catalog can grow with firmware updates, so it is extracted, sanity-checked and
persisted once per poll cycle (only written on actual change) to serve as a stable
data source for future analyses/rebuild features — no extra HTTP round-trip needed,
since get_raw_config() already fetches this page every cycle for markers/IOs.

Also cached: $FubModules["4"] (timeModule instances — e.g. Einschaltwischer/
Ausschaltverzögerung used in plans like "Zeit Pläne u. Funktionen") and $FubModules["3"]
(timeFunction instances — Comexio's own I18N calls these "Kalenderfunktionen", the
Sonnenaufgang/Sonnenuntergang/Dämmerung/Wochentag triggers shown as C1, C2, ... in
Studio). Unlike the fubBase catalog these are user-configured plan elements, not a
firmware template list, so they follow different persistence rules (see time_modules/
calendar_functions handling below).

NOT cached: constants (type 16) — their value lives directly in the plan element's own
"name" field (reference.ref_id is always 0, and $FubModules["16"] is empty on a live
server), verified against live backup snapshots. There is nothing to look up here.

The persisted catalog is stamped with Comexio's own firmware/frontend version
(extracted from static asset paths, e.g. "/11.0.2/js/cmb_admin.js" — Comexio doesn't
expose a version as a JS var) so a future consumer can tell which firmware state a
cached catalog reflects, and correlate it against the same stamp on plan backup
snapshots (function_plan_backup.py).
"""

from collections import Counter
import copy
import logging
from typing import Any

from aiocomexio.reference_catalog import KIND_FUB_BASE, fub_base_key, load_reference_catalogs
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, one_line
from .function_plan_block_keys import NO_FUB_BASE, block_ids_changed, catalog_entry_key

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# Category Comexio gives the blocks a user builds himself ("in-app" blocks). Unlike the firmware's
# blocks they come and go whenever the user builds or deletes one, on any firmware.
IN_APP_CATEGORY = "inapp"
# Seen on a live Comexio: the one-input entries of autogrow blocks (Oder, Und) were listed with ids of
# their own after the in-app blocks and later gone again, on unchanged firmware. That Comexio creates
# them when a plan needs one is inferred from that, so only this one form counts as such a variant.
VARIANT_INPUTS = 1
DROPPED_LOGGED_BLOCKS = 10  # how many dropped blocks one log line names


def _module_group(fub_modules: dict[str, Any], type_id: str) -> dict[str, Any]:
    """Return $FubModules[type_id], normalized to {} when Comexio serializes an empty
    group as a JSON array (`[]`) instead of an object — observed live for unused groups.
    """
    group = fub_modules.get(type_id, {})
    return group if isinstance(group, dict) else {}


def _extract_fub_base_catalog(fub_modules: dict[str, Any], fub_base_i18n: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build {ref_id: {name, short_name, display_name, description, in, out, categories, ...}}.

    Source: $FubModules["5"][ref_id].Name is the internal block code (e.g. "or"),
    which is the lookup key into $FubBaseI18N for the human-readable fields.
    Entries missing a Name or without an I18N match are skipped individually rather
    than failing the whole extraction.

    Geometry fields (for the SVG renderer, aiocomexio.function_plan.render): "width" is Comexio's
    canvas width in block units (1=narrow Oder/Nicht, 2=Auswahl, 3=Smart-Lighting —
    NOT pixels), "n_in"/"n_out" the exact port count of THIS block variant (the four
    "or" entries are 2/3/4/5-input variants sharing one I18N text), "autogrow" the
    maximum the input count may grow to (0 = fixed). "in_types"/"out_types" list each
    port's data type in Pos order (Comexio Type field: 0=digital, 1=analog) — the
    renderer draws them as triangle vs. circle glyphs like Comexio Studio.
    "in_hide"/"out_hide" are the port positions Studio collapses by default
    (auto_hide) — the renderer omits those rows unless a hidden port is wired.
    """
    catalog: dict[str, dict[str, Any]] = {}
    for ref_id, entry in _module_group(fub_modules, "5").items():
        name = entry.get("Name")
        if not name:
            continue
        i18n = fub_base_i18n.get(name)
        if i18n is None:
            continue
        catalog[ref_id] = {
            "name": name,
            # Stable across id shifts — backups freeze it per block id (function_plan_block_keys).
            "key": fub_base_key(entry),
            "short_name": i18n.get("short_name"),
            "display_name": i18n.get("name"),
            "description": i18n.get("description"),
            "in": i18n.get("in", {}),
            "out": i18n.get("out", {}),
            "categories": entry.get("categories", []),
            "width": entry.get("Width"),
            "height": entry.get("Height"),
            "autogrow": entry.get("Autogrow"),
            "n_in": len(entry.get("input") or []),
            "n_out": len(entry.get("output") or []),
            "in_types": _port_types(entry.get("input")),
            "out_types": _port_types(entry.get("output")),
            "in_hide": _auto_hide_positions(entry, "in"),
            "out_hide": _auto_hide_positions(entry, "out"),
        }
    return catalog


def _try_int(value: Any) -> int | None:
    """Best-effort int conversion — non-numeric values from Comexio are dropped instead
    of raising, since one malformed port/position must not abort catalog extraction.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _auto_hide_positions(entry: dict[str, Any], side: str) -> list[int]:
    """Port positions Studio hides while a block is collapsed ('Alles anzeigen' off).

    Source: fubBase "auto_hide": {"in": [7, 8, ...], "out": [5, 6]} — matches the
    'autohide' pin class in the Studio DOM. PHP serializes an empty mapping as a
    JSON array, hence the isinstance guard.
    """
    auto_hide = entry.get("auto_hide")
    if not isinstance(auto_hide, dict):
        return []
    return [pos for pos in (_try_int(raw) for raw in auto_hide.get(side) or []) if pos is not None]


def _port_types(ports: list[dict[str, Any]] | None) -> list[int]:
    """Port data types in Pos order (0=digital, 1=analog; Comexio's per-port Type field)."""
    sorted_ports = sorted(ports or [], key=lambda p: _try_int(p.get("Pos")) or 0)
    return [_try_int(port.get("Type")) or 0 for port in sorted_ports]


def _to_bool_flag(value: Any) -> bool:
    """Normalize a Comexio boolean-ish flag — numeric-string values like "0"/"1" are
    compared as integers so "0" isn't misread as truthy by a plain bool() cast.
    """
    as_int = _try_int(value)
    return bool(as_int) if as_int is not None else bool(value)


def _extract_time_modules(fub_modules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build {ref_id: {name, kind, t1, t2}} from $FubModules["4"].

    These are user-configured timer instances (e.g. Einschaltwischer/Ausschaltverzögerung),
    analogous to Markers rather than a firmware catalog — "kind" (Comexio's "Type" field,
    e.g. "on_delayed"/"off_delayed") is the only part with a fixed vocabulary, "name"/"t1"/
    "t2" are per-instance user configuration that legitimately shrinks when a timer is deleted.
    """
    return {
        ref_id: {
            "name": entry.get("Name"),
            "kind": entry.get("Type"),
            "t1": entry.get("T1"),
            "t2": entry.get("T2"),
        }
        for ref_id, entry in _module_group(fub_modules, "4").items()
    }


def _extract_calendar_functions(fub_modules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build {ref_id: {name, active, freq, by_day}} from $FubModules["3"].

    User-configured calendar-trigger instances (Sonnenaufgang/-untergang, Dämmerung,
    Wochentag-Zeitpläne — Comexio's I18N key is "timeFunction", Studio shows them as
    C1, C2, ...), analogous to Markers rather than a firmware catalog. "freq" is Comexio's
    raw vocabulary (e.g. "SUN_RISE"/"WEEKLY") — translated to a display label by the
    renderer, not here (catalog.py stores raw data, same convention as time_modules'
    untranslated "kind"). "Start"/"End"/"DtEnd" are deliberately NOT extracted: for
    astro-based Freq values they carry a fixed sentinel epoch identical across every
    instance (not a per-instance offset), so there is no reliable way to derive Studio's
    "Startversatz"/"Beenden an" dialog fields from them without risking a wrong value —
    better to omit than to guess.
    """
    return {
        ref_id: {
            "name": entry.get("Name"),
            "active": _to_bool_flag(entry.get("Active")),
            "freq": entry.get("Freq"),
            "by_day": entry.get("ByDay"),
        }
        for ref_id, entry in _module_group(fub_modules, "3").items()
    }


KIND_IN_APP = "in-app"
KIND_VARIANT = "variant"
KIND_FIRMWARE = "firmware"


def _is_in_app(entry: dict[str, Any]) -> bool:
    categories = entry.get("categories")
    return isinstance(categories, list | tuple) and IN_APP_CATEGORY in categories


def _is_reference_block(entry: dict[str, Any], reference_keys: frozenset[str]) -> bool:
    """True for a block aiocomexio's reference catalog lists as the firmware's own; a user-built one never is."""
    return not _is_in_app(entry) and catalog_entry_key(entry) in reference_keys


def _block_kind(entry: dict[str, Any], families: set[str | None], reference_keys: frozenset[str]) -> str:
    """in-app (user-built), variant (the VARIANT_INPUTS entry of an autogrow block whose name is
    still listed, see there) or firmware. What the reference catalog lists is firmware, whatever its shape.
    """
    if _is_in_app(entry):
        return KIND_IN_APP
    if _is_reference_block(entry, reference_keys):
        return KIND_FIRMWARE
    can_grow = (_try_int(entry.get("autogrow")) or 0) > 0
    if can_grow and _try_int(entry.get("n_in")) == VARIANT_INPUTS and entry.get("name") in families:
        return KIND_VARIANT
    return KIND_FIRMWARE


def _families(catalog: dict[str, Any]) -> set[str | None]:
    return {entry.get("name") for entry in catalog.values()}


def _dropped_blocks(
    old_base: dict[str, Any], new_base: dict[str, Any], reference_keys: frozenset[str]
) -> list[dict[str, Any]]:
    """The entries of the cached catalog that the new one lacks.

    Compared by key, not by id: ids shift when blocks are added or removed, so the id of a kept
    block can differ and a deleted block's id can be taken by another. A key two entries share is
    kept as often as the new catalog has it; the entries left over are the dropped ones, the
    in-app and variant entries matched first, so a doubtful case counts against the firmware blocks.
    """
    families = _families(new_base)
    left = Counter(catalog_entry_key(entry) for entry in new_base.values())
    dropped: list[dict[str, Any]] = []
    for entry in sorted(
        old_base.values(), key=lambda block: _block_kind(block, families, reference_keys) == KIND_FIRMWARE
    ):
        key = catalog_entry_key(entry)
        if left[key] > 0:
            left[key] -= 1
        else:
            dropped.append(entry)
    return dropped


def _skipped_block_keys(
    fub_modules: dict[str, Any], fub_base_i18n: dict[str, Any], old_base: dict[str, Any]
) -> set[str | None]:
    """Keys of the blocks Comexio still lists in $FubModules["5"] that _extract_fub_base_catalog left out.

    A listed entry without a text in FubBaseI18N is told by its own key. One without a Name has no
    key; where the cached catalog has a block under that id, it counts as that block. Both are still
    there, only unreadable this time.
    """
    skipped: set[str | None] = set()
    for ref_id, entry in _module_group(fub_modules, "5").items():
        if not (name := entry.get("Name")):
            if cached := old_base.get(ref_id):
                skipped.add(catalog_entry_key(cached))
        elif fub_base_i18n.get(name) is None:
            skipped.add(fub_base_key(entry))
    return skipped


def _describe_dropped(
    dropped: list[dict[str, Any]],
    skipped_keys: set[str | None],
    new_base: dict[str, Any],
    reference_keys: frozenset[str],
) -> str:
    """What a catalog lacks, for the log: counts by kind and the keys, the ones that keep
    the guard up (firmware, or still listed but unreadable) first.
    """
    families = _families(new_base)
    kinds = Counter(_block_kind(entry, families, reference_keys) for entry in dropped)
    unreadable = sum(catalog_entry_key(entry) in skipped_keys for entry in dropped)
    ordered = sorted(
        (
            _block_kind(entry, families, reference_keys) != KIND_FIRMWARE
            and catalog_entry_key(entry) not in skipped_keys,
            key,
        )
        for entry in dropped
        if (key := one_line(catalog_entry_key(entry)))
    )
    keys = ", ".join(key for _harmless, key in ordered[:DROPPED_LOGGED_BLOCKS])
    if (more := len(ordered) - DROPPED_LOGGED_BLOCKS) > 0:
        keys = f"{keys} and {more} more"
    return (
        f"{kinds[KIND_FIRMWARE]} {KIND_FIRMWARE}, {kinds[KIND_IN_APP]} {KIND_IN_APP}, "
        f"{kinds[KIND_VARIANT]} {KIND_VARIANT}, "
        f"of these {unreadable} still listed but unreadable: {keys}"
    )


def _only_on_demand(
    dropped: list[dict[str, Any]],
    skipped_keys: set[str | None],
    new_base: dict[str, Any],
    reference_keys: frozenset[str],
) -> bool:
    """True when something is dropped and all of it is a block Comexio builds or removes on demand.

    That is a user-built block or a generated variant of an autogrow block whose family is still
    listed (see _block_kind). A dropped block whose key the extraction merely skipped (see
    _skipped_block_keys) was not removed: that is a partial read, and it stays guarded.
    """
    families = _families(new_base)
    return bool(dropped) and all(
        _block_kind(entry, families, reference_keys) != KIND_FIRMWARE and catalog_entry_key(entry) not in skipped_keys
        for entry in dropped
    )


class FunctionPlanCatalogManager:
    """Cache the Comexio element/block-type catalog, refreshed opportunistically each poll."""

    def __init__(self, hass: HomeAssistant, server_id: str) -> None:
        self._hass = hass
        self._server_id = server_id
        # Keys of aiocomexio's reference catalog, None until the first update loaded them.
        self._reference_keys: frozenset[str] | None = None
        # Storage key keeps the legacy "logikplan" spelling — renaming it would discard
        # the catalog already persisted under .storage/.
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}_logikplan_catalog_{server_id}")
        # Always a dict — persistence failures fall back to an empty in-memory catalog
        # instead of raising, per this class's "never raises" contract.
        self._data: dict[str, Any] = {}
        self._loaded = False
        # Throttles the shrink-guard warnings below to once per episode instead of once
        # per poll, since a partial/logged-out scrape can persist for a while.
        self._shrink_warned = False
        # Same throttle idea for the missing-Fub*-vars debug log below.
        self._missing_vars_logged = False
        # True only while the last poll's fubBase passed every guard below: a kept (skipped or
        # shrink-guarded) catalog may name shifted block ids, so backups must not trust it.
        self._fub_base_verified = False

    async def _async_ensure_loaded(self) -> None:
        if self._loaded:
            return
        try:
            loaded = await self._store.async_load()
        except (HomeAssistantError, OSError):
            # Narrowed to storage/IO failures (disk, permissions, JSON decode — the last
            # wrapped as HomeAssistantError by HA's storage helper) so a real bug in this
            # class still surfaces instead of being silently absorbed here.
            # Give up on this file for the session (rather than retrying every poll and
            # spamming the log) — an empty in-memory catalog is a safe permanent fallback.
            _LOGGER.exception(
                "[%s] Function Plan catalog: failed to load persisted catalog — "
                "falling back to empty in-memory catalog",
                self._server_id,
            )
            self._loaded = True
            return
        if loaded is None:
            # No file yet (first run) — empty catalog is the correct, permanent state.
            self._loaded = True
            return
        if not isinstance(loaded, dict):
            _LOGGER.warning(
                "[%s] Function Plan catalog: persisted catalog has unexpected type %s — "
                "discarding and falling back to empty in-memory catalog for this session",
                self._server_id,
                type(loaded).__name__,
            )
            # Same "give up for the session" contract as the load-exception branch above —
            # a corrupted file would otherwise re-trigger this warning on every poll.
            self._data = {}
            self._loaded = True
            return
        self._data = loaded
        self._loaded = True

    async def _async_reference_keys(self) -> frozenset[str]:
        """Keys of the firmware blocks aiocomexio's reference catalog lists, loaded once.

        Empty when the reference file is unusable (the loader logs that): the guard then judges by
        the two catalogs alone, as it does for a block the reference does not list.
        """
        if self._reference_keys is None:
            catalogs = await self._hass.async_add_executor_job(load_reference_catalogs)
            reference = catalogs.get(KIND_FUB_BASE)
            if reference is None:
                _LOGGER.warning(
                    "[%s] Function Plan catalog: no usable reference list of firmware blocks — until the "
                    "integration is reloaded, a block that goes while the list gets no shorter is not noticed",
                    self._server_id,
                )
            self._reference_keys = frozenset(reference.entries) if reference else frozenset()
        return self._reference_keys

    def _log_shrink_warning(self, message: str, *args: Any) -> None:
        """Log a shrink-guard hit at WARNING once per episode, then downgrade repeats to
        DEBUG — a partial/logged-out scrape can persist for a while, and re-logging the
        same warning on every poll in the meantime just adds noise.
        """
        log = _LOGGER.debug if self._shrink_warned else _LOGGER.warning
        log(message, *args)
        self._shrink_warned = True

    def _shrink_guard_blocks_update(
        self,
        fub_types: dict[str, Any],
        fub_base: dict[str, Any],
        old_types: dict[str, Any],
        old_base: dict[str, Any],
        comexio_version: str | None,
        old_version: str | None,
        skipped_keys: set[str | None],
        reference_keys: frozenset[str],
    ) -> bool:
        """Return True if a suspicious loss of elements should block this update.

        Shrink guard for fub_types/fub_base only: within the same firmware, the firmware's
        own catalog only grows, so a drop in count more likely means a partial/logged-out page
        scrape than a genuine removal — UNLESS the version stamp itself changed, which
        means a real firmware update was detected and may legitimately have removed or
        consolidated block types. The user's own in-app blocks and the generated variants of autogrow
        blocks come and go on a running firmware: a fubBase that lost only those
        (`_dropped_blocks`, `_only_on_demand`; a block Comexio still lists but whose name or text was
        missing does not count) is a removal, not a partial scrape, and passes — otherwise one deleted block
        would leave the catalog unverified until the count reached its old height again.
        A block the reference catalog lists (`_is_reference_block`) that the cached fubBase had and the
        new one lacks blocks the update on the same firmware whatever the count: a list that swapped it
        for another block is no shorter. The reference is one firmware's snapshot; it cannot hold back
        a catalog for a block it only lists, the cached one must have had it too.
        time_modules is user configuration (like Markers) and legitimately shrinks when the user
        deletes a timer — no guard for it.
        A missing baseline (no stored old_version — catalog persisted before
        version-stamping existed, or first-ever save) or a missing current reading
        (comexio_version is None — transient scrape failure, see api.py's version
        parsing) both mean there's no reliable version comparison to block on, so
        either case counts as a version change too, letting a legitimate post-upgrade
        (or post-scrape-failure) shrink through instead of being incorrectly rejected.
        """
        version_changed = comexio_version is None or old_version is None or comexio_version != old_version
        shrank_types = bool(old_types) and len(fub_types) < len(old_types)
        shrank_base = bool(old_base) and len(fub_base) < len(old_base)
        # Compared whatever the count: a list that swapped one block for another is no shorter.
        dropped = [] if version_changed else _dropped_blocks(old_base, fub_base, reference_keys)
        lost_listed = any(_is_reference_block(entry, reference_keys) for entry in dropped)
        if version_changed and (shrank_types or shrank_base):
            # Debug trail for post-upgrade catalog changes: the guard below only blocks
            # this shrink when the version stamp is unchanged, so record the accepted
            # case too — otherwise a legitimate post-upgrade shrink leaves no log trace.
            _LOGGER.debug(
                "[%s] Function Plan catalog: accepting shrink (FubTypes %d -> %d, fubBase %d -> %d) "
                "because the version stamp changed (%s -> %s)",
                self._server_id,
                len(old_types),
                len(fub_types),
                len(old_base),
                len(fub_base),
                old_version,
                comexio_version,
            )
        if shrank_types and not version_changed:
            self._log_shrink_warning(
                "[%s] Function Plan catalog: new FubTypes count (%d) < cached (%d) — keeping previous catalog",
                self._server_id,
                len(fub_types),
                len(old_types),
            )
            return True
        if shrank_base and _only_on_demand(dropped, skipped_keys, fub_base, reference_keys):
            # Said once per shrink (the shorter catalog becomes the baseline), at INFO: this is the one
            # place a catalog with fewer blocks passes unquestioned, so the blocks must be traceable.
            _LOGGER.info(
                "[%s] Function Plan catalog: blocks gone from Comexio, shorter catalog accepted (fubBase %d -> %d; %s)",
                self._server_id,
                len(old_base),
                len(fub_base),
                _describe_dropped(dropped, skipped_keys, fub_base, reference_keys),
            )
        elif lost_listed or (shrank_base and not version_changed):
            self._log_shrink_warning(
                "[%s] Function Plan catalog: new fubBase (%d blocks, cached %d) lacks blocks — keeping previous "
                "catalog, unverified: backups get no block keys and missing blocks are not checked until "
                "it lists them again or its version changes (missing: %s)",
                self._server_id,
                len(fub_base),
                len(old_base),
                _describe_dropped(dropped, skipped_keys, fub_base, reference_keys),
            )
            return True
        return False

    async def async_update_from_raw_config(self, raw_config: dict[str, Any], comexio_version: str | None) -> None:
        """Extract, validate and persist the catalog if it changed and isn't corrupt.

        comexio_version (ComexioAPI.comexio_version, e.g. "11.0.2") is stamped onto the
        persisted catalog so a future consumer can tell which firmware state a given
        fub_base/time_modules snapshot corresponds to — Comexio updates could in theory
        change block templates, and there's no other way to correlate a plan backup
        (see function_plan_backup.py, same stamp) against "the catalog as it was back then".

        Never raises — a catalog problem must never affect the core marker/IO poll. This
        is the outer boundary of that contract: it delegates to _async_update_from_raw_config
        and turns any unexpected error there into a logged warning instead of propagating,
        so callers (the coordinator's poll loop) don't need their own safety net.

        Deliberately kept broad (`except Exception`, not a narrower tuple like the Store
        I/O handling inside _async_update_from_raw_config): this guards a data-extraction
        pipeline over untrusted, scraped admin-page HTML/JSON, where a malformed field can
        surface as KeyError, TypeError, AttributeError, IndexError or ValueError depending
        on which assumption it violates — no fixed exception tuple would be exhaustive here,
        and this boundary exists specifically to keep any of them from reaching the poll loop.
        """
        self._fub_base_verified = False
        try:
            await self._async_update_from_raw_config(raw_config, comexio_version)
        except Exception:
            _LOGGER.exception(
                "[%s] Function Plan catalog: unexpected error while updating catalog — keeping previous catalog",
                self._server_id,
            )

    async def _async_update_from_raw_config(self, raw_config: dict[str, Any], comexio_version: str | None) -> None:
        fub_types = raw_config.get("FubTypes")
        # PHP serializes an empty mapping as a JSON array (same quirk as _module_group) —
        # normalize so the shrink-guard's len() comparisons and the persisted shape stay a dict.
        if not isinstance(fub_types, dict):
            fub_types = {}
        fub_modules = raw_config.get("FubModules")
        # Same PHP empty-mapping-as-array quirk as fub_types above — _module_group calls
        # .get() on this, so a non-dict here would break the "never raises" contract.
        if not isinstance(fub_modules, dict):
            fub_modules = {}
        fub_base_i18n = raw_config.get("FubBaseI18N")
        # Same PHP empty-mapping-as-array quirk as fub_types above — _extract_fub_base_catalog
        # calls .get() on this, so a non-dict here would break the "never raises" contract.
        if not isinstance(fub_base_i18n, dict):
            fub_base_i18n = {}
        if not fub_types or not fub_modules or not fub_base_i18n:
            # Admin page didn't expose these vars this cycle — keep the existing cache.
            # Throttled like the shrink-guard warnings below: a partial/logged-out scrape
            # can persist for many consecutive polls, and re-logging every single one
            # would just add noise without new information.
            if not self._missing_vars_logged:
                _LOGGER.debug(
                    "[%s] Function Plan catalog: skipping update, required Fub* vars missing or empty "
                    "(FubTypes present=%s, FubModules present=%s, FubBaseI18N present=%s) — "
                    "further occurrences this episode are suppressed",
                    self._server_id,
                    bool(fub_types),
                    bool(fub_modules),
                    bool(fub_base_i18n),
                )
                self._missing_vars_logged = True
            return
        self._missing_vars_logged = False

        fub_base = _extract_fub_base_catalog(fub_modules, fub_base_i18n)
        if not fub_base:
            _LOGGER.warning(
                "[%s] Function Plan catalog: fubBase extraction produced no entries — keeping previous catalog",
                self._server_id,
            )
            return
        time_modules = _extract_time_modules(fub_modules)
        calendar_functions = _extract_calendar_functions(fub_modules)

        # Every await comes before the cached catalog is read: a poll that waits here for the reference
        # list (the first one) must not go on with a catalog another poll replaced meanwhile.
        await self._async_ensure_loaded()
        reference_keys = await self._async_reference_keys()
        old_types: dict[str, Any] = self._data.get("fub_types", {})
        old_base: dict[str, Any] = self._data.get("fub_base", {})
        old_time_modules: dict[str, Any] = self._data.get("time_modules", {})
        old_calendar_functions: dict[str, Any] = self._data.get("calendar_functions", {})
        old_version = self._data.get("comexio_version")

        skipped_keys = _skipped_block_keys(fub_modules, fub_base_i18n, old_base)
        if self._shrink_guard_blocks_update(
            fub_types, fub_base, old_types, old_base, comexio_version, old_version, skipped_keys, reference_keys
        ):
            return
        # Past the shrink-guard check — reset the throttle so a genuine future episode
        # is reported at WARNING again instead of staying silently downgraded to DEBUG.
        self._shrink_warned = False
        # The live fubBase is accepted from here on, whether or not anything changed.
        self._fub_base_verified = True

        if (
            fub_types == old_types
            and fub_base == old_base
            and time_modules == old_time_modules
            and calendar_functions == old_calendar_functions
            and comexio_version == old_version
        ):
            return

        now = dt_util.utcnow().isoformat()
        self._data = {
            "fetched_at": now,
            "fub_base_changed_at": self._fub_base_changed_at(old_base, fub_base, now),
            "comexio_version": comexio_version,
            "fub_types": fub_types,
            "fub_base": fub_base,
            "time_modules": time_modules,
            "calendar_functions": calendar_functions,
        }
        try:
            await self._store.async_save(self._data)
        except (HomeAssistantError, OSError):
            # Same narrowing rationale as the load path above.
            _LOGGER.exception(
                "[%s] Function Plan catalog: failed to persist catalog — keeping in-memory only",
                self._server_id,
            )
        _LOGGER.debug(
            "[%s] Function Plan catalog updated (Comexio %s): %d element types, %d fubBase blocks, "
            "%d time modules, %d calendar functions",
            self._server_id,
            comexio_version,
            len(fub_types),
            len(fub_base),
            len(time_modules),
            len(calendar_functions),
        )

    def _fub_base_changed_at(self, old_base: dict[str, Any], fub_base: dict[str, Any], now: str) -> str:
        """When a block id last started naming a different block — not every catalog save.

        fetched_at also moves with time modules, calendar functions or the UI language; backups
        need the moment block ids shifted (function_plan_block_keys.backfill_block_keys). A
        catalog cached before this stamp existed falls back to its fetched_at, which is never
        earlier than the real change.
        """
        if not old_base or block_ids_changed(old_base, fub_base):
            return now
        return self._data.get("fub_base_changed_at") or self._data.get("fetched_at") or now

    async def async_get_fub_base(self) -> tuple[dict[str, Any], str | None]:
        """(fub_base, when its block ids last changed) — the cache itself, callers must not mutate it.

        For the backup manager, which reads it on every snapshot use; async_get_catalog's deep
        copy of the whole catalog would be wasted there. ({}, None) unless the last poll verified
        the block catalog against Comexio (see _fub_base_verified).
        """
        if not self._fub_base_verified:
            return {}, None
        await self._async_ensure_loaded()
        fub_base = self._data.get("fub_base")
        changed_at = self._data.get("fub_base_changed_at") or self._data.get("fetched_at")
        return (fub_base if isinstance(fub_base, dict) else {}), changed_at

    def fub_base_sync(self) -> dict[str, Any]:
        """async_get_fub_base's fub_base from the cache, for state attributes that cannot await.

        A verified poll has loaded the cache, so nothing is lost by not awaiting the load here.
        """
        fub_base = self._data.get("fub_base") if self._fub_base_verified else None
        return fub_base if isinstance(fub_base, dict) else NO_FUB_BASE

    async def async_get_catalog(self) -> dict[str, Any]:
        """Return a copy of the cached catalog (for future consumers: analyses, rebuild).

        A deep copy is returned so callers can't mutate the manager's internal cache,
        including its nested fub_types/fub_base/time_modules/calendar_functions dicts.
        A shallow immutable view (e.g. MappingProxyType) would only protect the top-level
        dict, not those nested ones, so it would weaken this guarantee rather than just
        making it cheaper — not a trade worth making for a catalog this size. This isn't
        a hot path: it's meant to be called once per analysis/rebuild operation, not per
        poll cycle. A future caller that does need repeated access in a tight loop should
        cache the returned copy itself rather than re-calling this per iteration.
        """
        await self._async_ensure_loaded()
        return copy.deepcopy(self._data)
