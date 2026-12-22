from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, MutableMapping, Sequence, Set as AbstractSet
from dataclasses import dataclass
import logging
import re
from typing import Any

# Pure Comexio/KNX domain tables live in aiocomexio and are re-exported here, so the platforms
# keep importing them from const.
from aiocomexio.config import ParseOptions, iter_group
from aiocomexio.const import (
    MARKER_KNX_BRIDGE_SUFFIX_RE as MARKER_KNX_BRIDGE_SUFFIX_RE,
    MARKER_READ_ONLY_SUFFIX as MARKER_READ_ONLY_SUFFIX,
    MARKER_TRIGGER_SUFFIXES as MARKER_TRIGGER_SUFFIXES,
    WEBIO_MARKER_ANALOG_MAX as WEBIO_MARKER_ANALOG_MAX,
    WEBIO_MARKER_ANALOG_MIN as WEBIO_MARKER_ANALOG_MIN,
    MarkerKind as MarkerKind,
    WebioClass,
)
from aiocomexio.knx import (
    KNX_DPT3_COVER_DIRECTION_DOWN as KNX_DPT3_COVER_DIRECTION_DOWN,
    KNX_DPT3_COVER_DIRECTION_UP as KNX_DPT3_COVER_DIRECTION_UP,
    KNX_DPT3_LIGHT_DIRECTION_DECREASE as KNX_DPT3_LIGHT_DIRECTION_DECREASE,
    KNX_DPT3_LIGHT_DIRECTION_INCREASE as KNX_DPT3_LIGHT_DIRECTION_INCREASE,
    KNX_DPT3_STEPCODE_BREAK as KNX_DPT3_STEPCODE_BREAK,
    KNX_DPT3_STEPCODE_MOVE as KNX_DPT3_STEPCODE_MOVE,
    KNX_DPT_ANALOG_RANGES as KNX_DPT_ANALOG_RANGES,
    KNX_DPT_DEVICE_CLASS as KNX_DPT_DEVICE_CLASS,
    KNX_DPT_DIGITAL_AMBIGUOUS as KNX_DPT_DIGITAL_AMBIGUOUS,
    KNX_DPT_DIGITAL_DEVICE_CLASS as KNX_DPT_DIGITAL_DEVICE_CLASS,
)
from aiocomexio.onewire import OneWireStatus
from aiocomexio.webio import quickbus_command_name
from homeassistant.util import slugify

_LOGGER = logging.getLogger(__name__)

# Version: 0.8.1
DOMAIN = "comexio"
# Must match manifest.json "issue_tracker" — target of the pre-filled issue links in Repairs.
ISSUE_TRACKER_URL = "https://github.com/kayl-codes/homeassistant-comexio/issues"

CONF_HOST = "host"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"  # nosec B105
CONF_SERVER_ID = "server_id"
# Name of the Web-IO device class in Comexio ("<name> [M]", ...); the entry data key and its default.
CONF_WEBIO_NAME = "webio_name"
DEFAULT_WEBIO_NAME = "HomeAssistant"

CONF_SCHEMA_MARKER = "schema_marker"
CONF_SCHEMA_IO = "schema_io"
CONF_SCHEMA_KNX = "schema_knx"
DEFAULT_SCHEMA_MARKER = "M{MarkerId} {MarkerTitle}"
# {ExtName} is left out on purpose: IO entities sit on one device per extension and use
# has_entity_name, so HA already prefixes the friendly name with "<server> <ext>".
DEFAULT_SCHEMA_IO = "{IoId} {IoTitle}"
# Default before minor version 3 — pinned into older entries that never saved a schema.
LEGACY_DEFAULT_SCHEMA_IO = "{ExtName} {IoId} {IoTitle}"
DEFAULT_SCHEMA_KNX = "K{KnxId} {KnxTitle}"

# keys for API access
CONF_API_USERNAME = "api_username"
CONF_API_PASSWORD = "api_password"  # nosec B105
# SHA-256 fingerprint (64 lowercase hex digits) of Comexio's TLS certificate, pinned at setup (see
# certificate.py). Present: every request goes over HTTPS with that pin. Absent: plain HTTP, and
# each setup tries to switch the entry over.
CONF_CERTIFICATE_FINGERPRINT = "certificate_fingerprint"
# When that fingerprint was pinned (ISO 8601, UTC), written with it by certificate.pin_data. Absent on
# entries pinned before it was recorded; the connection sensor then shows no date.
CONF_CERTIFICATE_PINNED_AT = "certificate_pinned_at"
# Issuer (RFC 4514) and authority key identifier (lowercase hex) of a pinned certificate, with the fingerprint they
# were read from: {"fingerprint", "issuer", "authority_key_id"}. Learned at a setup whose handshake presents the pin
# (certificate.async_learn_pin_authority). They count only while that fingerprint is still the pin, so a new pin
# never inherits the old one's. A certificate change with the same pair may be taken over by the rule of
# certificate_auto_accept.py; otherwise the user decides.
CONF_CERTIFICATE_AUTHORITY = "certificate_authority"
# Comexio firmware up to this version replaces its certificate on its own (#294); only there is a new certificate
# of the pinned one's issuer and authority key identifier taken over without asking. A newer or unknown firmware
# keeps the repair.
CERTIFICATE_AUTO_ACCEPT_MAX_FIRMWARE = (11, 1, 5)
# How long a new certificate must stay the same before the rule takes it over: a certificate that changes again
# meanwhile starts the wait afresh, at most CERTIFICATE_AUTO_ACCEPT_MAX_READS reads, then the user decides.
CERTIFICATE_AUTO_ACCEPT_SETTLE_SEC = 60
CERTIFICATE_AUTO_ACCEPT_MAX_READS = 3
# How long the clear of an acceptance push, after the removal of its entry, waits for a push still being sent to end
# (the removal cancels it), so the clear does not overtake it.
CERTIFICATE_AUTO_ACCEPT_CLEAR_WAIT_SEC = 5
# The companion-app command that takes a push (by its tag) off the phone; any other notify service would deliver it as
# this text, so it goes to mobile_app services only.
MOBILE_APP_CLEAR_NOTIFICATION = "clear_notification"
# How often the certificate expiry sensor reads the validity period of the certificate Comexio presents
# (a bare TLS handshake, no request); Comexio renews its certificate on its own schedule, not by the hour.
CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC = 24 * 3600
# unique_id suffix (after "comexio_{server_id}_") of that sensor, which exists only on a pinned entry.
CERTIFICATE_EXPIRY_UNIQUE_ID_SUFFIX = "certificate_expiry"

CONF_ENABLE_NOTIFICATIONS = "enable_notifications"
DEFAULT_ENABLE_NOTIFICATIONS = True

CONF_COVER_KEYWORDS = "cover_keywords"
DEFAULT_COVER_KEYWORDS = "rollo, jalousie, blind, markise, awning"
# Default before markise/awning joined it (#179); entries that saved exactly this list get the new
# default on migration 1.3 -> 1.4 (see migrate_entry_options), a customised list is kept.
LEGACY_DEFAULT_COVER_KEYWORDS = "rollo, jalousie, blind"

# Where the Web-IO devices push to (#165): the resolved address (ha_address.py), the host and port of
# HA's external_url, or a URL of the user's own. Host and port are written to the Web-IO devices, the scheme to
# their commands' protocol field (HTTP or HTTPS, as HA is reached): Comexio does not pick it from the address.
CONF_WEBHOOK_ADDRESS_MODE = "webhook_address_mode"
CONF_WEBHOOK_URL = "webhook_url"
WEBHOOK_ADDRESS_AUTO = "auto"
WEBHOOK_ADDRESS_EXTERNAL = "external"
WEBHOOK_ADDRESS_CUSTOM = "custom"
WEBHOOK_ADDRESS_MODES = [WEBHOOK_ADDRESS_AUTO, WEBHOOK_ADDRESS_EXTERNAL, WEBHOOK_ADDRESS_CUSTOM]

CONF_ENTITY_ID_MIGRATION_IGNORED = "entity_id_migration_ignored"
CONF_STATISTICS_CLEANUP_IGNORED = "statistics_cleanup_ignored"
CONF_INCLUDE_OFFLINE_EXTENSIONS = "include_offline_extensions"
# Debug flag: extension name prefixes whose IOs get entities even while Comexio reports the extension
# offline and include_offline_extensions is off (see offline_io_skipped). A virtual extension without a
# device behind it reports no serial number and counts as offline, so include_offline_extensions would
# add all of them. Set ("vSM",) to check the entities of the Smart Meters (vSM1, vSM2, ...; #249) on a
# server without a meter; they stay unavailable and each IO expects a Web-IO command. Empty in a release.
OFFLINE_EXTENSION_PREFIXES_ALWAYS_INCLUDED: tuple[str, ...] = ()
CONF_IGNORED_MARKERS = "ignored_markers"
CONF_IGNORED_KNX = "ignored_knx"
# IO types (the letters of an identifier: "QI" of QI4) that are not imported at all (#317): no entity, no Web-IO
# command, no function plan wiring. An entry that never saved the option excludes nothing — only the setup flow
# offers DEFAULT_IGNORED_IO_TYPES, so an existing installation keeps its entities and their history.
CONF_IGNORED_IO_TYPES = "ignored_io_types"
# The power inputs (QI), the board temperature (TL) and the supply voltage (UL) report a new value about once per
# second (cycle time 1000 ms, the reading changes in the third decimal): every one of them pushes a Web-IO message
# per second, which the Comexio queue cannot work off and the bus load builds up (#317).
DEFAULT_IGNORED_IO_TYPES: tuple[str, ...] = ("QI", "TL", "UL")
# Key of the IOs that the ignored types leave out of data["io"]; only the extension list reads them.
IGNORED_TYPE_IO_DATA_KEY = "io_ignored_type"
IO_TYPE_RE = re.compile(r"[A-Z]+")

# Ids the user explicitly chose "leave as writable switch" for in the knx_dpt_ambiguous
# repair flow (see repairs.py) — distinct from CONF_IGNORED_KNX (excludes a KNX object from
# HA entirely); this only suppresses the classification nag for that one id. Same comma/
# range string format, parsed with parse_ignored_ids().
CONF_KNX_DPT_SUFFIX_IGNORED = "knx_dpt_suffix_ignored"

# The option-key VALUES below keep the legacy "logikplan" spelling — they are persisted
# in entry.options (and mirrored as field keys in translations/*.json); renaming them
# would silently drop every user's saved settings.
CONF_FUNCTION_PLAN_FUB_ID = "logikplan_fub_id"  # user-selected single plan (select entity)
# Legacy persisted CONF_FUNCTION_PLAN_FUB_ID value from the removed "Auto" option — read as
# "no selection" so an old entry doesn't resolve to a bogus plan.
FUNCTION_PLAN_FUB_ID_AUTO = "auto"
CONF_FUNCTION_PLAN_PLAN_MAP = "logikplan_plan_map"  # dict: plan_name → fub_id (HA-managed cluster plans)
CONF_FUNCTION_PLAN_PLAN_PREFIX = "logikplan_plan_prefix"
DEFAULT_FUNCTION_PLAN_PLAN_PREFIX = "HA"

# Config entry minor version 2 (v0.10.0): entries migrated from an older minor version get
# this one-shot option set, so the first setup checks for leftovers of the KNX pre-releases
# (v0.10.0-rc1..rc3 built KNX plans / Web-IO / bridge markers with an older layout) and
# offers the KNX cleanup as a repair issue. Removed again right after that check.
# Minor version 3: entries created before DEFAULT_SCHEMA_IO dropped {ExtName} get the old
# default pinned into their options (see migrate_entry_options).
# Minor version 4: entries that saved the old default cover keywords get the new default.
CONFIG_ENTRY_MINOR_VERSION = 4
CONF_KNX_PRERELEASE_CLEANUP_PENDING = "knx_prerelease_cleanup_pending"
# Repair issue translation keys; the issue id is "{key}_{server_id}".
ISSUE_UNINSTALL_CLEANUP = "uninstall_cleanup"
ISSUE_KNX_PRERELEASE_CLEANUP = "knx_prerelease_cleanup"
# One issue per source category whose import is switched off while its Web-IO commands,
# managed plans or Web-IO device still exist on the server; id "{key}_{class}_{server_id}".
ISSUE_IMPORT_DISABLED = "import_disabled"
# IOs of a type the integration has no entity for yet (unsupported_ios.py); id "{key}_{server_id}".
ISSUE_UNSUPPORTED_IO_TYPES = "unsupported_io_types"
# A Doorstation whose extension is not selected for the IO function plan, so its bell never pushes
# (doorstation_function_plan_hint.py); id "{key}_{server_id}".
ISSUE_DOORSTATION_NOT_IN_FUNCTION_PLAN = "doorstation_not_in_function_plan"
# The Repair of an earlier build for a newer Comexio OS release (id "{key}_{server_id}"): the update entity replaced it,
# the id is only left to delete one still standing (os_update_hint.py).
ISSUE_OS_UPDATE_AVAILABLE = "os_update_available"
# Units of meter readings no output can be set to. Comexio's type table marks some of them as
# outputs ($IOInputTypes input false: the Smart Meter's E1-E3 in Wh, S in VA, Q and DQ in var);
# as a writable number such an IO would offer a set point, so it gets no entity (#196). Since
# aiocomexio reads IntIsOutput 0 as read-only (#249) the Smart Meter's readings are sensors; this
# only still applies to a firmware whose IO rows carry no IntIsOutput flag.
IO_MEASUREMENT_ONLY_UNITS = frozenset({"Wh", "kWh", "VA", "var"})
# Web-IO classes (values) the user chose "Ignore" for in that repair; a class leaves this
# list again once its import is switched back on (see prune_import_disabled_ignored).
CONF_IMPORT_DISABLED_IGNORED = "import_disabled_ignored"
# Uninstall cleanup: update the running notification every N reset bridge markers.
UNINSTALL_CLEANUP_PROGRESS_EVERY = 10


def uninstall_cleanup_notification_id(server_id: str) -> str:
    """Notification id of the running/finished uninstall cleanup (result uses "<id>_result")."""
    return f"comexio_uninstall_cleanup_{server_id}"


def uninstall_cleanup_pending_notification_id(server_id: str) -> str:
    """Notification id of the button's "repair issue waiting for confirmation" hint."""
    return f"{uninstall_cleanup_notification_id(server_id)}_pending"


CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN = "logikplan_max_pairs_per_plan"
DEFAULT_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN = 100
# KNX cluster plans hard-cap at this size, ignoring CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN
# entirely (user decision 2026-09-20) — a KNX bridge row needs its own K-object column plus a
# wider WebIO column (services/_grid.py _KNX_COLUMN_WIDTH) and reserves two row-slots per pair
# for the Phase 7 API-Loopback fan-out (_KNX_LOOPBACK_Y_OFFSET), so an A3-formatted canvas fits
# 2 columns × 26 two-slot pairs = 52 pairs at the KNX-only row pitch (FUNCTION_PLAN_KNX_LAYOUT_Y_STEP)
# — see _cluster_plan_name's docstring (coordinator.py) for the full math and its correction
# history. Bucketing more than the canvas can hold under the generic (marker-sized) setting
# silently overflowed it (dropped pairs, see _assign_grid_positions' overflow warnings) — the
# plan's own name/range must reflect this real ceiling, not the marker-sized default of 100.
FUNCTION_PLAN_KNX_CLUSTER_SIZE = 50
# IO cluster plans: physical extension IOs wired to their Web-IO commands. Only extensions
# whose names are listed here are managed (staged rollout — the user opts extensions in one
# by one). Extensions-per-plan capacity derives from CONF_FUNCTION_PLAN_MAX_PAIRS_PER_PLAN:
# 50 → 1, 100 → 2, 150 → 3 extensions per plan; each extension fills exactly one column.
CONF_FUNCTION_PLAN_IO_EXTENSIONS = "logikplan_io_extensions"
# Quickbus cluster plans ("HA - QB [1,3]"): opted-in Quickbus device ids (str). The plan name
# lists the device ids; a plan has as many columns as an IO plan has extensions, and devices
# stack within a column while they fit its height (see io_plan_member_origins).
CONF_FUNCTION_PLAN_QUICKBUS_DEVICES = "logikplan_quickbus_devices"


# Web-IO class split: HA maintains separate Web-IO device classes on the Comexio
# server — one per source category (Marker, physical IO, KNX object, Quickbus IO) — derived
# from the single webio_name field in the config/options flow by appending a suffix. The webIoId
# (the per-command key inside $FubModules["10"]) is a global counter across ALL Web-IO
# devices on a Comexio server, never reused per-device (verified live 2026-07-27), so
# commands from every class can share one flat webio_commands lookup without ambiguity.
# WebioClass and MarkerKind come from aiocomexio (re-exported here).
WEBIO_CLASS_MARKER = WebioClass.MARKER
WEBIO_CLASS_IO = WebioClass.IO
WEBIO_CLASS_KNX = WebioClass.KNX
WEBIO_CLASS_QUICKBUS = WebioClass.QUICKBUS
WEBIO_CLASS_ONEWIRE = WebioClass.ONEWIRE
# The classes this integration manages, one SOURCE_CATEGORIES entry each — not tuple(WebioClass):
# a class a newer aiocomexio adds joins only together with its category.
WEBIO_CLASSES = (WEBIO_CLASS_MARKER, WEBIO_CLASS_IO, WEBIO_CLASS_KNX, WEBIO_CLASS_QUICKBUS, WEBIO_CLASS_ONEWIRE)

# Internal audit-map key convention (coordinator._async_update_data): IO entries are keyed
# as "IO_{ext_name}_{identifier}", markers as bare "M{id}", KNX objects as bare "K{id}",
# Quickbus IOs as "QB{io_id}" (their identifier repeats per device, only the IO's Id is
# unique), 1-Wire sensors as "1W{config_id}" — centralized here so the build and classify
# sides can't drift apart.
_IO_AUDIT_KEY_PREFIX = "IO_"
_MARKER_AUDIT_KEY_PREFIX = "M"
_KNX_AUDIT_KEY_PREFIX = "K"
_QUICKBUS_AUDIT_KEY_PREFIX = "QB"
_ONEWIRE_AUDIT_KEY_PREFIX = "1W"

