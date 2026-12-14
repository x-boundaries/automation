"""SessionMeter: how long the saved sign-in may last, read from the profile offline.

The session's life is set by the portal's server and is not known in advance,
so ``session-info`` and the sign-in console read these numbers (numbers and
dates only, never a cookie name or value, a token or any other text):

* the portal's cookies: how many there are, how many end with the browser
  session, and the earliest and latest expiry date (UTC). Read from the
  profile's cookie database, host and expiry columns only, while no browser
  has the profile open;
* the page's own storage record: ``client_expires_in`` (seconds) and the age of
  ``login_timestamp`` (hours), read by a script in a headless browser on the
  portal's origin. Every request that browser makes is answered locally (the
  page) or refused (everything else), so the portal is never contacted and its
  own script never runs. The script returns the two numbers only.

A number the profile does not hold is ``null``; a part that cannot be read
says ``"unreadable"``. Neither stops anything.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import time
from typing import Any, Callable, Protocol

from .config import Config

COOKIE_FILES = ("Default/Network/Cookies", "Default/Cookies")
_CHROME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
_BLANK_PAGE = "<!doctype html><title>session numbers</title>"

# Reads every storage record of the origin and keeps only the two numbers, from
# the record itself or one level inside it. Nothing else leaves the page.
_STORAGE_NUMBERS_JS = """() => {
  const out = {client_expires_in: null, login_timestamp: null};
  const take = (obj) => {
    if (!obj || typeof obj !== 'object') return;
    for (const name of Object.keys(out)) {
      if (out[name] === null && Number.isFinite(obj[name])) out[name] = obj[name];
    }
  };
  for (let i = 0; i < localStorage.length; i++) {
    let value;
    try { value = JSON.parse(localStorage.getItem(localStorage.key(i))); } catch (e) { continue; }
    take(value);
    if (value && typeof value === 'object') Object.values(value).forEach(take);
  }
  return out;
}"""


class StorageReader(Protocol):
    def __call__(self, config: Config, profile: Path) -> dict[str, Any]:
        """{"client_expires_in": number|None, "login_timestamp": number|None}; raises on failure."""


def portal_cookie(host_key: str, host: str) -> bool:
    """True when a cookie stored for ``host_key`` is sent to the portal host."""

    domain = host_key.lstrip(".").lower()
    return bool(domain) and (host == domain or host.endswith("." + domain))


def read_cookie_expiries(profile: Path, host: str) -> dict[str, Any]:
    path = next((profile / name for name in COOKIE_FILES if (profile / name).is_file()), None)
    if path is None:
        return {"count": 0, "session_only": 0, "earliest_expiry": None, "latest_expiry": None}
    try:
        uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute("SELECT host_key, has_expires, expires_utc FROM cookies").fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return {"count": "unreadable"}
    ours = [(bool(has), int(expires or 0)) for key, has, expires in rows
            if isinstance(key, str) and portal_cookie(key, host)]
    days = sorted((_CHROME_EPOCH + timedelta(microseconds=expires)).date().isoformat()
                  for has, expires in ours if has and expires > 0)
    return {"count": len(ours), "session_only": sum(1 for has, _ in ours if not has),
            "earliest_expiry": days[0] if days else None, "latest_expiry": days[-1] if days else None}


def read_storage_numbers(config: Config, profile: Path) -> dict[str, Any]:
    """The two numbers from the origin's storage; the portal is never contacted."""

    from playwright.sync_api import sync_playwright

    origin = config.url("/")

    def answer_locally(route: Any) -> None:
        request = route.request
        if request.is_navigation_request() and request.url == origin:
            route.fulfill(status=200, content_type="text/html", body=_BLANK_PAGE)
        else:
            route.abort()

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(profile), channel="chromium", headless=True,
                                                       service_workers="block")
        try:
            context.route("**/*", answer_locally)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(origin, wait_until="domcontentloaded")
            numbers = page.evaluate(_STORAGE_NUMBERS_JS)
        finally:
            context.close()
    return {name: numbers.get(name) if isinstance(numbers.get(name), (int, float)) else None
            for name in ("client_expires_in", "login_timestamp")}


class SessionMeter:
    def __init__(self, config: Config, *, storage_reader: StorageReader = read_storage_numbers,
                 clock: Callable[[], float] = time.time) -> None:
        self._config = config
        self._storage_reader = storage_reader
        self._clock = clock

    def read(self, profile: Path) -> dict[str, Any]:
        """Call only while holding the run lock (no browser has the profile open)."""

        numbers: dict[str, Any] = {"cookies": read_cookie_expiries(profile, self._config.host)}
        try:
            storage = self._storage_reader(self._config, profile)
        except Exception:
            numbers["storage"] = "unreadable"
            return numbers
        stamp = storage.get("login_timestamp")
        age = None
        if isinstance(stamp, (int, float)) and stamp > 0:
            age = round(max(0.0, self._clock() - stamp / 1000) / 3600, 1)
        numbers["storage"] = {"client_expires_in": storage.get("client_expires_in"), "signed_in_hours_ago": age}
        return numbers
