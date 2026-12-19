"""HTTPS to Comexio with a pinned certificate (CONF_CERTIFICATE_FINGERPRINT).

Comexio signs its certificate itself, so instead of a CA the integration pins the certificate's SHA-256
fingerprint, read from a bare TLS handshake at setup (trust on first use, see aiocomexio.tls). A Comexio
that serves no HTTPS keeps plain HTTP, and every setup of such an entry tries the switch again.

A certificate other than the pinned one is accepted only by the user, with one exception: the certificate_changed
repair and the urgent push show the pinned and the new fingerprint and pin the new one when the user confirms it
(the repair's button, or the push's). The exception is the rule of certificate_auto_accept.py (#294): on a Comexio
firmware that replaces its certificate on its own, a new certificate of the pinned one's issuer and authority key
identifier is taken over without asking, and the user is told.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
import re
from typing import Any

from aiocomexio import (
    CertificateInfo,
    ComexioError,
    fetch_certificate,
    fetch_certificate_fingerprint,
    format_fingerprint,
)
from aiocomexio.tls import https_address
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .api import ComexioAPI, doorstation_read_lock
from .const import (
    CONF_API_PASSWORD,
    CONF_API_USERNAME,
    CONF_CERTIFICATE_AUTHORITY,
    CONF_CERTIFICATE_FINGERPRINT,
    CONF_CERTIFICATE_PINNED_AT,
    CONF_FUNCTION_PLAN_WATCHDOG_NOTIFY,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SERVER_ID,
    CONF_USERNAME,
    DOMAIN,
    FUNCTION_PLAN_WATCHDOG_PUSH_TIMEOUT_SEC,
    LOGIN_ERROR_CERTIFICATE,
    LOGIN_ERROR_CONNECTION,
    LOGIN_ERROR_REJECTED,
    MOBILE_APP_CLEAR_NOTIFICATION,
)
from .issue_owner import async_create_entry_issue
from .plan_watchdog import MOBILE_APP_SERVICE_PREFIX, NOTIFY_DOMAIN

_LOGGER = logging.getLogger(__name__)

ISSUE_CERTIFICATE_CHANGED = "certificate_changed"
REPAIRS_PATH = "/config/repairs"
# hass.data: entry_id -> _EntryPushes, the urgent push of each entry's changed certificate.
CERTIFICATE_PUSHES = f"{DOMAIN}_certificate_pushes"
# hass.data: entry_id -> lock running one acceptance of the entry's certificate at a time (repair and push button).
CERTIFICATE_ACCEPT_LOCKS = f"{DOMAIN}_certificate_accept_locks"

# The push's "Accept certificate" button: the action id names the entry and the certificate the push showed,
# so a tap pins that very certificate and nothing else. It comes back as a mobile_app_notification_action event.
ACCEPT_ACTION_PREFIX = "COMEXIO_ACCEPT_CERTIFICATE_"
_ACCEPT_ACTION_RE = re.compile(
    re.escape(ACCEPT_ACTION_PREFIX) + r"(?P<entry_id>.+)_(?P<pinned>[0-9a-f]{64})_(?P<actual>[0-9a-f]{64})"
)

# Outcomes of async_accept_certificate; all but ACCEPT_PINNED are the repair's abort reasons as well.
ACCEPT_PINNED = "pinned"
ACCEPT_RESTORED = "certificate_restored"
ACCEPT_CHANGED_AGAIN = "certificate_changed_again"
ACCEPT_UNREACHABLE = "cannot_connect"
ACCEPT_ENTRY_GONE = "entry_not_found"
ACCEPT_ENTRY_CHANGED = "certificate_entry_changed"
# The push button's outcomes for a push older than the repair (another certificate is up, or the pin is back)
# and for an unexpected error.
_ACCEPT_OUTDATED = "outdated_push"
_ACCEPT_FAILED = "failed"
# Only for by_rule: a repair came up while the acceptance waited for its lock, so the user decides (no abort reason).
ACCEPT_REPAIR_OPEN = "repair_open"

# Push texts by HA language (English fallback); the certificate_changed placeholders are filled in.
CERTIFICATE_PUSH_TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "title": "Comexio: certificate changed",
        "message": (
            "Comexio {server_id} ({host}) presents another TLS certificate than the pinned one. Home Assistant "
            "sends nothing to it until you accept the new certificate, here or in the repair. Compare it with "
            "the SHA-256 value on Comexio's admin page first.\n"
            "Pinned (SHA-256): {pinned}\n"
            "New (SHA-256): {actual}"
        ),
        "accept": "Accept certificate",
    },
    "de": {
        "title": "Comexio: Zertifikat geändert",
        "message": (
            "Comexio {server_id} ({host}) zeigt ein anderes TLS-Zertifikat als das gepinnte. Home Assistant "
            "sendet nichts mehr dorthin, bis du das neue Zertifikat übernimmst, hier oder in der Reparatur. "
            "Vergleiche es vorher mit dem SHA-256-Wert auf der Admin-Seite der Comexio.\n"
            "Gepinnt (SHA-256): {pinned}\n"
            "Neu (SHA-256): {actual}"
        ),
        "accept": "Zertifikat übernehmen",
    },
}

# States of the connection sensor (sensor.ComexioConnectionSensor), see connection_state.
CONNECTION_HTTPS = "https"
CONNECTION_HTTP = "http"
CONNECTION_CERTIFICATE_CHANGED = ISSUE_CERTIFICATE_CHANGED
CONNECTION_STATES = [CONNECTION_HTTPS, CONNECTION_HTTP, CONNECTION_CERTIFICATE_CHANGED]


def pin_data(fingerprint: str) -> dict[str, str]:
    """The entry data that pins fingerprint: the fingerprint and when it was pinned (now, ISO 8601 UTC).

    Every pin goes through here, so the date always belongs to the fingerprint beside it; dropping the pin
    drops both (unpin_data).
    """
    return {CONF_CERTIFICATE_FINGERPRINT: fingerprint, CONF_CERTIFICATE_PINNED_AT: dt_util.utcnow().isoformat()}


def restamp_pin(data: dict[str, Any]) -> None:
    """Date the pin in data (if any) from now, for a flow that stores it later than it read the certificate.

    A setup waits at the ignore lists step and a reconfigure at its confirmation (pin_data ran when the
    handshake read the certificate), so the date would be the moment the certificate was read, not the moment
    the user's choice took effect.
    """
    if (fingerprint := data.get(CONF_CERTIFICATE_FINGERPRINT)) is not None:
        data |= pin_data(fingerprint)


def unpin_data(data: dict[str, Any]) -> bool:
    """Remove the pin, its date and its issuer from data in place; whether there was a pin."""
    data.pop(CONF_CERTIFICATE_PINNED_AT, None)
    data.pop(CONF_CERTIFICATE_AUTHORITY, None)
    return data.pop(CONF_CERTIFICATE_FINGERPRINT, None) is not None


def pinned_authority(data: Mapping[str, Any]) -> CertificateInfo | None:
    """Issuer and authority key identifier of the pinned certificate (no dates), None while not both are known.

    They count only while the fingerprint they were read from is still the pin: a pin replaced since (accepted,
    reconfigured) has none until a setup learns its own (async_learn_pin_authority).
    """
    pinned = data.get(CONF_CERTIFICATE_FINGERPRINT)
    stored = data.get(CONF_CERTIFICATE_AUTHORITY)
    if pinned is None or not isinstance(stored, Mapping) or stored.get("fingerprint") != pinned:
        return None
    try:
        info = CertificateInfo(pinned, None, None, stored.get("issuer"), stored.get("authority_key_id"))
    except ValueError:
        return None  # a damaged entry: no rule to apply, the user decides
    return info if info.issuer is not None and info.authority_key_id is not None else None


async def async_learn_pin_authority(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Record the pinned certificate's issuer and authority key identifier, once, from a handshake that presents it.

    Called after a login over the pin worked, before the update listener is registered (no reload). Read from a
    handshake whose fingerprint is the pin, so they belong to the certificate the user (or the first setup)
    trusted. Best effort: a failed read or a certificate without both leaves them unknown for the next setup, and
    a certificate change then goes to the user as before.
    """
    pinned = entry.data.get(CONF_CERTIFICATE_FINGERPRINT)
    if pinned is None or pinned_authority(entry.data) is not None:
        return
    host = entry.data[CONF_HOST]
    try:
        info = await fetch_certificate(host)
    except (ComexioError, ValueError) as err:
        _LOGGER.debug("Comexio at %s: issuer of the pinned certificate not read: %s", host, err)
        return
    except Exception:
        # Best effort: a bug in the read must not fail a setup whose login worked; the issuer stays unknown.
        _LOGGER.exception("Comexio at %s: reading the issuer of the pinned certificate failed unexpectedly", host)
        return
    if (entry.data[CONF_HOST], entry.data.get(CONF_CERTIFICATE_FINGERPRINT)) != (host, pinned):
        return  # reconfigured meanwhile: the certificate read belongs to the old connection
    if info.fingerprint != pinned:
        _LOGGER.debug(
            "Comexio at %s: issuer of the pinned certificate not recorded (handshake presented %s)",
            host,
            format_fingerprint(info.fingerprint),
        )
        return
    if info.issuer is None or info.authority_key_id is None:
        # Visible: without both, every certificate change goes to the user, and nothing else would say why.
        _LOGGER.info(
            "Comexio at %s: the pinned certificate names no %s, so a new certificate is never accepted "
            "automatically (#294); each change goes to the repair",
            host,
            "issuer" if info.issuer is None else "authority key identifier",
        )
        return
    authority = {"fingerprint": pinned, "issuer": info.issuer, "authority_key_id": info.authority_key_id}
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_CERTIFICATE_AUTHORITY: authority})
    _LOGGER.info("Comexio at %s: issuer of the pinned certificate recorded: %s", host, info.issuer)