# parse_config() output key of the Quickbus IOs (Multitouch gestures, motion sensors, ...). The
# integration keeps them apart from "io": every IO code path addresses an IO by ext_name +
# identifier, which a Quickbus IO's G1/TL1/R repeats on every device of the same kind.
QUICKBUS_IO_DATA_KEY = "quickbus_io"

# parse_config() output key of the 1-Wire sensors of known kind ($FubModules["12"]), a list of
# {"id": config id, "address", "name": "1Wire <address>", "title", "type", "prefix", "hw_id", "value"}
# — shaped like the markers, so the id-range plan machinery serves them too (see ComexioAPI._parse_onewire).
ONEWIRE_DATA_KEY = "onewire"
# Sensor prefixes with a known unit; any other prefix shows the bare number.
ONEWIRE_PREFIX_TEMPERATURE = "OT"
ONEWIRE_PREFIX_HUMIDITY = "OH"

# Doorstation cameras: the IO home page that lists the Doorstations reads as "none" when it changes (aiocomexio
# cannot tell the two apart), so the known cameras stay until this many polls in a row have shown none.
DOORSTATION_EMPTY_POLLS_BEFORE_DROP = 3
# A camera snapshot is the first frame of the stream, which Comexio opens for each request (it serves one request at
# a time): a frame younger than this is handed to a second request instead of opening the stream again.
DOORSTATION_SNAPSHOT_MIN_INTERVAL_SEC = 5.0
# The Doorstation also serves the stream under its own address, which the camera prefers (no IO-Server in between).
# The address is looked up again after this long (a known one too, so a changed address is noticed), a direct read
# that failed is tried again after the retry pause (the address is then read afresh), and a direct read gives up after
# the timeout. For a still image the timeout covers the address lookup and the read together (Home Assistant gives an
# image request 10 s in all, and the IO-Server, asked after a failed attempt, needs time too); a live stream times its
# address lookup, its connect and its first frame each.
# The Doorstation numbers its own cameras from 1 (`http://<ip>/proxy/cam/1/`); the IO-Server's `camera_id` (the
# extension id in practice, 7 on a real installation) only addresses the stream on the IO-Server's proxy.
DOORSTATION_OWN_CAMERA_ID = 1
DOORSTATION_ADDRESS_RECHECK_SEC = 600.0
DOORSTATION_DIRECT_RETRY_SEC = 300.0
DOORSTATION_DIRECT_TIMEOUT_SEC = 5.0
# A running live stream that delivers nothing for this long is let go (the frontend reconnects).
DOORSTATION_LIVE_STREAM_READ_TIMEOUT_SEC = 10.0
# A chunk that cannot be written to the viewer for this long (it stays connected but does not read) ends the stream;
# the viewer is to blame, not the Doorstation, so it neither pauses the direct way nor counts as a failure.
DOORSTATION_LIVE_STREAM_WRITE_TIMEOUT_SEC = 10.0
# A live stream the Doorstation ends, drops or lets stall after delivering data for less than this long counts as a
# failed stream (the direct way is paused, one warning per streak); a longer one was a stream that worked.
# Delivering time ends with the last chunk, so the stall at the end (the read timeout above) does not count in it.
DOORSTATION_LIVE_STREAM_MIN_RUN_SEC = 5.0
# A still read that finds less than this left of that budget after the address lookup is not started: a read that
# is cut off at once would blame the Doorstation, which was never asked.
DOORSTATION_DIRECT_MIN_READ_SEC = 1.0
# A frame is read from at most this many bytes of the stream (aiocomexio's cap for the IO-Server's stream).
DOORSTATION_DIRECT_MAX_BYTES = 4 * 1024 * 1024
# The bell buttons of a Doorstation (its inputs DI1-DI3, the identifiers compared in upper case) and the one event type
# of their `event` entities.
DOORSTATION_BELL_IDENTIFIERS = frozenset({"DI1", "DI2", "DI3"})
DOORBELL_EVENT_RING = "ring"
# The pictures a Doorstation stores for a bell press or motion (`image` entities, one per kind). The list of stored
# pictures is read again every this long, on a timer of the feed's own (a coordinator update after the interval has
# passed or after the Doorstation was unreachable reads too; the Doorstation's list is a request of its own on the
# IO-Server, which serves one request at a time).
DOORSTATION_PICTURE_REFRESH_INTERVAL_SEC = 300.0
# A bell or motion push is followed by a read of the list after this pause: the Doorstation stores the picture a moment
# after the event (not measured on a real device), and a read right at the push would list the picture before it.
DOORSTATION_PICTURE_PUSH_DELAY_SEC = 5.0
# A push whose read lists nothing new of its kind (or fails) is read again after this pause, at most this many times
# in all: the delay above is a guess, and without a repeat the picture would show only at the next poll after the
# interval. A push that comes while those reads are under way does not renew the tries (a forged or repeated push would
# keep the reads going): it gets its own tries once they are done.
DOORSTATION_PICTURE_PUSH_RETRY_SEC = 10.0
DOORSTATION_PICTURE_PUSH_TRIES = 3
# One picture read (waiting for the Doorstation reads in front of it included) gets this long: Home Assistant gives
# an image request about 10 s and cancels it without a trace, so a longer wait would end unseen.
DOORSTATION_PICTURE_READ_TIMEOUT_SEC = 8.0
# The list read holds the Doorstation lock of the camera and the picture reads for at most this long (the lock wait is
# not counted): the HTTP session would let it run for COMEXIO_HTTP_TIMEOUT_SEC, and a camera still or an image
# request queued behind a stalled list would time out unseen.
DOORSTATION_PICTURE_LIST_TIMEOUT_SEC = 10.0
# A picture whose read failed is asked for again after this pause, or at once when a newer one is listed: each failing
# read holds up the IO-Server's other Doorstation reads (camera stills, live stream starts) for its whole timeout.
DOORSTATION_PICTURE_RETRY_SEC = 60.0
# The IO of a Doorstation whose push says that a motion picture was taken (the bell buttons say it for bell pictures).
DOORSTATION_MOTION_IDENTIFIER = "PIR1"
# The gallery in the media browser (media_source.py) lists the newest bell and motion pictures of a Doorstation, this
# many at most: each thumbnail is one read of the Doorstation, and the reads queue behind the camera's on the IO-Server.
DOORSTATION_GALLERY_MAX_PICTURES = 20
# A folder of the gallery waits this long for its list at most, the wait for the Doorstation lock included (the list
# read itself holds the lock for DOORSTATION_PICTURE_LIST_TIMEOUT_SEC): the browser answers a browse request in time or
# not at all. The wait for a gallery place is in it too, behind the thumbnails already queued for that place: with one
# place, a folder opened while a batch of twenty thumbnails loads can run out of time (not measured on a Doorstation).
DOORSTATION_GALLERY_LIST_TIMEOUT_SEC = 20.0
# Once a thumbnail has its gallery place, its read has this long in all, the wait for the Doorstation lock included.
# The wait for the place comes before it (DOORSTATION_GALLERY_PLACE_WAIT_SEC), so a thumbnail is answered after that
# plus this at most. The gallery view is a plain HTTP view, not an image entity, so Home Assistant's image timeout does
# not apply to it; the shorter picture-entity budget let the last ones of a browser batch fail. 30 s is a guess, not
# measured against a real Doorstation. The read itself holds the lock for at most DOORSTATION_PICTURE_READ_TIMEOUT_SEC.
DOORSTATION_GALLERY_THUMBNAIL_TIMEOUT_SEC = 30.0
# The gallery puts at most this many reads on a Doorstation lock at a time, per config entry (media_source.py).
# The lock runs one read at a time anyway, so a second place adds no throughput; it only lets a second read queue
# on the lock ahead of the camera, which can then wait for two reads of up to DOORSTATION_GALLERY_THUMBNAIL_TIMEOUT_SEC
# each, past Home Assistant's image timeout. With one place the camera waits behind one read at most.
DOORSTATION_GALLERY_CONCURRENT_READS = 1
# A thumbnail that finds this many others already waiting for one of those places is answered at once. Each wait is
# bounded in time (DOORSTATION_GALLERY_PLACE_WAIT_SEC), but without this cap a flood of requests from an authenticated
# client parks an unbounded number of them. Two browser batches; a guess, not measured.
DOORSTATION_GALLERY_MAX_WAITING_READS = 2 * DOORSTATION_GALLERY_MAX_PICTURES
# A thumbnail waits this long for one of the gallery's places at most (media_source.py). A place is held for one read
# and its wait for the entry's Doorstation lock, which the camera and the picture entities take too: a thumbnail for
# DOORSTATION_GALLERY_THUMBNAIL_TIMEOUT_SEC at most, a folder list for DOORSTATION_GALLERY_LIST_TIMEOUT_SEC (the lock
# itself is held for DOORSTATION_PICTURE_READ_TIMEOUT_SEC / DOORSTATION_PICTURE_LIST_TIMEOUT_SEC of that). The value
# covers the holder and the cap's worth of reads ahead of a thumbnail at the longer of those holds, so an admitted
# thumbnail gets its place however long the reads ahead wait for the lock; its own read can still run out of its
# budget. About 20 minutes in the worst case: the value bounds how long a request is parked, not what a viewer sees (a
# browser or a proxy in between may give up sooner; no such limit was measured). Derived, not measured.
DOORSTATION_GALLERY_PLACE_HOLD_SEC = max(
    DOORSTATION_GALLERY_THUMBNAIL_TIMEOUT_SEC, DOORSTATION_GALLERY_LIST_TIMEOUT_SEC
)
DOORSTATION_GALLERY_PLACE_WAIT_SEC = (DOORSTATION_GALLERY_MAX_WAITING_READS + 1) * DOORSTATION_GALLERY_PLACE_HOLD_SEC
# A thumbnail still waiting for its gallery place after this long is logged once, while the wait runs: a stall is then
# visible before the wait ends, not only at the refusal. The wait itself is DOORSTATION_GALLERY_PLACE_WAIT_SEC. A guess.
DOORSTATION_GALLERY_SLOW_PLACE_WAIT_SEC = 60.0
# The same for a folder list, which has DOORSTATION_GALLERY_LIST_TIMEOUT_SEC in all: its mark must lie below that, or
# the warning could never come before the list gives up. A guess, like the mark above.
DOORSTATION_GALLERY_LIST_SLOW_PLACE_WAIT_SEC = 10.0
# How long a thumbnail link stays valid: it is signed for the connection that browses, and the browser loads the
# thumbnails of a folder in that time.
DOORSTATION_GALLERY_LINK_EXPIRY_SEC = 3600
# The view that serves one stored picture to the gallery (its path has the entry, the extension and the file name).
DOORSTATION_PICTURE_VIEW_PATH = "/api/comexio/doorstation_picture"
DOORSTATION_PICTURE_VIEW_NAME = "api:comexio:doorstation_picture"

# parse_config() output key of the stored Web-IO commands whose name an earlier command already
# has. "webio_commands" is keyed by name and holds only the first one; the audit reports the rest
# as orphans, so one sync deletes them all.
WEBIO_COMMAND_DUPLICATES_KEY = "webio_command_duplicates"


@dataclass(frozen=True, kw_only=True)
class SourceCategory:
    """Table-driven description of one Comexio source type HA mirrors as entities.

    Markers and KNX objects are near-identical twins: server-side state variables
    with numeric ids, mirrored 1:1 and clustered into "HA - <label> [n-m]" id-range
    function plans. Physical IOs are the odd one out (ext/identifier composite keys,
    one cluster plan per extension, binary_sensor support) and keep some special
    handling at the call sites where genericity isn't reachable. Quickbus IOs share the
    IOs' $FubModules group but are keyed by their IO Id, read-only and wired into their
    own column plans ("HA - QB [..]", see IoPlanKind). 1-Wire sensors are read-only and wired into
    id-range plans like the markers, but their entities are keyed by address (onewire_unique_id), not
    by id. Adding a further Comexio module type = one more entry in SOURCE_CATEGORIES.
    """

    key: WebioClass
    fub_module_type: str  # $FubModules key holding the raw source items
    data_key: str  # parse_config() output-dict key ("markers"/"io"/"knx"/"quickbus_io")
    audit_key_prefix: str  # coordinator audit-map key prefix
    webio_name_suffix: str  # appended to the configured webio_name (" [M]"/" [IO]"/" [KNX]"/" [QB]")
    label: str  # short display label for sync/audit messages (English — used in UI/log text)
    schema_conf_key: str  # entry.options key for the entity-name schema
    schema_default: str  # default entity-name schema
    id_placeholder: str  # entity-name schema format key for the id
    title_placeholder: str  # entity-name schema format key for the title
    unique_id_infix: str  # HA unique_id infix ("m"/""/"k"/"qb")
    range_clustered: bool  # True → id-range cluster plans; False → IO: one plan per extension, Quickbus: none
    supports_trigger_pairs: bool  # True → [TRIG]/[TP] items get a shared-trigger-plan self-reset pair
    import_conf_key: str  # entry.options opt-in flag
    import_default: bool  # default for the opt-in flag (KNX ships OFF)
    ignored_conf_key: str | None = None  # entry.options key for the ignore-list (None → not supported)
    # True → one entity per item, unique_id "comexio_<server>_<infix><id>" on the marker platform rules
    # (switch/number/sensor/button by kind and type); False → the category builds its entities itself.
    id_keyed_entities: bool = False


# KNX objects live under $FubModules["11"] ("knxIo" per $FubTypes). They are implemented
# blind (no real KNX hardware / sample JSON) — see project_knx_objects memory. Every
# blind-guessed code point elsewhere (set_value params, webhook routing, trigger ref_type)
# carries an inline marker.
SOURCE_CATEGORIES: dict[WebioClass, SourceCategory] = {
    WebioClass.MARKER: SourceCategory(
        key=WebioClass.MARKER,
        fub_module_type="2",
        data_key="markers",
        audit_key_prefix=_MARKER_AUDIT_KEY_PREFIX,
        webio_name_suffix=" [M]",
        label="Marker",
        schema_conf_key=CONF_SCHEMA_MARKER,
        schema_default=DEFAULT_SCHEMA_MARKER,
        id_placeholder="MarkerId",
        title_placeholder="MarkerTitle",
        unique_id_infix="m",
        range_clustered=True,
        supports_trigger_pairs=True,
        import_conf_key="import_markers",
        import_default=True,
        ignored_conf_key=CONF_IGNORED_MARKERS,
        id_keyed_entities=True,
    ),
    WebioClass.IO: SourceCategory(
        key=WebioClass.IO,
        fub_module_type="1",
        data_key="io",
        audit_key_prefix=_IO_AUDIT_KEY_PREFIX,
        webio_name_suffix=" [IO]",
        label="IO",
        schema_conf_key=CONF_SCHEMA_IO,
        schema_default=DEFAULT_SCHEMA_IO,
        id_placeholder="IoId",
        title_placeholder="IoTitle",
        unique_id_infix="",
        range_clustered=False,
        supports_trigger_pairs=False,
        import_conf_key="import_ios",
        import_default=True,
        ignored_conf_key=None,
    ),
    WebioClass.KNX: SourceCategory(
        key=WebioClass.KNX,
        fub_module_type="11",
        data_key="knx",
        audit_key_prefix=_KNX_AUDIT_KEY_PREFIX,
        webio_name_suffix=" [KNX]",
        label="KNX",
        schema_conf_key=CONF_SCHEMA_KNX,
        schema_default=DEFAULT_SCHEMA_KNX,
        id_placeholder="KnxId",
        title_placeholder="KnxTitle",
        unique_id_infix="k",
        range_clustered=True,
        supports_trigger_pairs=True,
        import_conf_key="import_knx",
        import_default=False,
        ignored_conf_key=CONF_IGNORED_KNX,
        id_keyed_entities=True,
    ),
    # IOs of Quickbus devices (Multitouch gestures, motion sensors, ...): same $FubModules group
    # as the IOs, so it must stay after IO here — category_by_fub_module_type("1") is the IO
    # category. Read-only entities (no known API write path), one HA device per Quickbus device,
    # Web-IO commands in their own class, wired into QB cluster plans (IO_PLAN_KIND_QUICKBUS). Named with the IO
    # schema: aiocomexio renders {ExtName} as the Quickbus device's name.
    WebioClass.QUICKBUS: SourceCategory(
        key=WebioClass.QUICKBUS,
        fub_module_type="1",
        data_key=QUICKBUS_IO_DATA_KEY,
        audit_key_prefix=_QUICKBUS_AUDIT_KEY_PREFIX,
        webio_name_suffix=" [QB]",
        label="Quickbus",
        schema_conf_key=CONF_SCHEMA_IO,
        schema_default=DEFAULT_SCHEMA_IO,
        id_placeholder="IoId",
        title_placeholder="IoTitle",
        unique_id_infix="qb",
        range_clustered=False,
        supports_trigger_pairs=False,
        import_conf_key="import_quickbus",
        import_default=True,
        ignored_conf_key=None,
    ),
    # 1-Wire sensors ($FubModules["12"], plan element type 12 with ref_id = config id): read-only, values
    # only by push from their own Web-IO class, wired into id-range plans ("HA - 1Wire [1-100]") like the
    # markers. No entity-name schema of their own: the IO schema fields are carried for the dataclass only,
    # the entity name is the address plus the sensor's name (onewire_entity_name).
    WebioClass.ONEWIRE: SourceCategory(
        key=WebioClass.ONEWIRE,
        fub_module_type="12",
        data_key=ONEWIRE_DATA_KEY,
        audit_key_prefix=_ONEWIRE_AUDIT_KEY_PREFIX,
        webio_name_suffix=" [1Wire]",
        label="1Wire",
        schema_conf_key=CONF_SCHEMA_IO,
        schema_default=DEFAULT_SCHEMA_IO,
        id_placeholder="IoId",
        title_placeholder="IoTitle",
        unique_id_infix="onewire_",
        range_clustered=True,
        supports_trigger_pairs=False,
        import_conf_key="import_onewire",
        import_default=True,
        ignored_conf_key=None,
    ),
}


