"""Fixtures for the Home Assistant integration tests (pytest-homeassistant-custom-component)."""

from collections.abc import Generator
from datetime import timedelta
import inspect
from pathlib import Path
import shutil
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiocomexio import ComexioConnectionError, SystemInfo, TimeServerSettings
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.comexio import api as api_module
from custom_components.comexio.api import ComexioAPI, SystemInfoReading
from custom_components.comexio.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SERVER_ID,
    CONF_USERNAME,
    CONFIG_ENTRY_MINOR_VERSION,
    DOMAIN,
)
from custom_components.comexio.services import _yaml_sync
from tests.common import load_json_fixture

SERVER_ID = "iosrv1"
HOST = "192.168.1.10"
HA_ADDRESS = "192.168.1.2"


def device_by_identifier(hass: HomeAssistant, entry_id: str, identifiers: set[tuple[str, str]]) -> dr.DeviceEntry:
    """Main device with the one identifier, owned by the entry; fails with a clear message if it is missing.

    Replaces device_registry.async_get_device, which HA deprecates because identifiers are not unique across entries.
    """
    assert len(identifiers) == 1, f"expected exactly one identifier, got {identifiers}"
    (identifier,) = identifiers
    device = dr.async_get(hass).async_get_device_by_identifier(identifier, entry_id)
    assert device is not None, f"no device {identifier} owned by config entry {entry_id}"
    return device


LOGGED_EXCEPTION_MARKER = "logged_exception"


def pytest_configure(config: pytest.Config) -> None:
    """Register the opt-out marker of fail_on_logged_exception."""
    config.addinivalue_line(
        "markers", f"{LOGGED_EXCEPTION_MARKER}: the test expects the integration to log an exception traceback"
    )


@pytest.fixture(autouse=True)
def fail_on_logged_exception(request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture) -> Generator[None]:
    """Fail a test in which the integration logged a traceback it then swallowed.

    The integration catches broadly in many places (webhook handler, listeners, background jobs), so a
    crash there leaves the asserted state untouched and the test green; the logged traceback is the
    only trace. Tests that provoke one on purpose carry @pytest.mark.logged_exception.
    """
    yield
    if request.node.get_closest_marker(LOGGED_EXCEPTION_MARKER):
        return
    # Setup and unload of an entry also run in the fixtures (loaded_entry, hass teardown), not only in the call.
    logged = [
        f"{when}: {record.name}: {record.getMessage()}"
        for when in ("setup", "call", "teardown")
        for record in caplog.get_records(when)
        if record.exc_info and record.name.startswith("custom_components.comexio")
    ]
    assert not logged, f"integration logged exception(s): {logged}"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(fail_on_logged_exception: None, enable_custom_integrations: None) -> None:
    """Load custom_components/comexio in every test.

    Requests the guard before hass (enable_custom_integrations pulls it in), so the guard is torn down
    after hass: it then also sees what the unload of still-loaded entries and hass.async_stop log.
    """


@pytest.fixture(autouse=True)
def no_statistics_unit_fix_delay() -> Generator[None]:
    """The statistics unit fix waits 15 s of real time before it starts; a test that waits for the background
    tasks of an entry (the second stage of a start is one) would sit that out."""
    with patch("custom_components.comexio.STATISTICS_UNIT_FIX_START_DELAY_SEC", 0):
        yield


