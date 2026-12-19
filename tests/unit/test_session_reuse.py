"""The admin session saved across restarts: login() asks Comexio once before it does the full RSA login."""

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aiocomexio import (
    ComexioAuthenticationError,
    ComexioCertificateMismatchError,
    ComexioConnectionError,
    ComexioDataError,
    ComexioResponseError,
)
import pytest

from custom_components.comexio import session_cookie
from custom_components.comexio.api import ComexioAPI
from custom_components.comexio.session_cookie import SessionKeeper

# Synthetic; the real value is 32 hex characters and as secret as the admin password.
SAVED = "0123456789abcdef0123456789abcdef"
FRESH = "fedcba9876543210fedcba9876543210"
HOST = "192.168.1.10"
USER = "admin"


@pytest.fixture
def client(comexio_api: ComexioAPI) -> MagicMock:
    fake = MagicMock()
    fake.restore_session_cookie = AsyncMock()
    fake.is_logged_in = AsyncMock(return_value=True)
    fake.login = AsyncMock()
    fake.session_cookie = MagicMock(return_value=FRESH)
    comexio_api._client = fake
    comexio_api._client_credentials = comexio_api._credentials()
    return fake


@pytest.fixture
def keeper(comexio_api: ComexioAPI) -> MagicMock:
    fake = MagicMock()
    fake.take = MagicMock(return_value=SAVED)
    comexio_api.session_keeper = fake
    return fake


def _login(api: ComexioAPI) -> bool:
    return asyncio.run(api.login())


