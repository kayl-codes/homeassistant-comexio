"""HTTPS to Comexio with a pinned certificate: config flow, setup upgrade, mismatch repair."""

import asyncio
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from functools import partial
import logging
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiocomexio import CertificateInfo, ComexioCertificateMismatchError, ComexioConnectionError
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN, RepairsFlowManager, repairs_flow_manager
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant, ServiceCall, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

import custom_components.comexio as comexio_module
from custom_components.comexio import certificate as certificate_module, config_flow as config_flow_module
from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.api_write import ATTR_LAST_FAILURES
from custom_components.comexio.certificate import (
    CERTIFICATE_ACCEPT_LOCKS,
    CERTIFICATE_PUSHES,
    accept_action_id,
    async_clear_certificate_changed,
    async_remove_certificate_pushes,
    async_report_certificate_changed,
    certificate_issue_id,
)
from custom_components.comexio.certificate_auto_accept import async_certificate_changed
from custom_components.comexio.const import (
    CERTIFICATE_CHANGED_MSG,
    CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC,
    CONF_CERTIFICATE_AUTHORITY,
    CONF_CERTIFICATE_FINGERPRINT,
    CONF_CERTIFICATE_PINNED_AT,
    CONF_HOST,
    CONF_INCLUDE_OFFLINE_EXTENSIONS,
    CONF_PASSWORD,
    CONF_SERVER_ID,
    CONF_USERNAME,
    CONFIG_ENTRY_MINOR_VERSION,
    DOMAIN,
    LOGIN_ERROR_CERTIFICATE,
    LOGIN_ERROR_CONNECTION,
    LOGIN_ERROR_REJECTED,
    QUICKBUS_IO_DATA_KEY,
    SETUP_UNREACHABLE_ENTRIES,
)
from custom_components.comexio.coordinator import ComexioCoordinator, mark_full_setup, saved_config_store
from custom_components.comexio.repairs import ComexioRepairFlow
from tests.common import load_json_fixture

from .conftest import HOST, SERVER_ID

PINNED = "a" * 64
OTHER = "b" * 64
THIRD = "c" * 64
NEW_HOST = "192.168.1.20"
MARKER_SWITCH = f"switch.{SERVER_ID}_m1"
IO_SENSOR = f"sensor.{SERVER_ID}_base_ai1"
API_WRITE_ERRORS = f"sensor.{SERVER_ID}_api_write_errors"
# When pinned_entry was pinned: a date long gone, so a new pin is told apart by its date.
PINNED_AT_BEFORE = "2026-01-01T00:00:00+00:00"

USER_INPUT = {
    CONF_SERVER_ID: SERVER_ID,
    CONF_HOST: HOST,
    CONF_USERNAME: "admin",
    CONF_PASSWORD: "secret",
    "scan_interval": "15",
}


@pytest.fixture
def notify() -> Generator[MagicMock]:
    """The persistent notification announcing the switch to HTTPS."""
    with patch("custom_components.comexio.certificate.persistent_notification.async_create") as create:
        yield create


@pytest.fixture(autouse=True)
def no_acceptance_push_clear() -> Generator[None]:
    """The removal of an entry also clears the push of the rule's acceptance (its own tag, own tests in
    test_certificate_auto_accept.py); these tests count the calls of the repair's push alone."""
    with patch("custom_components.comexio.certificate_auto_accept._async_clear_push", autospec=True):
        yield


@pytest.fixture
def no_auto_discovery() -> Generator[None]:
    """The user form's host suggestion resolves comexio.<domain>; DNS is disabled in tests."""
    with patch("custom_components.comexio.config_flow.socket.gethostbyname", side_effect=OSError):
        yield


@pytest.fixture
def mock_setup_entry() -> Generator[None]:
    """Keep a flow's entry from being set up; the setup has its own tests below."""
    with (
        patch("custom_components.comexio.async_setup_entry", return_value=True),
        patch("custom_components.comexio.async_unload_entry", return_value=True),
    ):
        yield


@pytest.fixture
def pinned_entry() -> MockConfigEntry:
    """An entry already on HTTPS with PINNED."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"Comexio {SERVER_ID} ({HOST})",
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
        data={
            CONF_HOST: HOST,
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "admin",
            CONF_SERVER_ID: SERVER_ID,
            CONF_CERTIFICATE_FINGERPRINT: PINNED,
            CONF_CERTIFICATE_PINNED_AT: PINNED_AT_BEFORE,
        },
    )


def _pinned_recently(data: Any) -> bool:
    """Whether data carries a pin date written just now (not PINNED_AT_BEFORE, not missing, not another date)."""
    pinned_at = data.get(CONF_CERTIFICATE_PINNED_AT)
    return pinned_at is not None and abs(dt_util.utcnow() - datetime.fromisoformat(pinned_at)) < timedelta(minutes=5)


@pytest.fixture
def pin_clock() -> Generator[list[datetime]]:
    """Every pin date issued while a test runs, each an hour after the one before (the flow's waiting time)."""
    issued: list[datetime] = []

    def _utcnow() -> datetime:
        issued.append(datetime(2026, 11, 25, tzinfo=UTC) + timedelta(hours=len(issued)))
        return issued[-1]

    with patch.object(certificate_module, "dt_util") as clock:  # only the module that dates a pin, not HA itself
        clock.utcnow.side_effect = _utcnow
        yield issued


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, certificate_issue_id(entry.entry_id))


# Config flow


async def _submit_user_step(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(result["flow_id"], dict(USER_INPUT))


async def _submit_user(hass: HomeAssistant) -> dict[str, Any]:
    """The user step, then the ignore lists step with nothing typed."""
    result = await _submit_user_step(hass)
    assert result.get("step_id") == "ignore_lists", result
    return await hass.config_entries.flow.async_configure(result["flow_id"], {})


@pytest.mark.usefixtures("mock_setup_entry", "no_auto_discovery", "mock_comexio_api")
async def test_an_abandoned_setup_announces_no_https(
    hass: HomeAssistant, certificate_handshake: AsyncMock, notify: MagicMock
) -> None:
    """The HTTPS notification waits for the entry: a setup left at the ignore lists step creates none."""
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = PINNED

    result = await _submit_user_step(hass)

    assert result["step_id"] == "ignore_lists"
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry", "no_auto_discovery", "mock_comexio_api")
async def test_a_setup_without_ignore_lists_step_announces_https(
    hass: HomeAssistant, certificate_handshake: AsyncMock, notify: MagicMock
) -> None:
    """Neither Markers, KNX nor IOs imported: the entry is created by the user step, and announced once."""
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = PINNED

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, "import_markers": False, "import_knx": False, "import_ios": False}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CERTIFICATE_FINGERPRINT] == PINNED
    notify.assert_called_once()


@pytest.mark.usefixtures("mock_setup_entry", "no_auto_discovery")
async def test_a_new_entry_pins_the_certificate_comexio_serves(
    hass: HomeAssistant, mock_comexio_api: list[ComexioAPI], certificate_handshake: AsyncMock, notify: MagicMock
) -> None:
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = PINNED

    result = await _submit_user(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _pinned_recently(result["data"])
    assert mock_comexio_api[0].fingerprint == PINNED  # the login test already ran over HTTPS
    mock_comexio_api[0].login.assert_awaited_once()
    notify.assert_called_once()
    assert PINNED_SHOWN in notify.call_args.args[1]


@pytest.mark.usefixtures("mock_setup_entry", "no_auto_discovery", "mock_comexio_api")
async def test_a_new_entry_is_pinned_when_created_not_when_the_certificate_was_read(
    hass: HomeAssistant, certificate_handshake: AsyncMock, pin_clock: list[datetime]
) -> None:
    # The ignore lists step can wait for the user: the date is the moment the entry exists.
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = PINNED

    result = await _submit_user(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert datetime.fromisoformat(result["data"][CONF_CERTIFICATE_PINNED_AT]) > pin_clock[0]
    assert result["data"][CONF_CERTIFICATE_PINNED_AT] == pin_clock[-1].isoformat()


@pytest.mark.usefixtures("mock_setup_entry", "no_auto_discovery")
async def test_a_new_entry_stays_on_http_without_https(
    hass: HomeAssistant, mock_comexio_api: list[ComexioAPI], notify: MagicMock
) -> None:
    result = await _submit_user(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_CERTIFICATE_FINGERPRINT not in result["data"]
    assert mock_comexio_api[0].fingerprint is None
    mock_comexio_api[0].login.assert_awaited_once()
    notify.assert_not_called()


@pytest.mark.usefixtures("no_auto_discovery")
@pytest.mark.parametrize(
    ("login_error", "replaced", "error"),
    [
        (LOGIN_ERROR_CERTIFICATE, None, "certificate_unstable"),
        (LOGIN_ERROR_CONNECTION, None, "cannot_connect"),
        # aiohttp reports a foreign certificate on a host name with several addresses as a connection error.
        (LOGIN_ERROR_CONNECTION, OTHER, "certificate_unstable"),
    ],
)
async def test_a_failed_login_test_names_its_cause(
    hass: HomeAssistant,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    notify: MagicMock,
    login_error: str,
    replaced: str | None,
    error: str,
) -> None:
    # A certificate refused right after it was read: there is no entry and no repair to point to yet.
    api_returns["login"] = False
    api_returns["fetch_replaced_fingerprint"] = replaced
    api_attributes["last_login_error"] = login_error

    result = await _submit_user_step(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    notify.assert_not_called()


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry, host: str) -> dict[str, Any]:
    result = await entry.start_reconfigure_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host, CONF_USERNAME: "admin", CONF_PASSWORD: "admin"}
    )


@pytest.mark.parametrize(
    ("pin", "placeholders"),
    [
        ({CONF_CERTIFICATE_FINGERPRINT: PINNED}, {"protocol": "HTTPS", "fingerprint": ":".join(["AA"] * 32)}),
        ({}, {"protocol": "HTTP", "fingerprint": "—"}),
    ],
    ids=["pinned entry", "entry on plain HTTP"],
)
async def test_the_reconfigure_form_shows_the_connection(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, pin: dict, placeholders: dict
) -> None:
    # Whether the connection is encrypted, and with which certificate — nothing to set, just shown.
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, data={**mock_config_entry.data, **pin})

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["step_id"] == "reconfigure"
    assert result["description_placeholders"] == placeholders


PINNED_SHOWN = ":".join(["AA"] * 32)
OTHER_SHOWN = ":".join(["BB"] * 32)


def _serve(handshake: AsyncMock, served: str | Exception) -> None:
    """What the reconfigured host answers to the bare TLS handshake: a fingerprint, or no HTTPS."""
    if isinstance(served, Exception):
        handshake.side_effect = served
    else:
        handshake.side_effect = None
        handshake.return_value = served


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("host", "served", "step_id", "placeholders", "expected_pin", "title"),
    [
        (
            NEW_HOST,
            OTHER,
            "reconfigure_certificate",
            {"host": NEW_HOST, "pinned": PINNED_SHOWN, "actual": OTHER_SHOWN},
            OTHER,
            "Comexio: connection encrypted",
        ),
        (
            NEW_HOST,
            ComexioConnectionError("no HTTPS"),
            "reconfigure_http",
            {"host": NEW_HOST, "pinned": PINNED_SHOWN},
            None,
            "Comexio: connection not encrypted",
        ),
        (
            HOST,
            ComexioConnectionError("no HTTPS"),
            "reconfigure_http",
            {"host": HOST, "pinned": PINNED_SHOWN},
            None,
            "Comexio: connection not encrypted",
        ),
    ],
    ids=["new host with another certificate", "new host without HTTPS", "pinned host without HTTPS"],
)
async def test_a_pinned_entry_asks_before_it_drops_or_replaces_the_pin(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    host: str,
    served: str | Exception,
    step_id: str,
    placeholders: dict,
    expected_pin: str | None,
    title: str,
) -> None:
    # A host that answers no HTTPS may just be unreachable this moment, and another certificate may be
    # anyone's: nothing - not even the login test - is sent before the user confirmed what is shown.
    pinned_entry.add_to_hass(hass)
    data_before = dict(pinned_entry.data)
    _serve(certificate_handshake, served)

    result = await _reconfigure(hass, pinned_entry, host)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["description_placeholders"] == placeholders
    assert not mock_comexio_api
    assert dict(pinned_entry.data) == data_before
    notify.assert_not_called()

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert pinned_entry.data[CONF_HOST] == host
    assert pinned_entry.data.get(CONF_CERTIFICATE_FINGERPRINT) == expected_pin
    if expected_pin is None:
        assert CONF_CERTIFICATE_PINNED_AT not in pinned_entry.data  # the date goes with the pin
    else:
        assert _pinned_recently(pinned_entry.data)
    assert mock_comexio_api[0].fingerprint == expected_pin
    mock_comexio_api[0].login.assert_awaited_once()
    notify.assert_called_once()
    assert notify.call_args.kwargs["title"] == title


def _without_pin(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in (CONF_CERTIFICATE_FINGERPRINT, CONF_CERTIFICATE_PINNED_AT)}