def source_category(webio_class: str) -> SourceCategory:
    """Registry entry for a Web-IO class; raises ValueError on an unknown class."""
    try:
        return SOURCE_CATEGORIES[WebioClass(webio_class)]
    except (ValueError, KeyError) as err:
        raise ValueError(f"Unknown Web-IO class {webio_class!r}, expected one of {WEBIO_CLASSES}") from err


def active_webio_classes(conf: Mapping[str, Any]) -> tuple[WebioClass, ...]:
    """Web-IO classes currently opted into via each category's import_conf_key flag.

    A category the user has opted out of (e.g. KNX, opt-in and OFF by default) is never
    expected to have a Web-IO device/class on the Comexio server — audit and full-sync
    logic must use this instead of the unconditional WEBIO_CLASSES, or an opted-out
    category's absence gets flagged as "missing" (spurious repair issue, wipes
    last_audit_results every poll) and a full sync force-creates it anyway. WEBIO_CLASSES
    itself stays the right choice for uninstall/cleanup, which must still catch a class
    left behind from before the user opted out.
    """
    return tuple(
        cls
        for cls in WEBIO_CLASSES
        if conf.get(SOURCE_CATEGORIES[cls].import_conf_key, SOURCE_CATEGORIES[cls].import_default)
    )


def required_webio_classes(conf: Mapping[str, Any], data: Mapping[str, Any]) -> tuple[WebioClass, ...]:
    """The opted-in Web-IO classes that must exist on the server (audit "missing class", sync create).

    The Quickbus class only once a selected Quickbus device has an IO (webio_quickbus_ios):
    import_quickbus is on by default, so without this every installation without a Quickbus
    device would get an empty [QB] class created and, until then, a "missing Web-IO class"
    repair — and a Quickbus IO only reaches HA through its wired plan pair, so a class for no
    selected device is of no use. The 1-Wire class likewise only once a 1-Wire sensor is configured.
    data: the (imported) parse result.
    """
    needs_items = {
        WebioClass.QUICKBUS: lambda: bool(webio_quickbus_ios(conf, data)),
        WebioClass.ONEWIRE: lambda: bool(data.get(ONEWIRE_DATA_KEY)),
    }
    return tuple(cls for cls in active_webio_classes(conf) if cls not in needs_items or needs_items[cls]())


def quickbus_device_id(io: Mapping[str, Any]) -> str:
    """Quickbus device id of a Quickbus IO, as it is stored in the options and named in QB plan names."""
    return str(io["quickbus"]["device_id"])


def selected_quickbus_devices(conf: Mapping[str, Any], data: Mapping[str, Any]) -> set[str]:
    """Quickbus device ids selected for the QB plans; every device while the option was never saved.

    Comexio refuses writes to a Quickbus IO, so its value reaches HA only through a Web-IO command
    wired in a QB plan — all devices by default, the user can deselect some.
    """
    if CONF_FUNCTION_PLAN_QUICKBUS_DEVICES in conf:
        return {str(device_id) for device_id in conf[CONF_FUNCTION_PLAN_QUICKBUS_DEVICES]}
    return {quickbus_device_id(io) for io in data.get(QUICKBUS_IO_DATA_KEY, [])}