def certificate_issue_id(entry_id: str) -> str:
    """Issue id of the certificate_changed repair of one config entry."""
    return f"{ISSUE_CERTIFICATE_CHANGED}_{entry_id}"


async def async_read_fingerprint(host: str) -> str | None:
    """Fingerprint of the certificate host serves over HTTPS, None if the TLS handshake fails."""
    try:
        return await fetch_certificate_fingerprint(host)
    except (ComexioError, ValueError) as err:
        _LOGGER.info("Comexio at %s serves no HTTPS: %s", host, err)
        return None


def is_valid_host(host: str) -> bool:
    """Whether host forms a URL to Comexio at all (name or address, optional port, nothing more)."""
    try:
        https_address(host)
    except ValueError:
        return False
    return True


def notify_https_enabled(hass: HomeAssistant, server_id: str, host: str, fingerprint: str) -> None:
    """Tell the user that the connection to Comexio is encrypted now, with the pinned fingerprint."""
    persistent_notification.async_create(
        hass,
        f"Home Assistant now connects to Comexio **{server_id}** ({host}) over HTTPS only.\n\n"
        f"Pinned certificate (SHA-256):\n`{format_fingerprint(fingerprint)}`\n\n"
        "It is the SHA-256 of the certificate itself. Comexio's admin page lists that value under its certificate "
        "hashes only for a certificate it generated; for an uploaded one the fingerprint fields stay empty, so "
        "compare the hash of the certificate file instead (for example certutil -hashfile <file> SHA256). "
        "Should Comexio "
        "present another certificate later, for example after generating a new one, the integration stops "
        "and asks in a repair before it trusts that certificate. Only a certificate of the same issuer and issuer "
        "key as the pinned one, on a firmware known to replace its certificate on its own, is taken over automatically "
        "once it stayed the same for a minute; a notification then names it.",
        title="Comexio: connection encrypted",
        notification_id=_https_notification_id(server_id),
    )