def test_a_saved_session_that_still_holds_is_taken_over_without_a_login(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    comexio_api.last_login_error = "connection"
    comexio_api.certificate_mismatch = ComexioCertificateMismatchError("foreign", expected="a" * 64, actual="b" * 64)
    comexio_api._mismatch_logged = "b" * 64
    generation = comexio_api._login_generation

    assert _login(comexio_api) is True

    keeper.take.assert_called_once_with(HOST, USER)
    client.restore_session_cookie.assert_awaited_once_with(SAVED)
    client.login.assert_not_awaited()
    keeper.forget.assert_not_called()
    keeper.remember.assert_not_called()
    assert comexio_api._logged_in_client is client
    assert comexio_api.last_login_error is None
    assert comexio_api.certificate_mismatch is None
    assert comexio_api._mismatch_logged is None
    assert comexio_api._login_generation == generation + 1


def test_a_full_login_waiting_for_the_restore_takes_it_over_instead_of_logging_in(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    async def both() -> list[bool]:
        return await asyncio.gather(comexio_api.login(), comexio_api.login())

    assert asyncio.run(both()) == [True, True]

    client.restore_session_cookie.assert_awaited_once()
    client.login.assert_not_awaited()


def test_a_taken_over_session_is_checked_like_any_other_the_next_time(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    assert _login(comexio_api) is True
    assert _login(comexio_api) is True

    keeper.take.assert_called_once()
    client.restore_session_cookie.assert_awaited_once()
    assert client.is_logged_in.await_count == 2


def test_a_session_comexio_no_longer_knows_is_dropped_and_replaced_by_the_full_login(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    client.is_logged_in.return_value = False

    assert _login(comexio_api) is True

    keeper.forget.assert_called_once_with()
    client.login.assert_awaited_once()
    keeper.remember.assert_called_once_with(FRESH, HOST, USER)


@pytest.mark.parametrize("err", [TypeError("x"), ValueError("x")])
def test_a_value_the_library_refuses_is_dropped_and_replaced_by_the_full_login(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, err: Exception
) -> None:
    client.restore_session_cookie.side_effect = err

    assert _login(comexio_api) is True

    keeper.forget.assert_called_once_with()
    client.is_logged_in.assert_not_awaited()
    client.login.assert_awaited_once()


def test_a_cookie_jar_that_drops_the_cookie_is_warned_about_by_class_and_the_full_login_follows(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A cause that holds on every start: visible, not a debug line; the cookie itself is no fault, so it stays."""
    client.restore_session_cookie.side_effect = RuntimeError(SAVED)

    assert _login(comexio_api) is True

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("RuntimeError" in line for line in warnings)
    assert SAVED not in caplog.text
    keeper.forget.assert_not_called()
    client.is_logged_in.assert_not_awaited()
    client.login.assert_awaited_once()


@pytest.mark.parametrize("err", [ComexioConnectionError("gone"), ComexioResponseError("busy", status=503)])
def test_an_unreachable_comexio_keeps_the_saved_session_and_reports_it_without_a_second_wait(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, err: Exception
) -> None:
    """Not logged out, just not answering: like a session of this run, no full login that waits for the same timeout."""
    client.is_logged_in.side_effect = err

    assert _login(comexio_api) is False

    keeper.forget.assert_not_called()
    keeper.remember.assert_not_called()
    client.login.assert_not_awaited()
    assert comexio_api.last_login_error == "connection"
    assert comexio_api._logged_in_client is None


def test_an_unreachable_comexio_offers_the_cookie_again_to_the_next_login_of_the_run(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    client.is_logged_in.side_effect = ComexioConnectionError("gone")

    assert _login(comexio_api) is False

    keeper.offer_again.assert_called_once_with(SAVED, HOST, USER)


@pytest.mark.parametrize("change", ["user", "client"])
def test_a_cookie_is_not_offered_again_once_the_settings_changed_during_the_check(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, change: str
) -> None:
    """A cookie of the old server must never be offered under the new host or user."""

    async def reconfigure_during_check() -> bool:
        if change == "user":
            comexio_api.username = "other"
        else:
            comexio_api._client = MagicMock()
        raise ComexioConnectionError("gone")

    client.is_logged_in.side_effect = reconfigure_during_check

    _login(comexio_api)

    keeper.offer_again.assert_not_called()


def test_a_cookie_jar_that_dropped_the_cookie_says_nothing_while_the_session_is_gone(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    comexio_api._closed = True
    client.restore_session_cookie.side_effect = RuntimeError("Session is closed")
    client.login.side_effect = ComexioConnectionError("gone")

    _login(comexio_api)

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and "taken over" in r.getMessage()]
    keeper.forget.assert_not_called()


@pytest.mark.parametrize("answer", ["expired", "data", "authentication", "certificate"])
def test_every_other_outcome_leaves_the_cookie_consumed(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, answer: str
) -> None:
    """Only a failed look at Comexio is offered again: an answer about the cookie settles it for this run."""
    if answer == "expired":
        client.is_logged_in.return_value = False
    elif answer == "data":
        client.is_logged_in.side_effect = ComexioDataError("neither")
    elif answer == "authentication":
        client.is_logged_in.side_effect = ComexioAuthenticationError("ended")
    else:
        client.is_logged_in.side_effect = ComexioCertificateMismatchError("x", expected="a" * 64, actual="b" * 64)

    _login(comexio_api)

    keeper.offer_again.assert_not_called()


def test_the_cookie_of_an_unreachable_comexio_is_checked_again_by_the_next_login(
    comexio_api: ComexioAPI, client: MagicMock, store: MagicMock
) -> None:
    """With the real keeper: the setup retry meets the same cookie and takes the session over, no full login."""
    comexio_api.session_keeper = _keeper(_stored(), store)
    client.is_logged_in.side_effect = [ComexioConnectionError("gone"), True]

    assert _login(comexio_api) is False
    assert _login(comexio_api) is True

    assert client.restore_session_cookie.await_count == 2
    client.login.assert_not_awaited()
    assert comexio_api._logged_in_client is client


def test_an_answer_that_tells_nothing_keeps_the_saved_session_and_the_full_login_follows(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    client.is_logged_in.side_effect = ComexioDataError("neither")

    assert _login(comexio_api) is True

    keeper.forget.assert_not_called()
    client.login.assert_awaited_once()


def test_an_ended_session_is_dropped_and_replaced_by_the_full_login(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    """The library raises this for a session Comexio ended: no reason to keep the cookie if the login then fails."""
    client.is_logged_in.side_effect = ComexioAuthenticationError("ended")

    assert _login(comexio_api) is True

    keeper.forget.assert_called_once_with()
    client.login.assert_awaited_once()


@pytest.mark.parametrize("err", [TypeError("x"), ValueError("x"), RuntimeError("x")])
def test_a_value_the_check_refuses_is_dropped(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, err: Exception
) -> None:
    client.is_logged_in.side_effect = err

    assert _login(comexio_api) is True

    keeper.forget.assert_called_once_with()


@pytest.mark.parametrize("failure", ["expired", "refused check", "dropped connection"])
def test_a_session_that_is_gone_says_nothing_about_the_saved_one(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, failure: str
) -> None:
    """Unload or Home Assistant stopping mid-start: aiohttp's refusal of a closed session must not cost the cookie."""
    comexio_api._closed = True
    if failure == "expired":
        client.is_logged_in.return_value = False
    elif failure == "refused check":
        client.is_logged_in.side_effect = RuntimeError("Session is closed")
    else:
        client.is_logged_in.side_effect = ComexioConnectionError("gone")
    client.login.side_effect = ComexioConnectionError("gone")

    _login(comexio_api)

    keeper.forget.assert_not_called()
    keeper.offer_again.assert_not_called()


def test_a_check_that_ended_with_the_session_is_no_unreachable_comexio(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    """The full login follows (and fails on the gone session itself); "connection" is not claimed by the check."""
    comexio_api._closed = True
    client.is_logged_in.side_effect = ComexioConnectionError("gone")

    _login(comexio_api)

    client.login.assert_awaited_once()


def test_another_certificate_than_the_pin_is_reported_by_the_full_login_as_before(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    mismatch = ComexioCertificateMismatchError("foreign", expected="a" * 64, actual="b" * 64)
    client.is_logged_in.side_effect = mismatch
    client.login.side_effect = mismatch

    assert _login(comexio_api) is False

    assert comexio_api.last_login_error == "certificate"
    keeper.forget.assert_not_called()


def test_refused_credentials_are_not_sent_again_through_the_saved_session(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    keeper.take.return_value = None
    client.login.side_effect = ComexioAuthenticationError("no")
    assert _login(comexio_api) is False
    assert comexio_api.last_login_error == "rejected"
    keeper.take.return_value = SAVED
    client.restore_session_cookie.reset_mock()

    assert _login(comexio_api) is False

    client.restore_session_cookie.assert_not_awaited()
    assert comexio_api.last_login_error == "rejected"


def test_a_full_login_saves_the_cookie_of_the_new_session(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    keeper.take.return_value = None

    assert _login(comexio_api) is True

    client.restore_session_cookie.assert_not_awaited()
    keeper.remember.assert_called_once_with(FRESH, HOST, USER)


def test_a_full_login_without_a_cookie_to_save_clears_the_saved_one(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock
) -> None:
    keeper.take.return_value = None
    client.session_cookie.return_value = None

    assert _login(comexio_api) is True

    keeper.forget.assert_called_once_with()
    keeper.remember.assert_not_called()


def test_without_a_keeper_every_login_is_a_full_one(comexio_api: ComexioAPI, client: MagicMock) -> None:
    assert comexio_api.session_keeper is None

    assert _login(comexio_api) is True

    client.restore_session_cookie.assert_not_awaited()
    client.login.assert_awaited_once()


@pytest.mark.parametrize("change", ["user", "client"])
def test_a_session_checked_while_the_settings_changed_is_not_used(
    comexio_api: ComexioAPI, client: MagicMock, keeper: MagicMock, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A reconfigure during the check: the cookie belongs to the old settings, so the full login decides (stubbed)."""

    async def reconfigure_during_check() -> bool:
        if change == "user":
            comexio_api.username = "other"
        else:
            comexio_api._client = MagicMock()
        return True

    client.is_logged_in.side_effect = reconfigure_during_check
    full_login = AsyncMock(return_value=False)
    monkeypatch.setattr(comexio_api, "_full_login", full_login)
    generation = comexio_api._login_generation

    assert _login(comexio_api) is False

    full_login.assert_awaited_once()
    keeper.forget.assert_not_called()
    assert comexio_api._logged_in_client is None
    assert comexio_api._login_generation == generation


@pytest.mark.parametrize("failure", ["unusable", "expired", "unreachable", "taken over", "unknown answer"])
def test_the_cookie_never_reaches_the_log(
    comexio_api: ComexioAPI,
    client: MagicMock,
    keeper: MagicMock,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    if failure == "unusable":
        client.restore_session_cookie.side_effect = ValueError(SAVED)
    elif failure == "expired":
        client.is_logged_in.return_value = False
    elif failure == "unreachable":
        client.is_logged_in.side_effect = ComexioConnectionError(SAVED)
    elif failure == "unknown answer":
        client.is_logged_in.side_effect = ComexioDataError(SAVED)
    caplog.set_level(logging.DEBUG)

    _login(comexio_api)

    assert SAVED not in caplog.text
    assert FRESH not in caplog.text


# --- the keeper itself -------------------------------------------------------------------------------------------


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    fake = MagicMock()
    fake.async_load = AsyncMock(return_value=None)
    fake.async_save = AsyncMock()
    monkeypatch.setattr(session_cookie, "session_cookie_store", lambda *_: fake)
    return fake


def _keeper(stored: Any, store: MagicMock) -> SessionKeeper:
    store.async_load.return_value = stored
    saved = SessionKeeper(MagicMock(), "entry")
    asyncio.run(saved.async_load())
    return saved


def _stored(**overrides: Any) -> dict[str, Any]:
    return {"cookie": SAVED, "host": HOST, "username": USER, **overrides}


def test_the_keeper_offers_the_saved_cookie_once(store: MagicMock) -> None:
    saved = _keeper(_stored(), store)

    assert saved.take(HOST, USER) == SAVED
    assert saved.take(HOST, USER) is None


@pytest.mark.parametrize(
    ("host", "user"), [("192.168.1.11", USER), (HOST, "other")], ids=["another host", "another admin user"]
)
def test_the_keeper_does_not_offer_a_cookie_issued_for_another_host_or_user(
    store: MagicMock, host: str, user: str
) -> None:
    assert _keeper(_stored(), store).take(host, user) is None


@pytest.mark.parametrize(
    "stored",
    [None, [], {}, _stored(cookie=None), _stored(cookie=""), _stored(cookie=123)],
    ids=["none", "list", "empty", "no cookie", "empty cookie", "number"],
)
def test_the_keeper_ignores_a_store_without_a_usable_cookie(store: MagicMock, stored: Any) -> None:
    assert _keeper(stored, store).take(HOST, USER) is None


def test_an_unreadable_store_costs_only_the_full_login(store: MagicMock, caplog: pytest.LogCaptureFixture) -> None:
    store.async_load.side_effect = OSError(SAVED)
    caplog.set_level(logging.DEBUG)

    saved = SessionKeeper(MagicMock(), "entry")
    asyncio.run(saved.async_load())

    assert saved.take(HOST, USER) is None
    assert SAVED not in caplog.text


def test_a_cookie_offered_again_is_taken_once_more_and_only_for_its_host_and_user(store: MagicMock) -> None:
    saved = _keeper(_stored(), store)
    assert saved.take(HOST, USER) == SAVED

    saved.offer_again(SAVED, HOST, USER)

    assert saved.take("192.168.1.11", USER) is None


def test_a_cookie_is_offered_again_only_once_per_run(store: MagicMock) -> None:
    """An outage costs one more check, not one per login."""
    saved = _keeper(_stored(), store)
    assert saved.take(HOST, USER) == SAVED
    saved.offer_again(SAVED, HOST, USER)
    assert saved.take(HOST, USER) == SAVED

    saved.offer_again(SAVED, HOST, USER)

    assert saved.take(HOST, USER) is None


def test_remember_saves_soon_with_host_and_user(store: MagicMock) -> None:
    saved = _keeper(None, store)

    saved.remember(FRESH, HOST, USER)

    store.async_delay_save.assert_called_once()
    assert store.async_delay_save.call_args.args[0]() == {"cookie": FRESH, "host": HOST, "username": USER}
    assert store.async_delay_save.call_args.args[1] == session_cookie._SAVE_DELAY_SEC


def test_forget_saves_an_empty_record_and_nothing_is_offered_afterwards(store: MagicMock) -> None:
    saved = _keeper(_stored(), store)

    saved.forget()

    store.async_delay_save.assert_called_once()
    assert store.async_delay_save.call_args.args[0]() == {}
    assert store.async_delay_save.call_args.args[1] == session_cookie._SAVE_DELAY_SEC
    assert saved.take(HOST, USER) is None


def test_the_store_is_private_versioned_and_keyed_by_the_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The file holds a credential-equivalent: only its owner may read it (the key is also what the removal deletes)."""
    created = MagicMock()
    monkeypatch.setattr(session_cookie, "Store", created)
    hass = MagicMock()

    session_cookie.session_cookie_store(hass, "entry-1")

    created.assert_called_once_with(hass, 1, "comexio_session_entry-1", private=True)


def test_flush_writes_what_the_delayed_save_still_holds(store: MagicMock) -> None:
    saved = _keeper(None, store)
    saved.remember(FRESH, HOST, USER)

    asyncio.run(saved.async_flush())

    store.async_save.assert_awaited_once_with({"cookie": FRESH, "host": HOST, "username": USER})


def test_flush_writes_nothing_when_nothing_changed(store: MagicMock) -> None:
    saved = _keeper(_stored(), store)

    asyncio.run(saved.async_flush())

    store.async_save.assert_not_awaited()


def test_a_flush_that_fails_is_a_warning_with_the_class_only(
    store: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """The unload must go on, and the error text (which may quote the value) stays out of the log."""
    store.async_save.side_effect = OSError(FRESH)
    saved = _keeper(None, store)
    saved.remember(FRESH, HOST, USER)
    caplog.set_level(logging.DEBUG)

    asyncio.run(saved.async_flush())

    assert "OSError" in caplog.text
    assert FRESH not in caplog.text


def test_a_flush_after_forget_writes_the_empty_record(store: MagicMock) -> None:
    saved = _keeper(_stored(), store)
    saved.forget()

    asyncio.run(saved.async_flush())

    store.async_save.assert_awaited_once_with({})


def test_the_session_that_replaced_an_expired_one_is_what_the_keeper_holds_in_the_end(
    comexio_api: ComexioAPI, client: MagicMock, store: MagicMock
) -> None:
    """The real keeper through login(): forget (expired) and then remember (full login) leave the new cookie."""
    keeper = _keeper(_stored(), store)
    comexio_api.session_keeper = keeper
    client.is_logged_in.return_value = False

    assert _login(comexio_api) is True

    asyncio.run(keeper.async_flush())
    store.async_save.assert_awaited_once_with({"cookie": FRESH, "host": HOST, "username": USER})