def webio_quickbus_ios(conf: Mapping[str, Any], data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The Quickbus IOs that get a Web-IO command: those of the selected devices.

    A command of an unselected device would never be wired, so it would push nothing.
    """
    selected = selected_quickbus_devices(conf, data)
    return [io for io in data.get(QUICKBUS_IO_DATA_KEY, []) if quickbus_device_id(io) in selected]


def quickbus_device_label(device_id: str, name: str | None) -> str:
    """Display label of a Quickbus device, as in its Web-IO command names: "QB3 MT1"."""
    return f"QB{device_id} {one_line(name)}" if name else f"QB{device_id}"


def import_disabled_issue_id(webio_class: str, server_id: str) -> str:
    """Repair issue id of the "import switched off, leftovers on the server" issue of one class."""
    return f"{ISSUE_IMPORT_DISABLED}_{WebioClass(webio_class).value}_{server_id}"


def prune_import_disabled_ignored(options: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    """options without the "ignore" choice of every class whose import is switched on again.

    data is the entry's data: the config flow saves the import flags there, options override
    them. The choice only covers the current opt-out: switching the import off again later
    must raise the repair again. The key is dropped when no class is left in it.
    """
    pruned = dict(options)
    active = {cls.value for cls in active_webio_classes({**data, **pruned})}
    if remaining := [value for value in pruned.get(CONF_IMPORT_DISABLED_IGNORED) or [] if value not in active]:
        pruned[CONF_IMPORT_DISABLED_IGNORED] = remaining
    else:
        pruned.pop(CONF_IMPORT_DISABLED_IGNORED, None)
    return pruned


def classify_audit_key(key: str) -> WebioClass:
    """Map an internal audit-map key back to its Web-IO class by longest-matching prefix.

    Every audit key built via io_audit_key()/source_audit_key() carries a registered
    prefix, so the loop below always finds a match in practice; the MARKER fallback only
    guards against a malformed/unexpected key reaching this function and is logged rather
    than applied silently, so such a case doesn't masquerade as a genuine Marker key.
    """
    best, best_len = None, -1
    for cat in SOURCE_CATEGORIES.values():
        if key.startswith(cat.audit_key_prefix) and len(cat.audit_key_prefix) > best_len:
            best, best_len = cat.key, len(cat.audit_key_prefix)
    if best is None:
        _LOGGER.warning("classify_audit_key: no category matches key %r, defaulting to MARKER", key)
        return WebioClass.MARKER
    return best


def category_by_fub_module_type(fub_module_type: int | str) -> SourceCategory:
    """Registry entry matching a $FubModules key / plan-element ref_type (2/11/...).

    The reverse of source_category(): trigger-pair and function-plan-link call sites
    only carry a bare ref_type int (see FUB_BASE_KEY_FLANKE / ref_type params in
    coordinator.py), not a WebioClass — this lets them derive the source's audit
    prefix/label registry-style instead of hard-coding a second "2"->"M" mapping.
    Raises ValueError for any fub_module_type not present in SOURCE_CATEGORIES.
    """
    fub_module_type = str(fub_module_type)
    for cat in SOURCE_CATEGORIES.values():
        if cat.fub_module_type == fub_module_type:
            return cat
    raise ValueError(f"No SourceCategory for fub_module_type {fub_module_type!r}")


def trigger_pair_categories() -> list[SourceCategory]:
    """Source categories whose [TRIG]/[TP] items get a shared-trigger-plan self-reset pair.

    Currently Marker + KNX (IO has no server-side state to self-reset). Callers iterate
    this instead of hard-coding the (2, 11) ref_type pair so a further trigger-capable
    module type is picked up by flipping one registry flag.
    """
    return [cat for cat in SOURCE_CATEGORIES.values() if cat.supports_trigger_pairs]


def ignore_list_categories() -> list[SourceCategory]:
    """Source categories that support an ignore-list (schema + import + ignored-ids options).

    Currently Marker + KNX — the same two categories trigger_pair_categories() returns today,
    but for an unrelated reason (ignored_conf_key vs. supports_trigger_pairs), so options_flow's
    per-category options schema loop uses this rather than trigger_pair_categories() as a
    stand-in. A future category could support one flag without the other.
    """
    return [cat for cat in SOURCE_CATEGORIES.values() if cat.ignored_conf_key is not None]


def webio_class_name(webio_name: str, webio_class: str) -> str:
    """Comexio Web-IO class name for one of the HA-managed classes (marker/io/knx)."""
    return f"{webio_name}{source_category(webio_class).webio_name_suffix}"


def webio_class_label(webio_class: str) -> str:
    """Short display label ('Marker'/'IO'/'KNX') for a Web-IO class, used in sync/audit messages."""
    return source_category(webio_class).label


def io_audit_key(ext_name: str, identifier: str) -> str:
    """Build the internal audit-map key identifying an IO (composite ext_name+identifier key —
    IO's own special case; range_clustered categories use source_audit_key() instead)."""
    return f"{_IO_AUDIT_KEY_PREFIX}{ext_name}_{identifier}"


def source_audit_key(category: SourceCategory, item_id: object) -> str:
    """Build the internal audit-map key identifying a source item keyed by its id (Marker/KNX/Quickbus IO).

    Registry-driven counterpart to io_audit_key(): every such category keys its audit-map
    entries by a plain "<prefix><id>" string (e.g. "M5"/"K5"/"QB211"), so one function
    covers all of them via category.audit_key_prefix — classify_audit_key() is the reverse
    lookup (audit key -> WebioClass) for callers that need to go the other way.
    """
    return f"{category.audit_key_prefix}{item_id}"


# Sync-progress percentage span shared by all active Web-IO classes, subdivided evenly per
# class in button.py's `_class_pct_ranges` so the UI progress bar advances smoothly regardless
# of how many classes are active (not hard-coded to a specific count).
SYNC_PROGRESS_START_PCT = 5
SYNC_PROGRESS_END_PCT = 95

# States of the sync status sensor. "partial": the run finished, but some Web-IO writes failed;
# "error": the run aborted. Both stay until the next sync starts, across the reload every sync
# ends with and across an HA restart.
SYNC_STATE_IDLE = "idle"
SYNC_STATE_SYNCING = "syncing"
SYNC_STATE_PARTIAL = "partial"
SYNC_STATE_ERROR = "error"
SYNC_STATES = [SYNC_STATE_IDLE, SYNC_STATE_SYNCING, SYNC_STATE_PARTIAL, SYNC_STATE_ERROR]


# UI icon literals — centralized so emoji usage stays consistent and easy to audit
ICON_WARNING = "⚠️"
ICON_FLAG = "🏁"
ICON_SUCCESS = "✅"
ICON_DURATION = "⏱"
ICON_CHECK = "✓"
ICON_ERROR = "❌"
ICON_ROCKET = "🚀"
ICON_TOOLS = "🛠️"
ICON_DELETE = "🗑️"
ICON_UPLOAD = "📤"
ICON_NETWORK = "🌐"
ICON_RENAME = "✏️"
ICON_ADD = "➕"
ICON_FIX = "🔧"
ICON_CLOCK = "🕒"
ICON_LINK = "🔗"
ICON_PUZZLE = "🧩"
ICON_MUTE = "🔇"
ICON_CLEANUP = "🧹"
ICON_INFO = "💡"
ICON_SYNC = "🔄"
ICON_INACTIVE = "➖"

DEFAULT_NAME = "Comexio"

# One-time statistics unit fix after setup (__init__._async_fix_statistics_units): wait for the
# entities' first states before comparing units, then for the recorder to commit the metadata.
STATISTICS_UNIT_FIX_START_DELAY_SEC = 15
STATISTICS_UNIT_FIX_COMMIT_WAIT_SEC = 5
# A recorder not ready yet, or an entity without its first state, gets the check again later.
STATISTICS_UNIT_FIX_ATTEMPTS = 3
STATISTICS_UNIT_FIX_RETRY_DELAY_SEC = 60
# A statistics lookup stuck behind the recorder ends the retries with a warning instead of halting them.
# Generous: right after startup the recorder may still migrate or purge a large database.
STATISTICS_UNIT_FIX_LOOKUP_TIMEOUT_SEC = 120
# Repair issue HA's sensor recorder platform files per statistic with a changed unit:
# domain "sensor", id "units_changed_{statistic_id}" (homeassistant/components/sensor/recorder.py).
STATISTICS_UNITS_CHANGED_ISSUE_DOMAIN = "sensor"
STATISTICS_UNITS_CHANGED_ISSUE_PREFIX = "units_changed_"
# A unit Comexio spells differently than HA accepts for the device class: same quantity, same values.
# Only for units without a unit class: the statistics label fix writes new_unit_class=None.
COMEXIO_UNIT_TO_HA_UNIT = {"lux": "lx"}

SCAN_INTERVAL_DEFAULT = 15
SCAN_INTERVAL_OPTIONS = ["1", "5", "10", "15", "30", "45", "60", "120", "300", "600", "1440"]

# Per-request HTTP timeout for all Comexio API calls (seconds). Without this, a stalled
# response hangs the calling coroutine indefinitely instead of failing fast.
# Must stay comfortably above SYNC_DURATION_WRITE (the calibrated ETA for a single Web-IO
# write/recreate call) -- at 30s it was tighter than that estimate itself, so a class recreate
# (create_webio_device's saveDeviceWindow POST) reproducibly hit TimeoutError under normal
# load on the live Comexio instance (observed repeatedly 20./21.09.2026, always at the same
# call). 120s (raised from the initial 45s fix, 21.09.2026) gives headroom for larger
# installations and for Comexio's own admin UI becoming slow for minutes after a heavy
# write batch (user-observed) -- COMEXIO_PROGRESS_LOG_INTERVAL_SEC below keeps a long wait
# like that visible instead of looking hung.
COMEXIO_HTTP_TIMEOUT_SEC = 120
# How often (seconds) a still-open Comexio HTTP request logs a "still waiting" progress line
# (see api.py's request trace config). Purely a UI/log-visibility knob, independent of the
# actual timeout above.
COMEXIO_PROGRESS_LOG_INTERVAL_SEC = 10
# A session no longer used (entry unloaded, preview session replaced) closes its connections this long after
# COMEXIO_HTTP_TIMEOUT_SEC: no request of it can still be under way then, so none is cut off.
COMEXIO_CONNECTOR_CLOSE_MARGIN_SEC = 5
# An /api/ write that failed because Comexio closed the connection before answering is sent again (#289), at most
# this many times, and only while each failure came back within API_WRITE_RETRY_WINDOW_SEC of its send: a late
# drop may mean Comexio took the command and then hung up. The window is an assumption, not a measurement: a local
# Comexio answers in milliseconds, so a quick drop can also come after the command ran, and a repetition of a
# marker that pulses on every write could then act twice.
API_WRITE_RETRY_MAX = 3
API_WRITE_RETRY_WINDOW_SEC = 0.5
# The latest failed value writes the "API write errors" sensor names in its attributes.
API_WRITE_FAILURES_KEPT = 3
# A /api/ write that failed without a clear answer (a timeout, an unexpected reply) reads the API settings page of
# Comexio once, to name the setting that explains it. The read has its own, short limit: it must not hold the
# write's caller for as long as the write itself may have waited.
API_SETTINGS_CHECK_TIMEOUT_SEC = 10
# A refused webhook request is logged once per kind and this many seconds (the endpoint is open to anybody who
# reaches HA); the refusals in between are counted and named in the next line.
WEBHOOK_REFUSAL_LOG_INTERVAL_SEC = 60
# Outer safety net around the whole Function Plan backup cycle (bulk load + auto-backup +
# paper backfill + purge): guarantees the cycle's lock is released even if some step hangs
# in a way COMEXIO_HTTP_TIMEOUT_SEC doesn't cover, so a stuck cycle can't permanently block
# every future backup attempt.
FUNCTION_PLAN_BACKUP_CYCLE_TIMEOUT_SEC = 300
# Backup cycles in a row (one per full poll) whose bulk load of the plans failed before a persistent
# notification says the automatic backups have stopped. Shown once per outage, dismissed when a load works again.
FUNCTION_PLAN_BULK_LOAD_FAIL_NOTIFY_THRESHOLD = 3
# Working bulk loads in a row that left out a plan the poll still lists before a persistent notification
# names it (Comexio skips a plan it cannot deliver without an error). Dismissed once every plan loads again.
FUNCTION_PLAN_OMITTED_NOTIFY_THRESHOLD = 3
# Plans a link check (ignored-source audit, cleanups) misses in the plan cache before it loads them in
# one bulk request instead of one by one — at startup, before the first backup cycle, that is every
# managed plan. The bulk load of all plans costs about three single loads (measured 2026-10-29:
# 30 plans in 2.2 s, a single plan 0.2–2 s, 15 managed plans one by one 11.5 s).
FUNCTION_PLAN_CHECK_BULK_LOAD_MIN_MISSES = 3

# Operation durations for progress calculation (seconds)
SYNC_DURATION_DELETE = 4
SYNC_DURATION_WRITE = 35
SYNC_DURATION_RECREATE = 79
SYNC_DURATION_FUNCTION_PLAN_PLAN = 90  # stop + element deletion per affected function plan
SYNC_DURATION_FUNCTION_PLAN_PAIR = 3  # fallback per-pair estimate for stale issues without an eta in their data
SYNC_DURATION_FUNCTION_PLAN_FINALIZE = (
    14  # PER-PLAN base: change backup, config reload, stop round-trips (measured live)
)
SYNC_DURATION_FUNCTION_PLAN_ELEMENT = (
    0.45  # per element in the plan: reposition + activation compile time (measured live)
)

MARKER_TYPE_INTERVAL = 3
MARKER_INTERVAL_MAX_VALUE = 86400

# Range of a temperature marker number (is_temperature_marker_name below, user decision
# 2026-10-17, #179): down to about absolute zero so negative correction offsets and outdoor
# setpoints are settable, up to a generous ceiling that still blocks gross typos. The
# minimum is -273, not -273.15: the frontend's number input counts its steps from the
# minimum, so -273.15 with step 0.1 accepted only values ending in 5 (49.95, 50.05).
MARKER_TEMPERATURE_MIN_VALUE = -273.0
MARKER_TEMPERATURE_MAX_VALUE = 10_000.0
# Decimals HA shows of a 0-10 V analog output, the same as Comexio's own display (#259).
ANALOG_OUTPUT_DISPLAY_DECIMALS = 1
_ANALOG_OUTPUT_IDENTIFIER_RE = re.compile(r"AO\d+")


def is_analog_output(identifier: str) -> bool:
    """Whether an IO is one of the 0-10 V analog outputs (AO1, AO2, ...).

    Not ``aiocomexio.io_written_over_admin_session``: since aiocomexio 0.9.0 that is true for every IO except
    Q*/DG*, which only picks the write route, while the AO value handling (one decimal, no whole-percent
    rounding) belongs to the AOs alone (#259).
    """
    return bool(_ANALOG_OUTPUT_IDENTIFIER_RE.fullmatch(identifier))


# A marker name that marks a temperature (user decision 2026-10-17, #179): "temp", "setpoint", "°C" or the
# word "Grad". A bare "Soll" is no longer enough — it marks any setpoint ("Markise Position SOLL"), not
# a temperature.
_MARKER_TEMPERATURE_NAME_RE = re.compile(r"temp|setpoint|°c|\bgrad\b", re.IGNORECASE)


def is_temperature_marker_name(name: str) -> bool:
    """Whether a marker name marks a temperature (number/sensor unit heuristic)."""
    return _MARKER_TEMPERATURE_NAME_RE.search(name) is not None


# Round-boundary size the KNX bridge marker block is aligned to (user decision 2026-09-14,
# see project_knx_write_path_design memory) — also caps how far _free_marker_ids() looks
# above an already-established block's start when hunting for a reusable blank marker, so
# an unrelated real marker created well above the block can never be swept up as "free" just
# because the block's boundary is now reused indefinitely instead of recomputed every call.
MARKER_KNX_BRIDGE_BLOCK_SIZE = 50

# One trailing title suffix a marker's kind is derived from: the KNX bridge "[K<id>]" or an
# evaluated one ("[RO]", "[TRIG]", "[TP]"). The KNX cleanup strips all of them from a bridge
# marker still in use, so it becomes a plain marker (a bridge title is "<KNX title> [K<id>]",
# and the KNX title itself may end in "[RO]"/"[TRIG]").
MARKER_KIND_SUFFIX_RE = re.compile(
    r"\s*(?:\[K\d+\]|" + "|".join(re.escape(s) for s in (MARKER_READ_ONLY_SUFFIX, *MARKER_TRIGGER_SUFFIXES)) + r")\s*$"
)

# Phase 7 "API-Loopback" (see project_knx_write_path_design memory, "Phase 7" section): a
# K-Element's read-path output already reaches an HA-webhook Web-IO command (the normal
# source->Web-IO pair every category gets). This adds a SECOND Web-IO command per K-Element,
# fanned out from the same K-Element output, whose Lua script GETs this same Comexio server's
# own /api/?action=set endpoint to write the bridge Marker directly — closing the "Punkt 4"
# stuck-bridge-marker loop entirely inside Comexio (no HA/AWL round trip involved), since an
# out-of-band HTTP call — unlike a function-plan wire or AWL — never enters Comexio's
# algebraic-loop plan-start dependency graph. Live-verified 17.09.2026 for both a digital
# (K1->M300) and an analog (K10->M309) test pair. One class + one device, created once per
# server (not per K-Element, unlike the per-category Marker/IO/KNX classes above) — every
# K-Element just gets one more command in this same class/device.
WEBIO_CLASS_NAME_KNX_LOOPBACK = "ComexioAPI"
WEBIO_DEVICE_NAME_KNX_LOOPBACK = "Comexio API - KNX Loopback"


def knx_loopback_command_name(k_id: int, marker_id: int) -> str:
    """Web-IO command name for one K-Element's API-Loopback command, e.g. "KNX K1 to M300"."""
    return f"KNX K{k_id} to M{marker_id}"


# Safety cap for the marker_delete service's marker_id field (supports comma lists AND
# inclusive ranges, e.g. "306-355") — a single typo'd range boundary (e.g. "306-3555")
# would otherwise fire thousands of sequential, irreversible delete requests against the
# live controller before the user notices. Confirm alone doesn't protect against this,
# since it's checked once per call, not once per resolved id.
MARKER_DELETE_MAX_COUNT = 200

# How many consecutive poll cycles coordinator._auto_suffix_unambiguous_knx retries a KNX
# object whose rename_knx_object() call failed, before giving up on it for the rest of this
# coordinator's runtime. Bounds a transient failure (e.g. a momentary HTTP error while Comexio
# is restarting) to a few retries instead of one permanent strike, while still capping a
# genuinely persistent failure (stale admin session, name collision) to a handful of attempts
# rather than hammering the API every ~15 min forever.
KNX_DPT_AUTOTAG_MAX_RETRIES = 3

# Best-effort Dimmer (DPT3.007) brightness tracking (see light.ComexioKnxLight): DPT3.007
# carries no absolute value at all, only relative increase/decrease telegrams — assumed
# time in seconds for one continuous move telegram to travel the full 0..255 brightness
# range, used to derive how long to hold the move telegram before sending the break
# telegram. Can only ever approximate the real actuator's own ramp time (user-accepted
# trade-off, 2026-09-20 — see project_knx_write_path_design memory). Tunable here rather
# than inline, see [[feedback_thresholds_in_const]].
KNX_DPT3_LIGHT_FULL_RANGE_SECONDS = 3.0

DEFAULT_HOST = "192.168.1.100"

# Extension firmware check: Comexio warns this call can briefly interrupt extension outputs
# while it runs, so it must not be polled like the other data. Gated instead on a change of
# api.comexio_version (already tracked for the catalog cache) — a base firmware update makes
# a matching extension update likely, so the check is deferred to the next nightly window
# and skipped entirely when the version hasn't moved since the last check.
FIRMWARE_CHECK_HOUR = 4
FIRMWARE_CHECK_MINUTE = 0


def fw_update_signal(server_id: str) -> str:
    """Dispatcher signal fired when a fresh extension firmware check result arrives."""
    return f"{DOMAIN}_{server_id}_fw_update"


# Web-IO analog range check: the bulk config scrape ($FubModules["10"], see aiocomexio.config
# _add_webhook_command) never returns a Web-IO command's actual Min/Max for HA's own
# commands (confirmed live 2026-08-30) — Comexio only exposes those via each command's
# individual edit form. Reading that form costs one HTTP GET per analog command
# (currently ~150-400), so — like the firmware check above — this runs on its own nightly
# schedule rather than on every poll or every manual sync. Offset by 20 minutes from
# FIRMWARE_CHECK_HOUR/MINUTE so the two nightly jobs don't burst requests at Comexio
# simultaneously.
WEBIO_RANGE_CHECK_HOUR = 4
WEBIO_RANGE_CHECK_MINUTE = 20

# Comexio OS update check (update entity, os_update_hint.py): Comexio asks its update server for the offered version,
# which takes ~8 s (and Comexio serialises requests), so it never runs on a poll — on Monday to Friday at these hours,
# plus once shortly after the entry is set up (the offer is not persistent, so a restart would otherwise leave the
# entity without one until the next window, over a weekend for two days).
OS_UPDATE_CHECK_HOURS = (8, 12, 16, 20)
OS_UPDATE_CHECK_LAST_WEEKDAY = 4  # datetime.weekday(): Monday 0 ... Friday 4
OS_UPDATE_FIRST_CHECK_DELAY_SEC = 300
# That first check is tried again while it cannot tell whether Comexio installs right now (an installation from before
# the restart is adopted only by a check), for about ten minutes.
OS_UPDATE_RETRY_DELAY_SEC = 120
OS_UPDATE_RETRY_MAX = 5
# Installing the offered release from the update entity (os_update_install.py): how often the progress is read, when an
# installation that never shows the new version is given up, and how long Comexio may answer with the old version
# without installing anything before that counts as failed.
OS_UPDATE_FOLLOW_INTERVAL_SEC = 10
OS_UPDATE_TIMEOUT_SEC = 1800
OS_UPDATE_IDLE_GIVE_UP_SEC = 300
# The progress the entity shows: Comexio took the job / Comexio does not answer (it restarts) / Comexio answers again
# and the version is still to be checked. 100 % is the end. Between STARTED and RESTARTING every new text of Comexio
# moves the bar on by a part of what is left, up to OS_UPDATE_PROGRESS_MESSAGES_CEILING (below RESTARTING, so a
# text never shows the restart): the number and the wording of Comexio's steps are not known, so this is an estimate.
OS_UPDATE_PROGRESS_STARTED = 25
OS_UPDATE_PROGRESS_MESSAGES_CEILING = 74
OS_UPDATE_PROGRESS_RESTARTING = 75
OS_UPDATE_PROGRESS_REACHABLE = 99
OS_UPDATE_PROGRESS_MESSAGES_DECAY = 0.7


def os_update_message_progress(changes: int) -> int:
    """The progress after Comexio's progress text changed `changes` times: STARTED for none, then ever smaller steps."""
    span = OS_UPDATE_PROGRESS_MESSAGES_CEILING - OS_UPDATE_PROGRESS_STARTED
    return OS_UPDATE_PROGRESS_STARTED + int(span * (1 - OS_UPDATE_PROGRESS_MESSAGES_DECAY ** max(changes, 0)))


# Comexio's own progress text during an installation: shown as this attribute of the update entity, and logged at
# INFO for the first OS_UPDATE_INFO_LOG_MAX changes of one installation (debug after that, a text with a counter in it
# must not flood the log).
OS_UPDATE_MESSAGE_ATTRIBUTE = "installation_message"
OS_UPDATE_INFO_LOG_MAX = 20
OS_UPDATE_RELEASE_URL = "https://www.comexio.com/firmware-download/"

# The configuration backup that the update entity's "Backup" choice takes before the OS update starts
# (config_backup.py): it lands on the Home Assistant host, in this directory under the config directory unless the
# option names another one, and the oldest files of this Comexio go once there are more than the option allows.
CONF_CONFIG_BACKUP_DIRECTORY = "config_backup_directory"
CONF_CONFIG_BACKUP_MAX_COUNT = "config_backup_max_count"
CONFIG_BACKUP_DEFAULT_SUBDIRECTORY = "comexio_backups"
CONFIG_BACKUP_MAX_COUNT_DEFAULT = 3
CONFIG_BACKUP_MAX_COUNT_CHOICES = (1, 2, 3, 5, 10)
# Owner only: the file holds the passwords of the installation.
CONFIG_BACKUP_FILE_MODE = 0o600
CONFIG_BACKUP_DIRECTORY_MODE = 0o700
CONFIG_BACKUP_FILE_SUFFIX = ".cfg"
# The write of a backup (a hanging target such as a network share) must not hold the sync lock for ever.
CONFIG_BACKUP_WRITE_TIMEOUT_SEC = 60


def os_update_signal(server_id: str) -> str:
    """Dispatcher signal fired when the offered OS release, the installed one or the progress changed."""
    return f"{DOMAIN}_{server_id}_os_update"


def config_backup_signal(server_id: str) -> str:
    """Dispatcher signal fired when a configuration backup was taken (the last-backup sensor follows it)."""
    return f"{DOMAIN}_{server_id}_config_backup"


# Nightly migration of the Web-IO commands to webhook ids of their own (dg): a command takes ~35 s to rewrite, so a
# run stops after its budget and the next night carries on.
WEBHOOK_MIGRATION_HOUR = 1
WEBHOOK_MIGRATION_MINUTE = 30
WEBHOOK_MIGRATION_BUDGET_SEC = 3.5 * 3600
WEBHOOK_MIGRATION_SAVE_EVERY = 20  # commands between two saves of the ledger
# The two things the migration can wait on for good: repairs raised (not fixable, they only say what to do) while the
# old id is still on, and deleted when it goes off or the cause is gone; id "{key}_{server_id}".
ISSUE_WEBHOOK_COMMANDS_STUCK = "webhook_commands_stuck"
ISSUE_WEBHOOK_RESTART = "webhook_restart_needed"
WEBHOOK_STUCK_LISTED = 10  # command names a log line or the repair of the stuck commands names
# Uptime readings that try to raise the migration's repairs again after a start (one every UPTIME_POLL_INTERVAL_SEC);
# a restore that failed every time leaves them to the nightly run instead of logging a traceback for as long as it runs.
WEBHOOK_RESTORE_ATTEMPTS = 3


def webhook_restart_notification_id(server_id: str) -> str:
    """Id of the notification that asks for a Comexio restart (raised, dismissed and dropped with the entry)."""
    return f"{DOMAIN}_{server_id}_webhook_restart"


# Before the old id goes off, every command is read back from Comexio (path and body). The reads start at the same
# nightly time as the rewrites, after them; a run that cannot finish them in its budget switches nothing off.
WEBHOOK_VERIFY_BUDGET_SEC = 1.5 * 3600
WEBHOOK_MIGRATION_PENDING = "pending"
WEBHOOK_MIGRATION_DONE = "done"
WEBHOOK_MIGRATION_FAILED = "failed"
WEBHOOK_MIGRATION_SKIPPED = "skipped"
WEBHOOK_MIGRATION_NEEDS_RESTART = "needs_restart"


def webio_range_check_entity_id(server_id: str) -> str:
    """Entity ID of the Web-IO range-check button — slugified so hyphens etc. in server_id stay valid.

    Used both at platform setup (button.py) and by the one-time migration that repoints
    any pre-existing registration built from the old, unslugified formula (__init__.py).
    """
    return f"button.comexio_{slugify(server_id)}_webio_range_check"


def one_line(text: object) -> str:
    """A name from Comexio on one line, for a log line, notification or service response.

    Control characters (newlines included) become spaces and runs of whitespace collapse: a newline in a
    name set in Comexio would forge extra log lines or break a notification's layout. Only for output, never
    for an identity (tokens, issue ids, option values keep the raw name). Any value is shown as str() would:
    a backup's name read back as null must not abort the log line or the work around it.
    """
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())


def one_line_values(placeholders: Mapping[str, object]) -> dict[str, str]:
    """Translation placeholders shown in a repair, every value on one line: the issue data keeps the raw names."""
    return {key: one_line(value) for key, value in placeholders.items()}


def _label_char(raw: str, index: int) -> str:
    char = raw[index]
    if char == "\\":
        return "\\\\"
    if char == " ":
        hidden = index in (0, len(raw) - 1) or raw[index - 1] == " "  # a space the frontend would not show
        return "\\x20" if hidden else char
    return char if char.isprintable() else ascii(char)[1:-1]


def distinct_one_line(text: object) -> str:
    """A name on one line for a selector label, different for every different name.

    one_line would show two names that differ only in line breaks or spacing alike, and a label is resolved
    back by equality. Here a control character, a space the frontend would not show (leading, trailing or
    repeated) and a backslash are written as escapes instead (`Hall\\nway`), so the label is the same on every
    rebuild and no two names share one. A name without such characters is shown unchanged.
    """
    raw = str(text)
    return "".join(_label_char(raw, index) for index in range(len(raw)))


def stable_object_id(unique_id: str) -> str:
    """Object id (entity_id without domain) a Comexio IO/Marker/KNX entity requests for itself.

    Derived from the unique_id alone — the technical address, e.g. "iosrv1_iox1_ai7" or
    "iosrv1_m12" — never from the (schema-built, renamable) display name, so a renamed
    description in Comexio or a changed naming schema never drifts the entity_id. HA only
    applies it when the entity is first registered (see entity.ComexioStableEntityIdMixin).
    """
    return slugify(unique_id.removeprefix("comexio_"))


def hub_era_object_id(server_id: str, name: str) -> str:
    """Object id HA derived for an entity named ``name`` on the hub device (named ``server_id``).

    The function plan entities moved to their own sub-device but keep requesting this id, so a
    new install gets the same entity_ids as before the move (see entity.ComexioFunctionPlanEntityMixin).
    """
    return slugify(f"{server_id} {name}")


def entity_id_migration_target(
    entity_id: str, unique_id: str, suggested_object_id: str | None, server_id: str
) -> str | None:
    """entity_id a registered Comexio entity should be migrated to, or None if it is fine as is.

    Entities that request a stable entity_id (see entity.ComexioStableEntityIdMixin) have it
    stored as the registry's suggested_object_id — that is the target, so an entity_id built
    by HA from the old display name converges on the technical address. Everything else
    (diagnostic buttons/sensors) is only corrected for the legacy doubled server prefix
    "comexio_<server>_<server>_" from before v0.7.5.
    """
    domain, slug = entity_id.split(".", 1)
    if suggested_object_id and suggested_object_id == stable_object_id(unique_id):
        target = f"{domain}.{suggested_object_id}"
    else:
        server_slug = slugify(server_id)
        double_prefix = f"comexio_{server_slug}_{server_slug}_"
        if not slug.startswith(double_prefix):
            return None
        target = f"{domain}.comexio_{server_slug}_{slug[len(double_prefix) :]}"
    return None if target == entity_id else target


def migrate_entry_options(minor_version: int, data: Mapping[str, Any], options: Mapping[str, Any]) -> dict[str, Any]:
    """Options of a config entry migrated from ``minor_version`` to CONFIG_ENTRY_MINOR_VERSION."""
    new_options = dict(options)
    if minor_version < 2:
        new_options[CONF_KNX_PRERELEASE_CLEANUP_PENDING] = True
    if minor_version < 3:
        if CONF_SCHEMA_IO not in data and CONF_SCHEMA_IO not in options:
            # Never saved a schema, i.e. ran on the old default: keep its entity names as they are.
            new_options[CONF_SCHEMA_IO] = LEGACY_DEFAULT_SCHEMA_IO
        # "Ignore" was given for the old, much narrower doubled-prefix repair; the stable
        # entity_id migration is a different question and must be offered once.
        new_options.pop(CONF_ENTITY_ID_MIGRATION_IGNORED, None)
    if minor_version < 4:
        saved = options.get(CONF_COVER_KEYWORDS, data.get(CONF_COVER_KEYWORDS))
        if saved is not None and parse_keyword_list(saved) == parse_keyword_list(LEGACY_DEFAULT_COVER_KEYWORDS):
            # Saved the old default unchanged (the options form stores the shown default too).
            new_options[CONF_COVER_KEYWORDS] = DEFAULT_COVER_KEYWORDS
    return new_options


def parse_keyword_list(keywords: Any) -> list[str]:
    """A comma-separated keyword option as a list: lower-case, stripped, no blanks (coordinator + migration)."""
    return [kw.strip().lower() for kw in str(keywords).split(",") if kw.strip()]


# Result dict keys shared between coordinator._async_webio_range_check_tick and the
# range-check button's notification — extracted so both sides can't drift apart on a typo.
RANGE_CHECK_CHECKED = "checked"
RANGE_CHECK_FIXED = "fixed"
RANGE_CHECK_FAILED = "failed"
RANGE_CHECK_CORRECTION_FAILED = "correction_failed"
RANGE_CHECK_EXCLUDED = "excluded"
RANGE_CHECK_SKIPPED = "skipped"


# Bus workload monitoring: independent fast poll of the Comexio internal bus/CPU load,
# separate from the main config-audit coordinator (which runs every few minutes). The raw
# reading is exposed as a sensor; sustained-rise/overload detection is handled by the
# Bus-Load-Watchdog below, which needs the sample history the poll builds up.
BUS_LOAD_POLL_INTERVAL_SEC = 10

# Consecutive failed ticks before the diagnostics fall back to "unknown" instead of
# silently keeping the last successful reading forever.
BUS_LOAD_FAIL_STREAK_THRESHOLD = 3

# System info: the uptime has its own 5-minute poll, so a reboot shows within one interval. Free storage
# and time server settings ride the config poll (their interval is the user's scan interval): the dashboard
# page they come from is the slow request of the system info, and Comexio answers it in seconds.
UPTIME_POLL_INTERVAL_SEC = 300
# Consecutive failed polls before the readings fall back to "unknown" (one hiccup keeps the last values).
# Counted per source: 2 failed uptime ticks, or 2 failed config polls for the storage and time server part.
SYSTEM_INFO_FAIL_STREAK_THRESHOLD = 2
# The boot time is now - uptime, which moves by the request latency on every poll: an estimate
# within this many seconds of the known boot time keeps it (no state change, no recorder row).
SYSTEM_BOOT_TIME_TOLERANCE_SEC = 60


def system_info_signal(server_id: str) -> str:
    """Dispatcher signal fired after every system info poll (see coordinator._async_system_info_tick)."""
    return f"{DOMAIN}_{server_id}_system_info_update"


def plan_watch_signal(server_id: str) -> str:
    """Dispatcher signal fired after every plan watchdog check (keeps the problem sensor's last_check current)."""
    return f"{DOMAIN}_{server_id}_plan_watch"


def io_push_signal(server_id: str, ext_id: str | int, identifier: str) -> str:
    """Dispatcher signal fired when a webhook push stored a value of this IO (an event entity listens, see event.py).

    Only a push fires it: a poll reads the IO too, but says nothing about when its value changed. The IO is named by
    its extension's id and its identifier (case-insensitive), not by its Comexio id (Comexio may hand an id to
    another IO) and not by the extension's name (a rename in Comexio would leave a listener on the old signal).
    """
    return f"{DOMAIN}_{server_id}_io_push_{ext_id}_{identifier.lower()}"


def doorstation_pictures_signal(server_id: str, ext_id: int | str) -> str:
    """Dispatcher signal fired when the newest bell or motion picture of a Doorstation changed (see image.py)."""
    return f"{DOMAIN}_{server_id}_doorstation_pictures_{ext_id}"


def bus_load_signal(server_id: str) -> str:
    """Dispatcher signal fired when a fresh Comexio bus workload reading arrives."""
    return f"{DOMAIN}_{server_id}_bus_load_update"


def certificate_check_signal(entry_id: str) -> str:
    """Dispatcher signal fired when the rule's check of a changed certificate (#294) starts, sees another or ends."""
    return f"{DOMAIN}_{entry_id}_certificate_check"


# Function plan run states (running / stopped), asked for all plans in one dashboard/refresh
# request (~90 ms for 26 plans, measured live 2026-10-01). A plan started or stopped in Comexio
# Studio sends no webhook, so the state is polled:
# - without an armed plan preview, on its own timer;
# - with one, piggybacked on the preview's connection-value poll, but no more often than this.
#   The debug box polls the element values every 0.5 s, and those matter more there.
FUNCTION_PLAN_RUN_STATE_POLL_INTERVAL_SEC = 60
FUNCTION_PLAN_RUN_STATE_PREVIEW_INTERVAL_SEC = 5
FUNCTION_PLAN_RUN_STATE_PREVIEW_DEBUG_INTERVAL_SEC = 10
# An open plan card counts as gone once its keepalive (every 30 s) stays away this long. Generous on
# purpose: browsers throttle timers in background tabs to about once a minute.
PREVIEW_CARD_ALIVE_SEC = 150
# The last rendered plan preview is kept in .storage for a restart, at most this long after a render. A live
# preview re-renders every few seconds; the delay bundles those renders into one write (HA's final write on
# shutdown and the entry unload save a pending one).
PLAN_PREVIEW_SAVE_DELAY_SEC = 30
# Consecutive failed run-state fetches before the plan run-state sensors turn unavailable
# instead of showing the last known state forever.
FUNCTION_PLAN_RUN_STATE_FAIL_STREAK_THRESHOLD = 3
# Full polls in a row that read the config page but not its plan list ($Fubs) before the plan
# run-state sensors turn unavailable: the cached plan list is kept meanwhile, so a plan deleted
# in Comexio would otherwise stay on as an available "stopped" sensor.
FUNCTION_PLAN_LIST_UNREAD_THRESHOLD = 2
# Recent config fetches whose run-state mark ComexioAPI remembers (by their $Fubs dict), so every
# path that writes a fetched plan list into the cache keeps HA's newer run states. More than this
# many fetches in flight at once never happens (Comexio serializes requests).
FUNCTION_PLAN_FETCH_MARK_SLOTS = 8
# Watchdog of the HA-managed plans (plan_map, trigger plan included), see plan_watchdog.py.
# A plan HA itself stopped this recently is not judged: sort, connect and restore stop a plan
# and start it again, and the bus-load cascade does the same, without holding the poll back.
FUNCTION_PLAN_WATCHDOG_HA_STOP_GRACE_SEC = 300
# States of the function plan run-state sensor (enum); starting/stopping while HA itself
# starts or stops the plan (coordinator.async_plan_transition).
PLAN_RUN_STATE_RUNNING = "running"
PLAN_RUN_STATE_STOPPED = "stopped"
PLAN_TRANSITION_STARTING = "starting"
PLAN_TRANSITION_STOPPING = "stopping"
PLAN_RUN_STATES = [PLAN_RUN_STATE_RUNNING, PLAN_RUN_STATE_STOPPED, PLAN_TRANSITION_STARTING, PLAN_TRANSITION_STOPPING]
# A successful function_plan_stop/activate only logs: the run-state sensor already shows the
# result. True brings back the "OK" notification; a failure always notifies.
FUNCTION_PLAN_RUN_STOP_SUCCESS_NOTIFICATION = False
# Failed auto-starts of one plan (start refused, or stopped again within the window below) after
# which Plan Auto-Start gives up on it: the plan likely has an error, so a "check the plan" repair
# and alarm push replace further tries. It resumes once the plan is seen running again.
FUNCTION_PLAN_WATCHDOG_MAX_FAILED_STARTS = 2
# A plan that stops again this soon after its auto-start counts as a failed auto-start; one that
# ran longer counts as healthy and starts with a clean slate.
FUNCTION_PLAN_WATCHDOG_RESTOP_WINDOW_SEC = 600
# Minimum gap after a refused auto-start before the next attempt: a check can follow within seconds
# (switch turned on, fast preview polling), which would use up both attempts on a short-lived refusal.
FUNCTION_PLAN_WATCHDOG_RETRY_MIN_INTERVAL_SEC = 60
# Minimum gap before a deleted plan's alarm push that reached no notify service is sent again: the
# checks run every few seconds while a plan card is open, and a removed phone must not get a retry each.
FUNCTION_PLAN_WATCHDOG_PUSH_RETRY_SEC = 300
# Longest wait for one notify service to take a watchdog push; a slower one counts as failed (retried like any).
FUNCTION_PLAN_WATCHDOG_PUSH_TIMEOUT_SEC = 30
# After Comexio was unreachable (a poll or run-state fetch failed to connect, or HA's own emergency
# reboot) the watchdog waits this long from the first successful read before judging the plans
# again: a booting Comexio starts its plans itself, so a stopped plan then is no fault.
FUNCTION_PLAN_WATCHDOG_BOOT_GRACE_SEC = 600
# hass.data key: entry ids whose last setup attempt could not reach Comexio, so the retry that
# succeeds starts the boot grace above (each attempt builds a new coordinator).
SETUP_UNREACHABLE_ENTRIES = f"{DOMAIN}_setup_unreachable"
# Two-stage start: at a Home Assistant start and at a reload by the user the entry is set up from the saved config
# plus one read of the live values, and the first full poll follows in the background.
# hass.data key: entry ids whose next setup runs the full poll up front: a reload of the integration's own (after a
# sync, changed options, a config changed since it was saved, ...). Set by coordinator.mark_full_setup.
FULL_SETUP_ENTRIES = f"{DOMAIN}_full_setup"
# hass.data key: entry id -> host of the entries unloaded in this run. While Home Assistant runs, only such an entry
# may be set up in two stages: its saved config is the one of the Comexio it was just connected to.
UNLOADED_ENTRY_HOSTS = f"{DOMAIN}_unloaded_entry_hosts"
# Pause before the background poll is tried again after a failed one; doubled each time up to the maximum.
FIRST_POLL_RETRY_SEC = 30
FIRST_POLL_RETRY_MAX_SEC = 900
# What a user action learns while that first poll is still running.
FIRST_POLL_RUNNING_MSG = "Comexio is still being read after the integration started. Please try again in a minute."
# What the "Update values" button learns when it cannot read right now / when Comexio gave no values.
VALUES_REFRESH_BLOCKED_MSG = (
    "The values cannot be updated right now: a sync, a restore or a full read of Comexio is running (it updates "
    "them itself), or the changed certificate is not accepted yet. Please try again in a minute."
)
# The event Home Assistant's logbook.log service fires; the logbook shows it as an entry of the entity (no import of
# the logbook component needed).
LOGBOOK_ENTRY_EVENT = "logbook_entry"
VALUES_REFRESH_FAILED_MSG = (
    "Comexio gave no values for some or all of them; what it did answer is applied, the rest keeps its last value. "
    "See the log for the cause."
)
VALUES_REFRESH_UNREACHABLE_MSG = (
    "Comexio could not be reached for a new login; what it did answer is applied, the rest keeps its last value."
)
# ComexioAPI.last_login_error when the server could not be reached or answered garbage.
LOGIN_ERROR_CONNECTION = "connection"
# ComexioAPI.last_login_error when the server presented another certificate than the pinned one.
LOGIN_ERROR_CERTIFICATE = "certificate"
# What a user action learns when its login met LOGIN_ERROR_CERTIFICATE.
CERTIFICATE_CHANGED_MSG = (
    "Comexio presents another certificate than the pinned one — nothing is sent to it until you decide "
    "in Settings → Repairs."
)
# ComexioAPI.last_login_error when Comexio answered and refused the credentials (setup and poll ask for reauth).
LOGIN_ERROR_REJECTED = "rejected"
# What a user action learns when its login met LOGIN_ERROR_REJECTED.
LOGIN_REJECTED_MSG = "Comexio rejected the admin login — please check the credentials (reconfigure the integration)."
# notify services (e.g. "mobile_app_pixel_8") that get a push with a "Start plan" action when a
# managed plan stops; the action comes back as a mobile_app_notification_action event.
CONF_FUNCTION_PLAN_WATCHDOG_NOTIFY = "function_plan_watchdog_notify"
# Longest the watchdog holds back a newly stopped plan while the plan list is re-read to tell a deleted
# plan from a stopped one (a full poll takes a few seconds; one that brings no plan list must not mute it).
FUNCTION_PLAN_WATCHDOG_EXISTENCE_CHECK_MAX_SEC = 120
# Longest an unload (HA's own reload) waits for a running sync, function plan restore or edit.
FUNCTION_PLAN_UNLOAD_WAIT_SEC = 120
# How often that unload looks whether the restore is over (it watches the lock, see async_wait_before_unload).
FUNCTION_PLAN_UNLOAD_POLL_SEC = 0.5
# Longest a deleted plan's Restore (watchdog push or repair) waits for a restore running elsewhere.
FUNCTION_PLAN_VANISHED_RESTORE_WAIT_SEC = 120
# How often that Restore compares the plan now holding the deleted plan's ID, should another take it meanwhile.
FUNCTION_PLAN_RENAME_CHECK_ATTEMPTS = 3
# Longest error detail a failed Restore names in its notification (an aiohttp error may carry a whole URL).
FUNCTION_PLAN_RESTORE_ERROR_DETAIL_MAX = 200
# User plans (not managed by HA) the watchdog also keeps an eye on: list of picks "<fub_id>:<name>"
# (see watchdog_user_plan_pick); a bare "<fub_id>" is a pick saved before the name was.
CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS = "function_plan_watchdog_user_plans"
MOBILE_APP_NOTIFICATION_ACTION_EVENT = "mobile_app_notification_action"


def function_plan_run_state_unique_id(server_id: str, fub_id: int | str) -> str:
    """unique_id of a function plan's run-state binary sensor — the plan id only, never its name."""
    return f"comexio_{server_id}_fub{fub_id}".lower()


def doorstation_camera_unique_id(server_id: str, ext_id: int | str) -> str:
    """unique_id of a Doorstation's camera — the extension id only, never its name."""
    return f"comexio_{server_id}_doorstation{ext_id}_camera".lower()


def doorstation_doorbell_unique_id(server_id: str, ext_id: int | str, identifier: str) -> str:
    """unique_id of the doorbell event of a bell button (DI1-DI3) — the extension id and the identifier only."""
    return f"comexio_{server_id}_doorstation{ext_id}_{identifier}_doorbell".lower()


def doorstation_picture_unique_id(server_id: str, ext_id: int | str, kind: str) -> str:
    """unique_id of a Doorstation's picture entity (kind `bell` or `motion`) — the extension id and the kind only."""
    return f"comexio_{server_id}_doorstation{ext_id}_{kind}_picture".lower()


def extension_firmware_update_unique_id(server_id: str, ext_name: str) -> str:
    """unique_id of an extension module's firmware update entity, from the extension's name as Comexio reports it."""
    return f"comexio_{server_id}_{ext_name}_firmware_update".lower()


def quickbus_io_unique_id(server_id: str, io_id: str | int) -> str:
    """unique_id of a Quickbus IO's entity — its IO Id only: G1/TL1 repeat on every device of a kind."""
    return f"comexio_{server_id}_{SOURCE_CATEGORIES[WebioClass.QUICKBUS].unique_id_infix}{io_id}".lower()


def io_unique_id(server_id: str, io: Mapping[str, Any]) -> str:
    """unique_id of an IO's entity, from its extension's name and identifier as Comexio reports them."""
    return f"comexio_{server_id}_{io['ext_name']}_{io['identifier']}".lower()


# Comexio's name for the IO-Server's own onboard IOs: its HA device keeps the plain name.
BASE_EXTENSION_NAME = "BASE"


def extension_device_name(server_id: str, ext_name: str) -> str:
    """HA device name of an extension module: "<server> EXT - <name>", so all modules list together.

    The IO-Server's onboard IOs (BASE) stay "<server> BASE" — the main unit, not an add-on module.
    """
    if is_base_extension(ext_name):
        return f"{server_id} {BASE_EXTENSION_NAME}"
    return f"{server_id} EXT - {one_line(ext_name)}"


def is_base_extension(ext_name: str) -> bool:
    """True for the IO-Server's onboard IOs — case-insensitive, like their lower-cased device identifier."""
    return ext_name.upper() == BASE_EXTENSION_NAME


def offline_io_skipped(io: Mapping[str, Any], include_offline: bool) -> bool:
    """True for an IO of an offline extension that gets no entity: include_offline_extensions is off
    and its extension is not one of OFFLINE_EXTENSION_PREFIXES_ALWAYS_INCLUDED."""
    return (
        bool(io.get("offline"))
        and not include_offline
        and not str(io.get("ext_name", "")).startswith(OFFLINE_EXTENSION_PREFIXES_ALWAYS_INCLUDED)
    )


# Per extension TypeId (canonical text), the identifiers (upper case) of writable IOs that Comexio resets to 0 by
# itself right after a 1, though aiocomexio does not flag them `momentary` yet. flag_momentary_io_exceptions sets the
# flag for them, so each gets a button instead of a switch (io_is_momentary). Keyed by device type like aiocomexio's
# own rule (_MOMENTARY_IO_RES): another module's IO of the same name stays what it is.
# "16": the Doorstation, "SCREENSHOT1" its screenshot trigger. Drop the entry once the pinned aiocomexio flags it.
# The IO field aiocomexio sets for a key press and flag_momentary_io_exceptions sets for its exceptions.
IO_MOMENTARY_KEY = "momentary"
MOMENTARY_IO_EXCEPTIONS: Mapping[str, frozenset[str]] = {"16": frozenset({"SCREENSHOT1"})}
# Longest id taken as canonical text; a longer digit string is no id (aiocomexio's _strict_id caps the same way).
_MAX_TYPE_ID_DIGITS = 18


def _canonical_type_id(value: Any) -> str | None:
    """An extension TypeId as canonical text (16, "16" and "016" are "16"); None if it is no id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if 0 <= value < 10**_MAX_TYPE_ID_DIGITS else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= _MAX_TYPE_ID_DIGITS:
        return str(int(value))
    return None


def extension_type_ids(fub_modules: Any) -> dict[str, str]:
    """The TypeId of each extension in a raw config's $FubModules, keyed by its group key (the IOs' ext_id)."""
    group = fub_modules.get("1") if isinstance(fub_modules, Mapping) else None
    type_ids: dict[str, str] = {}
    for ext_id, ext_content in iter_group(group):
        meta = ext_content.get("extension") if isinstance(ext_content, Mapping) else None
        if isinstance(meta, Mapping) and (type_id := _canonical_type_id(meta.get("TypeId"))) is not None:
            type_ids[ext_id] = type_id
    return type_ids


def flag_momentary_io_exceptions(ios: Iterable[MutableMapping[str, Any]], fub_modules: Any) -> None:
    """Flag `momentary` on the IOs of MOMENTARY_IO_EXCEPTIONS, the key presses aiocomexio does not flag yet.

    By the same rule as aiocomexio's flag: the extension's type and the identifier, for a writable IO that is no
    Quickbus IO (its identifier repeats per device); the IO type table is not asked.
    """
    type_ids = extension_type_ids(fub_modules)
    for io in ios:
        identifiers = MOMENTARY_IO_EXCEPTIONS.get(type_ids.get(str(io.get("ext_id")), ""), frozenset())
        if (
            str(io.get("identifier", "")).upper() in identifiers
            and io.get("quickbus") is None
            and not io.get("is_input", True)
        ):
            io[IO_MOMENTARY_KEY] = True


def io_is_momentary(io: Mapping[str, Any]) -> bool:
    """True for a writable IO that Comexio resets to 0 by itself after a 1: a key press, not a switch.

    The `momentary` flag: aiocomexio's (a Multiroom-Server's Next1/Prev1/Play1/Pause1/Toggle1, a Touchpanel's
    DisplayOn1) or flag_momentary_io_exceptions' (a Doorstation's Screenshot1). Both go by device type and
    identifier alone, so the flag holds even where the IO type table has no row. A Quickbus IO is never one: its
    identifier repeats per device and the Comexio API refuses its writes.
    """
    if io.get("quickbus") is not None or io.get("is_input", True):
        return False
    return bool(io.get(IO_MOMENTARY_KEY))


def io_type(io: Mapping[str, Any]) -> str:
    """The type of an IO: the leading letters of its identifier, upper case ("QI" for QI4, "" without letters).

    "Q" (relay output) and "QI" (power input) are two types: the whole letter run counts, never a prefix of it.
    """
    match = IO_TYPE_RE.match(str(io.get("identifier", "")).strip().upper())
    return match.group() if match else ""


def normalize_io_types(values: Iterable[Any]) -> list[str]:
    """The IO types of a form input: upper case, each once, in the order given.

    Raises ValueError naming the entries that are no type (letters only: "QI", not "QI4" or "Q I").
    """
    if isinstance(values, str):
        # A bare string is no list of types: iterating it would read "QI" as the two types Q and I.
        raise ValueError(f"Not a list of IO types: {values!r}")
    types: dict[str, None] = {}
    invalid: list[str] = []
    for value in values:
        text = str(value).strip().upper()
        if IO_TYPE_RE.fullmatch(text):
            types[text] = None
        else:
            invalid.append(str(value))
    if invalid:
        raise ValueError(f"Not an IO type: {', '.join(repr(entry) for entry in invalid[:3])}")
    return list(types)


def ignored_io_types(conf: Mapping[str, Any]) -> frozenset[str]:
    """The IO types left out of the import; empty while the option was never saved (#317).

    Read leniently: a saved entry that is not a string of letters is ignored, never an error — the value comes
    from stored options, which an older or hand-edited entry may hold in another shape.
    """
    saved = conf.get(CONF_IGNORED_IO_TYPES)
    if not isinstance(saved, list | tuple | set | frozenset):
        return frozenset()
    return frozenset(
        text for value in saved if isinstance(value, str) and IO_TYPE_RE.fullmatch(text := value.strip().upper())
    )


def known_io_types(data: Mapping[str, Any]) -> list[str]:
    """The IO types of the server's extensions, sorted: what the ignored-types field offers besides the usual ones.

    From io_all, which still holds the IOs of an ignored type; Quickbus IOs are no extension IOs and stay out.
    """
    return sorted(
        {found for io in data.get("io_all", data.get("io", [])) if not io.get("quickbus") and (found := io_type(io))}
    )


def known_extension_names(data: Mapping[str, Any], include_offline: bool) -> set[str]:
    """Names of the extensions the poll reports IOs for, offline ones only with ``include_offline``.

    Counts Quickbus hosts too: a module that only hosts Quickbus devices lists no IO of its own, and the IOs left out
    by their type (#317): a module whose IOs are all of those types keeps its device and firmware entity.
    """
    ios = (*data.get("io", []), *data.get(IGNORED_TYPE_IO_DATA_KEY, []), *data.get(QUICKBUS_IO_DATA_KEY, []))
    return {io["ext_name"] for io in ios if include_offline or not io.get("offline")}


def marker_device_name(server_id: str) -> str:
    """HA device name of the marker group: "<server> Markers"."""
    return f"{server_id} Markers"


def extension_firmware_object_id(server_id: str, ext_name: str) -> str:
    """Object id of an extension's firmware entity, as HA derived it before the device got its "EXT - " tag.

    The entity names itself "Firmware" on the extension device, so HA would now derive
    "<server> EXT - <ext> Firmware"; requesting the old id keeps new installs on the same ids.
    """
    return slugify(f"{server_id} {ext_name} Firmware")


def quickbus_device_name(server_id: str, device_name: str) -> str:
    """HA device name of a Quickbus device: "<server> QB - <name>", so all Quickbus devices list together."""
    return f"{server_id} QB - {one_line(device_name)}"


def quickbus_io_platform(io: Mapping[str, Any]) -> str:
    """Platform of a Quickbus IO's entity: read-only always (no known API write path for its address)."""
    return "binary_sensor" if io.get("is_binary") else "sensor"


def onewire_unique_id_prefix(server_id: str) -> str:
    """The unique_id prefix every 1-Wire sensor entity of a server shares."""
    return f"comexio_{server_id}_{SOURCE_CATEGORIES[WebioClass.ONEWIRE].unique_id_infix}".lower()


def onewire_unique_id(server_id: str, address: str) -> str:
    """unique_id of a 1-Wire sensor's entity — its address (OT1), which stays when the sensor is renamed."""
    return f"{onewire_unique_id_prefix(server_id)}{address}".lower()


def onewire_problem_unique_id(server_id: str) -> str:
    """unique_id of the 1-Wire problem sensor (read errors, sensors not found)."""
    return f"comexio_{server_id}_onewire_problem"


def onewire_platform(sensor: Mapping[str, Any]) -> str:
    """Platform of a 1-Wire sensor's entity: read-only always, binary_sensor for a digital one."""
    return "binary_sensor" if sensor.get("type") == "digital" else "sensor"


def onewire_device_name(server_id: str) -> str:
    """HA device name of the 1-Wire bus: "<server> 1-Wire", carrying every 1-Wire sensor."""
    return f"{server_id} 1-Wire"


def onewire_entity_name(sensor: Mapping[str, Any]) -> str:
    """Entity name of a 1-Wire sensor: its address and, if Comexio has one, its name ("OT1 Kitchen")."""
    label = one_line(sensor.get("title") or "")
    return f"{sensor['address']} {label}" if label else sensor["address"]


# Problem kinds of onewire_problems(), also the 1-Wire problem sensor's attribute names.
ONEWIRE_PROBLEM_READ_ERROR = "read_error"
ONEWIRE_PROBLEM_NOT_FOUND = "not_found"
# Configured, but the 1-Wire monitor does not list it at all.
ONEWIRE_PROBLEM_MISSING = "missing"


def onewire_reading_ok(statuses: Mapping[str, OneWireStatus] | None, address: str) -> bool:
    """Whether the sensor at address may show its reading: True while the status is unknown, else its status's ok."""
    return statuses is None or ((status := statuses.get(address)) is not None and status.ok)


def onewire_problems(statuses: Mapping[str, OneWireStatus], addresses: Iterable[str]) -> dict[str, list[str]]:
    """The configured sensors (addresses) with a problem, per kind, each list sorted."""
    found: dict[str, list[str]] = {
        ONEWIRE_PROBLEM_READ_ERROR: [],
        ONEWIRE_PROBLEM_NOT_FOUND: [],
        ONEWIRE_PROBLEM_MISSING: [],
    }
    for address in sorted(set(addresses)):
        if (status := statuses.get(address)) is None:
            found[ONEWIRE_PROBLEM_MISSING].append(address)
        elif not status.visible:
            found[ONEWIRE_PROBLEM_NOT_FOUND].append(address)
        elif not status.online:
            found[ONEWIRE_PROBLEM_READ_ERROR].append(address)
    return found


def function_plan_id(fid: Any) -> int | None:
    """Plan id of a $Fubs key (api.fub_data), None for a key that is no plan id as str(fub_id) spells it.

    Only the canonical spelling counts ("08" does not): every lookup goes by fub_data.get(str(fub_id)).
    """
    text = str(fid)
    # isascii+isdecimal, not isdigit: "²".isdigit() is True but int("²") raises.
    return int(text) if text.isascii() and text.isdecimal() and str(int(text)) == text else None


def function_plan_ids(fub_data: Mapping[str, Any]) -> set[int]:
    """Plan ids in a $Fubs listing (api.fub_data), skipping keys that are no plain number."""
    return {fub_id for fid in fub_data if (fub_id := function_plan_id(fid)) is not None}


def _readable_plan_entry_id(fid: Any, info: Any) -> int | None:
    """Plan id of a readable $Fubs entry: a canonical key, dict info, and an Id it carries matching the key."""
    if (fub_id := function_plan_id(fid)) is None or not isinstance(info, dict):
        return None
    if "Id" in info and str(info["Id"]) != str(fid):
        return None
    return fub_id


def function_plans(fub_data: Mapping[str, Any]) -> Iterator[tuple[int, dict[str, Any]]]:
    """(fub_id, plan info) per readable plan in a $Fubs listing (see unreadable_plan_keys for what is skipped)."""
    for fid, info in fub_data.items():
        if (fub_id := _readable_plan_entry_id(fid, info)) is not None:
            yield fub_id, info


def function_plan_info(fub_data: Mapping[Any, Any], fub_id: int | str) -> dict[str, Any]:
    """The $Fubs info of plan fub_id, {} when it is not listed or its entry is unreadable."""
    key = str(fub_id)
    info: Any = fub_data.get(key)
    if info is None and (plan_id := function_plan_id(key)) is not None:
        info = fub_data.get(plan_id)  # a listing keyed by int, which function_plan_id accepts as well
    return info if _readable_plan_entry_id(key, info) is not None else {}


def unreadable_plan_keys(fub_data: Mapping[str, Any]) -> list[str]:
    """Keys of a $Fubs listing function_plans skips.

    A key that is no plan id as str(fub_id) spells it, an entry that is no plan info, or an Id the entry
    carries that differs from its key. A listing with any such key is unknown, never "these plans are
    gone": the skipped entry may be a plan.
    """
    return [str(fid) for fid, info in fub_data.items() if _readable_plan_entry_id(fid, info) is None]


# Sync actions acting on the audit's function plan findings only: refused while the plan list has
# unreadable entries (the findings are unknown then), so the repair dialog does not offer them either.
PLAN_WIRING_ACTIONS = frozenset({"function_plan_add_missing", "knx_bridge_add_missing"})


def watchdog_user_plan_pick(fub_id: int, name: str) -> str:
    """Saved form of a user plan picked for the watchdog: its ID and its name.

    Comexio reuses the IDs of deleted plans, so the ID alone would hand the pick to a stranger's plan.
    """
    return f"{fub_id}:{name}"


def parse_watchdog_user_plan_pick(value: object) -> tuple[int, str | None] | None:
    """(fub_id, name) of a saved pick, name None for a bare ID saved before the name was; None if unreadable."""
    raw_id, separator, name = str(value).partition(":")
    if not raw_id.isdigit():
        return None
    return int(raw_id), (name if separator else None)


def repointed_watchdog_user_plan_picks(
    options: Mapping[str, Any], plan_name: str, old_fub_id: int, new_fub_id: int, *, old_id_still_live: bool = False
) -> list[Any] | None:
    """The watchdog's user-plan picks with plan_name's pick moved from old_fub_id to new_fub_id.

    For a restore-as-new, which gives a plan a fresh ID: the watched plan stays watched. A bare-ID
    pick (saved before names were) moves too when old_fub_id is free, as it can only mean this
    plan; while another plan holds old_fub_id (old_id_still_live) it watches that one and stays.
    None if no pick matched.
    """
    movable_names = (plan_name,) if old_id_still_live else (None, plan_name)
    raw_picks = options.get(CONF_FUNCTION_PLAN_WATCHDOG_USER_PLANS)
    if not isinstance(raw_picks, list):
        return None
    moved = False
    picks: list[Any] = []
    for value in raw_picks:
        pick = parse_watchdog_user_plan_pick(value)
        kept = value
        if pick is not None and pick[0] == old_fub_id and pick[1] in movable_names:
            kept = watchdog_user_plan_pick(new_fub_id, plan_name)
            moved = True
        if kept not in picks:
            picks.append(kept)
    return picks if moved else None


# Bus-Load-Watchdog: self-healing reaction to a sustained bus-load rise (observed root cause:
# a Comexio-side WebIO command stack that gets stuck over many hours; restarting the HA-managed
# cluster function plans relieves it — discovered manually 2026-07-30/31). Kept as plain module
# constants (not options-flow fields) so they can be tuned without picking through the logic.
#
# Rise-detection window/threshold are a first estimate from the real incident (~20 percentage
# points over ~40h, i.e. ~0.5pp/h): a 6h window with a 10pp threshold would fire around the
# halfway mark of a comparable slow-burn rise, well before it reaches critical levels. Tune
# after living with real data rather than reworking the algorithm.
BUS_LOAD_STARTUP_GRACE_SEC = 900  # no rise-evaluation for 15 min after coordinator start
BUS_LOAD_RISE_WINDOW_SEC = 21600  # 6h comparison window
BUS_LOAD_RISE_THRESHOLD_PCT = 10  # rise over the window that counts as "sustained"
BUS_LOAD_SMOOTHING_SAMPLES = 5  # last N 10s ticks averaged into "current" (ignore single spikes)

CASCADE_POST_STOP_WAIT_SEC = 30  # wait after stopping each managed plan, before restarting it
CASCADE_POST_RESTART_SETTLE_SEC = 30  # wait after restarting, before checking for recovery
CASCADE_RECOVERY_DROP_PCT = 10  # drop from the pre-cascade baseline that counts as "recovered"
CASCADE_COOLDOWN_SEC = 1800  # don't re-trigger a cascade for this long after one finishes

EMERGENCY_REBOOT_WINDOW_SEC = 300  # 5 min sustained-average window
EMERGENCY_REBOOT_THRESHOLD_PCT = 90  # average bus load over the window that triggers a reboot
EMERGENCY_REBOOT_COOLDOWN_SEC = 3600  # don't re-trigger for 1h after a reboot (system is rebooting)

WATCHDOG_HISTORY_MAX_ENTRIES = 20  # trim limit for the persisted watchdog event log

CONF_BUS_WATCHDOG_ENABLED = "bus_watchdog_enabled"
DEFAULT_BUS_WATCHDOG_ENABLED = True  # cascade-restarts HA-managed plans only, non-destructive
CONF_BUS_WATCHDOG_AUTO_REBOOT = "bus_watchdog_auto_reboot"
DEFAULT_BUS_WATCHDOG_AUTO_REBOOT = False  # gates the immediate, unconfirmed system reboot call


# Function Plan backup/restore: rotating snapshot slots per plan (see function_plan_backup.py).
FUNCTION_PLAN_AUTO_BACKUP_SLOTS = 3
FUNCTION_PLAN_CHANGE_BACKUP_SLOTS = 10
CONF_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS = "function_plan_backup_retention_months"
DEFAULT_FUNCTION_PLAN_BACKUP_RETENTION_MONTHS = 6
TIMESTAMP_DISPLAY_FORMAT = "%d.%m.%Y %H:%M"
# Last entry of the 'Plan' selector: switches the plan card to the backups of deleted
# plans. A view choice only — it never replaces the persisted managed plan (see
# coordinator.get_managed_function_plan_fub_id), so audit and sync keep working meanwhile.
FUNCTION_PLAN_ORPHANED_VIEW_OPTION = "Orphaned plans"

# The six live-plan-state services with a services.yaml `fub_id` dropdown that needs to stay in
# sync with the managed plan set (services/_yaml_sync.py) — single source of truth also used by
# services/__init__.py's registration, so the two lists can't silently diverge. Named individually
# (rather than relying on positional unpacking of FUNCTION_PLAN_SERVICE_NAMES) so a reorder can't
# silently swap which service a consumer module thinks it's registering.
FUNCTION_PLAN_SERVICE_CONNECT = "function_plan_connect"
FUNCTION_PLAN_SERVICE_SORT = "function_plan_sort"
FUNCTION_PLAN_SERVICE_STOP = "function_plan_stop"
FUNCTION_PLAN_SERVICE_ACTIVATE = "function_plan_activate"
FUNCTION_PLAN_SERVICE_VISUALIZE = "function_plan_visualize"
FUNCTION_PLAN_SERVICE_ANALYZE = "function_plan_analyze"
FUNCTION_PLAN_SERVICE_FLOW_DIAGRAM = "function_plan_flow_diagram"
FUNCTION_PLAN_SERVICE_NAMES = (
    FUNCTION_PLAN_SERVICE_CONNECT,
    FUNCTION_PLAN_SERVICE_SORT,
    FUNCTION_PLAN_SERVICE_STOP,
    FUNCTION_PLAN_SERVICE_ACTIVATE,
    FUNCTION_PLAN_SERVICE_VISUALIZE,
    FUNCTION_PLAN_SERVICE_ANALYZE,
    FUNCTION_PLAN_SERVICE_FLOW_DIAGRAM,
)

# HA-bus event fired for every webhook value push that belongs to the currently rendered
# live plan preview — consumed by the comexio-plan-card debug box (frontend/).
EVENT_PLAN_VALUE = "comexio_plan_event"

# DEBUG-log line emitted once per inbound webhook value push (marker or IO). Lets a burst of
# "Manually updated comexio data" coordinator lines be traced back to the exact marker/IO and
# value that caused it. Args: kind ("marker"/"io"), resolved label, new value, previous value.
WEBHOOK_VALUE_LOG_MSG = "Webhook %s push: %s = %r (prev %r)"

# WARNING emitted when a webhook pushes a value for an IO key that is not in the parsed config
# index — the value cannot be tracked and is dropped. Args: ext name, identifier, new value.
WEBHOOK_UNKNOWN_IO_LOG_MSG = "Webhook push for unknown IO %s/%s (value %r) — not tracked, dropped"

# The push of an IO whose type is left out of the import (#317): Comexio still sends it until a sync removed its
# command, so it is no unknown IO and gets no warning. Args: extension, IO.
WEBHOOK_IGNORED_TYPE_IO_LOG_MSG = "Webhook push for %s/%s ignored: its IO type is not imported"

# The same for a Quickbus IO, addressed by its IO Id (unknown, or its import is off). Args: IO Id, new value.
WEBHOOK_UNKNOWN_QUICKBUS_IO_LOG_MSG = "Webhook push for unknown Quickbus IO %s (value %r) — not tracked, dropped"

# The same for a 1-Wire sensor, addressed by its address (unknown, or its import is off). Args: address, new value.
WEBHOOK_UNKNOWN_ONEWIRE_LOG_MSG = (
    "Webhook push for unknown 1-Wire sensor %s (value %r) — not in the current config, "
    "kept only for the config fetch that may bring it"
)
# How many readings of 1-Wire sensors the data does not have (yet) the coordinator keeps for that fetch (the
# configured sensors' readings do not count). The pushed address comes from the request, so the dict must stay
# bounded; the next config fetch prunes it as well.
ONEWIRE_PENDING_VALUES_MAX = 64
WEBHOOK_EARLY_ONEWIRE_LOG_MSG = "Webhook push for 1-Wire sensor %s (value %r) before the first refresh, held for it"
WEBHOOK_UNKNOWN_ONEWIRE_DROPPED_LOG_MSG = (
    "Webhook push for unknown 1-Wire sensor %s (value %r) — not in the current config and not kept: "
    "too many readings of unknown sensors are held already"
)
ONEWIRE_SAVED_CONFIG_UNREADABLE_LOG_MSG = (
    "[%s] Saved Comexio config is unreadable (%s); a first poll that reads no 1-Wire sensors starts without any"
)

# Why api._parse_onewire kept the last 1-Wire sensors when the config carried no $FubModules (a failed fetch).
ONEWIRE_NO_FUB_MODULES_CAUSE = "the config carries no $FubModules"
# The 1-Wire sensors api._parse_onewire leaves out, each warned about once per changed set.
ONEWIRE_UNKNOWN_KIND_LOG_MSG = "1-Wire sensors of unknown kind get no Web-IO command and no entity: %s"
ONEWIRE_SHARED_ID_LOG_MSG = (
    "1-Wire sensors that share their Id with another one get no Web-IO command and no entity: %s"
)

# How many unknown IOs the coordinator remembers as already warned about (later pushes of them log
# at DEBUG only). The pushed ext/identifier come from the request, so the set must stay bounded:
# past the limit, one warning says so and every further unknown IO logs at DEBUG only.
WEBHOOK_UNKNOWN_IO_WARNED_MAX = 512

# The request-supplied parts of a remembered unknown IO are cut to this length: the limit above counts
# entries, so without it a request could make the coordinator hold strings of any size. Real extension
# names and IO identifiers are far shorter.
WEBHOOK_UNKNOWN_IO_KEY_MAX_LEN = 64

# Logged once when WEBHOOK_UNKNOWN_IO_WARNED_MAX is reached. Args: the limit.
WEBHOOK_UNKNOWN_IO_CAP_LOG_MSG = (
    "Webhook pushes for more than %s unknown IOs — further unknown IOs are logged at DEBUG only"
)

# DEBUG for a push matched to an IO whose id the latest scrape gave another IO (deleted and reused):
# it is the former IO's value and is dropped. Args: server id, IO label, new value.
WEBHOOK_FORMER_IO_LOG_MSG = "[%s] Webhook push for %s (value %r) is for the IO that had its id before — dropped"

# Marker for a comment element the restore-as-new path adds to a rebuilt plan, so a user
# opening it in Comexio Studio immediately understands why it exists and shouldn't hand-edit it.
FUNCTION_PLAN_MANAGED_PLAN_COMMENT = "! Administrated by HomeAssistant, dont delete or rename !"
# reference.type of a plan element that stands for a Web-IO command.
FUNCTION_PLAN_REF_TYPE_WEBIO = 10


# Function Plan canvas grid layout — shared by the function plan services (sorting) and the
# direct grid placement in api.function_plan_add_source_pairs / _add_io_pairs.
FUNCTION_PLAN_LAYOUT_X_MARKER = 15.0  # left margin of the source (marker/IO) column
FUNCTION_PLAN_LAYOUT_X_WEBIO = 210.0  # marker + 195 gap
# KNX write bridge (Entwurf A "Merker-Brücke"): a K-object sits at X_WEBIO itself — matching
# wire_knx_bridge_pair's own fresh-plan placement (api.function_plan_add_knx_bridge_pairs),
# so a sort run reproduces exactly the row a freshly created triad already gets — and its own
# downstream Web-IO (the read-path pair every K-object also has) gets this third column, one
# more 195-unit pitch further out. Confirmed live 2026-09-16: without a dedicated column here,
# the generic marker->Web-IO sort pass treats the K-object as if IT were the Web-IO partner
# (it's the direct output of the Marker->K connection) and orphans the real Web-IO element
# into an unrelated parking row elsewhere on the plan.
FUNCTION_PLAN_LAYOUT_X_KNX_WEBIO = 405.0  # bridge K-object (at X_WEBIO) + 195 gap
# Phase 7 API-Loopback Web-IO (see WEBIO_CLASS_NAME_KNX_LOOPBACK above): used only as the
# off-canvas parking x (see api.function_plan_add_knx_bridge_loopback_pairs) before the
# mandatory follow-up sort pass places it — the sort pass (services/_grid.py) puts the
# Loopback Web-IO in the SAME column as the read-path Web-IO (X_KNX_WEBIO), one row below,
# not a further-right column of its own (changed 2026-09-19 per user feedback: wanted both
# stacked in one column, not spread across two).
FUNCTION_PLAN_LAYOUT_X_KNX_LOOPBACK = 600.0
FUNCTION_PLAN_LAYOUT_Y_START = 30.0  # first data row — leaves room for the managed-plan comment
FUNCTION_PLAN_LAYOUT_COMMENT_Y = 7.5  # the managed-plan comment sits above the first data row
FUNCTION_PLAN_LAYOUT_Y_STEP = 22.5
# Studio's own port-row pitch (aiocomexio.function_plan.render_constants._ROW_H mirrors this same value
# for the renderer) — two elements this far apart sit directly adjacent with zero visual gap,
# unlike FUNCTION_PLAN_LAYOUT_Y_STEP above (1.5 rows: the extra half-row is deliberate
# breathing room between DIFFERENT marker/KNX pairs, not wanted WITHIN one pair's own hops —
# see services/_grid.py's _KNX_LOOPBACK_Y_OFFSET, user request 2026-09-20).
FUNCTION_PLAN_LAYOUT_ROW_HEIGHT = 15.0
# Pair-to-pair row pitch used ONLY for KNX cluster plans (see coordinator.is_knx_cluster_plan /
# services/plan_actions.py's row_step selection) — a KNX bridge pair reserves 2 row-slots
# (FUNCTION_PLAN_LAYOUT_ROW_HEIGHT each, one per WebIO hop), so using that same 15.0 value for
# the pair-to-pair pitch too made every row in the plan perfectly equidistant (15 units), with
# no visual distinction between the WITHIN-pair hop gap and the gap to the NEXT pair — user
# feedback 2026-09-20 ("alles press an press") after testing that live. 18.75 keeps the
# within-pair hop gap tight (still FUNCTION_PLAN_LAYOUT_ROW_HEIGHT, unchanged) while leaving a
# visibly larger gap after each pair (22.5 units: 2*18.75-15) than within one (15) — a
# user-chosen compromise between the 15.0 that felt cramped and the generic 22.5 that felt too
# spread out. See _cluster_plan_name's docstring for the resulting cluster-size capacity math.
FUNCTION_PLAN_KNX_LAYOUT_Y_STEP = 18.75
FUNCTION_PLAN_LAYOUT_COLUMN_WIDTH = 450.0  # x-distance between column groups
FUNCTION_PLAN_LAYOUT_GRID_SNAP = 7.5  # Studio snaps element positions to half the 15-unit raster

# Freshly uploaded Web-IO commands don't always show up in the very next config reload —
# Comexio's admin page appears to regenerate on its own cycle rather than per write.
# Retry the reload with exponential backoff before giving up on a pair.
FUNCTION_PLAN_PAIR_RELOAD_MAX_ATTEMPTS = 5
FUNCTION_PLAN_PAIR_RELOAD_INITIAL_DELAY = 1.0  # seconds, doubles every attempt

# Trigger markers ([TRIG]/[TP]): HA maintains one dedicated managed plan containing only
# Marker+Flanke self-reset pairs — never a Web-IO element. A trigger marker's Web-IO command
# stays exactly where every other marker's already lives (the normal marker cluster plan, a
# completely separate fub_id), because the marker's write path is the same direct
# api.set_value() call used by any writable marker; only the auto-reset-to-0 needs Comexio-side
# logic. Verified live 2026-08-29 (TestPlan fub_id 33, M6): with only Marker+Flanke wired in
# one plan (Marker output -> Flanke "In"; Flanke "+" output -> Marker input, no Web-IO element
# involved at all) and the Web-IO wiring left in the standard "HA - Marker" plan, toggling the
# HA switch on made M6 fall back to off immediately, exactly as intended — the marker's plan
# input behaves as a toggle, not a level-set, so each incoming edge (from any plan) flips it.
FUNCTION_PLAN_TRIGGER_PLAN_NAME = "HA - TRIGGER"
# Polls without a block catalog before the reference check raises its Repair — only until the first
# successful check since setup, later it is raised at once. Features are blocked from the first
# such poll (reference_monitor._handle_missing_live_catalog).
REFERENCE_MISSING_CATALOG_POLLS_BEFORE_ISSUE = 2
# Stable reference catalog key of the Flanke block (aiocomexio reference/fub_base.json): internal Name plus
# port types (In digital, two analog delays / outputs ~ + - digital). Its database id (113 on the
# reference servers) is resolved per server at runtime — api.ComexioAPI.flanke_ref_id.
FUB_BASE_KEY_FLANKE = "flankenerkenner/daa/ddd"
FLANKE_PORT_IN = 0  # "In"
FLANKE_PORT_OUT_RISING = 1  # "+", fires for one cycle on a rising edge only

# Compact per-pair layout in the trigger plan (Marker + Flanke only, no Web-IO element).
FUNCTION_PLAN_TRIGGER_LAYOUT_X_MARKER = FUNCTION_PLAN_LAYOUT_X_MARKER
FUNCTION_PLAN_TRIGGER_LAYOUT_X_FLANKE = FUNCTION_PLAN_LAYOUT_X_WEBIO
# The Flanke block has 3 in-/3 out-ports -> renders 1+3 = 4 row-heights tall (see the
# renderer's own geo["h"] formula, aiocomexio.function_plan.render_geometry), unlike the single-row-tall
# marker/WebIO pills the generic FUNCTION_PLAN_LAYOUT_Y_STEP (22.5) was sized for. Reusing that
# step let consecutive trigger rows' Flanke blocks visually overlap. 90.0 = 4 rows (60) + one
# blank row (15) of breathing room between pairs, rounded up to the 7.5 grid snap.
FUNCTION_PLAN_TRIGGER_LAYOUT_Y_STEP = 90.0

# Fixed top-to-bottom rhythm of one extension column in a managed IO cluster plan. Groups the
# extension lacks are skipped; one blank row separates consecutive groups (visual scanning
# aid). "?" is the bucket for unknown prefixes — they sort after the known groups but before
# the onboard TL/UL tail, which always closes the column (TL + UL with no blank row between).
FUNCTION_PLAN_IO_GROUP_ORDER = ("I", "AI", "AO", "EI", "Q", "QI", "?", "TL", "UL")
_IO_GROUP_UNKNOWN = FUNCTION_PLAN_IO_GROUP_ORDER.index("?")
_IO_GROUP_TAIL = FUNCTION_PLAN_IO_GROUP_ORDER.index("TL")
# English header text per group, for the auto-placed comment block above each group.
FUNCTION_PLAN_IO_GROUP_LABELS: dict[str, str] = {
    "I": "Inputs",
    "AI": "Analog Inputs",
    "AO": "Analog Outputs",
    "EI": "EnOcean Input",
    "Q": "Outputs",
    "QI": "Power Inputs",
    "?": "not Listed",
    "TL": "Onboard",
    "UL": "Onboard",
}

_IO_IDENTIFIER_RE = re.compile(r"^([A-Za-z]+)(\d+)(?:_.*)?$")


def snap_to_grid(value: float) -> float:
    """Snap a canvas coordinate to the Studio placement grid (avoids off-raster drift)."""
    return round(value / FUNCTION_PLAN_LAYOUT_GRID_SNAP) * FUNCTION_PLAN_LAYOUT_GRID_SNAP


def io_sort_key(identifier: str) -> tuple[int, int, str]:
    """Sort key of an IO within its extension column: (group index, number, identifier).

    The group is the letter prefix matched exactly against FUNCTION_PLAN_IO_GROUP_ORDER
    (exact match keeps Q and QI distinct); a suffix after the number is allowed
    (EnOcean profile inputs like "EI1_WIN"). Unknown prefixes land in the "?" bucket
    between the known groups and the TL/UL tail.
    """
    if m := _IO_IDENTIFIER_RE.match(identifier):
        prefix, num = m.group(1).upper(), int(m.group(2))
        if prefix in FUNCTION_PLAN_IO_GROUP_ORDER:
            return (FUNCTION_PLAN_IO_GROUP_ORDER.index(prefix), num, identifier)
        return (_IO_GROUP_UNKNOWN, num, identifier)
    return (_IO_GROUP_UNKNOWN, 0, identifier)


def _io_group_prefix(identifier: str) -> str:
    """Letter prefix of an IO identifier ('I1' -> 'I', 'EI1_WIN' -> 'EI'), '?' if unmatched."""
    m = _IO_IDENTIFIER_RE.match(identifier)
    return m.group(1).upper() if m else "?"


def io_group_header_text(prefix: str) -> str:
    """Comment text for an IO type-group's header row (see io_group_headers)."""
    return f"---  {FUNCTION_PLAN_IO_GROUP_LABELS.get(prefix, prefix)}  ---"


def _io_row_blocks(identifiers: list[str]) -> tuple[dict[str, int], dict[int, str]]:
    """Row slot per IO identifier + header comment text per reserved header row.

    One row is reserved for a header comment before the very first type group and before
    every later group boundary (skipped inside the TL/UL onboard tail, which reads as one
    block); every later boundary additionally gets one blank separator row between the
    prior group's last IO and its header, so the header never reads as touching the
    previous block — io_column_rows and io_group_headers both derive from this single
    pass so their row numbering can never drift apart.
    """
    rows: dict[str, int] = {}
    headers: dict[int, str] = {}
    row = 0
    prev_group: int | None = None
    for ident in sorted(identifiers, key=io_sort_key):
        group = io_sort_key(ident)[0]
        if prev_group is None or (group != prev_group and min(group, prev_group) < _IO_GROUP_TAIL):
            if prev_group is not None:
                row += 1  # blank row between the previous group's last IO and this header
            headers[row] = io_group_header_text(_io_group_prefix(ident))
            row += 1
        rows[ident] = row
        row += 1
        prev_group = group
    return rows, headers


def io_column_rows(identifiers: list[str]) -> dict[str, int]:
    """Deterministic row slot of every IO inside its extension column.

    IOs are sorted by io_sort_key; one row is reserved for a header comment above each
    type group's first IO (see io_group_headers), except inside the TL/UL onboard tail
    (temperature + voltage read as one block, no separate header). Because the slots
    derive from the FULL identifier list of the extension, an IO retrofitted later lands
    in exactly the slot the initial layout reserved for it.
    """
    return _io_row_blocks(identifiers)[0]


def io_group_headers(identifiers: list[str]) -> dict[int, str]:
    """Row -> header comment text ('---  Inputs  ---') for every IO type group's block.

    The row is always the one directly above the group's first IO row from
    io_column_rows — both are computed together in _io_row_blocks so they can't diverge.
    """
    return _io_row_blocks(identifiers)[1]


def _io_ident_blocks(_member: str, ios: Sequence[Mapping[str, Any]]) -> tuple[dict[str, int], dict[int, str]]:
    """Rows + type-group headers of an extension column (see _io_row_blocks)."""
    return _io_row_blocks([io["identifier"] for io in ios])


def _quickbus_io_order(io: Mapping[str, Any]) -> tuple[int, str]:
    """Comexio's own order of a Quickbus device's IOs: by IO Id (a malformed Id sorts last)."""
    io_id = str(io.get("id"))
    return (int(io_id), io_id) if io_id.isascii() and io_id.isdecimal() else (2**31, io_id)


def quickbus_column_blocks(member: str, ios: Sequence[Mapping[str, Any]]) -> tuple[dict[str, int], dict[int, str]]:
    """Rows + header of a Quickbus device block: its name as the one header, then its IOs in Comexio's order.

    The type-group rows of an extension column do not fit: G1, TL1, R or HUM name no IO type.
    member: the device id — the header shows the device name the IOs carry.
    """
    rows = {io["identifier"]: row for row, io in enumerate(sorted(ios, key=_quickbus_io_order), start=1)}
    name = ios[0]["quickbus"].get("name") if ios else None
    return rows, ({0: io_group_header_text(one_line(name or quickbus_device_label(member, None)))} if rows else {})


@dataclass(frozen=True, kw_only=True)
class IoPlanKind:
    """One kind of managed column plan: IO extensions ("HA - IO [..]") or Quickbus devices ("HA - QB [..]").

    Both wire each IO of a member (an extension / a Quickbus device) to its Web-IO command at a
    deterministic slot and share the column count (50/100/150 pairs → 1/2/3 columns per plan).
    An extension fills a column of its own; Quickbus devices often bring only a handful of IOs,
    so they stack within a column while they fit its height (stacked). Only what tells the
    kinds apart lives here.
    """

    label: str  # plan-name label: "{prefix} - {label} [A,B]"
    data_key: str  # coordinator-data key of the IOs ("io" / "quickbus_io")
    conf_key: str  # entry.options key of the opted-in members
    member_noun: str  # English noun of one member for logs and messages
    member_of: Callable[[Mapping[str, Any]], str]  # member an IO belongs to (extension name / device id)
    member_display: Callable[[Mapping[str, Any]], str]  # its member as shown to the user
    command_name: Callable[[Mapping[str, Any]], str]  # its Web-IO command name
    column_blocks: Callable[[str, Sequence[Mapping[str, Any]]], tuple[dict[str, int], dict[int, str]]]
    stacked: bool  # members share a column while they fit (else one column per member)
    member_fallback: Callable[[str], str]  # a member with no IO in the data, as shown to the user

    def member_ios(self, data: Mapping[str, Any] | None, member: str) -> list[dict[str, Any]]:
        """The IOs of one member in data (coordinator data or a fresh parse)."""
        return [io for io in (data or {}).get(self.data_key, []) if self.member_of(io) == member]

    def member_label(self, data: Mapping[str, Any] | None, member: str) -> str:
        """A member as shown to the user (repairs, notifications): the extension / "QB3 MT1"."""
        ios = self.member_ios(data, member)
        return self.member_display(ios[0]) if ios else self.member_fallback(member)

    def rows_needed(self, data: Mapping[str, Any] | None, member: str) -> int:
        """Column rows one member package needs in data (IOs + header/blank separator rows)."""
        rows, _headers = self.column_blocks(member, self.member_ios(data, member))
        return (max(rows.values()) + 1) if rows else 0


def io_plan_member_origins(
    kind: IoPlanKind, members: list[str], rows_needed: Callable[[str], int], rows_per_col: int
) -> dict[str, tuple[int, int]]:
    """(column, first row) of every member of a column plan, in membership order.

    An extension gets the column of its membership index. Quickbus devices fill a column top
    to bottom, one blank row apart, and move on to the next column once the next device would
    not fit — membership order never changes and a new device is appended, so a placed device
    keeps its slot. A device taller than a column starts a fresh column and wraps into the ones
    after it.
    rows_needed: rows of one member incl. its header.
    """
    if not kind.stacked:
        return {member: (index, 0) for index, member in enumerate(members)}
    origins: dict[str, tuple[int, int]] = {}
    column = row = 0
    for member in members:
        need = rows_needed(member)
        if not need:  # no IO any more (device gone): it takes no rows, not even a blank one
            origins[member] = (column, row)
            continue
        start = row + 1 if row else 0  # a blank row below the device above
        if row and start + need > rows_per_col:
            column, start = column + 1, 0
        origins[member] = (column, start)
        row = start + need
        if row >= rows_per_col:
            column, row = column - (-row // rows_per_col), 0
    return origins


def io_plan_columns(kind: IoPlanKind, members: list[str], rows_needed: Callable[[str], int], rows_per_col: int) -> int:
    """Columns a column plan's members take (see io_plan_member_origins)."""
    if not kind.stacked:
        return len(members)
    if not members:
        return 0
    column, row = io_plan_member_origins(kind, members, rows_needed, rows_per_col)[members[-1]]
    return column - (-(row + rows_needed(members[-1])) // rows_per_col)


def canvas_columns(x_max: float) -> int:
    """Column groups a plan canvas x_max wide takes (FUNCTION_PLAN_LAYOUT_COLUMN_WIDTH apart)."""
    return max(1, round((x_max - FUNCTION_PLAN_LAYOUT_X_MARKER) / FUNCTION_PLAN_LAYOUT_COLUMN_WIDTH))


# Why a column plan member was not wired (resolve_io_clusters → the sync summary).
PLAN_FAILURE_NOT_RESOLVED = "not resolved/created"
PLAN_FAILURE_OFF_CANVAS = "no longer fits the plan canvas — delete the plan in Comexio to have it laid out afresh"
PLAN_FAILURE_UNREADABLE_PLAN_LIST = "not placed — the plan list has unreadable entries, one may be its plan"
PLAN_FAILURE_AFTER_GONE_MEMBER = (
    "not wired — a device before it in the plan has no IOs loaded (removed, every IO ignored, or missing"
    " from this poll); if that stays so, delete the plan in Comexio to have it laid out afresh"
)


def io_plan_overflow(
    kind: IoPlanKind,
    members: list[str],
    rows_needed: Callable[[str], int],
    rows_per_col: int,
    max_columns: int,
    *,
    check_first: bool = False,
) -> list[str]:
    """Members of a Quickbus plan that end past its last canvas column, in membership order.

    A device joins only while the plan's columns take it, but its IO count can grow later (or the
    plan's paper change): the devices behind it then move right, past the canvas edge. From the
    first member that ends there on, every later one is returned too, as each is placed after it.
    The first member only with check_first (a fresh plan would take it, e.g. this plan's paper
    shrank): otherwise no layout fits it, and failing it would leave its plan empty on every sync.
    Columns beyond the configured capacity but still on the canvas are fine. An extension keeps its
    own column (empty list).
    """
    if not kind.stacked:
        return []
    first = next(
        (
            i
            for i in range(0 if check_first else 1, len(members))
            if io_plan_columns(kind, members[: i + 1], rows_needed, rows_per_col) > max_columns
        ),
        len(members),
    )
    return members[first:]


def io_plan_shifted(kind: IoPlanKind, members: list[str], rows_needed: Callable[[str], int]) -> list[str]:
    """Members of a Quickbus plan placed after a member that takes no rows any more, in membership order.

    A device without IOs (removed, or every IO ignored) stays in the plan name and its pairs stay
    in the plan, but io_plan_member_origins gives it no rows: every device after it gets origins
    inside the old slots, so a new pair would land on existing wiring. The sort refuses such a
    plan too (_column_plan_sort_skip). An extension keeps its own column (empty list).
    """
    if not kind.stacked:
        return []
    first = next((i for i, member in enumerate(members) if not rows_needed(member)), len(members))
    return members[first + 1 :]


def io_command_name(io: Mapping[str, Any]) -> str:
    """Web-IO command name of an IO, e.g. "HA IO BASE I1": the name Comexio must report back."""
    return f"HA IO {io['ext_name']} {io['identifier']}"


IO_PLAN_KIND_IO = IoPlanKind(
    label="IO",
    data_key="io",
    conf_key=CONF_FUNCTION_PLAN_IO_EXTENSIONS,
    member_noun="extension",
    member_of=lambda io: io["ext_name"],
    member_display=lambda io: io["ext_name"],
    command_name=io_command_name,
    column_blocks=_io_ident_blocks,
    stacked=False,
    member_fallback=lambda ext_name: ext_name,
)
IO_PLAN_KIND_QUICKBUS = IoPlanKind(
    label="QB",
    data_key=QUICKBUS_IO_DATA_KEY,
    conf_key=CONF_FUNCTION_PLAN_QUICKBUS_DEVICES,
    member_noun="Quickbus device",
    member_of=quickbus_device_id,
    member_display=lambda io: quickbus_device_label(quickbus_device_id(io), io["quickbus"].get("name")),
    command_name=quickbus_command_name,
    column_blocks=quickbus_column_blocks,
    stacked=True,
    member_fallback=lambda device_id: quickbus_device_label(device_id, None),
)
IO_PLAN_KINDS = (IO_PLAN_KIND_IO, IO_PLAN_KIND_QUICKBUS)


def io_plan_kind_of(io: Mapping[str, Any]) -> IoPlanKind:
    """Column-plan kind of an IO: Quickbus for an IO of a Quickbus device, IO otherwise."""
    return IO_PLAN_KIND_QUICKBUS if io.get("quickbus") else IO_PLAN_KIND_IO


# Key of the member in a missing-wiring item of a column plan: "ext_name" for an IO extension,
# "quickbus_device" for a Quickbus device (both items also carry "name" and "identifier").
_IO_PLAN_ITEM_MEMBER_KEYS = {IO_PLAN_KIND_IO.label: "ext_name", IO_PLAN_KIND_QUICKBUS.label: "quickbus_device"}


def io_plan_gap_item(name: str, io: Mapping[str, Any]) -> dict[str, Any]:
    """Missing-wiring item of one IO in its column plan (audit function_plan_missing)."""
    kind = io_plan_kind_of(io)
    return {"name": name, _IO_PLAN_ITEM_MEMBER_KEYS[kind.label]: kind.member_of(io), "identifier": io["identifier"]}


def io_plan_item_member(item: Mapping[str, Any]) -> tuple[IoPlanKind, str] | None:
    """(kind, member) of a column-plan missing-wiring item, None for a marker/KNX item."""
    for kind in IO_PLAN_KINDS:
        if (member := item.get(_IO_PLAN_ITEM_MEMBER_KEYS[kind.label])) is not None:
            return kind, member
    return None


def io_plan_label(io: Mapping[str, Any]) -> str:
    """Display label of an IO in a column plan: "<extension or Quickbus device> <identifier>", on one line."""
    return f"{one_line(io_plan_kind_of(io).member_display(io))} {one_line(io['identifier'])}"


# need for ha ip dns validation, to avoid false positives
KNOWN_DOMAINS = [
    "fritz.box",
    "local",
    "lan",
    "home",
    "speedport.ip",
    "tplinkwifi.net",
    "home.arpa",
    "mshome.net",
    "internal",
]

# HA address resolution (ha_address.py): the one lookup of a known name, and each of the
# homeassistant.<domain> candidates (looked up in parallel, only as the last resort), is capped at this.
HA_ADDRESS_DNS_TIMEOUT_SEC = 5.0
# How long a definite miss (the name does not exist) of one homeassistant.<domain> candidate is
# trusted before it is looked up again. Timeouts are never cached.
HA_ADDRESS_NEGATIVE_CACHE_SEC = 3600


def parse_ignored_marker_tokens(
    raw: str, prefix_chars: str = "Mm"
) -> Iterator[tuple[str, int | tuple[int, int] | None]]:
    """Split and parse an ignored-ids string into (token, parsed) pairs.

    Handles comma/semicolon/space/dot separators, an optional leading letter prefix
    (`prefix_chars` — "Mm" for markers, "Kk" for KNX objects), and ranges like '8-12'.
    Empty tokens are skipped. `parsed` is an int for a single ID, a (start, end)
    tuple for an inclusive range, or None if the token could not be parsed.

    Shared low-level parser: `split_ignored_ids` below uses it for lenient runtime
    parsing, `options_flow._normalize_ignored_ids` uses it for strict UI validation.
    """
    for token in raw.replace(";", ",").replace(" ", ",").replace(".", ",").split(","):
        display_token = token.strip()
        if not display_token:
            continue
        parse_token = display_token.lstrip(prefix_chars)
        if not parse_token:
            yield display_token, None
            continue
        if "-" in parse_token:
            parts = parse_token.split("-", 1)
            try:
                start, end = int(parts[0]), int(parts[1].lstrip(prefix_chars))
            except ValueError:
                yield display_token, None
                continue
            yield display_token, (min(start, end), max(start, end))
        else:
            try:
                yield display_token, int(parse_token)
            except ValueError:
                yield display_token, None


def split_ignored_ids(raw: str, prefix_chars: str = "Mm") -> tuple[set[int], set[tuple[int, int]]]:
    """Split an ignored-ids config string into its single IDs and its inclusive (start, end) ranges.

    A single ID a range also covers (a hand-edited '1-10,5') is left out: it is redundant, and
    pruning it as a single would report a removal while the range still ignores it.
    Invalid tokens are silently ignored (runtime use; options_flow validates separately).
    """
    singles: set[int] = set()
    ranges: set[tuple[int, int]] = set()
    for _token, parsed in parse_ignored_marker_tokens(raw, prefix_chars):
        if isinstance(parsed, tuple):
            ranges.add(parsed)
        elif parsed is not None:
            singles.add(parsed)
    return {i for i in singles if not ignored_id_in_ranges(i, ranges)}, ranges


def invalid_ignored_tokens(raw: str, prefix_chars: str = "Mm") -> list[str]:
    """The tokens of an ignored-ids string that are no ID or range — a rewrite of the string drops them."""
    return [token for token, parsed in parse_ignored_marker_tokens(raw, prefix_chars) if parsed is None]


def ignored_id_in_ranges(source_id: int, ranges: Iterable[tuple[int, int]]) -> bool:
    """True if one of the inclusive ranges covers source_id — without expanding the ranges."""
    return any(start <= source_id <= end for start, end in ranges)


def _merged_intervals(intervals: Iterable[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """Sorted, disjoint, non-adjacent inclusive intervals covering the same IDs."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _subtracted_intervals(
    keep: tuple[tuple[int, int], ...], drop: tuple[tuple[int, int], ...]
) -> tuple[tuple[int, int], ...]:
    """keep's IDs minus drop's (both merged) — linear in the number of intervals, never in the IDs."""
    result: list[tuple[int, int]] = []
    first = 0
    for keep_start, end in keep:
        start = keep_start
        while first < len(drop) and drop[first][1] < start:
            first += 1
        cut = first
        while cut < len(drop) and drop[cut][0] <= end:
            if drop[cut][0] > start:
                result.append((start, drop[cut][0] - 1))
            start = max(start, drop[cut][1] + 1)
            cut += 1
        if start <= end:
            result.append((start, end))
    return tuple(result)


class IgnoredIds(AbstractSet[int]):
    """The IDs an ignore-list covers, held as sorted, disjoint inclusive intervals.

    Membership and every set operation work on the intervals themselves, so a range costs no
    memory or time however wide it is ('1-1000000000' expanded into a set would exhaust it).
    Only iterating visits every ID; len() raises OverflowError past sys.maxsize, like len(range(...)).
    The other operand of an operator is iterated only when it is not an IgnoredIds, i.e. finite.
    """

    __slots__ = ("_intervals", "_starts")

    def __init__(self, singles: Iterable[int] = (), ranges: Iterable[tuple[int, int]] = ()) -> None:
        bounds = [(min(start, end), max(start, end)) for start, end in ranges]
        self._intervals = _merged_intervals([*bounds, *((i, i) for i in singles)])
        self._starts = [start for start, _end in self._intervals]

    @staticmethod
    def _intervals_of(other: AbstractSet[Any]) -> tuple[tuple[int, int], ...]:
        """other's integer IDs as merged intervals; other's non-integers are never covered here."""
        if isinstance(other, IgnoredIds):
            return other._intervals
        return _merged_intervals((i, i) for i in other if isinstance(i, int))

    @staticmethod
    def _only_ints(other: AbstractSet[Any]) -> bool:
        return isinstance(other, IgnoredIds) or all(isinstance(i, int) for i in other)

    def __contains__(self, item: object) -> bool:
        if not isinstance(item, int):
            return False
        index = bisect_right(self._starts, item) - 1
        return index >= 0 and item <= self._intervals[index][1]

    def __iter__(self) -> Iterator[int]:
        for start, end in self._intervals:
            yield from range(start, end + 1)

    def __bool__(self) -> bool:
        # Not via __len__: a range wider than sys.maxsize IDs makes len() raise OverflowError.
        return bool(self._intervals)

    def __len__(self) -> int:
        return sum(end - start + 1 for start, end in self._intervals)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return self._only_ints(other) and self._intervals == self._intervals_of(other)

    __hash__ = None  # type: ignore[assignment]

    def __le__(self, other: AbstractSet[Any]) -> bool:
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return not _subtracted_intervals(self._intervals, self._intervals_of(other))

    def __ge__(self, other: AbstractSet[Any]) -> bool:
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return self._only_ints(other) and not _subtracted_intervals(self._intervals_of(other), self._intervals)

    def __lt__(self, other: AbstractSet[Any]) -> bool:
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return self <= other and self != other

    def __gt__(self, other: AbstractSet[Any]) -> bool:
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return self >= other and self != other

    def __sub__(self, other: AbstractSet[Any]) -> "IgnoredIds":
        """Remove other's IDs (e.g. the unignorable bridge markers) without expanding a range."""
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return IgnoredIds(ranges=_subtracted_intervals(self._intervals, self._intervals_of(other)))

    def __rsub__(self, other: AbstractSet[Any]) -> set[Any]:
        # other is no IgnoredIds here (that one's __sub__ ran first), so it is finite to walk.
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return {i for i in other if i not in self}

    def __and__(self, other: AbstractSet[Any]) -> "IgnoredIds":
        if not isinstance(other, AbstractSet):
            return NotImplemented
        return self - IgnoredIds(ranges=_subtracted_intervals(self._intervals, self._intervals_of(other)))

    __rand__ = __and__

    def __or__(self, other: AbstractSet[Any]) -> "IgnoredIds":
        if not isinstance(other, AbstractSet) or not self._only_ints(other):
            return NotImplemented
        return IgnoredIds(ranges=(*self._intervals, *self._intervals_of(other)))

    __ror__ = __or__

    def __xor__(self, other: AbstractSet[Any]) -> "IgnoredIds":
        if not isinstance(other, AbstractSet) or not self._only_ints(other):
            return NotImplemented
        theirs = self._intervals_of(other)
        return IgnoredIds(
            ranges=(*_subtracted_intervals(self._intervals, theirs), *_subtracted_intervals(theirs, self._intervals))
        )

    __rxor__ = __xor__

    def isdisjoint(self, other: Iterable[Any]) -> bool:
        if isinstance(other, IgnoredIds):
            return not self & other
        return all(i not in self for i in other)

    def __repr__(self) -> str:
        return f"IgnoredIds({format_ignored_ids(set(), set(self._intervals))!r})"


def parse_ignored_ids(raw: str, prefix_chars: str = "Mm") -> IgnoredIds:
    """The IDs an ignored-ids config string (markers or KNX) covers, ranges kept unexpanded.

    Invalid tokens are silently ignored (runtime use; options_flow validates separately).
    """
    singles, ranges = split_ignored_ids(raw, prefix_chars)
    return IgnoredIds(singles, ranges)


def format_ignored_ids(singles: set[int], ranges: set[tuple[int, int]], prefix: str = "") -> str:
    """The ignored-ids option string: singles and ranges sorted by start, e.g. '1,3,8-12'.

    The one writer of the format, so a rewrite never flattens the user's ranges into single IDs.
    A single ID a range already covers (e.g. '1-3,2') is dropped as redundant.
    """
    items = sorted([*ranges, *((i, i) for i in singles if not ignored_id_in_ranges(i, ranges))])
    return ",".join(f"{prefix}{start}" if start == end else f"{prefix}{start}-{end}" for start, end in items)


def is_valid_entity_name_schema(schema: Any) -> bool:
    """True if aiocomexio accepts schema as an entity-name template (str.format_map with named keys).

    parse_config validates all schemas up front and rejects the whole config over one malformed
    schema, so callers check a schema before saving or using it.
    """
    try:
        ParseOptions(schema_marker=schema)
    except ValueError:
        return False
    return True