def notify_https_disabled(hass: HomeAssistant, server_id: str, host: str) -> None:
    """Tell the user that a reconfigure put the connection to Comexio back on plain HTTP."""
    persistent_notification.async_create(
        hass,
        f"Comexio **{server_id}** ({host}) served no HTTPS when the connection was reconfigured, so Home "
        "Assistant now connects to it over plain HTTP — unencrypted, including the admin login.\n\n"
        "As soon as Comexio serves HTTPS again, the next start of the integration switches back and pins "
        "the certificate it then presents.",
        title="Comexio: connection not encrypted",
        notification_id=_https_notification_id(server_id),
    )


def _https_notification_id(server_id: str) -> str:
    """One notification per server: the latest switch replaces an earlier one."""
    return f"{DOMAIN}_https_{server_id}"


def async_report_certificate_changed(hass: HomeAssistant, entry: ConfigEntry, actual: str) -> None:
    """Raise (or update) the certificate_changed repair: Comexio presents `actual` instead of the pin.

    A certificate not reported yet also goes out as an urgent push (see _certificate_push_data); the reports
    of the same certificate at every retry and poll only retry the notify services it has not reached yet.
    That state lives in memory only, so a certificate still changed after a restart of Home Assistant is
    pushed once more.
    """
    pinned = entry.data.get(CONF_CERTIFICATE_FINGERPRINT)
    if pinned is None or actual == pinned or hass.config_entries.async_get_entry(entry.entry_id) is None:
        # Nothing pinned, a late report of a client still on the pin the user just replaced, or of an entry
        # removed meanwhile (its repair and push are gone with it).
        return
    async_create_entry_issue(
        hass,
        entry.entry_id,
        certificate_issue_id(entry.entry_id),
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_CERTIFICATE_CHANGED,
        translation_placeholders=certificate_placeholders(entry, actual),
        data={"entry_id": entry.entry_id, "actual": actual},
    )
    pushes = _entry_pushes(hass, entry)
    if pushes.current is None or (pushes.current.actual, pushes.current.pinned) != (actual, pinned):
        # A new certificate, or a new pin (reconfigured): the old push compares against a pin no longer in use.
        pushes.current = _CertificatePush(actual, pinned, _certificate_push_data(hass, entry, actual))
    push = pushes.current
    targets = [target for target in _notify_targets(entry) if target not in push.delivered]
    if targets and not push.sending:
        push.sending = True
        hass.async_create_background_task(
            _async_send_certificate_push(hass, pushes, push, targets), f"{DOMAIN} certificate changed push"
        )


def async_clear_certificate_changed(hass: HomeAssistant, entry_id: str, *, final: bool = False) -> None:
    """Drop the certificate_changed repair: Comexio presents the pinned certificate (again).

    The push is removed from the companion apps it reached as well (also of a removed entry), retried at the
    next clear where that failed or the companion app was not registered; the clear at every successful poll
    starts no task once no registered companion app is left to clear.

    final: the last clear of a removed entry. Nothing retries it, so a failure, or a companion app it cannot
    reach, is logged as a warning.
    """
    if presented_fingerprint(hass, entry_id) is not None:
        ir.async_delete_issue(hass, DOMAIN, certificate_issue_id(entry_id))
    pushes = _pushes_to_clear(hass, entry_id)
    if pushes is None:
        return
    # A send still waiting for the lock is dropped; one already sending adds to shown only when it is done.
    pushing, pushes.current = pushes.current is not None, None
    # The final one always runs: behind the lock it also catches a send a poll's clear started waiting for.
    if final or pushing or _registered_phones(hass, pushes):
        hass.async_create_background_task(
            _async_clear_certificate_push(hass, pushes, entry_id, final=final),
            f"{DOMAIN} certificate changed push clear",
        )