@pytest.fixture(autouse=True)
def services_yaml_copy(tmp_path: Path) -> Generator[Path]:
    """Redirect the runtime rewrite of services.yaml (plan/backup dropdowns) to a copy.

    Without this, every setup rewrites the checked-in file with the test's plans and entry ids.
    """
    copy = tmp_path / "services.yaml"
    shutil.copyfile(_yaml_sync._SERVICES_YAML_PATH, copy)
    with patch.object(_yaml_sync, "_SERVICES_YAML_PATH", copy):
        yield copy


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """A config entry as the config flow creates it."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"Comexio {SERVER_ID} ({HOST})",
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
        data={CONF_HOST: HOST, CONF_USERNAME: "admin", CONF_PASSWORD: "admin", CONF_SERVER_ID: SERVER_ID},
    )


@pytest.fixture
def api_returns() -> dict[str, Any]:
    """Return values of the stubbed ComexioAPI coroutines; a test changes them before the setup.

    An exception instance as value is raised instead of returned.
    """
    return {
        "login": True,
        "get_raw_config": load_json_fixture("config_basic.json"),
        "get_live_states": ({}, {}),
        # No IO answered: every IO shows "unknown" (no real value known yet, #175).
        "get_io_live_states": {},
        # The real bulk load returns a dict, never None — even when it fails or there is no plan.
        "function_plan_load_all_plans": {},
        # Never None either: each part's failure is its own None plus the cause.
        "get_system_info": SystemInfoReading(
            SystemInfo(free_storage_percent=42.0, time_server=TimeServerSettings(True, "pool.ntp.org", 86400)),
            timedelta(days=3),
        ),
        # No Doorstation on the IO home page, and no failure (a poll unpacks the tuple; None would be an error).
        "get_doorstations": ({}, None),
        # A Doorstation extension with no usable address of its own (`local`), so its camera stays on the IO-Server.
        "get_doorstation_address": (None, None),
        # No picture stored on the Doorstation (an empty list, no failure) and none to read.
        "get_doorstation_pictures": ((), None),
        "get_doorstation_picture": (None, None),
        # An unreadable form, as the real method returns it. The nightly range check (04:20 test time) runs in any
        # test whose loaded entry spans that minute; it counts the command as not checked.
        "get_webio_command_form": None,
    }


@pytest.fixture
def api_attributes() -> dict[str, Any]:
    """Plain attributes set on every ComexioAPI instance (e.g. last_login_error)."""
    return {}


@pytest.fixture
def certificate_handshake() -> Generator[AsyncMock]:
    """The bare TLS handshake reading Comexio's certificate fingerprint; by default Comexio serves no HTTPS.

    A test sets return_value (a fingerprint) or side_effect on it before the setup or flow.
    """
    handshake = AsyncMock(name="fetch_certificate_fingerprint", side_effect=ComexioConnectionError("no HTTPS"))
    with (
        patch("custom_components.comexio.certificate.fetch_certificate_fingerprint", handshake),
        patch("custom_components.comexio.api.fetch_certificate_fingerprint", handshake),
    ):
        yield handshake


@pytest.fixture
def certificate_read() -> Generator[AsyncMock]:
    """The certificate expiry sensor's TLS handshake (fingerprint and validity); by default it fails.

    A test sets return_value (a CertificateInfo) or side_effect on it before the setup.
    """
    read = AsyncMock(name="fetch_certificate", side_effect=ComexioConnectionError("no HTTPS"))
    with patch("custom_components.comexio.sensor.fetch_certificate", read):
        yield read


@pytest.fixture
def authority_read() -> Generator[AsyncMock]:
    """The handshake that reads the certificate with its issuer: learning the pin's, and the rule of #294.

    By default it fails. A test sets return_value (a CertificateInfo) or side_effect on it before the setup.
    """
    read = AsyncMock(name="fetch_certificate (issuer)", side_effect=ComexioConnectionError("no HTTPS"))
    with (
        patch("custom_components.comexio.certificate.fetch_certificate", read),
        patch("custom_components.comexio.certificate_auto_accept.fetch_certificate", read),
    ):
        yield read


@pytest.fixture
def mock_comexio_api(
    api_returns: dict[str, Any],
    api_attributes: dict[str, Any],
    certificate_handshake: AsyncMock,
    certificate_read: AsyncMock,
    authority_read: AsyncMock,
) -> Generator[list[ComexioAPI]]:
    """The one place the HA tests construct a ComexioAPI; yields every instance created.

    Pure parsing (parse_config) stays real and runs on the synthetic fixtures; every coroutine
    method is an AsyncMock (None unless api_returns names it), so no test reaches the network,
    including through a method added later. Once the client moves into aiocomexio, only this
    fixture follows.
    """
    stubbed = {name for name, _ in inspect.getmembers(ComexioAPI, inspect.iscoroutinefunction)}
    assert set(api_returns) <= stubbed, f"api_returns names no ComexioAPI coroutine: {set(api_returns) - stubbed}"
    created: list[ComexioAPI] = []

    def _factory(*args: Any, **kwargs: Any) -> ComexioAPI:
        with (
            # closed=False: a MagicMock attribute is truthy, and a write asks the session whether it is still open.
            patch.object(api_module, "async_create_session", return_value=MagicMock(closed=False)),
            patch.object(ComexioAPI, "_build_session_kwargs", return_value={}),
        ):
            api = ComexioAPI(*args, **kwargs)
        for name in stubbed:
            value = api_returns.get(name)
            if isinstance(value, BaseException):
                setattr(api, name, AsyncMock(name=name, side_effect=value))
            else:
                setattr(api, name, AsyncMock(name=name, return_value=value))
        api.close = MagicMock(name="close")
        api.io_types = load_json_fixture("io_types.json")
        api.io_input_types = load_json_fixture("io_input_types.json")
        for name, value in api_attributes.items():
            assert hasattr(api, name), f"api_attributes names no ComexioAPI attribute: {name}"
            setattr(api, name, value)
        created.append(api)
        return api

    with (
        patch("custom_components.comexio.certificate.ComexioAPI", side_effect=_factory),
        patch("custom_components.comexio.config_flow.ComexioAPI", side_effect=_factory),
        # DNS and sockets are disabled in tests; the resolver's own logic has unit tests (test_ha_address.py).
        # Patched below async_target, so the address mode around the search still runs for real.
        patch("custom_components.comexio.ha_address.HaAddressResolver._async_get", return_value=HA_ADDRESS),
    ):
        yield created
