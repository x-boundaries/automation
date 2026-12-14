"""The sign-in alert: one closed event to the n8n webhook on this PC.

When a session ends, the run latches and sends one event. n8n turns it into
the email "<portal> needs you to sign in again" through the shared XB Ops
Alert Email sub-workflow (system COURIER); the email's words are fixed lines
in that workflow, chosen by code and reason. The event carries only codes,
the latch's date, the masked account (last 3 characters, from the config) and
the portal's display name, never page text, a token or the account itself.

The webhook is on loopback only (the config refuses any other address). Its
Header Auth secret is read from a Windows Credential Manager entry at send
time and never printed, logged or kept.
"""

from __future__ import annotations

from datetime import date
import json
from typing import Any, Callable, Protocol
import urllib.error
import urllib.request

from .config import AlertSettings
from .errors import LATCH_CODES, SIGN_IN_REASONS

ALERT_SCHEMA = "xb.courier.sign_in_alert.v1"
ALERT_EVENT = "sign_in_needed"
PAYLOAD_KEYS = ("schema", "event", "code", "reason", "since", "account", "portal")
USER_AGENT = "xb-courier-statement-downloader"
# The reason a wrong-account latch carries in the event.
WRONG_ACCOUNT_REASON = "wrong_account"


def build_payload(code: str, reason: str, since: date, account: str, portal: str) -> dict[str, str]:
    """The event, keys in contract order. Raises ValueError outside the closed lists."""

    if code not in LATCH_CODES:
        raise ValueError("code")
    allowed = SIGN_IN_REASONS if code == "LL_SIGN_IN_NEEDED" else (WRONG_ACCOUNT_REASON,)
    if reason not in allowed:
        raise ValueError("reason")
    return {"schema": ALERT_SCHEMA, "event": ALERT_EVENT, "code": code, "reason": reason,
            "since": since.isoformat(), "account": account, "portal": portal}


class AlertSender(Protocol):
    def send(self, payload: dict[str, str]) -> str:
        """'sent', 'send_failed' or 'disabled'. Never raises."""


class CredentialReader(Protocol):
    def __call__(self, target: str) -> str | None:
        """The secret of a generic Credential Manager entry, or None."""


def read_windows_credential(target: str) -> str | None:
    """The secret of a generic Windows Credential Manager entry (CredReadW), or
    None when it is missing or unreadable. The value stays in memory."""

    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:  # pragma: no cover - not Windows
        return None

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                    ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    except (AttributeError, OSError):  # pragma: no cover - not Windows
        return None
    advapi32.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.POINTER(ctypes.POINTER(CREDENTIAL)))
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = (ctypes.c_void_p,)
    pointer = ctypes.POINTER(CREDENTIAL)()
    if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pointer)):  # CRED_TYPE_GENERIC
        return None
    try:
        blob = ctypes.string_at(pointer.contents.CredentialBlob, pointer.contents.CredentialBlobSize)
    finally:
        advapi32.CredFree(pointer)
    for encoding in ("utf-16-le", "utf-8"):
        try:
            secret = blob.decode(encoding)
        except UnicodeDecodeError:
            continue
        if secret and secret.isprintable():
            return secret
    return None


def post_json(url: str, headers: dict[str, str], body: bytes, timeout: int) -> int:
    """POST without following redirects; returns the HTTP status."""

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return int(error.code)


Transport = Callable[[str, dict[str, str], bytes, int], int]


class WebhookAlertSender:
    """Sends the event to the loopback n8n webhook with its Header Auth secret."""

    def __init__(self, settings: AlertSettings, credential_reader: CredentialReader = read_windows_credential,
                 transport: Transport = post_json) -> None:
        self._settings = settings
        self._read_credential = credential_reader
        self._transport = transport

    def send(self, payload: dict[str, str]) -> str:
        settings = self._settings
        if not settings.enabled:
            return "disabled"
        try:
            if tuple(payload) != PAYLOAD_KEYS:
                return "send_failed"
            secret = self._read_credential(settings.credential_target)
            if not secret:
                return "send_failed"
            body = json.dumps(payload, ensure_ascii=True).encode("ascii")
            headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT,
                       settings.auth_header_name: secret}
            status = self._transport(settings.webhook_url, headers, body, settings.timeout_seconds)
        except Exception:  # noqa: BLE001 - a network, credential or alert bug never changes the run's result
            return "send_failed"
        return "sent" if 200 <= status < 300 else "send_failed"