def async_remove_certificate_pushes(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Last clear of a removed entry; its push state goes with it (the clear holds on to it, no retry after).

    The entry is out of the registry already, so its state is set up from the entry itself: with none yet since
    Home Assistant started, a push from before the restart may still be on every companion app.
    """
    if CONF_CERTIFICATE_FINGERPRINT in entry.data:
        _entry_pushes(hass, entry)
    async_clear_certificate_changed(hass, entry.entry_id, final=True)
    hass.data.get(CERTIFICATE_PUSHES, {}).pop(entry.entry_id, None)
    hass.data.get(CERTIFICATE_ACCEPT_LOCKS, {}).pop(entry.entry_id, None)


@dataclass
class _CertificatePush:
    """The urgent push of one presented certificate: the notify services it reached, and whether a send runs."""

    actual: str
    pinned: str  # the pin it compares against; its button accepts only while that is still the pin
    service_data: dict[str, Any]
    delivered: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)  # failed once already: a retry's failure is logged at debug level
    sending: bool = False


@dataclass
class _EntryPushes:
    """One entry's certificate push; the lock keeps a clear behind the push it takes off the phones."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    current: _CertificatePush | None = None
    # Companion apps a push (of any certificate) reached and no clear has since: the next clear goes to them.
    shown: set[str] = field(default_factory=set)
    # Of shown: the ones whose last clear failed, so a retried failure is logged at debug level.
    clear_failed: set[str] = field(default_factory=set)
    # Of shown: the ones logged as not registered, so each is logged once until it registers.
    unregistered: set[str] = field(default_factory=set)


def _entry_pushes(hass: HomeAssistant, entry: ConfigEntry) -> _EntryPushes:
    """The entry's push state; the first since Home Assistant started takes every companion app as showing one.

    The state lives in memory only, so a push sent before a restart may still be on the phones: the first
    clear goes to all of them, whether a report or a clear comes first after the start.
    """
    all_pushes: dict[str, _EntryPushes] = hass.data.setdefault(CERTIFICATE_PUSHES, {})
    if (pushes := all_pushes.get(entry.entry_id)) is None:
        pushes = all_pushes[entry.entry_id] = _EntryPushes(shown=_phones(entry))
    return pushes


def _pushes_to_clear(hass: HomeAssistant, entry_id: str) -> _EntryPushes | None:
    """The entry's push state, None for an entry without a pin (or one removed) that never had one this run."""
    if (pushes := hass.data.get(CERTIFICATE_PUSHES, {}).get(entry_id)) is not None:
        return pushes
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or CONF_CERTIFICATE_FINGERPRINT not in entry.data:
        return None
    return _entry_pushes(hass, entry)


def _notify_targets(entry: ConfigEntry) -> list[str]:
    return list(entry.options.get(CONF_FUNCTION_PLAN_WATCHDOG_NOTIFY) or [])


def _phones(entry: ConfigEntry) -> set[str]:
    return {target for target in _notify_targets(entry) if _is_mobile_app(target)}


def _certificate_push_data(hass: HomeAssistant, entry: ConfigEntry, actual: str) -> dict[str, Any]:
    """Urgent push: the new certificate needs the user, Comexio gets nothing until then.

    Through Do Not Disturb (iOS: a critical alert, Android: the alarm stream), delivered at once; a tap
    opens the repairs, the button accepts the certificate shown (see async_handle_certificate_action; iOS
    asks to unlock the phone first). The fingerprints are the hashes of public certificates, no secret.
    """
    texts = CERTIFICATE_PUSH_TEXTS.get(hass.config.language, CERTIFICATE_PUSH_TEXTS["en"])
    data: dict[str, Any] = {
        "tag": _certificate_push_tag(entry.entry_id),
        "group": f"{DOMAIN}_{entry.data[CONF_SERVER_ID]}",
        "url": REPAIRS_PATH,
        "clickAction": REPAIRS_PATH,
        "ttl": 0,
        "priority": "high",
        "channel": "alarm_stream",
        "push": {"interruption-level": "critical", "sound": {"name": "default", "critical": 1, "volume": 1.0}},
        "actions": [
            {
                "action": accept_action_id(entry.entry_id, entry.data[CONF_CERTIFICATE_FINGERPRINT], actual),
                "title": texts["accept"],
                "authenticationRequired": True,
            }
        ],
    }
    message = texts["message"].format(**certificate_placeholders(entry, actual))
    return {"title": texts["title"], "message": message, "data": data}


async def _async_send_certificate_push(
    hass: HomeAssistant, pushes: _EntryPushes, push: _CertificatePush, targets: list[str]
) -> None:
    try:
        async with pushes.lock:
            if pushes.current is not push:
                # Cleared, or another certificate reported, while it waited: its alarm is no news anymore.
                _LOGGER.debug("Comexio certificate push %s dropped: no longer current", format_fingerprint(push.actual))
                return
            delivered, failed = await _async_notify(hass, push.service_data, targets, push.failed)
            if delivered:
                # The only trace of a push that went out: the companion app reports nothing back.
                _LOGGER.info(
                    "Comexio certificate push %s sent to %s", format_fingerprint(push.actual), sorted(delivered)
                )
            push.delivered |= delivered
            push.failed |= failed
            pushes.shown |= {target for target in delivered if _is_mobile_app(target)}
    finally:
        push.sending = False


async def _async_clear_certificate_push(
    hass: HomeAssistant, pushes: _EntryPushes, entry_id: str, *, final: bool = False
) -> None:
    """Take the push off the phones, after a send still on its way (the lock); the failed ones stay for the next."""
    async with pushes.lock:
        # Also a phone taken off the notify option since: the push may still be on it.
        targets = _registered_phones(hass, pushes)
        if final and (unreachable := sorted(pushes.shown.difference(targets))):
            _LOGGER.warning(
                "Comexio certificate push may stay on %s: not registered when the entry was removed", unreachable
            )
        if not targets:
            return
        # A companion-app command: any other notify service would deliver it as text.
        service_data = {"message": MOBILE_APP_CLEAR_NOTIFICATION, "data": {"tag": _certificate_push_tag(entry_id)}}
        quiet = set() if final else pushes.clear_failed
        delivered, failed = await _async_notify(hass, service_data, targets, quiet)
        pushes.shown -= delivered
        pushes.unregistered -= delivered  # gone and back during the await
        pushes.clear_failed = ((pushes.clear_failed | failed) - delivered) & pushes.shown


async def _async_notify(
    hass: HomeAssistant, service_data: dict[str, Any], targets: list[str], quiet: set[str]
) -> tuple[set[str], set[str]]:
    """Send to each target; a failing one does not stop the others. Returns the delivered and the failed ones.

    quiet: targets whose failure was logged before, logged at debug level now: a dead notify service, retried
    at every poll, must not flood the log.
    """
    delivered: set[str] = set()
    failed: set[str] = set()
    for target in targets:
        service = target.removeprefix(f"{NOTIFY_DOMAIN}.")
        log_failure = _LOGGER.debug if target in quiet else _LOGGER.warning
        try:
            # Bounded: a hanging notify service would hold the lock, and so the clear, too.
            async with asyncio.timeout(FUNCTION_PLAN_WATCHDOG_PUSH_TIMEOUT_SEC):
                await hass.services.async_call(NOTIFY_DOMAIN, service, service_data, blocking=True)
            delivered.add(target)
        except TimeoutError:
            failed.add(target)
            log_failure("Comexio certificate push to notify.%s timed out", service)
        except (HomeAssistantError, vol.Invalid) as err:
            failed.add(target)
            log_failure("Comexio certificate push to notify.%s failed: %s", service, err)
        except Exception:
            # Third-party notify platforms raise their own errors; none may skip the remaining targets.
            failed.add(target)
            log_failure("Comexio certificate push to notify.%s failed", service, exc_info=True)
    return delivered, failed


def _registered_phones(hass: HomeAssistant, pushes: _EntryPushes) -> list[str]:
    """The companion apps showing the push whose notify service is registered, the ones a clear can reach.

    One not registered (yet: right after a restart the companion app may come up after this integration, or
    the device was removed) stays for the next clear, logged once at debug level.
    """
    targets: list[str] = []
    for target in sorted(pushes.shown):
        if hass.services.has_service(NOTIFY_DOMAIN, target.removeprefix(f"{NOTIFY_DOMAIN}.")):
            targets.append(target)
            pushes.unregistered.discard(target)
        elif target not in pushes.unregistered:
            pushes.unregistered.add(target)
            _LOGGER.debug("Comexio certificate push clear waits for %s: not registered", target)
    return targets


def _is_mobile_app(target: str) -> bool:
    return target.removeprefix(f"{NOTIFY_DOMAIN}.").startswith(MOBILE_APP_SERVICE_PREFIX)


def _certificate_push_tag(entry_id: str) -> str:
    """One push per entry: a newer one replaces it on the phone, the clear removes it."""
    return f"{DOMAIN}_certificate_{entry_id}"


def accept_action_id(entry_id: str, pinned: str, actual: str) -> str:
    """Action id of the push's "Accept certificate" button: the certificate `actual` it shows instead of `pinned`."""
    return f"{ACCEPT_ACTION_PREFIX}{entry_id}_{pinned}_{actual}"


def parse_accept_action(action: Any) -> tuple[str, str, str] | None:
    """(entry_id, pin, certificate shown) of an "Accept certificate" button, None for any other action."""
    if not isinstance(action, str) or (match := _ACCEPT_ACTION_RE.fullmatch(action)) is None:
        return None
    return match["entry_id"], match["pinned"], match["actual"]


async def async_accept_certificate(
    hass: HomeAssistant, entry: ConfigEntry, shown: str, *, by_rule: bool = False
) -> tuple[str, str | None]:
    """Pin `shown`, the certificate the user has seen, if Comexio still presents it.

    Never pins anything the user has not seen: the certificate is read again, and a different one than shown
    is put up for comparison instead (repair and push). One acceptance runs at a time, so a second tap, or the
    repair confirmed alongside, finds the certificate pinned already and leaves it at that.

    by_rule: `shown` is the certificate the rule of certificate_auto_accept.py checked, not one the user saw. The
    log line differs, and the rule steps back more often: a certificate pinned already (by someone else meanwhile)
    is ACCEPT_ENTRY_CHANGED, so the rule does not tell the user it accepted it, as is an entry disabled meanwhile;
    a repair that is up, once the lock is its own and again after the certificate was read, is ACCEPT_REPAIR_OPEN:
    nothing is pinned, the user decides (unless that read found the pin again: ACCEPT_RESTORED, the repair cleared).

    Returns the outcome (ACCEPT_*) and the certificate Comexio presents now; None where it was not read (the read
    failed, or the acceptance stopped before it) or the entry changed meanwhile.
    """
    # The connection the user decided on: a reconfigure while this waits for the lock or reads counts as a change,
    # as does a pin gone already (HTTPS dropped): nothing left that the user's decision compared against.
    host, pinned = entry.data[CONF_HOST], entry.data.get(CONF_CERTIFICATE_FINGERPRINT)
    locks: dict[str, asyncio.Lock] = hass.data.setdefault(CERTIFICATE_ACCEPT_LOCKS, {})
    async with locks.setdefault(entry.entry_id, asyncio.Lock()):
        if (already := _pinned_already(hass, entry, shown, by_rule)) is not None:
            return already
        if by_rule and (stand_back := _rule_must_stand_back(hass, entry)) is not None:
            return stand_back, None
        if _connection_changed(entry, host, pinned, shown):
            return ACCEPT_ENTRY_CHANGED, None
        try:
            current = await fetch_certificate_fingerprint(host)
        except (ComexioError, ValueError) as err:
            _LOGGER.warning("Comexio certificate could not be read again to accept it: %s", err)
            return ACCEPT_UNREACHABLE, None
        if hass.config_entries.async_get_entry(entry.entry_id) is not entry:
            _LOGGER.warning("Comexio at %s: entry removed while its certificate was read, nothing pinned", host)
            return ACCEPT_ENTRY_GONE, None
        if (stop := _stop_after_read(hass, entry, host, pinned, shown, current, by_rule)) is not None:
            # A repair that came up meanwhile is brought up to this read, the newest; a changed entry's read was
            # of the connection it no longer has.
            return stop, current if stop == ACCEPT_REPAIR_OPEN else None
        if current == pinned:
            # The pinned certificate is back: nothing to accept. A loaded entry's next poll gets through on its own.
            async_clear_certificate_changed(hass, entry.entry_id)
            if entry.state is not ConfigEntryState.LOADED:
                hass.config_entries.async_schedule_reload(entry.entry_id)
            return ACCEPT_RESTORED, current
        if current != shown:
            # Yet another certificate than the one the user just compared: put that one up instead.
            async_report_certificate_changed(hass, entry, current)
            return ACCEPT_CHANGED_AGAIN, current
        _LOGGER.warning(
            "Comexio at %s: certificate %s pinned %s, replacing %s",
            entry.data[CONF_HOST],
            format_fingerprint(current),
            "by the rule for the pinned issuer" if by_rule else "by the user",
            format_fingerprint(entry.data[CONF_CERTIFICATE_FINGERPRINT]),  # still the pin: unchanged, checked above
        )
        # A loaded entry reloads through its update listener on the data change below.
        reload = entry.state is not ConfigEntryState.LOADED
        hass.config_entries.async_update_entry(entry, data={**entry.data, **pin_data(current)})
        async_clear_certificate_changed(hass, entry.entry_id)  # also removes the push from the phones
        if reload:
            hass.config_entries.async_schedule_reload(entry.entry_id)
        return ACCEPT_PINNED, current


def _pinned_already(hass: HomeAssistant, entry: ConfigEntry, shown: str, by_rule: bool) -> tuple[str, str] | None:
    """The outcome if `shown` is the pin already (a second tap, or the repair alongside), else None."""
    if entry.data.get(CONF_CERTIFICATE_FINGERPRINT) != shown:
        return None
    # A repair still showing it is left over.
    if presented_fingerprint(hass, entry.entry_id) == shown:
        async_clear_certificate_changed(hass, entry.entry_id)
    # The rule never calls with the pin itself: someone else pinned it meanwhile, not the rule.
    return (ACCEPT_ENTRY_CHANGED if by_rule else ACCEPT_PINNED), shown


def _rule_must_stand_back(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    """Outcome if the rule, which looked before it queued for the lock, must not pin any more, else None.

    A repair that came up since is the user's to answer; an entry disabled since is not ours to pin.
    """
    if presented_fingerprint(hass, entry.entry_id) is not None:
        return ACCEPT_REPAIR_OPEN
    if entry.disabled_by is not None:
        return ACCEPT_ENTRY_CHANGED
    return None


def _stop_after_read(
    hass: HomeAssistant, entry: ConfigEntry, host: str, pinned: str | None, shown: str, current: str, by_rule: bool
) -> str | None:
    """Outcome if the acceptance must not go on once the certificate was read again (the entry was reconfigured; for
    the rule also a repair that came up or a disable meanwhile), else None.

    A repair does not stop the rule when the read found the pin again: that repair asks about a certificate Comexio
    no longer presents, and the restore that follows clears it, as it does for the user's acceptance."""
    if _connection_changed(entry, host, pinned, shown):
        return ACCEPT_ENTRY_CHANGED
    if not by_rule:
        return None
    if current == pinned and entry.disabled_by is None:
        return None
    return _rule_must_stand_back(hass, entry)


def _connection_changed(entry: ConfigEntry, host: str, pinned: str | None, shown: str) -> bool:
    """Whether the entry was reconfigured since the user accepted `shown` (host or pin differ); logs it if so.

    The user compared `shown` against that connection's pin: pinning it now would overwrite the new one's.
    No pin to compare against (HTTPS dropped already) counts as a change too.
    """
    now_host, now_pin = entry.data[CONF_HOST], entry.data.get(CONF_CERTIFICATE_FINGERPRINT)
    if pinned is not None and (now_host, now_pin) == (host, pinned):
        return False
    _LOGGER.warning(
        "Comexio at %s: connection changed while accepting certificate %s, nothing pinned (now %s, %s)",
        host,
        format_fingerprint(shown),
        now_host,
        "no pin" if now_pin is None else format_fingerprint(now_pin),
    )
    return True


async def async_handle_certificate_action(hass: HomeAssistant, event: Event) -> None:
    """The push's "Accept certificate" button: pin the certificate the push showed, as the repair does.

    Listens for every entry, also one waiting for the repair (not loaded). Only an administrator's tap counts,
    as only an administrator sees the repair (any companion app can fire this event), and only while the repair
    shows the very certificate of the push and the entry still has the pin the push compared it against.
    Comexio not answering, an error (the user lookup's too) or a push older than the repair, the pin or the host put the
    repair's push up again: the tap may have taken the push off the phone. Yet another certificate gets its
    own push from the repair it raises. Nothing is pushed once the repair is gone (the pinned certificate is back).
    """
    if (tap := _accept_tap(hass, event)) is None:
        return
    entry, host, issued_pin, shown = tap
    try:
        if not await _tapped_by_admin(hass, event, host):
            return
        outcome = await _accept_tapped(hass, entry, host, issued_pin, shown)
    except Exception:
        _LOGGER.exception("Comexio at %s: the certificate push button failed", host)
        outcome = _ACCEPT_FAILED
    _LOGGER.info("Comexio at %s: certificate push button: %s", host, outcome)
    if (
        outcome in (ACCEPT_UNREACHABLE, _ACCEPT_FAILED, _ACCEPT_OUTDATED)
        and (presented := presented_fingerprint(hass, entry.entry_id)) is not None
    ):
        if (pushes := hass.data.get(CERTIFICATE_PUSHES, {}).get(entry.entry_id)) is not None:
            pushes.current = None  # sent afresh to every target, also the ones it reached before
        async_report_certificate_changed(hass, entry, presented)


def _accept_tap(hass: HomeAssistant, event: Event) -> tuple[ConfigEntry, str, str, str] | None:
    """(entry, its host, pin the push compared against, certificate shown) of an "Accept certificate" tap, else None.

    The host is taken at the tap, before the user lookup awaits: a reconfigure meanwhile outdates the push.
    """
    if (parsed := parse_accept_action(event.data.get("action"))) is None:
        return None
    entry_id, issued_pin, shown = parsed
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or CONF_CERTIFICATE_FINGERPRINT not in entry.data:
        _LOGGER.warning("Comexio certificate push answered for an entry that is gone or has no pin: %s", entry_id)
        return None
    return entry, entry.data[CONF_HOST], issued_pin, shown


async def _tapped_by_admin(hass: HomeAssistant, event: Event, host: str) -> bool:
    """Whether an administrator tapped; anyone else's tap is logged and ignored."""
    user_id = event.context.user_id
    user = await hass.auth.async_get_user(user_id) if user_id else None
    if user is None or not user.is_admin:
        _LOGGER.warning(
            "Comexio at %s: certificate push button ignored, only an administrator may accept a certificate (user %s)",
            host,
            user.name if user else user_id,
        )
        return False
    return True


async def _accept_tapped(hass: HomeAssistant, entry: ConfigEntry, host: str, issued_pin: str, shown: str) -> str:
    """Outcome of an administrator's tap; a push older than the repair, the pin or the host is outdated.

    One whose certificate is pinned already goes on: the acceptance clears a repair left over from that pin.
    """
    if (now_host := entry.data[CONF_HOST]) != host:
        _LOGGER.info("Comexio at %s: certificate push outdated, the entry moved to %s meanwhile", host, now_host)
        return _ACCEPT_OUTDATED
    pin = entry.data.get(CONF_CERTIFICATE_FINGERPRINT)
    if presented_fingerprint(hass, entry.entry_id) != shown or pin not in (issued_pin, shown):
        return _ACCEPT_OUTDATED
    outcome, _current = await async_accept_certificate(hass, entry, shown)
    return outcome


def certificate_placeholders(entry: ConfigEntry, actual: str) -> dict[str, str]:
    """Placeholders of the certificate_changed repair: server, host, pinned and presented fingerprint."""
    return {
        "server_id": str(entry.data[CONF_SERVER_ID]),
        "host": str(entry.data[CONF_HOST]),
        "pinned": format_fingerprint(entry.data[CONF_CERTIFICATE_FINGERPRINT]),
        "actual": format_fingerprint(actual),
    }


def connection_placeholders(data: Any) -> dict[str, str]:
    """Placeholders of the reconfigure form's connection lines: protocol and the pinned fingerprint.

    The fingerprint is the hash of Comexio's public certificate, shown to anyone who connects — no secret.
    """
    pinned = data.get(CONF_CERTIFICATE_FINGERPRINT)
    if pinned is None:
        return {"protocol": "HTTP", "fingerprint": "—"}
    return {"protocol": "HTTPS", "fingerprint": format_fingerprint(pinned)}


def presented_fingerprint(hass: HomeAssistant, entry_id: str) -> str | None:
    """The certificate Comexio presents instead of the pinned one; None while no certificate_changed repair is open."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, certificate_issue_id(entry_id))
    if issue is None or issue.data is None:
        return None
    actual = issue.data.get("actual")
    return actual if isinstance(actual, str) else None  # the repair stores the fingerprint as text


def connection_state(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """CONNECTION_HTTP without a pin, CONNECTION_CERTIFICATE_CHANGED while the repair is open, else CONNECTION_HTTPS."""
    if CONF_CERTIFICATE_FINGERPRINT not in entry.data:
        return CONNECTION_HTTP
    if presented_fingerprint(hass, entry.entry_id) is not None:
        return CONNECTION_CERTIFICATE_CHANGED
    return CONNECTION_HTTPS


def _new_api(hass: HomeAssistant, entry_id: str, data: Any, fingerprint: str | None) -> ComexioAPI:
    return ComexioAPI(
        hass,
        data[CONF_HOST],
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        api_user=data.get(CONF_API_USERNAME),
        api_pass=data.get(CONF_API_PASSWORD),
        fingerprint=fingerprint,
        doorstation_lock=doorstation_read_lock(hass, entry_id),
    )


def _check_entry_unchanged(entry: ConfigEntry, read_from: dict[str, Any], api: ComexioAPI | None = None) -> None:
    """Retry the setup when the entry's data changed while the certificate was read and the login tested.

    Pinned now, the fingerprint would be merged into the new data (e.g. another host) and pair it with a
    certificate of the old connection; an API without a pin would send the credentials of an entry that is
    pinned meanwhile over plain HTTP. The retry reads the certificate afresh.
    """
    if dict(entry.data) != read_from:
        if api is not None:
            api.close()
        raise ConfigEntryNotReady(
            f"The settings of Comexio at {read_from[CONF_HOST]} changed while its connection was being tested"
        )


async def async_create_api(hass: HomeAssistant, entry: ConfigEntry) -> ComexioAPI:
    """The entry's ComexioAPI; an entry still on plain HTTP is switched to HTTPS when Comexio serves it.

    The switch pins the certificate only after a login over HTTPS worked with it — then the entry keeps
    the fingerprint and the user gets a notification. Otherwise the entry stays on HTTP for this setup
    (the next one tries again) and the API returned is not logged in, as before. Two failures send nothing
    over plain HTTP: a login that met a certificate other than the one just read — also the one aiohttp
    reports as a connection error — retries the setup (ConfigEntryNotReady), which reads it afresh; and
    credentials Comexio refused over HTTPS are not sent again unencrypted (ConfigEntryAuthFailed).
    Only a plain connection failure keeps the entry on HTTP: a Comexio whose HTTPS answers the handshake
    but not the login would otherwise never set up again, and the entry encrypted nothing before.
    """
    if CONF_CERTIFICATE_FINGERPRINT in entry.data:
        return _new_api(hass, entry.entry_id, entry.data, entry.data[CONF_CERTIFICATE_FINGERPRINT])
    host = entry.data[CONF_HOST]
    read_from = dict(entry.data)  # what the handshake and the login below are based on
    fingerprint = await async_read_fingerprint(host)
    if fingerprint is None:
        _check_entry_unchanged(entry, read_from)  # an entry pinned meanwhile is not logged in to over plain HTTP
        return _new_api(hass, entry.entry_id, entry.data, None)
    api = _new_api(hass, entry.entry_id, read_from, fingerprint)
    try:
        logged_in = await api.login()
    except BaseException:  # an error or the cancellation of an unload must not leave the session open
        api.close()
        raise
    _check_entry_unchanged(entry, read_from, api)  # before any outcome: a login of the old settings proves nothing
    if logged_in:
        hass.config_entries.async_update_entry(entry, data={**entry.data, **pin_data(fingerprint)})
        _LOGGER.info("Comexio at %s: switched to HTTPS, certificate %s pinned", host, format_fingerprint(fingerprint))
        notify_https_enabled(hass, str(entry.data[CONF_SERVER_ID]), host, fingerprint)
        return api
    if api.last_login_error == LOGIN_ERROR_CERTIFICATE or (
        api.last_login_error == LOGIN_ERROR_CONNECTION and await async_replaced_fingerprint(api) is not None
    ):
        api.close()
        raise ConfigEntryNotReady(f"Comexio at {host} changed its certificate during the switch to HTTPS")
    if api.last_login_error == LOGIN_ERROR_REJECTED:
        api.close()
        _LOGGER.error("Comexio login rejected for %s — check credentials", host)
        raise ConfigEntryAuthFailed
    _check_entry_unchanged(entry, read_from, api)  # the replaced-certificate check above awaited
    _LOGGER.warning(
        "Comexio at %s serves HTTPS, but the login over it failed (%s) — staying on plain HTTP for now",
        host,
        api.last_login_error,
    )
    api.close()
    return _new_api(hass, entry.entry_id, entry.data, None)


async def async_replaced_fingerprint(api: ComexioAPI) -> str | None:
    """After a failed login: the certificate Comexio presents instead of the pinned one, None if that is no cause.

    A login refused for the certificate names it; a connection error is checked with a fresh handshake,
    since aiohttp reports a foreign certificate on a host name with several addresses as one.
    """
    if api.certificate_mismatch is not None:
        return api.certificate_mismatch.actual
    return await api.fetch_replaced_fingerprint()
