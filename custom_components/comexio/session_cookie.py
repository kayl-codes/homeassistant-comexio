"""The admin session of Comexio, kept across restarts so a start does not have to log in again.

A full RSA login takes about 4.7 s (measured 2026-12-18), the check whether a session is still valid about 0.1 s.
Comexio keeps a session for hours at least (the cookie is a session cookie, the server expires it on its own), so
the cookie of the last login is saved in a store of the entry and offered to the next login, which asks Comexio
once whether it still holds (``ComexioAPI._restore_saved_session``) and falls back to the full login if not.

The cookie is as good as the admin password for as long as the session lasts: it is never logged, notified, put in
a repair or a diagnostic, and the store is deleted with the entry. It is bound to the host and the admin user it
was issued for; a reconfigure to another Comexio or another user leaves it unused.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

_SAVE_DELAY_SEC = 2
_KEY_COOKIE = "cookie"
_KEY_HOST = "host"
_KEY_USERNAME = "username"


def session_cookie_store(hass: HomeAssistant, entry_id: str) -> Store:
    """The store of an entry's saved session, removed with the entry; ``private``: only its owner can read the file."""
    return Store(hass, 1, f"{DOMAIN}_session_{entry_id}", private=True)


class SessionKeeper:
    """The saved admin session cookie of one entry: loaded at setup, offered once, replaced after a full login."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store = session_cookie_store(hass, entry_id)
        self._saved: dict[str, Any] | None = None
        self._pending: dict[str, Any] | None = None
        self._offered_again = False

    async def async_load(self) -> None:
        """Read the store. A store that cannot be read only costs the full login, so it never fails the setup."""
        try:
            stored = await self._store.async_load()
        except (OSError, HomeAssistantError) as err:
            _LOGGER.warning("The saved Comexio session could not be read (%s), logging in anew", type(err).__name__)
            return
        if isinstance(stored, dict):
            self._saved = stored

    def take(self, host: str, username: str) -> str | None:
        """The saved cookie if it belongs to this host and admin user; offered once per start."""
        saved, self._saved = self._saved, None
        if saved is None:
            return None
        cookie = saved.get(_KEY_COOKIE)
        if not isinstance(cookie, str) or not cookie:
            return None
        if saved.get(_KEY_HOST) != host or saved.get(_KEY_USERNAME) != username:
            return None
        return cookie

    def offer_again(self, cookie: str, host: str, username: str) -> None:
        """Offer a cookie taken but not tried to an end (Comexio was unreachable) to the next login, once per run.

        Once, so an outage costs at most one more check, one more warning and no cookie kept for good.
        """
        if self._offered_again:
            return
        self._offered_again = True
        self._saved = {_KEY_COOKIE: cookie, _KEY_HOST: host, _KEY_USERNAME: username}

    @callback
    def remember(self, cookie: str, host: str, username: str) -> None:
        """Save the cookie of a login that just succeeded for this host and user (written soon, not at once)."""
        self._pending = {_KEY_COOKIE: cookie, _KEY_HOST: host, _KEY_USERNAME: username}
        self._store.async_delay_save(self._data, _SAVE_DELAY_SEC)

    @callback
    def forget(self) -> None:
        """Drop the saved cookie (Comexio no longer knows it, or the login that made it is gone)."""
        self._saved = None
        self._pending = {}
        self._store.async_delay_save(self._data, _SAVE_DELAY_SEC)

    def _data(self) -> dict[str, Any]:
        return self._pending or {}

    async def async_flush(self) -> None:
        """Write what a delayed save still holds (the entry is unloading; a reload builds a new keeper)."""
        if self._pending is None:
            return
        try:
            await self._store.async_save(self._data())
        except (OSError, HomeAssistantError) as err:
            _LOGGER.warning("The Comexio session could not be saved (%s)", type(err).__name__)