# What changes the entry behind an open reconfigure: a certificate accepted in the repair (another pin), a pin that
# is gone, a renewed password (reauth).
ENTRY_CHANGES = pytest.mark.parametrize(
    "change",
    [
        lambda data: {**data, CONF_CERTIFICATE_FINGERPRINT: "c" * 64},
        _without_pin,
        lambda data: {**data, CONF_PASSWORD: "renewed"},
    ],
    ids=["another pin", "pin gone", "password renewed"],
)


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
@ENTRY_CHANGES
@pytest.mark.parametrize(
    ("served", "step_id"),
    [(OTHER, "reconfigure_certificate"), (ComexioConnectionError("no HTTPS"), "reconfigure_http")],
    ids=["replace the pin", "drop the pin"],
)
async def test_a_confirmation_does_not_undo_a_change_made_while_it_was_open(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    served: str | Exception,
    step_id: str,
    change: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    # The settings were merged from the entry when the question was asked: stored later, they would put the
    # old values back over e.g. a certificate accepted in the repair meanwhile.
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, served)
    result = await _reconfigure(hass, pinned_entry, NEW_HOST)
    assert result["step_id"] == step_id
    hass.config_entries.async_update_entry(pinned_entry, data=change(dict(pinned_entry.data)))
    data_changed = dict(pinned_entry.data)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_entry_changed"
    assert dict(pinned_entry.data) == data_changed  # nothing of the flow was stored, the host included
    notify.assert_not_called()  # nothing was stored, so nobody is told the connection changed


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
async def test_a_change_made_while_the_login_is_tested_is_not_undone_either(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_handshake: AsyncMock, notify: MagicMock
) -> None:
    # No confirmation here (same host, same certificate): the entry changes during the login test.
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)

    async def _entry_changes_during_the_login_test(*_args: Any) -> dict:
        hass.config_entries.async_update_entry(pinned_entry, data={**pinned_entry.data, CONF_PASSWORD: "renewed"})
        return {}

    with patch.object(
        config_flow_module.ComexioConfigFlow, "_connection_errors", side_effect=_entry_changes_during_the_login_test
    ):
        result = await _reconfigure(hass, pinned_entry, HOST)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_entry_changed"
    assert pinned_entry.data[CONF_PASSWORD] == "renewed"
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
async def test_a_failed_login_test_shows_the_form_even_if_the_entry_changed_meanwhile(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_handshake: AsyncMock, notify: MagicMock
) -> None:
    # The check of the entry comes after the login test: a wrong password is the first thing the user has to hear.
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)

    async def _entry_changes_and_the_login_fails(*_args: Any) -> dict:
        hass.config_entries.async_update_entry(pinned_entry, data={**pinned_entry.data, CONF_PASSWORD: "renewed"})
        return {"base": "invalid_auth"}

    with patch.object(
        config_flow_module.ComexioConfigFlow, "_connection_errors", side_effect=_entry_changes_and_the_login_fails
    ):
        result = await _reconfigure(hass, pinned_entry, HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "invalid_auth"}
    assert pinned_entry.data[CONF_PASSWORD] == "renewed"
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
async def test_a_change_of_the_options_while_a_confirmation_is_open_does_not_stop_it(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_handshake: AsyncMock
) -> None:
    # Only the entry's data is compared: the options are read when the flow stores, so they cannot be undone by it.
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, OTHER)
    result = await _reconfigure(hass, pinned_entry, NEW_HOST)
    assert result["step_id"] == "reconfigure_certificate"
    hass.config_entries.async_update_entry(pinned_entry, options={**pinned_entry.options, "scan_interval": 99})

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["reason"] == "reconfigure_successful"
    assert pinned_entry.data[CONF_HOST] == NEW_HOST
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
async def test_a_replaced_pin_is_dated_when_the_user_confirms_not_when_it_was_read(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_handshake: AsyncMock, pin_clock: list[datetime]
) -> None:
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, OTHER)
    result = await _reconfigure(hass, pinned_entry, NEW_HOST)
    assert result["step_id"] == "reconfigure_certificate"
    assert pinned_entry.data[CONF_CERTIFICATE_PINNED_AT] == PINNED_AT_BEFORE  # nothing stored before the confirmation

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["reason"] == "reconfigure_successful"
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    assert datetime.fromisoformat(pinned_entry.data[CONF_CERTIFICATE_PINNED_AT]) > pin_clock[0]
    assert pinned_entry.data[CONF_CERTIFICATE_PINNED_AT] == pin_clock[-1].isoformat()


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
@pytest.mark.parametrize("host", [HOST, NEW_HOST], ids=["same host", "other host, same certificate"])
async def test_a_reconfigure_that_keeps_the_pin_keeps_its_date(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    certificate_handshake: AsyncMock,
    pin_clock: list[datetime],
    host: str,
) -> None:
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)

    result = await _reconfigure(hass, pinned_entry, host)

    assert result["reason"] == "reconfigure_successful"
    assert pinned_entry.data[CONF_CERTIFICATE_PINNED_AT] == PINNED_AT_BEFORE
    assert not pin_clock  # nothing was pinned, so nothing was dated


def _form_default(result: dict[str, Any], field: str) -> Any:
    """The value a form field is prefilled with."""
    return next(key.default() for key in result["data_schema"].schema if key == field)


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("served", "api_attributes", "error"),
    [
        (OTHER, {"last_login_error": LOGIN_ERROR_CONNECTION}, "cannot_connect"),
        (
            OTHER,
            {
                "last_login_error": LOGIN_ERROR_CERTIFICATE,
                "certificate_mismatch": ComexioCertificateMismatchError("foreign", expected=OTHER, actual=THIRD),
            },
            "certificate_unstable",
        ),
        (ComexioConnectionError("no HTTPS"), {"last_login_error": LOGIN_ERROR_CONNECTION}, "cannot_connect"),
    ],
    ids=["replace, unreachable", "replace, yet another certificate at the login", "drop, unreachable"],
)
async def test_a_confirmed_change_whose_login_test_fails_changes_nothing(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    served: str | Exception,
    error: str,
) -> None:
    # The certificate just confirmed is not the pinned one, so a mismatch at the login is no repair's case;
    # a confirmed switch to HTTP whose login fails keeps the pin.
    pinned_entry.add_to_hass(hass)
    data_before = dict(pinned_entry.data)
    _serve(certificate_handshake, served)
    api_returns["login"] = False

    result = await _reconfigure(hass, pinned_entry, NEW_HOST)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}
    assert _form_default(result, CONF_HOST) == NEW_HOST  # what the user entered, not the entry's host
    assert mock_comexio_api[0].fingerprint == (None if isinstance(served, Exception) else OTHER)
    assert dict(pinned_entry.data) == data_before
    assert _issue(hass, pinned_entry) is None
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("served", "expected_pin", "notified"),
    [(PINNED, PINNED, True), (ComexioConnectionError("no HTTPS"), None, False)],
    ids=["Comexio serves HTTPS", "Comexio serves no HTTPS"],
)
async def test_an_entry_on_plain_http_takes_https_without_asking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    served: str | Exception,
    expected_pin: str | None,
    notified: bool,
) -> None:
    # Like at setup: encryption is only gained, nothing trusted is given up.
    mock_config_entry.add_to_hass(hass)
    _serve(certificate_handshake, served)

    result = await _reconfigure(hass, mock_config_entry, HOST)

    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data.get(CONF_CERTIFICATE_FINGERPRINT) == expected_pin
    assert _pinned_recently(mock_config_entry.data) is (expected_pin is not None)
    assert mock_comexio_api[0].fingerprint == expected_pin
    mock_comexio_api[0].login.assert_awaited_once()
    assert notify.called is notified


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize("host", ["http://192.168.1.20", "192.168.1.20/admin"])
async def test_an_invalid_host_is_named_as_such(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    host: str,
) -> None:
    # Not "no HTTPS": the pinned entry is not offered a switch to plain HTTP for a typo.
    pinned_entry.add_to_hass(hass)
    data_before = dict(pinned_entry.data)

    result = await _reconfigure(hass, pinned_entry, host)

    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "invalid_host"}
    assert _form_default(result, CONF_HOST) == host
    certificate_handshake.assert_not_awaited()
    assert not mock_comexio_api
    assert dict(pinned_entry.data) == data_before


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize("host", [HOST, NEW_HOST], ids=["same host", "new host, same certificate"])
async def test_the_pinned_certificate_keeps_its_pin(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    host: str,
) -> None:
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)

    result = await _reconfigure(hass, pinned_entry, host)

    assert result["reason"] == "reconfigure_successful"
    assert pinned_entry.data[CONF_HOST] == host
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert mock_comexio_api[0].fingerprint == PINNED
    mock_comexio_api[0].login.assert_awaited_once()
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("actual", "error", "repaired"),
    [(OTHER, "certificate_changed", True), (None, "certificate_unstable", False)],
    ids=["names the certificate", "names none"],
)
async def test_another_certificate_at_the_login_test_on_the_pinned_host(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    actual: str | None,
    error: str,
    repaired: bool,
) -> None:
    # The handshake still met the pin, the login then another certificate: the repair if it is known which.
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CERTIFICATE
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=actual)

    result = await _reconfigure(hass, pinned_entry, HOST)

    assert result["errors"] == {"base": error}
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    issue = _issue(hass, pinned_entry)
    assert (issue is not None) is repaired
    if repaired:
        assert issue.data["actual"] == OTHER


@pytest.mark.usefixtures("mock_setup_entry")
async def test_another_certificate_at_the_login_test_on_another_host_raises_no_repair(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
) -> None:
    # The new host met the pin at the handshake, another certificate at the login: the repair would check the
    # entry's old host, so the new one goes through reconfigure again instead.
    pinned_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CERTIFICATE
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)

    result = await _reconfigure(hass, pinned_entry, NEW_HOST)

    assert result["errors"] == {"base": "certificate_unstable"}
    assert pinned_entry.data[CONF_HOST] == HOST
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _issue(hass, pinned_entry) is None


@pytest.mark.usefixtures("mock_setup_entry")
async def test_a_changed_certificate_on_the_pinned_host_is_left_to_the_repair(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
) -> None:
    # Never accepted along with other settings: the form names the repair, which now exists. Decided by the
    # handshake alone — on a host name with several addresses the login test would only see a connection error.
    pinned_entry.add_to_hass(hass)
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = OTHER

    result = await _reconfigure(hass, pinned_entry, HOST)

    assert result["errors"] == {"base": "certificate_changed"}
    assert not mock_comexio_api  # no login (and no credentials) sent to that certificate
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER
    notify.assert_not_called()


async def _reauth(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    result = await entry.start_reauth_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin2", CONF_PASSWORD: "new-secret"}
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_tests_the_new_credentials_over_the_pinned_https(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], notify: MagicMock
) -> None:
    # New credentials never go out unencrypted to a Comexio that serves HTTPS.
    pinned_entry.add_to_hass(hass)

    result = await _reauth(hass, pinned_entry)

    assert result["reason"] == "reauth_successful"
    api = mock_comexio_api[0]
    assert (api.username, api.password, api.fingerprint) == ("admin2", "new-secret", PINNED)
    api.login.assert_awaited_once()
    assert (pinned_entry.data[CONF_USERNAME], pinned_entry.data[CONF_PASSWORD]) == ("admin2", "new-secret")
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert pinned_entry.data[CONF_CERTIFICATE_PINNED_AT] == PINNED_AT_BEFORE  # no new pin, no new date
    notify.assert_not_called()  # nothing was pinned, nobody is told about a new certificate


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_of_an_http_entry_pins_the_certificate_the_login_worked_with(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
) -> None:
    # Tested like the next setup logs in: over HTTPS, and the new credentials never go out unencrypted.
    mock_config_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)

    result = await _reauth(hass, mock_config_entry)

    assert result["reason"] == "reauth_successful"
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED]
    assert [api.login.await_count for api in mock_comexio_api] == [1] * len(mock_comexio_api)  # tested
    assert mock_config_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _pinned_recently(mock_config_entry.data)
    assert mock_config_entry.data[CONF_PASSWORD] == "new-secret"
    notify.assert_called_once()
    assert PINNED_SHOWN in notify.call_args.args[1]


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
@pytest.mark.parametrize("entry_fixture", ["pinned_entry", "mock_config_entry"], ids=["pinned", "not yet pinned"])
@pytest.mark.parametrize(
    "change",
    [
        lambda data: {**data, CONF_CERTIFICATE_FINGERPRINT: "c" * 64},
        lambda data: {**data, CONF_HOST: NEW_HOST},
    ],
    ids=["another pin", "another host"],
)
async def test_reauth_does_not_store_what_was_tested_against_an_entry_that_changed_meanwhile(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    caplog: pytest.LogCaptureFixture,
    entry_fixture: str,
    change: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    # The test ran against the host and pin read when it began: stored after another flow changed them, its pin and
    # date would undo that change, and nobody is told about a pin that was not stored.
    entry: MockConfigEntry = request.getfixturevalue(entry_fixture)
    entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)
    host = entry.data[CONF_HOST]

    async def _entry_changes_during_the_login_test(*_args: Any) -> dict:
        hass.config_entries.async_update_entry(entry, data=change(dict(entry.data)))
        return {}

    with patch.object(
        config_flow_module.ComexioConfigFlow, "_connection_errors", side_effect=_entry_changes_during_the_login_test
    ):
        result = await _reauth(hass, entry)

    # The form stays open: an aborted reauth would not come back by itself.
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "reauth_entry_changed"}
    assert entry.data == change(dict(entry.data)) | {CONF_PASSWORD: entry.data[CONF_PASSWORD]}  # the change stays
    assert entry.data[CONF_PASSWORD] != "new-secret"
    assert f"Reauth of '{host}' not saved" in caplog.text
    notify.assert_not_called()

    # Entered again, it is tested against the entry as it is now and stored.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin2", CONF_PASSWORD: "new-secret"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-secret"
    assert entry.data[CONF_HOST] == change(dict(entry.data))[CONF_HOST]  # the other host is kept


@pytest.mark.usefixtures("mock_setup_entry", "mock_comexio_api")
async def test_reauth_dates_the_pin_when_it_is_stored_not_when_the_certificate_was_read(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    certificate_handshake: AsyncMock,
    pin_clock: list[datetime],
) -> None:
    # The login test sits between reading the certificate and storing it: the pin takes effect when it is stored.
    mock_config_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)

    result = await _reauth(hass, mock_config_entry)

    assert result["reason"] == "reauth_successful"
    assert len(pin_clock) == 2  # one date when the certificate was read, one when it is stored
    assert datetime.fromisoformat(mock_config_entry.data[CONF_CERTIFICATE_PINNED_AT]) > pin_clock[0]
    assert mock_config_entry.data[CONF_CERTIFICATE_PINNED_AT] == pin_clock[-1].isoformat()


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("login_error", "replaced", "error", "fingerprints"),
    [
        # The setup asks for reauth for exactly this refusal: a test passing over HTTP would loop.
        (LOGIN_ERROR_REJECTED, None, "invalid_auth", [PINNED]),
        (LOGIN_ERROR_CERTIFICATE, None, "certificate_unstable", [PINNED]),
        # aiohttp reports a foreign certificate on a host name with several addresses as a connection error.
        (LOGIN_ERROR_CONNECTION, OTHER, "certificate_unstable", [PINNED]),
        # As the setup does: HTTPS that answers the handshake but not the login falls back to HTTP.
        (LOGIN_ERROR_CONNECTION, None, "cannot_connect", [PINNED, None]),
    ],
    ids=["refused over HTTPS", "another certificate at the login", "reported as a connection error", "unreachable"],
)
async def test_reauth_of_an_http_entry_judges_like_the_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    login_error: str,
    replaced: str | None,
    error: str,
    fingerprints: list[str | None],
) -> None:
    mock_config_entry.add_to_hass(hass)
    data_before = dict(mock_config_entry.data)
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = False
    api_returns["fetch_replaced_fingerprint"] = replaced
    api_attributes["last_login_error"] = login_error

    result = await _reauth(hass, mock_config_entry)

    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error}
    assert [api.fingerprint for api in mock_comexio_api] == fingerprints
    assert [api.login.await_count for api in mock_comexio_api] == [1] * len(mock_comexio_api)  # tested
    assert dict(mock_config_entry.data) == data_before
    assert _issue(hass, mock_config_entry) is None  # nothing pinned: no repair to point to
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_of_an_http_entry_whose_https_login_cannot_connect_passes_over_http(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
) -> None:
    mock_config_entry.add_to_hass(hass)
    _serve(certificate_handshake, PINNED)
    factory = config_flow_module.ComexioAPI.side_effect

    def https_login_unreachable(*args: Any, **kwargs: Any) -> ComexioAPI:
        api = factory(*args, **kwargs)
        if kwargs.get("fingerprint") is not None:
            api.login.return_value = False
            api.last_login_error = LOGIN_ERROR_CONNECTION
        return api

    with patch.object(config_flow_module.ComexioAPI, "side_effect", https_login_unreachable):
        result = await _reauth(hass, mock_config_entry)

    assert result["reason"] == "reauth_successful"
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED, None]
    assert [api.login.await_count for api in mock_comexio_api] == [1] * len(mock_comexio_api)  # tested
    assert mock_config_entry.data[CONF_PASSWORD] == "new-secret"
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_of_an_entry_without_https_stays_on_http(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    notify: MagicMock,
) -> None:
    mock_config_entry.add_to_hass(hass)

    result = await _reauth(hass, mock_config_entry)

    assert result["reason"] == "reauth_successful"
    assert [api.fingerprint for api in mock_comexio_api] == [None]
    assert [api.login.await_count for api in mock_comexio_api] == [1] * len(mock_comexio_api)  # tested
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    notify.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_meeting_another_certificate_is_left_to_the_repair(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
) -> None:
    # aiohttp reports a foreign certificate on a host name with several addresses as a connection error.
    pinned_entry.add_to_hass(hass)
    data_before = dict(pinned_entry.data)
    api_returns["login"] = False
    api_returns["fetch_replaced_fingerprint"] = OTHER
    api_attributes["last_login_error"] = LOGIN_ERROR_CONNECTION

    result = await _reauth(hass, pinned_entry)

    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "certificate_changed"}
    assert dict(pinned_entry.data) == data_before
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER


# Setup


async def test_setup_switches_an_http_entry_to_https(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
) -> None:
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = PINNED

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _pinned_recently(mock_config_entry.data)
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED]
    notify.assert_called_once()


async def test_setup_stays_on_http_when_the_https_login_cannot_connect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
) -> None:
    # Pinned only after a login over HTTPS worked with the certificate. A Comexio whose HTTPS answers the
    # handshake but not the login keeps working over HTTP, as before; the HTTP login's failure decides.
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = False
    api_returns["fetch_replaced_fingerprint"] = None  # the fresh handshake still shows the certificate read
    api_attributes["last_login_error"] = LOGIN_ERROR_CONNECTION

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    https_api, http_api = mock_comexio_api[:2]
    assert https_api.fingerprint == PINNED
    https_api.fetch_replaced_fingerprint.assert_awaited_once()
    https_api.close.assert_called()
    assert http_api.fingerprint is None
    notify.assert_not_called()


async def test_setup_does_not_resend_credentials_rejected_over_https(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
) -> None:
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_REJECTED

    hass.data.setdefault(SETUP_UNREACHABLE_ENTRIES, set()).add(mock_config_entry.entry_id)
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.entry_id not in hass.data[SETUP_UNREACHABLE_ENTRIES]  # Comexio answered
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED]  # no second, unencrypted login
    mock_comexio_api[0].close.assert_called()
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    notify.assert_not_called()


@pytest.mark.parametrize(
    ("login_error", "replaced"),
    [(LOGIN_ERROR_CERTIFICATE, None), (LOGIN_ERROR_CONNECTION, OTHER)],
    ids=["named by the login", "reported as a connection error"],
)
async def test_setup_meeting_a_changing_certificate_during_the_switch_is_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    login_error: str,
    replaced: str | None,
) -> None:
    # The handshake read one certificate, the login met another: no fallback to plain HTTP with the credentials.
    # aiohttp reports a foreign certificate on a host name with several addresses as a connection error.
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = False
    api_returns["fetch_replaced_fingerprint"] = replaced
    api_attributes["last_login_error"] = login_error

    hass.data.setdefault(SETUP_UNREACHABLE_ENTRIES, set()).add(mock_config_entry.entry_id)
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.entry_id not in hass.data[SETUP_UNREACHABLE_ENTRIES]  # Comexio answered
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED]
    mock_comexio_api[0].close.assert_called()
    notify.assert_not_called()


@pytest.mark.parametrize("moment", ["handshake", "login", "rejected login"])
async def test_setup_does_not_pin_what_it_read_for_an_entry_that_changed_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    pin_clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    # A reconfigure that lands while the certificate is read or the login tested: the pin of the old host must not
    # be merged into the new data, and a login of the old settings that fails (rejected) is no reason for a reauth.
    # The retry reads the certificate afresh and pins it for the new host.
    changed: list[bool] = []

    def _entry_changes() -> None:
        changed.append(True)
        hass.config_entries.async_update_entry(mock_config_entry, data={**mock_config_entry.data, CONF_HOST: NEW_HOST})

    if moment == "handshake":

        async def _handshake(*_args: Any) -> str:
            _entry_changes()
            return PINNED

        certificate_handshake.side_effect = _handshake
    else:
        _serve(certificate_handshake, PINNED)
        api_attributes["last_login_error"] = LOGIN_ERROR_REJECTED

        async def _login(*_args: Any) -> bool:
            if changed:
                return True
            _entry_changes()
            return moment == "login"

        real_new_api = certificate_module._new_api

        def _new_api_whose_login_changes_the_entry(*args: Any) -> ComexioAPI:
            api = real_new_api(*args)
            api.login = AsyncMock(name="login", side_effect=_login)
            return api

        monkeypatch.setattr(certificate_module, "_new_api", _new_api_whose_login_changes_the_entry)

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    assert CONF_CERTIFICATE_PINNED_AT not in mock_config_entry.data
    assert not pin_clock  # nothing was dated
    assert len(mock_comexio_api) == 1
    mock_comexio_api[0].close.assert_called_once()
    assert all(flow["context"]["source"] != "reauth" for flow in hass.config_entries.flow.async_progress())
    notify.assert_not_called()

    _serve(certificate_handshake, PINNED)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST
    assert mock_config_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert len(pin_clock) == 1
    notify.assert_called_once()
    assert NEW_HOST in notify.call_args.args[1]


async def test_setup_closes_the_https_session_when_the_login_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    certificate_handshake: AsyncMock,
) -> None:
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = RuntimeError("boom")

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED]
    mock_comexio_api[0].close.assert_called_once()


async def test_setup_sends_no_credentials_over_http_to_an_entry_pinned_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    notify: MagicMock,
) -> None:
    # The handshake finds no HTTPS for the host it read, but a reconfigure pinned the entry to another host in
    # the meantime: an API without a pin would log in to that host unencrypted.
    async def _entry_is_pinned_during_the_handshake(*_args: Any) -> str:
        hass.config_entries.async_update_entry(
            mock_config_entry, data={**mock_config_entry.data, CONF_HOST: NEW_HOST, CONF_CERTIFICATE_FINGERPRINT: OTHER}
        )
        raise ComexioConnectionError("no HTTPS")

    certificate_handshake.side_effect = _entry_is_pinned_during_the_handshake

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not mock_comexio_api  # no API, so no login of any kind
    notify.assert_not_called()


async def test_setup_does_not_fall_back_to_http_for_an_entry_that_changed_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The HTTPS login failed without a clear cause; the check for a replaced certificate awaits, and the entry is
    # pinned to another host during it: the fallback must not log in to that host over plain HTTP.
    _serve(certificate_handshake, PINNED)
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CONNECTION

    async def _entry_is_pinned_during_the_check() -> None:
        hass.config_entries.async_update_entry(
            mock_config_entry, data={**mock_config_entry.data, CONF_HOST: NEW_HOST, CONF_CERTIFICATE_FINGERPRINT: OTHER}
        )

    monkeypatch.setattr(
        certificate_module, "async_replaced_fingerprint", lambda _api: _entry_is_pinned_during_the_check()
    )

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED]  # no second, unpinned API
    mock_comexio_api[0].close.assert_called_once()
    notify.assert_not_called()


@pytest.mark.parametrize(
    ("login_error", "state"),
    [(LOGIN_ERROR_CONNECTION, ConfigEntryState.SETUP_RETRY), ("rejected", ConfigEntryState.SETUP_ERROR)],
)
async def test_a_pinned_entry_never_falls_back_to_http(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    notify: MagicMock,
    login_error: str,
    state: ConfigEntryState,
) -> None:
    api_returns["login"] = False
    api_attributes["last_login_error"] = login_error

    await _setup(hass, pinned_entry)

    assert pinned_entry.state is state
    assert [api.fingerprint for api in mock_comexio_api] == [PINNED]
    certificate_handshake.assert_not_awaited()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    notify.assert_not_called()


@pytest.mark.parametrize(
    "api_attributes",
    [
        {
            "last_login_error": LOGIN_ERROR_CERTIFICATE,
            "certificate_mismatch": ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER),
        }
    ],
)
async def test_setup_meeting_another_certificate_raises_the_repair(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], api_returns: dict
) -> None:
    api_returns["login"] = False

    await _setup(hass, pinned_entry)

    assert pinned_entry.state is ConfigEntryState.SETUP_RETRY
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED  # never replaced on its own
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.is_fixable is True
    assert issue.data == {"entry_id": pinned_entry.entry_id, "actual": OTHER}
    assert issue.translation_placeholders["actual"] == ":".join(["BB"] * 32)


async def test_a_connection_error_with_a_replaced_certificate_raises_the_repair(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
) -> None:
    # aiohttp reports a foreign certificate on a host name with several addresses as a connection error.
    api_returns["login"] = False
    api_returns["fetch_replaced_fingerprint"] = OTHER
    api_attributes["last_login_error"] = LOGIN_ERROR_CONNECTION

    await _setup(hass, pinned_entry)

    assert pinned_entry.state is ConfigEntryState.SETUP_RETRY
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER


@pytest.mark.parametrize(("entry_fixture", "hinted"), [("pinned_entry", True), ("mock_config_entry", False)])
async def test_a_connection_failure_names_the_way_back_to_http_only_for_a_pinned_entry(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    entry_fixture: str,
    hinted: bool,
) -> None:
    # Shown under "Retrying setup" too: a Comexio whose HTTPS was switched off retries forever otherwise.
    entry: MockConfigEntry = request.getfixturevalue(entry_fixture)
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CONNECTION

    await _setup(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ("reconfigure the entry to go back to HTTP" in str(entry.reason)) is hinted


ORPHANED_MARKER = f"switch.{SERVER_ID}_m999"


@pytest.fixture
def comexio_checks() -> Generator[SimpleNamespace]:
    """The checks beside the poll and the extension rename migration, counted but run as usual."""
    renames = ComexioCoordinator.async_detect_and_migrate_extension_renames
    with (
        patch.object(comexio_module, "_start_comexio_checks", wraps=comexio_module._start_comexio_checks) as checks,
        patch.object(
            ComexioCoordinator, "async_detect_and_migrate_extension_renames", autospec=True, side_effect=renames
        ) as rename_migration,
    ):
        yield SimpleNamespace(checks=checks, rename_migration=rename_migration)


async def _restart_meeting_another_certificate(
    hass: HomeAssistant, entry: MockConfigEntry, api_returns: dict, api_attributes: dict
) -> set[str]:
    """A full setup (whose poll saves the config), then a setup that meets OTHER. Returns the entity_ids before.

    In between, an entity of a marker Comexio no longer has is left in the registry for the cleanup.
    """
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    entity_registry = er.async_get(hass)
    entity_ids = {e.entity_id for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)}
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    orphan = entity_registry.async_get_or_create(
        "switch", DOMAIN, f"comexio_{SERVER_ID}_m999", config_entry=entry, suggested_object_id=f"{SERVER_ID}_m999"
    )
    assert orphan.entity_id == ORPHANED_MARKER
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CERTIFICATE
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entity_ids


# set_value and the coroutines it awaits one after the other (send, repeat, report the failure and look at the API
# settings); _diagnose_failed_write ends at once for the certificate mismatch these tests send.
_REAL_WRITE_PATH = (
    "set_value",
    "_write_and_repeat",
    "_send_until_done",
    "_write_once",
    "_report_failed_write",
    "_diagnose_failed_write",
)


def _write_for_real(api: ComexioAPI) -> None:
    """set_value and its send to the client run as in production, for a marker or KNX write.

    The client underneath stays the test's; the coroutines an IO write or a connection error would reach
    (_set_io_value, _replaced_certificate_behind) stay the fixture's mocks.
    """
    # Every coroutine of the write path: the fixture stubs each of them, and a stubbed one would swallow the refusal.
    for name in _REAL_WRITE_PATH:
        setattr(api, name, partial(getattr(ComexioAPI, name), api))


def _comexio_answers_again(api_returns: dict, api_attributes: dict, api: ComexioAPI) -> None:
    api_returns["login"] = True
    api_attributes.clear()
    api.certificate_mismatch = None
    api.last_login_error = None


async def test_a_restart_meeting_another_certificate_sets_up_read_only_from_the_saved_config(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    comexio_checks: SimpleNamespace,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    # #250: a restart (an update of another integration) while another certificate answers keeps the entities and
    # the webhook; before, the entry waited in SETUP_RETRY and the pushes went nowhere.
    entity_ids = await _restart_meeting_another_certificate(hass, pinned_entry, api_returns, api_attributes)

    assert pinned_entry.state is ConfigEntryState.LOADED
    assert _issue(hass, pinned_entry) is not None
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    entries = er.async_entries_for_config_entry(er.async_get(hass), pinned_entry.entry_id)
    assert {e.entity_id for e in entries} == {*entity_ids, ORPHANED_MARKER}  # the cleanup waits for a full setup
    assert hass.states.get(MARKER_SWITCH).state == STATE_UNKNOWN  # no saved value: unknown until a push
    api = mock_comexio_api[-1]
    api.get_raw_config.assert_not_awaited()  # nothing goes to the server with the other certificate
    api.get_live_states.assert_not_awaited()
    # Only the full setup before started the checks and looked for renamed extensions.
    comexio_checks.checks.assert_called_once()
    comexio_checks.rename_migration.assert_called_once()

    client = await hass_client_no_auth()
    response = await client.post(f"/api/webhook/comexio_{SERVER_ID}", json={"type": "marker", "id": "1", "value": 1})
    await hass.async_block_till_done()
    assert response.status == 200
    assert hass.states.get(MARKER_SWITCH).state == "on"

    # The real write, on a client whose request meets the other certificate: refused, the state stays.
    _write_for_real(api)
    api.client.set_marker_value = AsyncMock(
        side_effect=ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
    )
    with pytest.raises(HomeAssistantError, match=re.escape(CERTIFICATE_CHANGED_MSG)):
        await hass.services.async_call("switch", "turn_off", {"entity_id": MARKER_SWITCH}, blocking=True)
    assert hass.states.get(MARKER_SWITCH).state == "on"
    # The refused write shows in the counter sensor the setup registered.
    errors = hass.states.get(API_WRITE_ERRORS)
    assert errors.state == "1"
    (failure,) = errors.attributes[ATTR_LAST_FAILURES]
    assert (failure["target"], failure["error"]) == ("marker 1", "ComexioCertificateMismatchError")


async def test_the_pinned_certificate_back_sets_a_read_only_entry_up_in_full(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    comexio_checks: SimpleNamespace,
) -> None:
    await _restart_meeting_another_certificate(hass, pinned_entry, api_returns, api_attributes)
    read_only = hass.data[DOMAIN][pinned_entry.entry_id]
    assert read_only.started_from_saved_config is True
    _comexio_answers_again(api_returns, api_attributes, read_only.api)

    await read_only.async_refresh()
    await hass.async_block_till_done()

    assert pinned_entry.state is ConfigEntryState.LOADED
    assert _issue(hass, pinned_entry) is None
    full = hass.data[DOMAIN][pinned_entry.entry_id]
    assert full is not read_only
    assert full.started_from_saved_config is False
    assert comexio_checks.checks.call_count == 2
    assert comexio_checks.rename_migration.call_count == 2
    assert er.async_get(hass).async_get(ORPHANED_MARKER) is None  # the full setup caught the cleanup up


async def test_accepting_the_certificate_sets_a_read_only_entry_up_in_full(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
) -> None:
    await _restart_meeting_another_certificate(hass, pinned_entry, api_returns, api_attributes)
    read_only = hass.data[DOMAIN][pinned_entry.entry_id]
    flow = await _repair_form(hass, pinned_entry)
    _comexio_answers_again(api_returns, api_attributes, read_only.api)
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = OTHER

    result = await flow.async_step_certificate_changed({})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    assert _pinned_recently(pinned_entry.data)  # the accepted certificate's own date, not the old pin's
    assert pinned_entry.state is ConfigEntryState.LOADED
    full = hass.data[DOMAIN][pinned_entry.entry_id]
    assert full is not read_only
    assert full.started_from_saved_config is False
    assert mock_comexio_api[-1].fingerprint == OTHER


async def test_a_restart_whose_first_poll_meets_another_certificate_sets_up_read_only(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_attributes: dict,
    comexio_checks: SimpleNamespace,
) -> None:
    # #250: the login gets through with the pinned certificate, a request of the first poll meets another one;
    # before, the entry waited in SETUP_RETRY for the repair like a restart whose login met it.
    await _setup_then_unload_with_an_orphan(hass, pinned_entry)
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)

    await hass.config_entries.async_setup(pinned_entry.entry_id)
    await hass.async_block_till_done()

    assert pinned_entry.state is ConfigEntryState.LOADED
    assert _issue(hass, pinned_entry) is not None
    coordinator = hass.data[DOMAIN][pinned_entry.entry_id]
    assert coordinator.started_from_saved_config is True
    # The failed first refresh left the coordinator unsuccessful: the saved config stands in for it.
    assert coordinator.last_update_success is True
    assert coordinator.last_poll_met_another_certificate is False
    assert hass.states.get(MARKER_SWITCH).state == STATE_UNKNOWN  # available, without a value until a push
    assert er.async_get(hass).async_get(ORPHANED_MARKER) is not None  # the cleanup waits for a full setup
    comexio_checks.checks.assert_called_once()  # only the full setup before
    comexio_checks.rename_migration.assert_called_once()


@pytest.mark.logged_exception  # the coordinator logs the failed first refresh with its traceback
async def test_a_first_poll_outage_does_not_set_up_from_the_saved_config(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
) -> None:
    # Only the certificate starts an entry read only: a plain outage keeps the setup retrying as before.
    await _setup_then_unload_with_an_orphan(hass, pinned_entry)
    api_returns["get_raw_config"] = ComexioConnectionError("down")
    api_returns["fetch_replaced_fingerprint"] = None
    mark_full_setup(hass, pinned_entry.entry_id)  # a reload by the user would poll in the background

    await hass.config_entries.async_setup(pinned_entry.entry_id)
    await hass.async_block_till_done()

    assert pinned_entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, pinned_entry) is None
    assert pinned_entry.entry_id not in hass.data[DOMAIN]


async def _setup_then_unload_with_an_orphan(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """A full setup (whose poll saves the config), unloaded, with an entity the next full setup's cleanup removes."""
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    orphan = er.async_get(hass).async_get_or_create(
        "switch", DOMAIN, f"comexio_{SERVER_ID}_m999", config_entry=entry, suggested_object_id=f"{SERVER_ID}_m999"
    )
    assert orphan.entity_id == ORPHANED_MARKER


async def test_a_first_poll_meeting_another_certificate_without_a_saved_config_waits_for_the_repair(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], api_attributes: dict
) -> None:
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)

    await _setup(hass, pinned_entry)

    assert pinned_entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, pinned_entry) is not None


def _including_offline_extensions(entry: MockConfigEntry) -> MockConfigEntry:
    """The entry with the entities of offline extensions on: only those can be seen going available again."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=entry.title,
        minor_version=entry.minor_version,
        data=entry.data,
        options={CONF_INCLUDE_OFFLINE_EXTENSIONS: True},
    )


async def _read_only_with_everything_saved_as_offline(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    hass_storage: dict[str, Any],
) -> ComexioCoordinator:
    """The entry set up from a saved config that has every extension offline, while another certificate answers."""
    await _setup(hass, entry)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    saved = hass_storage[f"{DOMAIN}_saved_config_{entry.entry_id}"]["data"]
    for io in [*saved["io"], *saved[QUICKBUS_IO_DATA_KEY]]:
        io["offline"] = True
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CERTIFICATE
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.started_from_saved_config is True
    return coordinator


@pytest.mark.parametrize(
    ("config_fixture", "io_types", "payload", "entity_id", "expected", "sibling", "other_ext", "other_entity"),
    [
        (
            "config_basic.json",
            {},
            {"type": "io", "ext": "BASE", "io": "AI1", "value": 22.75},
            IO_SENSOR,
            "22.75",
            f"binary_sensor.{SERVER_ID}_base_i1",
            "UD 1",
            f"sensor.{SERVER_ID}_ud_1_qi1",
        ),
        (
            "config_quickbus.json",
            {
                "io_types": {
                    "126": {"binary": True, "min": 0, "max": 1, "unit": "0/1"},
                    "134": {"binary": True, "min": 0, "max": 1, "unit": "0/1"},
                }
            },
            {"type": "quickbus", "id": "201", "value": 1},
            f"binary_sensor.{SERVER_ID}_qb201",
            "on",
            f"binary_sensor.{SERVER_ID}_qb202",
            "Multibridge A6",
            f"binary_sensor.{SERVER_ID}_qb301",
        ),
    ],
    ids=["io", "quickbus"],
)
async def test_a_push_shows_an_extension_saved_as_offline_is_back(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
    hass_client_no_auth: ClientSessionGenerator,
    config_fixture: str,
    io_types: dict[str, Any],
    payload: dict[str, Any],
    entity_id: str,
    expected: str,
    sibling: str,
    other_ext: str,
    other_entity: str,
) -> None:
    # #250: no poll corrects the saved flag before the full setup, so the entities of an extension that came back
    # would stay unavailable while it pushes.
    entry = _including_offline_extensions(pinned_entry)
    api_returns["get_raw_config"] = load_json_fixture(config_fixture)
    api_attributes |= io_types
    coordinator = await _read_only_with_everything_saved_as_offline(
        hass, entry, api_returns, api_attributes, hass_storage
    )
    assert coordinator.offline_extensions == {"BASE", other_ext}
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get(sibling).state == STATE_UNAVAILABLE

    client = await hass_client_no_auth()
    response = await client.post(f"/api/webhook/comexio_{SERVER_ID}", json=payload)
    await hass.async_block_till_done()

    assert response.status == 200
    assert hass.states.get(entity_id).state == expected
    assert hass.states.get(sibling).state == STATE_UNKNOWN  # the whole extension is back, without a value yet
    assert coordinator.offline_extensions == {other_ext}
    assert hass.states.get(other_entity).state == STATE_UNAVAILABLE


async def test_a_push_without_a_reading_leaves_an_extension_saved_as_offline_offline(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    # Only a finite number counts as a reading (#175), so only that shows the extension is back.
    entry = _including_offline_extensions(pinned_entry)
    coordinator = await _read_only_with_everything_saved_as_offline(
        hass, entry, api_returns, api_attributes, hass_storage
    )
    offline_before = set(coordinator.offline_extensions)

    client = await hass_client_no_auth()
    response = await client.post(
        f"/api/webhook/comexio_{SERVER_ID}", json={"type": "io", "ext": "BASE", "io": "AI1", "value": "nan"}
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert coordinator.offline_extensions == offline_before
    assert hass.states.get(IO_SENSOR).state == STATE_UNAVAILABLE


async def test_a_push_leaves_the_offline_extensions_to_the_poll_of_a_full_setup(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    mock_comexio_api: list[ComexioAPI],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    # Only a read-only setup has no poll to tell: here the next one decides, as before #250.
    entry = _including_offline_extensions(pinned_entry)
    for module in api_returns["get_raw_config"]["FubModules"]["1"].values():
        module["extension"]["Identifier"] = ""  # no serial number: the extension is offline
    await _setup(hass, entry)
    assert hass.states.get(IO_SENSOR).state == STATE_UNAVAILABLE

    client = await hass_client_no_auth()
    response = await client.post(
        f"/api/webhook/comexio_{SERVER_ID}", json={"type": "io", "ext": "BASE", "io": "AI1", "value": 22.75}
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert hass.states.get(IO_SENSOR).state == STATE_UNAVAILABLE


async def test_removing_the_entry_removes_its_saved_config(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    hass_storage: dict[str, Any],
) -> None:
    # A new entry for this Comexio must not set up from what the removed one saved (#250).
    await _setup(hass, pinned_entry)
    key = f"{DOMAIN}_saved_config_{pinned_entry.entry_id}"
    assert key in hass_storage

    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done()

    assert key not in hass_storage


async def test_the_saved_config_is_kept_under_the_entry_id(hass: HomeAssistant) -> None:
    # Saving, loading and removing all go through this store, so its key decides where the file lands: the entry
    # id is unique and free of path separators, whatever server ID the entry carries.
    assert saved_config_store(hass, "01JABCDEF").key == f"{DOMAIN}_saved_config_01JABCDEF"


@pytest.mark.parametrize(
    "server_id", [None, "", "../../configuration", "my-server"], ids=["missing", "empty", "path", "plain"]
)
async def test_an_entry_added_again_does_not_share_the_removed_ones_saved_config(
    hass: HomeAssistant, hass_storage: dict[str, Any], server_id: str | None
) -> None:
    # Two entries with one server ID (or IDs with one slug) never share the file; removing one drops only its own,
    # also when the entry carries no server ID at all.
    data = {} if server_id is None else {CONF_SERVER_ID: server_id}
    removed = MockConfigEntry(domain=DOMAIN, data=data)
    kept = MockConfigEntry(domain=DOMAIN, data=data)
    removed.add_to_hass(hass)
    kept.add_to_hass(hass)
    removed_key = saved_config_store(hass, removed.entry_id).key
    kept_key = saved_config_store(hass, kept.entry_id).key
    for key in (removed_key, kept_key):
        hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {}}

    await hass.config_entries.async_remove(removed.entry_id)
    await hass.async_block_till_done()

    assert removed_key != kept_key
    assert removed_key not in hass_storage
    assert kept_key in hass_storage


async def test_a_setup_with_the_pinned_certificate_drops_the_repair(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> None:
    pinned_entry.add_to_hass(hass)
    ir.async_create_issue(
        hass,
        DOMAIN,
        certificate_issue_id(pinned_entry.entry_id),
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="certificate_changed",
        data={"entry_id": pinned_entry.entry_id, "actual": OTHER},
    )

    await hass.config_entries.async_setup(pinned_entry.entry_id)
    await hass.async_block_till_done()

    assert pinned_entry.state is ConfigEntryState.LOADED
    assert _issue(hass, pinned_entry) is None


# Connection sensor

CONNECTION_SENSOR = f"sensor.{SERVER_ID}_connection"


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_connection_sensor_follows_the_certificate_repair(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # Watchable by an automation: the state turns to certificate_changed while the repair is open.
    await _setup(hass, pinned_entry)

    state = hass.states.get(CONNECTION_SENSOR)
    assert state.state == "https"
    assert state.attributes["pinned_fingerprint"] == ":".join(["AA"] * 32)
    assert state.attributes["pinned_at"] == PINNED_AT_BEFORE
    assert "presented_fingerprint" not in state.attributes  # only while the repair is open

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    state = hass.states.get(CONNECTION_SENSOR)
    assert state.state == "certificate_changed"
    assert state.attributes["presented_fingerprint"] == ":".join(["BB"] * 32)

    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(CONNECTION_SENSOR).state == "https"


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_connection_sensor_shows_the_rules_check_of_a_changed_certificate(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, authority_read: AsyncMock
) -> None:
    # While the rule of #294 waits, Home Assistant sends nothing to Comexio either: the sensor must not say https.
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=pinned_entry.title,
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
        data={
            **pinned_entry.data,
            CONF_CERTIFICATE_AUTHORITY: {
                "fingerprint": PINNED,
                "issuer": "CN=Comexio LAN CA",
                "authority_key_id": "0a",
            },
        },
    )
    await _setup(hass, entry)
    assert hass.states.get(CONNECTION_SENSOR).state == "https"
    read_again = asyncio.Event()

    async def _read(_host: str) -> CertificateInfo:
        await read_again.wait()
        return CertificateInfo(PINNED, None, None, "CN=Comexio LAN CA", "0a")  # the pin is back: nothing to accept

    authority_read.side_effect = _read
    with patch("custom_components.comexio.certificate_auto_accept.CERTIFICATE_AUTO_ACCEPT_SETTLE_SEC", 0):
        async_certificate_changed(hass, entry, OTHER, "11.1.5")
        await hass.async_block_till_done()

        state = hass.states.get(CONNECTION_SENSOR)
        assert state.state == "certificate_changed"
        assert state.attributes["presented_fingerprint"] == ":".join(["BB"] * 32)
        assert _issue(hass, entry) is None  # no repair: the rule's wait alone

        read_again.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(CONNECTION_SENSOR)
    assert state.state == "https"  # the wait is over
    assert "presented_fingerprint" not in state.attributes


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_connection_sensor_of_a_pin_from_before_the_date_was_recorded(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    data = dict(pinned_entry.data)
    del data[CONF_CERTIFICATE_PINNED_AT]
    legacy_entry = MockConfigEntry(
        domain=DOMAIN, title=pinned_entry.title, minor_version=CONFIG_ENTRY_MINOR_VERSION, data=data
    )

    await _setup(hass, legacy_entry)

    state = hass.states.get(CONNECTION_SENSOR)
    assert state.state == "https"
    assert state.attributes["pinned_fingerprint"] == ":".join(["AA"] * 32)
    assert state.attributes["pinned_at"] is None  # unknown, until the certificate is pinned again
    assert CONF_CERTIFICATE_PINNED_AT not in legacy_entry.data  # the setup invents no date


# Urgent push

PHONE = "mobile_app_phone"
FAMILY = "family"  # a notify group: gets the push, but no companion-app clear
PUSH_TARGETS = {"function_plan_watchdog_notify": [f"notify.{PHONE}", f"notify.{FAMILY}"]}


def _certificate_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == "custom_components.comexio.certificate" and record.levelno >= logging.WARNING
    ]


def _with_push_targets(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=PUSH_TARGETS)


async def test_another_certificate_is_pushed_urgently_once(hass: HomeAssistant, pinned_entry: MockConfigEntry) -> None:
    _with_push_targets(hass, pinned_entry)
    phone = async_mock_service(hass, "notify", PHONE)
    family = async_mock_service(hass, "notify", FAMILY)

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()

    assert len(phone) == 1
    assert len(family) == 1
    push = phone[0].data
    assert push["title"] == "Comexio: certificate changed"
    assert f"New (SHA-256): {OTHER_SHOWN}" in push["message"]
    assert f"Pinned (SHA-256): {PINNED_SHOWN}" in push["message"]
    assert HOST in push["message"]
    assert push["data"]["tag"] == f"{DOMAIN}_certificate_{pinned_entry.entry_id}"
    assert push["data"]["url"] == "/config/repairs"
    assert push["data"]["clickAction"] == "/config/repairs"
    assert push["data"]["group"] == f"{DOMAIN}_{SERVER_ID}"
    assert push["data"]["priority"] == "high"
    assert push["data"]["channel"] == "alarm_stream"
    assert push["data"]["ttl"] == 0
    assert push["data"]["push"]["interruption-level"] == "critical"
    assert push["data"]["push"]["sound"]["critical"] == 1
    assert push["data"]["actions"] == [
        {
            "action": f"COMEXIO_ACCEPT_CERTIFICATE_{pinned_entry.entry_id}_{PINNED}_{OTHER}",
            "title": "Accept certificate",
            "authenticationRequired": True,
        }
    ]
    assert family[0].data == push

    # Every retry and poll reports the same certificate again: no second push.
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    assert len(phone) == 1

    # Yet another certificate is news again.
    async_report_certificate_changed(hass, pinned_entry, THIRD)
    await hass.async_block_till_done()
    assert len(phone) == 2
    assert ":".join(["CC"] * 32) in phone[1].data["message"]


async def test_no_push_without_targets_or_for_the_pinned_certificate(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    pinned_entry.add_to_hass(hass)
    phone = async_mock_service(hass, "notify", PHONE)

    async_report_certificate_changed(hass, pinned_entry, OTHER)  # no notify targets configured
    await hass.async_block_till_done()
    assert not phone
    assert _issue(hass, pinned_entry) is not None

    hass.config_entries.async_update_entry(pinned_entry, options=PUSH_TARGETS)
    async_report_certificate_changed(hass, pinned_entry, PINNED)  # late report of the pin itself
    await hass.async_block_till_done()
    assert not phone


async def test_a_failing_notify_service_does_not_stop_the_others(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    _with_push_targets(hass, pinned_entry)

    async def _broken(_call: ServiceCall) -> None:
        raise HomeAssistantError("push gateway down")

    hass.services.async_register("notify", PHONE, _broken)
    family = async_mock_service(hass, "notify", FAMILY)

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()

    assert len(family) == 1
    assert f"Comexio certificate push to notify.{PHONE} failed: push gateway down" in caplog.text

    # The next report retries the service the push has not reached, and only that one.
    phone = async_mock_service(hass, "notify", PHONE)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    assert len(phone) == 1
    assert len(family) == 1


async def test_a_notify_service_not_there_yet_gets_the_push_at_the_next_report(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    # Right after a restart the setup can report before the mobile app has registered its notify service.
    caplog.set_level(logging.INFO, logger="custom_components.comexio.certificate")
    _with_push_targets(hass, pinned_entry)
    family = async_mock_service(hass, "notify", FAMILY)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    assert f"Comexio certificate push to notify.{PHONE} failed" in caplog.text
    assert f"sent to ['notify.{FAMILY}']" in caplog.text  # the only trace of a push that went out

    phone = async_mock_service(hass, "notify", PHONE)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()

    assert f"sent to ['notify.{PHONE}']" in caplog.text
    assert len(phone) == 1
    assert phone[0].data["title"] == "Comexio: certificate changed"
    assert len(family) == 1


async def test_a_hanging_notify_service_times_out_without_holding_up_the_others(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    _with_push_targets(hass, pinned_entry)

    async def _hanging(_call: ServiceCall) -> None:
        await asyncio.sleep(10)

    hass.services.async_register("notify", PHONE, _hanging)
    family = async_mock_service(hass, "notify", FAMILY)

    with patch("custom_components.comexio.certificate.FUNCTION_PLAN_WATCHDOG_PUSH_TIMEOUT_SEC", 0.01):
        async_report_certificate_changed(hass, pinned_entry, OTHER)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert len(family) == 1
    assert f"Comexio certificate push to notify.{PHONE} timed out" in caplog.text


@pytest.mark.parametrize(
    ("language", "title", "button"),
    [
        ("de", "Comexio: Zertifikat geändert", "Zertifikat übernehmen"),
        ("fr", "Comexio: certificate changed", "Accept certificate"),
    ],
)
async def test_the_push_speaks_the_language_of_home_assistant(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, language: str, title: str, button: str
) -> None:
    # German has its own texts, any other language gets the English ones.
    hass.config.language = language
    _with_push_targets(hass, pinned_entry)
    phone = async_mock_service(hass, "notify", PHONE)
    async_mock_service(hass, "notify", FAMILY)

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()

    assert phone[0].data["title"] == title
    assert phone[0].data["data"]["actions"][0]["title"] == button
    for part in (SERVER_ID, HOST, ":".join(["BB"] * 32)):
        assert part in phone[0].data["message"]


CLEAR = "clear_notification"


def _messages(calls: list[ServiceCall]) -> list[str]:
    return [CLEAR if call.data["message"] == CLEAR else "push" for call in calls]


def _gated(hass: HomeAssistant, service: str) -> tuple[list[ServiceCall], asyncio.Event]:
    """A notify service that holds every call until the event is set: a push still on its way."""
    calls: list[ServiceCall] = []
    gate = asyncio.Event()

    async def _held(call: ServiceCall) -> None:
        calls.append(call)
        await gate.wait()

    hass.services.async_register("notify", service, _held)
    return calls, gate


async def test_clearing_the_repair_removes_the_push_from_the_phones(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    _with_push_targets(hass, pinned_entry)
    phone = async_mock_service(hass, "notify", PHONE)
    family = async_mock_service(hass, "notify", FAMILY)

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done(wait_background_tasks=True)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == ["push", CLEAR]
    assert phone[1].data == {"message": CLEAR, "data": {"tag": f"{DOMAIN}_certificate_{pinned_entry.entry_id}"}}
    assert len(family) == 1  # the clear is a companion-app command
    assert _issue(hass, pinned_entry) is None

    # Every later successful poll clears again: nothing left to send.
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(phone) == 2


async def test_the_first_clear_after_a_restart_clears_the_phones_blindly(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # A push sent before the restart may still be on the phone; which phones got it is forgotten.
    _with_push_targets(hass, pinned_entry)
    phone = async_mock_service(hass, "notify", PHONE)
    family = async_mock_service(hass, "notify", FAMILY)

    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == [CLEAR]
    assert not family


async def test_a_failed_clear_is_retried_at_the_next_clear(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.comexio.certificate")
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)
    pushed = async_mock_service(hass, "notify", PHONE)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(pushed) == 1

    async def _broken(_call: ServiceCall) -> None:
        raise HomeAssistantError("push gateway down")

    hass.services.async_remove("notify", PHONE)
    hass.services.async_register("notify", PHONE, _broken)
    for _ in range(2):
        async_clear_certificate_changed(hass, pinned_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    levels = [record.levelno for record in caplog.records if f"push to notify.{PHONE} failed" in record.getMessage()]
    assert levels == [logging.WARNING, logging.DEBUG]  # one warning, not one per poll

    hass.services.async_remove("notify", PHONE)
    phone = async_mock_service(hass, "notify", PHONE)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _messages(phone) == [CLEAR]


async def test_a_clear_waits_for_a_companion_app_not_set_up_yet(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    # Right after a restart the mobile app may register its notify service after this integration's first clear.
    _with_push_targets(hass, pinned_entry)

    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "failed" not in caplog.text

    phone = async_mock_service(hass, "notify", PHONE)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _messages(phone) == [CLEAR]


async def test_a_report_first_after_a_restart_still_clears_the_earlier_push(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # The setup reports the changed certificate before any clear, and its push does not get through: the
    # push from before the restart is still on the phone once the pinned certificate is back.
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)
    async_report_certificate_changed(hass, pinned_entry, OTHER)  # notify.mobile_app_phone not there yet
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = async_mock_service(hass, "notify", PHONE)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == [CLEAR]


async def test_no_blind_clear_for_an_entry_without_a_pin(hass: HomeAssistant, pinned_entry: MockConfigEntry) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
        data={key: value for key, value in pinned_entry.data.items() if key != CONF_CERTIFICATE_FINGERPRINT},
    )
    _with_push_targets(hass, entry)
    phone = async_mock_service(hass, "notify", PHONE)

    async_clear_certificate_changed(hass, entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not phone
    assert entry.entry_id not in hass.data.get(CERTIFICATE_PUSHES, {})


async def test_a_phone_taken_off_the_notify_option_still_gets_the_clear(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # The alarm is still on it: taking it off the option must not leave it there.
    _with_push_targets(hass, pinned_entry)
    phone = async_mock_service(hass, "notify", PHONE)
    async_mock_service(hass, "notify", FAMILY)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done(wait_background_tasks=True)

    family_only = {"function_plan_watchdog_notify": [f"notify.{FAMILY}"]}
    hass.config_entries.async_update_entry(pinned_entry, options=family_only)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == ["push", CLEAR]


async def test_a_clear_reaches_the_registered_phone_and_waits_for_the_other(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.comexio.certificate")
    tablet_service = "mobile_app_tablet"
    two_phones = {"function_plan_watchdog_notify": [f"notify.{PHONE}", f"notify.{tablet_service}"]}
    pinned_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(pinned_entry, options=two_phones)
    phone = async_mock_service(hass, "notify", PHONE)

    for _ in range(2):  # restart: both taken as showing an earlier push; the tablet not registered yet
        async_clear_certificate_changed(hass, pinned_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    waiting = [record for record in caplog.records if "waits for notify.mobile_app_tablet" in record.getMessage()]
    assert len(waiting) == 1  # logged once, not at every poll

    tablet = async_mock_service(hass, "notify", tablet_service)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == [CLEAR]
    assert _messages(tablet) == [CLEAR]


async def test_no_clear_task_while_only_unregistered_phones_are_left(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # The clear at every successful poll must cost nothing while the companion app is not there.
    _with_push_targets(hass, pinned_entry)
    with patch.object(hass, "async_create_background_task", wraps=hass.async_create_background_task) as spawn:
        async_clear_certificate_changed(hass, pinned_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    spawn.assert_not_called()


async def test_a_phone_gone_again_after_it_registered_is_logged_again(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.comexio.certificate")
    _with_push_targets(hass, pinned_entry)

    async def _broken(_call: ServiceCall) -> None:
        raise HomeAssistantError("push gateway down")

    async_clear_certificate_changed(hass, pinned_entry.entry_id)  # not registered: logged
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.services.async_register("notify", PHONE, _broken)  # registered, the clear fails: stays shown
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.services.async_remove("notify", PHONE)  # gone again: logged again
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    waiting = [record for record in caplog.records if f"waits for notify.{PHONE}" in record.getMessage()]
    assert len(waiting) == 2


async def test_the_certificate_back_after_a_clear_is_pushed_again(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # Pinned certificate back, then the other one again before the clear ran: the phone must end on the alarm.
    _with_push_targets(hass, pinned_entry)
    phone, gate = _gated(hass, PHONE)
    async_mock_service(hass, "notify", FAMILY)

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == ["push", CLEAR, "push"]


async def test_a_clear_waits_for_the_push_on_its_way(hass: HomeAssistant, pinned_entry: MockConfigEntry) -> None:
    # The pinned certificate back while the push is still being sent: the clear must not overtake it.
    _with_push_targets(hass, pinned_entry)
    phone, gate = _gated(hass, PHONE)
    async_mock_service(hass, "notify", FAMILY)

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    assert _messages(phone) == ["push"]

    async_report_certificate_changed(hass, pinned_entry, OTHER)  # a poll while it is on its way: no second send
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done()
    assert _messages(phone) == ["push"]  # the clear waits

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _messages(phone) == ["push", CLEAR]


async def test_a_push_overtaken_while_waiting_is_not_sent(hass: HomeAssistant, pinned_entry: MockConfigEntry) -> None:
    # A push waiting behind another send must not sound an alarm for a certificate that is no news anymore.
    _with_push_targets(hass, pinned_entry)
    phone, gate = _gated(hass, PHONE)
    async_mock_service(hass, "notify", FAMILY)

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    async_report_certificate_changed(hass, pinned_entry, THIRD)  # waits for OTHER's send
    async_clear_certificate_changed(hass, pinned_entry.entry_id)  # THIRD's send is dropped
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == ["push", CLEAR]
    assert ":".join(["BB"] * 32) in phone[0].data["message"]


async def test_the_clear_reaches_a_phone_only_the_earlier_certificate_was_pushed_to(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)
    pushed = async_mock_service(hass, "notify", PHONE)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done(wait_background_tasks=True)

    hass.services.async_remove("notify", PHONE)
    async_report_certificate_changed(hass, pinned_entry, THIRD)  # does not reach the phone
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = async_mock_service(hass, "notify", PHONE)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(pushed) == 1
    assert _messages(phone) == [CLEAR]  # OTHER's alarm is still on it


async def test_a_retried_failure_is_logged_at_debug_level(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    # Every poll retries a dead notify service: one warning, not one per poll.
    caplog.set_level(logging.DEBUG, logger="custom_components.comexio.certificate")
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)

    for _ in range(3):
        async_report_certificate_changed(hass, pinned_entry, OTHER)
        await hass.async_block_till_done(wait_background_tasks=True)

    levels = [record.levelno for record in caplog.records if f"push to notify.{PHONE} failed" in record.getMessage()]
    assert levels == [logging.WARNING, logging.DEBUG, logging.DEBUG]


async def test_removing_the_entry_removes_its_push_from_the_phones(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    _with_push_targets(hass, pinned_entry)
    phone = async_mock_service(hass, "notify", PHONE)
    family = async_mock_service(hass, "notify", FAMILY)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == ["push", CLEAR]
    assert len(family) == 1
    assert _issue(hass, pinned_entry) is None
    assert pinned_entry.entry_id not in hass.data[CERTIFICATE_PUSHES]
    assert not _certificate_warnings(caplog)  # every phone reached

    # A poll still on its way when the entry went: no repair and no alarm for an entry that is gone.
    async_report_certificate_changed(hass, pinned_entry, THIRD)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _messages(phone) == ["push", CLEAR]
    assert _issue(hass, pinned_entry) is None
    assert pinned_entry.entry_id not in hass.data[CERTIFICATE_PUSHES]


async def test_removing_the_entry_warns_about_a_phone_the_clear_cannot_reach(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", PHONE)
    async_mock_service(hass, "notify", FAMILY)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done(wait_background_tasks=True)

    hass.services.async_remove("notify", PHONE)
    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert f"Comexio certificate push may stay on ['notify.{PHONE}']" in caplog.text


async def test_removing_the_entry_warns_when_its_last_clear_fails(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    # A clear that failed before is retried at debug level, but after the removal nothing retries it.
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)

    async def _broken(_call: ServiceCall) -> None:
        raise HomeAssistantError("push gateway down")

    hass.services.async_register("notify", PHONE, _broken)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)  # the blind clear after a restart fails
    await hass.async_block_till_done(wait_background_tasks=True)
    caplog.clear()

    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    failures = [record for record in caplog.records if f"push to notify.{PHONE} failed" in record.getMessage()]
    assert [record.levelno for record in failures] == [logging.WARNING]


async def test_removing_the_entry_during_a_failing_clear_still_warns_about_its_last_one(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    # A poll's clear still on its way when the entry goes: its failure must not quiet the last clear's.
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)
    gate = asyncio.Event()

    async def _broken(_call: ServiceCall) -> None:
        await gate.wait()
        raise HomeAssistantError("push gateway down")

    hass.services.async_register("notify", PHONE, _broken)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_remove(pinned_entry.entry_id)
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    failures = [record for record in caplog.records if f"push to notify.{PHONE} failed" in record.getMessage()]
    assert [record.levelno for record in failures] == [logging.WARNING, logging.WARNING]


async def test_removing_an_entry_without_a_pin_leaves_no_push_state(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
        data={key: value for key, value in pinned_entry.data.items() if key != CONF_CERTIFICATE_FINGERPRINT},
        options=PUSH_TARGETS,
    )
    phone = async_mock_service(hass, "notify", PHONE)

    async_remove_certificate_pushes(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not phone
    assert entry.entry_id not in hass.data.get(CERTIFICATE_PUSHES, {})
    assert not _certificate_warnings(caplog)


async def test_removing_the_entry_first_after_a_restart_clears_the_phones_blindly(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # No report or clear since the start: a push from before the restart may still be on the phone.
    _with_push_targets(hass, pinned_entry)
    phone = async_mock_service(hass, "notify", PHONE)

    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == [CLEAR]
    assert pinned_entry.entry_id not in hass.data[CERTIFICATE_PUSHES]


async def test_removing_the_entry_while_its_push_and_a_clear_wait_still_runs_the_last_clear(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    # The push on its way, a poll's clear waiting behind it, then the entry goes: the last clear runs too.
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)
    gate = asyncio.Event()
    gateway_down = False
    clears_tried: list[ServiceCall] = []

    async def _held(call: ServiceCall) -> None:
        if call.data["message"] != CLEAR:
            await gate.wait()
        elif gateway_down:
            clears_tried.append(call)
            raise HomeAssistantError("push gateway down")

    hass.services.async_register("notify", PHONE, _held)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)  # the blind clear: no phone shows one now
    await hass.async_block_till_done(wait_background_tasks=True)
    gateway_down = True
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.config_entries.async_remove(pinned_entry.entry_id)
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    failures = [record for record in caplog.records if f"push to notify.{PHONE} failed" in record.getMessage()]
    assert [record.levelno for record in failures] == [logging.WARNING, logging.WARNING]
    assert len(clears_tried) == 2  # the poll's clear and the last one
    assert pinned_entry.entry_id not in hass.data[CERTIFICATE_PUSHES]


async def test_removing_the_entry_after_its_push_was_cleared_sends_nothing_more(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    _with_push_targets(hass, pinned_entry)
    async_mock_service(hass, "notify", FAMILY)
    phone = async_mock_service(hass, "notify", PHONE)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done(wait_background_tasks=True)
    async_clear_certificate_changed(hass, pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _messages(phone) == ["push", CLEAR]
    assert not _certificate_warnings(caplog)


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_connection_sensor_shows_plain_http(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    # The default handshake finds no HTTPS, so the entry stays on HTTP.
    await _setup(hass, mock_config_entry)

    state = hass.states.get(CONNECTION_SENSOR)
    assert state.state == "http"
    assert state.attributes["pinned_fingerprint"] is None
    assert state.attributes["pinned_at"] is None
    assert hass.states.get(CERTIFICATE_EXPIRY_SENSOR) is None  # only a pinned entry has a certificate to watch


# Certificate expiry sensor

CERTIFICATE_EXPIRY_SENSOR = f"sensor.{SERVER_ID}_certificate_expiry"
VALID_FROM = datetime(2026, 1, 1, tzinfo=UTC)
VALID_UNTIL = datetime(2027, 1, 1, tzinfo=UTC)


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_certificate_expiry_sensor_shows_the_pinned_certificate_s_validity(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_read: AsyncMock
) -> None:
    certificate_read.side_effect = None
    certificate_read.return_value = CertificateInfo(PINNED, VALID_FROM, VALID_UNTIL)

    await _setup(hass, pinned_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(CERTIFICATE_EXPIRY_SENSOR)
    assert datetime.fromisoformat(state.state) == VALID_UNTIL
    assert state.attributes["valid_from"] == VALID_FROM
    certificate_read.assert_awaited_once_with(HOST)


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_certificate_expiry_sensor_ignores_another_certificate(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_read: AsyncMock
) -> None:
    # Another certificate is the repair's business; its dates say nothing about the pinned one.
    certificate_read.side_effect = None
    certificate_read.return_value = CertificateInfo(OTHER, VALID_FROM, VALID_UNTIL)

    await _setup(hass, pinned_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(CERTIFICATE_EXPIRY_SENSOR)
    assert state.state == STATE_UNKNOWN
    assert state.attributes["valid_from"] is None


@pytest.mark.usefixtures("mock_comexio_api")
@pytest.mark.parametrize(("stored_pin", "restored"), [(PINNED, True), (OTHER, False)], ids=["same pin", "old pin"])
async def test_the_certificate_expiry_sensor_restores_the_last_validity_of_the_same_pin(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, stored_pin: str, restored: bool
) -> None:
    # The read fails (certificate_read's default): the date of the last run stays, if it belongs to this pin.
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(CERTIFICATE_EXPIRY_SENSOR, VALID_UNTIL.isoformat()),
                {
                    "fingerprint": stored_pin,
                    "not_valid_before": VALID_FROM.isoformat(),
                    "not_valid_after": VALID_UNTIL.isoformat(),
                },
            )
        ],
    )

    await _setup(hass, pinned_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(CERTIFICATE_EXPIRY_SENSOR)
    if restored:
        assert datetime.fromisoformat(state.state) == VALID_UNTIL
        assert state.attributes["valid_from"] == VALID_FROM
    else:
        assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_certificate_expiry_sensor_reads_again_every_day_until_unloaded(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_read: AsyncMock
) -> None:
    await _setup(hass, pinned_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert certificate_read.await_count == 1  # at setup

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC - 60))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert certificate_read.await_count == 1  # not before the day is over

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC + 1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert certificate_read.await_count == 2

    await hass.config_entries.async_unload(pinned_entry.entry_id)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3 * CERTIFICATE_EXPIRY_CHECK_INTERVAL_SEC))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert certificate_read.await_count == 2


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_registered_certificate_expiry_sensor_survives_the_next_setup_of_a_pinned_entry(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    # The orphan cleanup of every setup must count the expiry sensor among the entities of a pinned entry.
    await _setup(hass, pinned_entry)
    registry = er.async_get(hass)
    assert registry.async_get(CERTIFICATE_EXPIRY_SENSOR) is not None
    await hass.config_entries.async_unload(pinned_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_setup(pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)  # the second stage cleans up

    assert pinned_entry.state is ConfigEntryState.LOADED
    assert registry.async_get(CERTIFICATE_EXPIRY_SENSOR) is not None


@pytest.mark.usefixtures("mock_comexio_api")
async def test_dropping_the_pin_removes_the_certificate_expiry_sensor(
    hass: HomeAssistant, pinned_entry: MockConfigEntry
) -> None:
    await _setup(hass, pinned_entry)
    registry = er.async_get(hass)
    assert registry.async_get(CERTIFICATE_EXPIRY_SENSOR) is not None
    await hass.config_entries.async_unload(pinned_entry.entry_id)
    await hass.async_block_till_done()
    data = dict(pinned_entry.data)
    certificate_module.unpin_data(data)
    hass.config_entries.async_update_entry(pinned_entry, data=data)

    # The default handshake finds no HTTPS: the entry comes back on HTTP, and the cleanup drops the sensor.
    await hass.config_entries.async_setup(pinned_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)  # the second stage cleans up

    assert pinned_entry.state is ConfigEntryState.LOADED
    assert CONF_CERTIFICATE_FINGERPRINT not in pinned_entry.data
    assert registry.async_get(CERTIFICATE_EXPIRY_SENSOR) is None
    assert registry.async_get(CONNECTION_SENSOR) is not None  # only the expiry sensor goes


# Repair


async def _repair_form(hass: HomeAssistant, entry: MockConfigEntry, shown: str = OTHER) -> ComexioRepairFlow:
    entry.add_to_hass(hass)
    issue_id = certificate_issue_id(entry.entry_id)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="certificate_changed",
        data={"entry_id": entry.entry_id, "actual": shown},
    )
    flow = ComexioRepairFlow(issue_id, {"entry_id": entry.entry_id, "actual": shown})
    flow.hass = hass
    form = await flow.async_step_init()
    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == "certificate_changed"
    assert form["description_placeholders"]["pinned"] == ":".join(["AA"] * 32)
    assert form["description_placeholders"]["actual"] == ":".join(["BB"] * 32)
    return flow


async def test_confirming_the_shown_certificate_pins_it(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
) -> None:
    flow = await _repair_form(hass, pinned_entry)
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = OTHER

    result = await flow.async_step_certificate_changed({})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    assert _issue(hass, pinned_entry) is None
    assert pinned_entry.state is ConfigEntryState.LOADED  # set up again with the new pin
    assert mock_comexio_api[-1].fingerprint == OTHER


@pytest.mark.usefixtures("mock_comexio_api")
async def test_confirming_the_certificate_removes_the_push_from_the_phones(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_handshake: AsyncMock
) -> None:
    flow = await _repair_form(hass, pinned_entry)
    hass.config_entries.async_update_entry(pinned_entry, options=PUSH_TARGETS)
    phone = async_mock_service(hass, "notify", PHONE)
    async_mock_service(hass, "notify", FAMILY)
    async_report_certificate_changed(hass, pinned_entry, OTHER)  # the push the repair goes with
    await hass.async_block_till_done()
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = OTHER

    await flow.async_step_certificate_changed({})
    await hass.async_block_till_done()

    assert [call.data["message"] for call in phone][1:] == ["clear_notification"]


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_pinned_certificate_back_in_the_repair_removes_the_push_from_the_phones(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_handshake: AsyncMock
) -> None:
    flow = await _repair_form(hass, pinned_entry)
    hass.config_entries.async_update_entry(pinned_entry, options=PUSH_TARGETS)
    phone = async_mock_service(hass, "notify", PHONE)
    family = async_mock_service(hass, "notify", FAMILY)
    async_report_certificate_changed(hass, pinned_entry, OTHER)  # the push the repair goes with
    await hass.async_block_till_done()
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = PINNED

    result = await flow.async_step_certificate_changed({})
    await hass.async_block_till_done()

    assert result["reason"] == "certificate_restored"
    assert [call.data["message"] for call in phone][1:] == ["clear_notification"]
    assert len(family) == 1
    assert _issue(hass, pinned_entry) is None


@pytest.mark.parametrize(
    ("served", "reason", "issue_actual"),
    [
        (PINNED, "certificate_restored", None),
        (THIRD, "certificate_changed_again", THIRD),
        (ComexioConnectionError("down"), "cannot_connect", OTHER),
        (ValueError("no fingerprint in the answer"), "cannot_connect", OTHER),
    ],
    ids=["pinned one back", "yet another one", "unreachable", "unreadable"],
)
async def test_the_repair_pins_nothing_but_the_certificate_shown(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    served: str | Exception,
    reason: str,
    issue_actual: str | None,
) -> None:
    flow = await _repair_form(hass, pinned_entry)
    if isinstance(served, Exception):
        certificate_handshake.side_effect = served
    else:
        certificate_handshake.side_effect = None
        certificate_handshake.return_value = served

    result = await flow.async_step_certificate_changed({})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    issue = _issue(hass, pinned_entry)
    assert (issue.data["actual"] if issue else None) == issue_actual


async def test_a_repair_of_a_removed_entry_drops_the_issue(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> None:
    flow = await _repair_form(hass, pinned_entry)
    await hass.config_entries.async_remove(pinned_entry.entry_id)

    result = await flow.async_step_certificate_changed()

    assert result["reason"] == "entry_not_found"
    assert _issue(hass, pinned_entry) is None


async def test_a_repair_of_an_entry_on_http_pins_nothing(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, certificate_handshake: AsyncMock
) -> None:
    # A stale issue must never switch an entry without a pin to HTTPS.
    mock_config_entry.add_to_hass(hass)
    issue_id = certificate_issue_id(mock_config_entry.entry_id)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="certificate_changed",
        data={"entry_id": mock_config_entry.entry_id, "actual": OTHER},
    )
    flow = ComexioRepairFlow(issue_id, {"entry_id": mock_config_entry.entry_id, "actual": OTHER})
    flow.hass = hass

    result = await flow.async_step_init()

    assert result["reason"] == "entry_not_found"
    assert _issue(hass, mock_config_entry) is None
    assert CONF_CERTIFICATE_FINGERPRINT not in mock_config_entry.data
    certificate_handshake.assert_not_awaited()


async def test_confirming_on_a_loaded_entry_reloads_it_once_with_the_new_pin(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
) -> None:
    # The update listener reloads a loaded entry; the flow must not schedule a second reload.
    await _setup(hass, pinned_entry)
    assert pinned_entry.state is ConfigEntryState.LOADED
    flow = await _repair_form(hass, pinned_entry)
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = OTHER

    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        result = await flow.async_step_certificate_changed({})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    schedule_reload.assert_not_called()
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert len(mock_comexio_api) == 2  # set up again by the update listener
    assert mock_comexio_api[-1].fingerprint == OTHER


async def test_the_pinned_certificate_back_sets_up_a_waiting_entry(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
) -> None:
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CERTIFICATE
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
    await _setup(hass, pinned_entry)
    assert pinned_entry.state is ConfigEntryState.SETUP_RETRY
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    flow = ComexioRepairFlow(issue.issue_id, issue.data)
    flow.hass = hass
    api_returns["login"] = True
    api_attributes.clear()
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = PINNED

    result = await flow.async_step_certificate_changed({})
    await hass.async_block_till_done()

    assert result["reason"] == "certificate_restored"
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED


# The push's "Accept certificate" button


async def _waiting_for_the_button(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
) -> tuple[list[ServiceCall], list[ServiceCall]]:
    """Set up an entry whose login meets OTHER: not loaded, repair and push up. Returns the phone's and group's calls.

    Comexio then lets the login through again and serves `certificate_handshake.return_value` (OTHER until a
    test sets another one), so whatever the button leads to can set the entry up.
    """
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=PUSH_TARGETS)
    phone = async_mock_service(hass, "notify", PHONE)
    family = async_mock_service(hass, "notify", FAMILY)
    api_returns["login"] = False
    api_attributes["last_login_error"] = LOGIN_ERROR_CERTIFICATE
    api_attributes["certificate_mismatch"] = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _messages(phone) == ["push"]
    assert _messages(family) == ["push"]
    api_returns["login"] = True
    api_attributes.clear()
    certificate_handshake.reset_mock()
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = OTHER
    return phone, family


def _fire_tap(hass: HomeAssistant, action: str, user: MockUser | None) -> None:
    """A tap as the companion app reports it: in the context of the user its registration belongs to."""
    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": action}, context=Context(user_id=user.id if user else None)
    )


async def _tap(hass: HomeAssistant, action: str, user: MockUser | None) -> None:
    _fire_tap(hass, action, user)
    await hass.async_block_till_done()


def _button(call: ServiceCall) -> str:
    return call.data["data"]["actions"][0]["action"]


async def test_the_push_button_pins_the_certificate_it_shows(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
) -> None:
    # The entry is not loaded: the button must work without a coordinator.
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )

    await _tap(hass, _button(phone[0]), hass_admin_user)

    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    assert _issue(hass, pinned_entry) is None
    assert _messages(phone) == ["push", CLEAR]
    assert _messages(family) == ["push"]
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert mock_comexio_api[-1].fingerprint == OTHER

    # A second tap (another phone, or the same push twice) finds no repair for it: no handshake, no reload.
    certificate_handshake.reset_mock()
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        await _tap(hass, _button(phone[0]), hass_admin_user)
    certificate_handshake.assert_not_awaited()
    schedule_reload.assert_not_called()
    assert _messages(phone) == ["push", CLEAR]


@pytest.mark.usefixtures("mock_comexio_api")
async def test_two_taps_at_once_read_the_certificate_once(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    handshake_running = asyncio.Event()
    comexio_answers = asyncio.Event()

    async def _slow_handshake(_host: str) -> str:
        handshake_running.set()
        await comexio_answers.wait()
        return OTHER

    certificate_handshake.side_effect = _slow_handshake

    _fire_tap(hass, _button(phone[0]), hass_admin_user)
    _fire_tap(hass, _button(phone[0]), hass_admin_user)
    await handshake_running.wait()
    for _ in range(5):  # let the second tap get past its checks and wait at the lock
        await asyncio.sleep(0)
    comexio_answers.set()
    await hass.async_block_till_done()

    certificate_handshake.assert_awaited_once()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    assert _issue(hass, pinned_entry) is None
    assert pinned_entry.state is ConfigEntryState.LOADED
    # The second tap finds the first one's pin before it compares connections: not taken for a reconfigure.
    assert "connection changed" not in caplog.text
    assert caplog.text.count("pinned by the user, replacing") == 1


@pytest.mark.parametrize(
    ("served", "issue_actual", "messages", "loaded"),
    [
        (PINNED, None, ["push", CLEAR], True),
        (THIRD, THIRD, ["push", "push"], False),
        (ComexioConnectionError("down"), OTHER, ["push", "push"], False),
        (ValueError("no fingerprint in the answer"), OTHER, ["push", "push"], False),
    ],
    ids=["pinned one back", "yet another one", "unreachable", "unreadable"],
)
@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_push_button_pins_nothing_but_the_certificate_shown(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    served: str | Exception,
    issue_actual: str | None,
    messages: list[str],
    loaded: bool,
) -> None:
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    if isinstance(served, Exception):
        certificate_handshake.side_effect = served
    else:
        certificate_handshake.return_value = served

    await _tap(hass, _button(phone[0]), hass_admin_user)

    certificate_handshake.assert_awaited_once()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    issue = _issue(hass, pinned_entry)
    assert (issue.data["actual"] if issue else None) == issue_actual
    assert (pinned_entry.state is ConfigEntryState.LOADED) is loaded
    # Yet another certificate is pushed for comparison; an unreachable Comexio gets the same push put up again,
    # on every target, since the tap may have taken it off the phone.
    assert _messages(phone) == messages
    if issue_actual is not None:
        assert _button(phone[-1]).endswith(issue_actual)
        assert len(family) == 2
        assert family[-1].data == phone[-1].data


@pytest.mark.logged_exception  # the handler logs the unexpected error with its traceback
@pytest.mark.usefixtures("mock_comexio_api")
async def test_an_error_while_accepting_puts_the_push_up_again(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    certificate_handshake.side_effect = RuntimeError("boom")

    await _tap(hass, _button(phone[0]), hass_admin_user)

    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _issue(hass, pinned_entry) is not None
    assert _messages(phone) == ["push", "push"]
    assert "the certificate push button failed" in caplog.text


@pytest.mark.parametrize("repair", [THIRD, None], ids=["yet another one up", "repair gone"])
@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_push_older_than_the_repair_pins_nothing(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    repair: str | None,
) -> None:
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    stale = _button(phone[0])
    if repair is None:
        async_clear_certificate_changed(hass, pinned_entry.entry_id)
    else:
        async_report_certificate_changed(hass, pinned_entry, repair)
    await hass.async_block_till_done()
    calls = len(phone)

    await _tap(hass, stale, hass_admin_user)

    certificate_handshake.assert_not_awaited()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    if repair is None:
        assert len(phone) == calls  # nothing left to accept: no alarm through Do Not Disturb
    else:
        # The tap may have taken the newer push off the phone as well: it comes again.
        assert len(phone) == calls + 1
        assert _button(phone[-1]).endswith(repair)


@pytest.mark.parametrize("read_only_user", [True, False], ids=["not an administrator", "no user"])
@pytest.mark.usefixtures("mock_comexio_api")
async def test_only_an_administrator_s_tap_pins(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    read_only_user: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Any companion app can fire the event: only who may confirm the repair may accept the certificate.
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )

    await _tap(hass, _button(phone[0]), hass_read_only_user if read_only_user else None)

    certificate_handshake.assert_not_awaited()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _issue(hass, pinned_entry) is not None
    # Ignored, not failed: no push again (anyone could force one), no outcome.
    assert _messages(phone) == ["push"]
    assert "only an administrator may accept" in caplog.text
    assert "certificate push button:" not in caplog.text


@pytest.mark.parametrize(
    "action",
    [
        f"COMEXIO_ACCEPT_CERTIFICATE_unknown_entry_{PINNED}_{OTHER}",
        f"COMEXIO_ACCEPT_CERTIFICATE_{{entry_id}}_{PINNED}_{OTHER.upper()}",
        f"COMEXIO_ACCEPT_CERTIFICATE_{{entry_id}}_{PINNED}_" + "b" * 40,
        f"COMEXIO_START_PLAN_{SERVER_ID}_7",
    ],
    ids=["entry gone", "not a fingerprint as pinned", "sha-1 length", "another button"],
)
@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_push_button_ignores_any_other_action(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    action: str,
) -> None:
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )

    await _tap(hass, action.format(entry_id=pinned_entry.entry_id), hass_admin_user)

    certificate_handshake.assert_not_awaited()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _issue(hass, pinned_entry) is not None
    assert _messages(phone) == ["push"]


@pytest.mark.parametrize(
    ("domain", "data"),
    [
        (DOMAIN, {CONF_HOST: HOST, CONF_SERVER_ID: "other"}),
        ("another_integration", {CONF_HOST: HOST, CONF_CERTIFICATE_FINGERPRINT: PINNED}),
    ],
    ids=["entry on http", "entry of another integration"],
)
@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_push_button_touches_no_entry_without_a_comexio_pin(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    domain: str,
    data: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A stale or forged push must never switch an entry to HTTPS, nor write into another integration's entry.
    await _waiting_for_the_button(hass, pinned_entry, api_returns, api_attributes, certificate_handshake)
    other = MockConfigEntry(domain=domain, data=data)
    other.add_to_hass(hass)

    # Well-formed, so the entry guard decides, not the parser.
    await _tap(hass, accept_action_id(other.entry_id, PINNED, OTHER), hass_admin_user)

    certificate_handshake.assert_not_awaited()
    assert other.data == data
    assert f"answered for an entry that is gone or has no pin: {other.entry_id}" in caplog.text
    assert "certificate push button:" not in caplog.text  # stopped at the guard, no later check decided


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_repair_confirmed_after_the_push_button_pinned_reads_nothing_again(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
) -> None:
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    flow = ComexioRepairFlow(issue.issue_id, issue.data)
    flow.hass = hass
    await flow.async_step_certificate_changed()  # the repair form open on another screen
    await _tap(hass, _button(phone[0]), hass_admin_user)
    certificate_handshake.reset_mock()

    result = await flow.async_step_certificate_changed({})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    certificate_handshake.assert_not_awaited()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER


async def test_the_push_button_pins_a_loaded_entry_through_its_update_listener(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
) -> None:
    # A poll met another certificate; the entry stays loaded. The update listener reloads it, nothing else.
    await _setup(hass, pinned_entry)
    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    certificate_handshake.reset_mock()
    certificate_handshake.side_effect = None
    certificate_handshake.return_value = OTHER

    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        await _tap(hass, accept_action_id(pinned_entry.entry_id, PINNED, OTHER), hass_admin_user)

    certificate_handshake.assert_awaited_once()
    schedule_reload.assert_not_called()
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    assert _issue(hass, pinned_entry) is None
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert len(mock_comexio_api) == 2  # set up again by the update listener
    assert mock_comexio_api[-1].fingerprint == OTHER


@pytest.mark.usefixtures("mock_comexio_api")
async def test_an_entry_removed_while_the_button_reads_the_certificate_pins_nothing(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )

    async def _removed_meanwhile(_host: str) -> str:
        await hass.config_entries.async_remove(pinned_entry.entry_id)
        return OTHER

    certificate_handshake.side_effect = _removed_meanwhile

    await _tap(hass, _button(phone[0]), hass_admin_user)

    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _issue(hass, pinned_entry) is None
    assert _messages(phone) == ["push", CLEAR]  # the removal's clear, no push for an entry that is gone
    assert len(family) == 1
    assert "entry removed while its certificate was read" in caplog.text


async def test_a_repair_whose_entry_is_removed_while_it_reads_the_certificate_pins_nothing(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, certificate_handshake: AsyncMock
) -> None:
    flow = await _repair_form(hass, pinned_entry)

    async def _removed_meanwhile(_host: str) -> str:
        await hass.config_entries.async_remove(pinned_entry.entry_id)
        return OTHER

    certificate_handshake.side_effect = _removed_meanwhile

    result = await flow.async_step_certificate_changed({})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_found"
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _issue(hass, pinned_entry) is None


RECONFIGURED = pytest.mark.parametrize(
    "change",
    [{CONF_HOST: "192.168.1.11"}, {CONF_CERTIFICATE_FINGERPRINT: THIRD}, {CONF_CERTIFICATE_FINGERPRINT: None}],
    ids=["host", "pin", "https_dropped"],
)


def _reconfigured(entry: MockConfigEntry, change: dict[str, str | None]) -> dict[str, Any]:
    """The entry's data after a reconfigure applying `change`; a None value drops the key (HTTPS turned off)."""
    return {key: value for key, value in {**entry.data, **change}.items() if value is not None}


@RECONFIGURED
async def test_a_repair_whose_entry_is_reconfigured_while_it_reads_the_certificate_pins_nothing(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    certificate_handshake: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    change: dict[str, str | None],
) -> None:
    # The certificate read belongs to the old connection: pinning it would overwrite the reconfigured one's pin.
    flow = await _repair_form(hass, pinned_entry)
    reconfigured = _reconfigured(pinned_entry, change)

    async def _reconfigured_meanwhile(_host: str) -> str:
        hass.config_entries.async_update_entry(pinned_entry, data=reconfigured)
        return OTHER

    certificate_handshake.side_effect = _reconfigured_meanwhile

    result = await flow.async_step_certificate_changed({})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "certificate_entry_changed"
    assert dict(pinned_entry.data) == reconfigured
    assert "connection changed while accepting certificate" in caplog.text


@RECONFIGURED
async def test_a_repair_whose_entry_is_reconfigured_while_it_waits_for_another_acceptance_pins_nothing(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    certificate_handshake: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    change: dict[str, str | None],
) -> None:
    # Another acceptance holds the lock; the reconfigured values must not become this one's baseline.
    flow = await _repair_form(hass, pinned_entry)
    lock = hass.data.setdefault(CERTIFICATE_ACCEPT_LOCKS, {}).setdefault(pinned_entry.entry_id, asyncio.Lock())
    await lock.acquire()
    confirm = hass.async_create_task(flow.async_step_certificate_changed({}))
    await asyncio.sleep(0)
    assert not confirm.done()  # waiting at the lock, its baseline taken
    assert lock.locked()
    reconfigured = _reconfigured(pinned_entry, change)
    hass.config_entries.async_update_entry(pinned_entry, data=reconfigured)
    lock.release()

    result = await confirm

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "certificate_entry_changed"
    certificate_handshake.assert_not_awaited()
    assert dict(pinned_entry.data) == reconfigured
    assert "connection changed while accepting certificate" in caplog.text
    assert _issue(hass, pinned_entry).data["actual"] == OTHER  # left as it is: the reload decides on it


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_push_button_pins_nothing_for_a_connection_reconfigured_while_it_reads(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # No push again either: it would offer the old connection's certificate; the reload owns the next one.
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )

    async def _reconfigured_meanwhile(_host: str) -> str:
        hass.config_entries.async_update_entry(
            pinned_entry, data={**pinned_entry.data, CONF_CERTIFICATE_FINGERPRINT: THIRD}
        )
        return OTHER

    certificate_handshake.side_effect = _reconfigured_meanwhile

    await _tap(hass, _button(phone[0]), hass_admin_user)

    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == THIRD
    assert _messages(phone) == ["push"]
    assert len(family) == 1
    assert "connection changed while accepting certificate" in caplog.text


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_push_button_pins_nothing_once_https_is_dropped_while_it_looks_the_user_up(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A reconfigure drops the pin while the button looks the user up: the push is outdated. No traceback, no pin.
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    get_user = hass.auth.async_get_user

    async def _https_dropped_meanwhile(user_id: str) -> MockUser | None:
        data = {key: value for key, value in pinned_entry.data.items() if key != CONF_CERTIFICATE_FINGERPRINT}
        hass.config_entries.async_update_entry(pinned_entry, data=data)
        return await get_user(user_id)

    with patch.object(hass.auth, "async_get_user", side_effect=_https_dropped_meanwhile):
        await _tap(hass, _button(phone[0]), hass_admin_user)

    assert CONF_CERTIFICATE_FINGERPRINT not in pinned_entry.data
    certificate_handshake.assert_not_awaited()
    assert "certificate push button: outdated_push" in caplog.text
    assert "the certificate push button failed" not in caplog.text
    assert _messages(phone) == ["push"]
    assert len(family) == 1
    assert _issue(hass, pinned_entry).data["actual"] == OTHER  # left as it is: the reload decides on it


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_push_button_pins_nothing_on_a_host_reconfigured_while_it_looks_the_user_up(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Another host, same pin, while the button looks the user up: the push was about the host before, so it
    # pins nothing there, even if the new host presents the certificate shown, and goes out afresh.
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    get_user = hass.auth.async_get_user

    async def _host_changed_meanwhile(user_id: str) -> MockUser | None:
        hass.config_entries.async_update_entry(pinned_entry, data={**pinned_entry.data, CONF_HOST: "192.0.2.99"})
        return await get_user(user_id)

    with patch.object(hass.auth, "async_get_user", side_effect=_host_changed_meanwhile):
        await _tap(hass, _button(phone[0]), hass_admin_user)

    assert pinned_entry.data[CONF_HOST] == "192.0.2.99"
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    assert _issue(hass, pinned_entry).data["actual"] == OTHER  # the repair still shows it: the host decided
    certificate_handshake.assert_not_awaited()
    assert f"Comexio at {HOST}: certificate push outdated, the entry moved to 192.0.2.99 meanwhile" in caplog.text
    assert f"Comexio at {HOST}: certificate push button: outdated_push" in caplog.text
    assert _messages(phone) == ["push", "push"]
    assert len(family) == 2


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_push_issued_against_a_replaced_pin_accepts_nothing_and_goes_out_afresh(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
) -> None:
    # Reconfigured to another pin while the repair still shows the push's certificate: the old push compared
    # against a pin no longer in use, so its button must not replace the new one.
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    old_button = _button(phone[0])
    hass.config_entries.async_update_entry(
        pinned_entry, data={**pinned_entry.data, CONF_CERTIFICATE_FINGERPRINT: THIRD}
    )

    await _tap(hass, old_button, hass_admin_user)

    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == THIRD
    certificate_handshake.assert_not_awaited()
    assert _messages(phone) == ["push", "push"]
    assert _button(phone[1]) == accept_action_id(pinned_entry.entry_id, THIRD, OTHER)
    assert len(family) == 2


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_new_pin_puts_the_push_up_afresh(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
) -> None:
    # The same certificate reported against a new pin: the phones that had the old push get the new one.
    phone, family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    hass.config_entries.async_update_entry(
        pinned_entry, data={**pinned_entry.data, CONF_CERTIFICATE_FINGERPRINT: THIRD}
    )

    async_report_certificate_changed(hass, pinned_entry, OTHER)
    await hass.async_block_till_done()
    async_report_certificate_changed(hass, pinned_entry, OTHER)  # the next retry: nothing new to send
    await hass.async_block_till_done()

    assert _messages(phone) == ["push", "push"]
    assert _button(phone[1]) == accept_action_id(pinned_entry.entry_id, THIRD, OTHER)
    assert len(family) == 2


@pytest.mark.logged_exception  # the handler logs the failed user lookup with its traceback
@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_failed_user_lookup_puts_the_push_up_again(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Unknown who tapped: nothing accepted, but the tap may have taken the push off the phone.
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )

    with patch.object(hass.auth, "async_get_user", side_effect=RuntimeError("auth store down")):
        await _tap(hass, _button(phone[0]), hass_admin_user)

    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == PINNED
    certificate_handshake.assert_not_awaited()
    assert _issue(hass, pinned_entry).data["actual"] == OTHER
    assert _messages(phone) == ["push", "push"]
    assert "the certificate push button failed" in caplog.text


@pytest.mark.usefixtures("mock_comexio_api")
async def test_the_push_button_clears_a_repair_left_over_from_the_pin(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
) -> None:
    # The certificate got pinned, but its repair stayed up (the clear after the pin failed).
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    hass.config_entries.async_update_entry(
        pinned_entry, data={**pinned_entry.data, CONF_CERTIFICATE_FINGERPRINT: OTHER}
    )
    assert _issue(hass, pinned_entry) is not None

    await _tap(hass, _button(phone[0]), hass_admin_user)

    certificate_handshake.assert_not_awaited()
    assert _issue(hass, pinned_entry) is None
    assert _messages(phone) == ["push", CLEAR]


async def _repairs_page_form(hass: HomeAssistant, entry: MockConfigEntry) -> tuple[RepairsFlowManager, Any]:
    """Open the certificate repair through HA's repairs flow manager, as the repairs page does."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    form = await manager.async_init(DOMAIN, data={"issue_id": certificate_issue_id(entry.entry_id)})
    assert form["step_id"] == "certificate_changed"
    return manager, form


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_repair_confirmed_on_the_repairs_page_pins_and_closes_it(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
) -> None:
    # The counterpart of the late confirmation below: nothing newer came up, so the flow manager closes the repair.
    await _waiting_for_the_button(hass, pinned_entry, api_returns, api_attributes, certificate_handshake)
    manager, form = await _repairs_page_form(hass, pinned_entry)

    result = await manager.async_configure(form["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    assert _issue(hass, pinned_entry) is None
    assert pinned_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_comexio_api")
async def test_a_repair_confirmed_late_leaves_the_newer_repair_up(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    api_returns: dict,
    api_attributes: dict,
    certificate_handshake: AsyncMock,
    hass_admin_user: MockUser,
) -> None:
    # The repair form for OTHER is open; meanwhile OTHER got pinned by the button and THIRD came up. Run through
    # HA's repairs flow manager: it deletes the issue on any result but an abort.
    phone, _family = await _waiting_for_the_button(
        hass, pinned_entry, api_returns, api_attributes, certificate_handshake
    )
    manager, form = await _repairs_page_form(hass, pinned_entry)
    await _tap(hass, _button(phone[0]), hass_admin_user)
    async_report_certificate_changed(hass, pinned_entry, THIRD)
    await hass.async_block_till_done()

    result = await manager.async_configure(form["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "certificate_changed_again"
    assert result["description_placeholders"]["actual"] == ":".join(["CC"] * 32)
    assert pinned_entry.data[CONF_CERTIFICATE_FINGERPRINT] == OTHER
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == THIRD


async def test_removing_the_entry_drops_its_repair(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI]
) -> None:
    await _repair_form(hass, pinned_entry)

    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done()

    assert _issue(hass, pinned_entry) is None


async def test_a_poll_meeting_another_certificate_keeps_reading_until_one_gets_through(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    # #250: the entities stay available and pushes keep landing; writes are refused, the repair asks the user.
    await _setup(hass, pinned_entry)
    api = mock_comexio_api[0]
    coordinator = hass.data[DOMAIN][pinned_entry.entry_id]
    data_before = coordinator.data

    async def foreign_certificate() -> dict:
        # What ComexioAPI.get_raw_config does on a mismatch: keep it for the caller and hand it to the hook.
        api.certificate_mismatch = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
        api.on_certificate_mismatch(OTHER)
        return {}

    api.get_raw_config = AsyncMock(side_effect=foreign_certificate)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True
    assert coordinator.data is data_before
    assert hass.states.get(MARKER_SWITCH).state != STATE_UNAVAILABLE
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER

    client = await hass_client_no_auth()
    for value, state in ((1, "on"), (0, "off")):  # a change of state, whatever the switch started with
        response = await client.post(
            f"/api/webhook/comexio_{SERVER_ID}", json={"type": "marker", "id": "1", "value": value}
        )
        await hass.async_block_till_done()
        assert response.status == 200
        assert hass.states.get(MARKER_SWITCH).state == state

    # The real write, on a client whose request meets the mismatch.
    _write_for_real(api)
    api.client.set_marker_value = AsyncMock(
        side_effect=ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
    )
    with pytest.raises(HomeAssistantError, match=re.escape(CERTIFICATE_CHANGED_MSG)):
        await hass.services.async_call("switch", "turn_on", {"entity_id": MARKER_SWITCH}, blocking=True)
    api.client.set_marker_value.assert_awaited_once()
    assert hass.states.get(API_WRITE_ERRORS).state == "1"  # the counter sensor of a full setup follows the write

    async def pinned_certificate() -> dict:
        api.certificate_mismatch = None
        return api_returns["get_raw_config"]

    api.get_raw_config = AsyncMock(side_effect=pinned_certificate)
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert _issue(hass, pinned_entry) is None


async def test_a_poll_keeps_the_repair_another_of_its_requests_raised(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], api_returns: dict
) -> None:
    # The config fetch still met the pinned certificate, a request alongside the poll another one.
    await _setup(hass, pinned_entry)
    api = mock_comexio_api[0]
    coordinator = hass.data[DOMAIN][pinned_entry.entry_id]

    async def pinned_certificate() -> dict:
        api.certificate_mismatch = None
        return api_returns["get_raw_config"]

    async def write_meets_foreign_certificate(*_args: object) -> tuple[dict, dict]:
        api.certificate_mismatch = ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER)
        api.on_certificate_mismatch(OTHER)
        return api_returns["get_live_states"]

    api.get_raw_config = AsyncMock(side_effect=pinned_certificate)
    api.get_live_states = AsyncMock(side_effect=write_meets_foreign_certificate)
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER

    api.get_live_states = AsyncMock(return_value=api_returns["get_live_states"])
    await coordinator.async_refresh()  # every request meets the pinned certificate again

    assert _issue(hass, pinned_entry) is None


async def test_live_states_failing_for_another_reason_keep_the_last_values(
    hass: HomeAssistant,
    pinned_entry: MockConfigEntry,
    mock_comexio_api: list[ComexioAPI],
    api_returns: dict,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Only another certificate fails the poll; a plain read failure keeps the last known values.
    api_returns["get_live_states"] = ({"1": "1"}, {})
    await _setup(hass, pinned_entry)
    api = mock_comexio_api[0]
    coordinator = hass.data[DOMAIN][pinned_entry.entry_id]
    before = dict(coordinator.marker_states)
    assert before  # a real live value, so dropping it shows

    api.get_live_states = AsyncMock(return_value=(None, None))
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.marker_states == before
    assert _issue(hass, pinned_entry) is None
    assert "Live states fetch failed; keeping last known values" in caplog.text


async def test_live_states_meeting_another_certificate_end_the_poll(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], api_returns: dict
) -> None:
    # The kept values of a failed live-states read must not pass as fetched ones: the poll keeps its last data.
    await _setup(hass, pinned_entry)
    api = mock_comexio_api[0]
    coordinator = hass.data[DOMAIN][pinned_entry.entry_id]
    data_before = coordinator.data
    parse_config = MagicMock(wraps=api.parse_config)
    api.parse_config = parse_config

    async def pinned_certificate() -> dict:
        api.certificate_mismatch = None
        return api_returns["get_raw_config"]

    scraped_when_met: list[bool] = []

    async def foreign_certificate(*_args: object) -> tuple[None, None]:
        scraped_when_met.append(coordinator._last_poll_scraped)  # the config page was read before
        api._keep_certificate_mismatch(ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER))
        api.certificate_mismatch = None  # a login alongside got through meanwhile
        return None, None

    api.get_raw_config = AsyncMock(side_effect=pinned_certificate)
    api.get_live_states = AsyncMock(side_effect=foreign_certificate)
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.data is data_before
    parse_config.assert_not_called()
    # The config page it read is not the data it keeps: no scraped poll for the cleanups.
    assert scraped_when_met == [True]
    assert coordinator._last_poll_scraped is False
    assert coordinator._polled_plan_ids is None
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER


async def test_a_login_alongside_the_poll_does_not_hide_its_mismatch(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], api_returns: dict
) -> None:
    # A login that got through after a request of this poll met another certificate clears certificate_mismatch.
    await _setup(hass, pinned_entry)
    api = mock_comexio_api[0]
    coordinator = hass.data[DOMAIN][pinned_entry.entry_id]

    async def pinned_certificate() -> dict:
        api.certificate_mismatch = None
        return api_returns["get_raw_config"]

    async def mismatch_then_login(*_args: object) -> tuple[dict, dict]:
        api._keep_certificate_mismatch(ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER))
        api.certificate_mismatch = None  # what a login alongside does once it gets through
        return api_returns["get_live_states"]

    api.get_raw_config = AsyncMock(side_effect=pinned_certificate)
    api.get_live_states = AsyncMock(side_effect=mismatch_then_login)
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    issue = _issue(hass, pinned_entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER


async def test_a_knx_catalog_meeting_another_certificate_ends_the_poll(
    hass: HomeAssistant, pinned_entry: MockConfigEntry, mock_comexio_api: list[ComexioAPI], api_returns: dict
) -> None:
    # The catalog keeps its last known-good value; the poll must not go on to later requests.
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=pinned_entry.title,
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
        data=dict(pinned_entry.data),
        options={"import_knx": True},
    )
    await _setup(hass, entry)
    api = mock_comexio_api[0]
    coordinator = hass.data[DOMAIN][entry.entry_id]
    parse_config = MagicMock(wraps=api.parse_config)
    api.parse_config = parse_config

    async def pinned_certificate() -> dict:
        api.certificate_mismatch = None
        return api_returns["get_raw_config"]

    async def foreign_certificate() -> dict:
        api._keep_certificate_mismatch(ComexioCertificateMismatchError("foreign", expected=PINNED, actual=OTHER))
        api.certificate_mismatch = None  # a login alongside got through meanwhile
        return {}

    api.get_raw_config = AsyncMock(side_effect=pinned_certificate)
    api.get_knx_dpt_catalog = AsyncMock(side_effect=foreign_certificate)
    data_before = coordinator.data
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.data is data_before
    parse_config.assert_not_called()
    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.data["actual"] == OTHER
