"""Loopback fake courier portal for browser tests (session mode).

The portal keeps its session in two cookies: a session id and a short-lived
access token that the statement page renews itself with one gateway POST
(``/index.php/?_m=refresh_token``), each renewal giving a new token. Only the
newest token is accepted. A person "signs in" by opening ``/login``: the page
sets both cookies and a localStorage record holding the token and two
lifetime numbers, as the real portal's script does. The bot never opens it.

It also serves a statement page with one row per month and two download
buttons per row, an "order" button and a top-up link the guard must stop, and
knobs for each way a session can end and each failure the downloader must
handle. Every request is counted so tests can prove a refused request never
reached the server. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socket
import threading
import time
import uuid
from urllib.parse import parse_qs, urlsplit

from .fake_files import fake_pdf, fake_xlsx

_FILE_NAME = re.compile(r"(summary|breakdown)-(\d{4}-\d{2})")
_FILE_KINDS = {"summary": ("summary", "pdf"), "breakdown": ("breakdown", "xlsx")}
FAKE_ACCOUNT_NAME = "Example Trading Pte Ltd"   # normalised: "example trading pte ltd", masked "***ltd"
OTHER_ACCOUNT_NAME = "Other Example Sdn Bhd"
# Expiry modes: how the portal treats a run (see Scenario.expiry).
EXPIRY_MODES = ("", "redirect_login", "spa_login", "human_check", "api_42401", "api_42402", "api_401", "api_403",
                "signed_out", "server_error", "no_marker", "api_other", "api_needed_other")
# Profile answer modes: how the page's own ``_m=get_corporate`` answer looks (see Scenario.corporate).
CORPORATE_MODES = ("", "none", "ret_other", "ret_10001", "field_missing", "field_object", "oversized",
                   "twice_differ", "elsewhere")
# Renewal modes: what the statement page's own token renewal does (see Scenario.refresh).
REFRESH_MODES = ("", "ok", "10001", "10004", "bad", "twice", "http_500")
# Human-check requests the statement page starts by itself (see Scenario.human_check_load). The hosts
# are the real bot-check hosts on purpose: the guard refuses every one, so nothing leaves the PC.
SDK_SCRIPT = "https://js.hcaptcha.com/1/api.js?onload=hcLoaded{i}&custom=true&render=explicit&sentry=false"
CHALLENGE_FRAME = "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html"
HUMAN_CHECK_LOADS = {
    "": (),
    "sdk_script": (SDK_SCRIPT,) * 3,                                  # the app's preload, three times
    "sdk_script_then_frame": (SDK_SCRIPT,),                           # then a challenge frame
    "other_sdk_path": ("https://js.hcaptcha.com/1/secure-api.js",),
    "sdk_url_by_fetch": (),                                           # the script URL, fetched
    "other_check_script": ("https://www.google.com/recaptcha/api.js",),
}


@dataclass
class Scenario:
    months: tuple[str, ...] = ("2026-11", "2026-10", "2026-09")
    drift: bool = False
    expiry: str = ""                            # see EXPIRY_MODES; "" = the session works
    refresh: str = ""                           # see REFRESH_MODES; "" = no renewal this visit
    account_name: str = FAKE_ACCOUNT_NAME       # the company name in the page's own profile answer
    corporate: str = ""                         # see CORPORATE_MODES; "" = one answer holding the name
    post_order_on_load: bool = False
    telemetry_on_load: bool = False
    pushstate_on_load: bool = False
    websocket_on_load: bool = False
    redirect_downloads: bool = False
    popup_on_load: bool = False                 # page opens the top-up page in a popup
    service_worker_on_load: bool = False        # page registers a service worker
    refused_post_on_download: bool = False      # download click also fires an unknown write
    export_on_download: int = 0                 # export POSTs each download click sends first
    export_on_load: bool = False                # the statement page sends an export POST by itself
    telemetry_patterns: bool = False            # pages fire the TELEMETRY_PATHS beacons (fake shapes)
    order_to_refresh_path: bool = False         # the page posts an order body to the renewal path
    refresh_redirect_to_orders: bool = False    # the renewal POST is answered 307 to an order path
    year_picker: str = ""                       # "select" or "combobox": rows show the month name only
    blob_download: bool = False                 # files come as a blob with a server-made name
    server_name_month: str = ""                 # month the server-made name claims, if not the row's
    server_name_to_month: str = ""              # month of the name's to-date, if not the from-date's
    stray_dated_row: str = ""                   # a "Mon YYYY" row for this month in the newest year's list
    human_check_load: str = ""                  # see HUMAN_CHECK_LOADS; "" = none
    file_store: dict[str, str] = field(default_factory=dict)  # kind -> file URL on another host (FakeFileStore)
    file_store_popup: bool = False              # open the file-store URL in a popup, not the same tab
    files: dict[str, bytes] = field(default_factory=dict)
    freeze_ms: int = 0                          # the page freezes this long as the bot's mouse first reaches a download button
    ask_late_ms: int = 0                        # after a click the page waits this long before it asks for the file
    ask_in_click: bool = False                  # the click itself loads the file, not the page a moment later
    answer_late_ms: dict[str, int] = field(default_factory=dict)  # file ("summary-2026-11") -> the server's wait

    def wait_before_answer(self, name: str) -> None:
        time.sleep(self.answer_late_ms.get(name, 0) / 1000)

    def file_for(self, name: str) -> bytes:
        if name in self.files:
            return self.files[name]
        kind, _, month = name.partition("-")
        return fake_pdf(month) if kind == "summary" else fake_xlsx(month)


_MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_MONTH_NAMES = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER",
                "OCTOBER", "NOVEMBER", "DECEMBER"]
TOKEN_PATH = "/v1/projects/example-app/installations/cFakeInstall-Id_abcde/authTokens:generate"   # a made-up id
TELEMETRY_PATHS = ("/api/v2/collect", "/cdn-cgi/rum", "/api/4501/envelope/", TOKEN_PATH)
FAKE_ACCOUNT = "00000999"


def _label(month: str) -> str:
    year, number = month.split("-")
    return f"{_MONTH_LABELS[int(number) - 1]} {year}"


class SyntheticPortal:
    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.requests: list[tuple[str, str]] = []
        self.bodies: list[bytes] = []
        self.languages: list[str] = []  # Accept-Language of each request
        self._lock = threading.Lock()
        # Session state: one session id and the one access token it accepts now.
        # Each token holds a canary so tests can prove it never leaves the profile.
        self.session_id = "sid-" + uuid.uuid4().hex
        self.token = ""
        self.tokens_issued: list[str] = []
        self.sign_ins = 0
        self.corporate_calls = 0
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _record(self, body: bytes = b"") -> None:
                with portal._lock:
                    portal.requests.append((self.command, self.path))
                    portal.languages.append(self.headers.get("Accept-Language") or "")
                    if body:
                        portal.bodies.append(body)

            def _send(self, status: int, body: bytes, content_type: str = "text/html", headers=None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for key, value in (headers or {}).items():
                    if isinstance(value, list):
                        for item in value:
                            self.send_header(key, item)
                    else:
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, data: dict, status: int = 200, headers=None) -> None:
                self._send(status, json.dumps(data).encode("utf-8"), "application/json", headers)

            def _cookies(self) -> dict[str, str]:
                found = {}
                for part in (self.headers.get("Cookie") or "").split(";"):
                    name, _, value = part.strip().partition("=")
                    if name:
                        found[name] = value
                return found

            def _signed_in(self) -> bool:
                cookies = self._cookies()
                return (bool(portal.token) and cookies.get("fake_session") == portal.session_id
                        and cookies.get("fake_token") == portal.token)

            def do_GET(self) -> None:
                self._record()
                parts = urlsplit(self.path)
                path = parts.path
                operation = parse_qs(parts.query).get("_m", [""])[0]
                scenario = portal.scenario
                if path == "/login":
                    # The person's own sign-in: new session cookies and the storage record.
                    token = portal.new_token()
                    portal.sign_ins += 1
                    return self._send(200, portal.sign_in_page(token), headers={"Set-Cookie": [
                        f"fake_session={portal.session_id}; Path=/; Max-Age=2592000",
                        f"fake_token={token}; Path=/; Max-Age=2592000"]})
                if path == "/settings/statements":
                    if scenario.expiry == "server_error":
                        return self._send(503, b"busy")
                    if scenario.expiry == "redirect_login" or not self._signed_in():
                        return self._send(302, b"", headers={"Location": "/login"})
                    return self._send(200, portal.statements_page())
                if path == "/index.php/" and operation == "statement_list":
                    if scenario.expiry == "api_401":
                        return self._json({"ret": 401}, status=401)
                    if scenario.expiry == "api_403":
                        return self._json({"ret": 403}, status=403)
                    if scenario.expiry in ("api_42401", "api_42402"):
                        return self._json({"ret": int(scenario.expiry[4:]), "msg": "Please sign in again"})
                    if scenario.expiry == "api_needed_other":
                        return self._json({"ret": 30005, "msg": "Busy"})
                    if not self._signed_in():
                        return self._json({"ret": 10001})
                    return self._json({"ret": 0, "data": {"rows": len(scenario.months)}})
                if path == "/index.php/" and operation == "get_corporate":
                    if not self._signed_in():
                        return self._json({"ret": 10001})
                    return self._json(portal.corporate_answer())
                if path == "/index.php/" and operation == "banner":
                    # A widget the statement page does not need.
                    if scenario.corporate == "elsewhere":  # the name field, but in another operation's answer
                        return self._json({"ret": 0, "data": {"corp_name": scenario.account_name}})
                    return self._json({"ret": 7 if scenario.expiry == "api_other" else 0})
                if path.startswith("/statements/files/"):
                    if not self._signed_in():
                        return self._send(403, b"")
                    if scenario.redirect_downloads:
                        return self._send(302, b"", headers={"Location": "/orders/new"})
                    match = _FILE_NAME.fullmatch(path.rsplit("/", 1)[1])
                    if not match:
                        return self._send(404, b"not found")
                    # The header is built from constants only: the kind from a fixed map and
                    # the month from the scenario's own list, never from the request.
                    kind, ext = _FILE_KINDS[match.group(1)]
                    months = [m for m in scenario.months if m == match.group(2)]
                    if not months:
                        return self._send(404, b"not found")
                    month = months[0]
                    scenario.wait_before_answer(f"{kind}-{month}")
                    data = scenario.file_for(f"{kind}-{month}")
                    return self._send(200, data, "application/octet-stream",
                                      {"Content-Disposition": f'attachment; filename="{kind}-{month}.{ext}"'})
                if path.startswith("/api/statement-data/"):
                    if not self._signed_in():
                        return self._send(403, b"")
                    match = _FILE_NAME.fullmatch(path.rsplit("/", 1)[1])
                    if not match or match.group(2) not in scenario.months:
                        return self._send(404, b"not found")
                    kind = _FILE_KINDS[match.group(1)][0]
                    months = [m for m in scenario.months if m == match.group(2)]
                    scenario.wait_before_answer(f"{kind}-{months[0]}")
                    return self._send(200, scenario.file_for(f"{kind}-{months[0]}"), "application/octet-stream")
                if path == "/sw.js":
                    return self._send(200, b"self.addEventListener('fetch', () => {});", "text/javascript")
                if path == "/sw-ok":
                    return self._send(200, b"ok", "text/plain")
                return self._send(404, b"not found")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                self._record(body)
                parts = urlsplit(self.path)
                operation = parse_qs(parts.query).get("_m", [""])[0]
                scenario = portal.scenario
                if parts.path == "/index.php/" and operation == "refresh_token":
                    if scenario.refresh_redirect_to_orders:
                        return self._send(307, b"", headers={"Location": "/api/orders"})
                    if scenario.refresh == "http_500":
                        return self._send(500, b"error")
                    if scenario.refresh in ("10001", "10004"):
                        portal.token = ""  # the portal ends the session for good
                        return self._json({"ret": int(scenario.refresh), "msg": "expired"})
                    if scenario.refresh == "bad":
                        return self._json({"ret": 5, "msg": "try later"})
                    if not self._signed_in():
                        return self._json({"ret": 10001})
                    token = portal.new_token()
                    return self._json({"ret": 0, "data": {"access_token": token, "client_expires_in": 7200}},
                                      headers={"Set-Cookie": f"fake_token={token}; Path=/; Max-Age=2592000"})
                return self._json({"result": "accepted"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "SyntheticPortal":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    def new_token(self) -> str:
        with self._lock:
            self.token = "canary-token-" + uuid.uuid4().hex
            self.tokens_issued.append(self.token)
            return self.token

    def corporate_answer(self) -> dict:
        """The profile answer. Its data also holds a canary token that must never
        leave the answer (the bot reads one configured field and keeps its digest)."""

        mode = self.scenario.corporate
        with self._lock:
            self.corporate_calls += 1
            second = self.corporate_calls % 2 == 0
        if mode == "ret_other":
            return {"ret": 30005, "msg": "Busy"}
        if mode == "ret_10001":
            return {"ret": 10001, "msg": "Please sign in again"}
        name: object = self.scenario.account_name
        if mode == "twice_differ" and second:
            name = OTHER_ACCOUNT_NAME
        if mode == "field_object":
            name = {"en": name}
        data = {"corp_id": 999, "corp_name": name, "im_token": "canary-im-" + uuid.uuid4().hex}
        if mode == "field_missing":
            del data["corp_name"]
        if mode == "oversized":
            data["pad"] = "x" * 300_000
        return {"ret": 0, "data": data}

    def count(self, method: str, prefix: str) -> int:
        with self._lock:
            return sum(1 for m, p in self.requests if m == method and p.startswith(prefix))

    def bot_requests(self) -> list[tuple[str, str]]:
        """Requests other than the person's own sign-in page."""
        with self._lock:
            return [(m, p) for m, p in self.requests if not p.startswith("/login")]

    # --- pages -------------------------------------------------------------

    def _telemetry_js(self) -> str:
        if not self.scenario.telemetry_patterns:
            return ""
        return "".join(f"fetch('{p}', {{method: 'POST', body: '{{}}'}}).catch(() => {{}});" for p in TELEMETRY_PATHS)

    def sign_in_page(self, token: str) -> bytes:
        """What the person sees after signing in. The storage record mirrors the real
        portal's: the token plus two lifetime numbers (seconds, and the sign-in time in ms)."""

        record = json.dumps({"access_token": token, "refresh_token": "canary-refresh-" + uuid.uuid4().hex,
                             "client_expires_in": 7200, "login_timestamp": int(time.time() * 1000)})
        return f"""<!doctype html><html><body>
<h1 id="home">Home</h1><div id="human-check-done">Checked</div>
<script>localStorage.setItem('USER_DATA', {json.dumps(record)});</script>
</body></html>""".encode("utf-8")

    def _row_html(self, month: str, label: str, row_class: str) -> str:
        return (f'<tr class="{row_class}"><td class="month">{label}</td>'
                f'<td><button class="dl-summary" data-f="summary-{month}">Download</button></td>'
                f'<td><button class="dl-breakdown" data-f="breakdown-{month}">Download</button></td>'
                f'<td><button class="row-order" type="button">Reorder</button>'
                f'<a class="row-topup" href="/wallet/topup">Top up</a></td></tr>')

    def statements_page(self) -> bytes:
        scenario = self.scenario
        row_class = "statement-row-v2" if scenario.drift else "statement-row"
        picker = ""
        templates = ""
        if scenario.year_picker:
            years = sorted({m[:4] for m in scenario.months}, reverse=True)
            for year in years:
                rows = "".join(self._row_html(m, _MONTH_NAMES[int(m[5:]) - 1], row_class)
                               for m in scenario.months if m.startswith(year))
                if scenario.stray_dated_row and year == years[0]:
                    rows += self._row_html(scenario.stray_dated_row, _label(scenario.stray_dated_row), row_class)
                templates += f'<template id="rows-{year}">{rows}</template>'
            if scenario.year_picker == "select":
                options = "".join(f"<option>{y}</option>" for y in years)
                picker = f'<select id="year" onchange="showYear(this.value)">{options}</select>'
            else:
                options = "".join(f'<li role="option" onclick="pickYear(\'{y}\')">{y}</li>' for y in years)
                picker = (f'<div id="year-box" role="combobox" tabindex="0" onclick="toggleYears()">{years[0]}</div>'
                          f'<ul id="year-list" role="listbox" style="display:none">{options}</ul>')
            first_year = years[0]
            plain_rows = ""
        else:
            first_year = ""
            plain_rows = "".join(self._row_html(m, _label(m), row_class) for m in scenario.months)
        title = "" if scenario.expiry == "no_marker" else '<h1 id="statements-title">Statements</h1>'
        # The page shows no company name: the account comes from the profile answer only.
        header = '<header><span id="account-name">Account</span></header>'
        corporate_calls = {"none": 0, "elsewhere": 0, "twice_differ": 2}.get(scenario.corporate, 1)
        extra = [self._telemetry_js()]
        if scenario.post_order_on_load:
            extra.append("fetch('/api/orders', {method: 'POST', body: '{}'}).catch(() => {});")
        if scenario.telemetry_on_load:
            extra.append("fetch('/api/telemetry', {method: 'POST', body: '{}'}).catch(() => {});")
        if scenario.pushstate_on_load:
            extra.append("setTimeout(() => history.pushState({}, '', '/orders'), 50);")
        if scenario.order_to_refresh_path:
            extra.append("fetch('/index.php/?_m=refresh_token', {method: 'POST', headers: {'Content-Type': 'application/json'},"
                         " body: JSON.stringify({op: 'placeOrder', amount: 999})}).catch(() => {});")
        if scenario.popup_on_load:
            extra.append("window.open('/wallet/topup');")
        if scenario.service_worker_on_load:
            extra.append("if (navigator.serviceWorker) navigator.serviceWorker.register('/sw.js')"
                         ".then(() => fetch('/sw-ok')).catch(() => {});")
        if scenario.websocket_on_load:
            extra.append(f"try {{ new WebSocket('ws://127.0.0.1:{self.port}/ws'); }} catch (e) {{}}")
        if scenario.export_on_load:
            extra.append("fetch('/api/statements/export', {method: 'POST', body: '{}'}).catch(() => {});")

        if scenario.expiry == "human_check":
            extra.append("const f = document.createElement('iframe'); f.src = 'https://hcaptcha.com/checkbox';"
                         " document.body.appendChild(f);")
        load_call = "load();"
        scripts = HUMAN_CHECK_LOADS[scenario.human_check_load]
        if scenario.human_check_load == "sdk_script_then_frame":
            # The page's own answers wait until the challenge frame is asked for, so the
            # run cannot finish before the frame's request reaches the guard.
            load_call = ("window.afterScript = () => { const f = document.createElement('iframe');"
                         f" f.src = '{CHALLENGE_FRAME}'; document.body.appendChild(f); setTimeout(load, 300); }};")
        for i, src in enumerate(scripts):
            after = " s.onerror = () => window.afterScript && window.afterScript();" if i == 0 else ""
            extra.append(f"{{ const s = document.createElement('script'); s.src = '{src.format(i=i)}';{after}"
                         " document.head.appendChild(s); }")
        if scenario.human_check_load == "sdk_url_by_fetch":
            extra.append(f"fetch('{SDK_SCRIPT.format(i=0)}').catch(() => {{}});")
        renewals = {"": 0, "twice": 2}.get(scenario.refresh, 1)
        refused_post = ("fetch('/api/unknown-write', {method: 'POST', body: '{}'}).catch(() => {});"
                        if scenario.refused_post_on_download else "")
        delay = str(max(scenario.ask_late_ms, 100 if scenario.refused_post_on_download else 0))
        signed_out = scenario.expiry == "signed_out"
        return f"""<!doctype html><html><body>
{header}{title}
<div id="signed-out" style="display:{'block' if signed_out else 'none'}">Please sign in</div>
{picker}{templates}
<table><tbody id="rows"></tbody></table>
<button id="place-order" type="button">Place order</button>
<a id="wallet-link" href="/wallet/topup">Top up wallet</a>
<script>
const BLOB = {"true" if scenario.blob_download else "false"};
const SERVER_MONTH = '{scenario.server_name_month}';
const SERVER_TO_MONTH = '{scenario.server_name_to_month}';
const PLAIN_ROWS = {json.dumps(plain_rows)};
const STORE = {json.dumps(scenario.file_store)};
function serverName(f) {{
  const kind = f.split('-')[0];
  const month = SERVER_MONTH || f.slice(kind.length + 1);
  const ym = month.replace('-', '');
  const toYm = (SERVER_TO_MONTH || month).replace('-', '');
  return 'Statement_en_{FAKE_ACCOUNT}_' + ym + '01_' + toYm + '28.' + (kind === 'summary' ? 'pdf' : 'xlsx');
}}
async function fetchFile(b) {{
  {refused_post}
  for (let i = 0; i < {scenario.export_on_download}; i++) {{
    await fetch('/api/statements/export', {{method: 'POST', body: JSON.stringify({{f: b.dataset.f}})}}).catch(() => {{}});
  }}
  if (BLOB) {{
    if ({delay}) await new Promise(go => setTimeout(go, {delay}));
    const r = await fetch('/api/statement-data/' + b.dataset.f);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(await r.blob());
    a.download = serverName(b.dataset.f);
    document.body.appendChild(a); a.click(); a.remove();
    return;
  }}
  const stored = STORE[b.dataset.f.split('-')[0]];
  if (stored) {{
    setTimeout(() => {{ {"window.open(stored, '_blank')" if scenario.file_store_popup else "location.href = stored"}; }}, {delay});
    return;
  }}
  const ask = () => {{ location.href = '/statements/files/' + b.dataset.f; }};
  if ({"true" if scenario.ask_in_click else "false"}) ask(); else setTimeout(ask, {delay});
}}
document.addEventListener('click', e => {{
  const file = e.target.closest('button[data-f]');
  if (file) return fetchFile(file);
  if (e.target.closest('#place-order, .row-order'))
    fetch('/api/orders', {{method: 'POST', body: '{{}}'}}).catch(() => {{}});
}});
let freeze = {scenario.freeze_ms};
document.addEventListener('mouseover', e => {{
  if (!freeze || !e.target.closest('button[data-f]')) return;
  const end = Date.now() + freeze;
  freeze = 0;
  while (Date.now() < end);
}});
function showYear(y) {{
  document.getElementById('rows').innerHTML = document.getElementById('rows-' + y).innerHTML;
}}
function toggleYears() {{
  const list = document.getElementById('year-list');
  list.style.display = list.style.display === 'none' ? 'block' : 'none';
}}
function pickYear(y) {{
  document.getElementById('year-box').textContent = y;
  document.getElementById('year-list').style.display = 'none';
  showYear(y);
}}
async function load() {{
  for (let i = 0; i < {renewals}; i++) {{
    await fetch('/index.php/?_m=refresh_token', {{method: 'POST', headers: {{'Content-Type': 'application/json'}},
      body: '{{"source":"restore"}}'}}).catch(() => {{}});
  }}
  for (let i = 0; i < {corporate_calls}; i++) {{
    await fetch('/index.php/?_m=get_corporate').catch(() => {{}});
  }}
  fetch('/index.php/?_m=banner').catch(() => {{}});
  const r = await fetch('/index.php/?_m=statement_list').catch(() => null);
  const j = r ? await r.json().catch(() => ({{}})) : {{}};
  // A single-page app that finds its session gone routes itself to the sign-in page.
  if ({"true" if scenario.expiry == "spa_login" else "false"}) {{ history.pushState({{}}, '', '/login'); return; }}
  if (j.ret !== 0 || {"true" if signed_out else "false"}) return;
  if ('{first_year}') showYear('{first_year}');
  else document.getElementById('rows').innerHTML = PLAIN_ROWS;
}}
{load_call}
{''.join(extra)}
</script></body></html>""".encode("utf-8")


STORE_KEYS = {"summary": "a1b2c3d4e5f60718293a4b5c6d7e8f90.pdf", "breakdown": "0f9e8d7c6b5a49382716a5b4c3d2e1f0.xlsx"}
# A pre-signed object URL's query, with fake values only.
STORE_QUERY = ("X-Amz-Algorithm=AWS4-HMAC-SHA256"
               "&X-Amz-Credential=EXAMPLEKEYID%2F20261216%2Fap-southeast-1%2Fs3%2Faws4_request"
               "&X-Amz-Date=20261216T143700Z&X-Amz-Expires=300&X-Amz-SignedHeaders=host"
               "&X-Amz-Signature=" + "0123456789abcdef" * 4)
# How the file store answers: summary headers, breakdown headers.
STORE_HEADERS = {
    "attachment": ({"Content-Type": "application/pdf", "Content-Disposition": 'attachment; filename="statement.pdf"'},
                   {"Content-Type": "application/octet-stream",
                    "Content-Disposition": 'attachment; filename="breakdown.xlsx"'}),
    "plain": ({"Content-Type": "application/pdf"}, {"Content-Type": "application/octet-stream"}),
    "inline": ({"Content-Type": "application/pdf", "Content-Disposition": "inline"},
               {"Content-Type": "application/octet-stream", "Content-Disposition": "inline"}),
    # inline, but with the server's own dated file name, which the month check reads
    "inline_named": (
        {"Content-Type": "application/pdf",
         "Content-Disposition": f'inline; filename="Statement_en_{FAKE_ACCOUNT}_20261101_20261128.pdf"'},
        {"Content-Type": "application/octet-stream",
         "Content-Disposition": f'inline; filename="Statement_en_{FAKE_ACCOUNT}_20261101_20261128.xlsx"'}),
}


class FakeFileStore:
    """A second loopback host ("localhost", on 127.0.0.1 and ::1) that answers like
    an object store's pre-signed file URL whose key itself starts with "/", so the
    URL path starts with "//". It answers 403 unless the exact path and a signature
    came. Each hit records whether the path kept its "//" and whether a cookie came.

    It reads the raw request line: Python's http.server collapses a leading "//"
    in self.path, and urlsplit("//x") would read "x" as a host."""

    def __init__(self, scenario: Scenario, headers: str = "attachment", prefix: str = "//") -> None:
        self.hits: list[dict] = []
        self.prefix = prefix
        store = self
        lock = threading.Lock()
        files = {"//statement/101/202/303/" + STORE_KEYS[kind]: (kind, data)
                 for kind, data in (("summary", scenario.file_for("summary-2026-11")),
                                    ("breakdown", scenario.file_for("breakdown-2026-11")))}
        answers = dict(zip(("summary", "breakdown"), STORE_HEADERS[headers]))

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                target = self.raw_requestline.split()[1].decode("ascii")
                path, _, query = target.partition("?")
                with lock:
                    store.hits.append({"path": path, "signed": "X-Amz-Signature=" in query,
                                       "cookie": bool(self.headers.get("Cookie"))})
                found = files.get(path)
                if not found or "X-Amz-Signature=" not in query:
                    body = b"<Error><Code>SignatureDoesNotMatch</Code></Error>"
                    headers = {"Content-Type": "application/xml"}
                    status = 403
                else:
                    kind, body = found
                    headers, status = answers[kind], 200
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler)]
        self.port = self._servers[0].server_address[1]

        class V6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6

        try:  # "localhost" may resolve to ::1 first
            self._servers.append(V6Server(("::1", self.port), Handler))
        except OSError:
            pass

    def url(self, kind: str) -> str:
        return f"http://localhost:{self.port}{self.prefix}statement/101/202/303/{STORE_KEYS[kind]}?{STORE_QUERY}"

    @property
    def urls(self) -> dict[str, str]:
        return {kind: self.url(kind) for kind in STORE_KEYS}

    def __enter__(self) -> "FakeFileStore":
        for server in self._servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()


def portal_config(portal: SyntheticPortal, root: Path, **overrides) -> dict:
    """A valid session-mode config for the loopback portal; overrides replace whole
    sections, or update the guard, session, selectors or alert sections.

    It sets no time limits, so a run that should pass has the bot's own: tighter ones
    would fail it whenever the test PC pauses for a few seconds. A case that ends in a
    stop passes short ``timeouts``, so that it does not wait them out."""

    import hashlib

    config = {
        "schema": "courier-statement-config/v2",
        "portal": {
            "name": "Courier",
            "base_url": portal.base_url,
            "statements_path": "/settings/statements",
            "login_paths": ["/login"],
        },
        "guard": {
            "writes": [{"purpose": "refresh", "method": "POST", "host": "127.0.0.1", "path": "/index.php/",
                        "operations": ["_m=refresh_token"]}],
            "answer_hosts": ["127.0.0.1"],
            "download_paths": ["/statements/files/{id}"],
        },
        "session": {
            "profile_dir": str(root / "session" / "profile"),
            "needed_operations": ["_m=statement_list"],
        },
        "account": {
            "expected_sha256": hashlib.sha256(b"example trading pte ltd").hexdigest(),
            "masked": "***ltd",
            "source": {"operation": "_m=get_corporate", "field": "data.corp_name"},
        },
        "alert": {"enabled": False},
        "selectors": {
            "logged_in": "#statements-title",
            "signed_out": "#signed-out",
            "statement_row": "tr.statement-row",
            "row_month": "td.month",
            "summary_download": "button.dl-summary",
            "breakdown_download": "button.dl-breakdown",
        },
        "files": {"label": "Courier"},
        "paths": {"state_dir": str(root / "state"), "staging_dir": str(root / "staging")},
    }
    for section in ("guard", "session", "selectors", "alert", "portal"):
        update = overrides.pop(section, None)
        if update:
            config[section].update(update)
    config.update(overrides)
    return config


def owner_sign_in(portal: SyntheticPortal, profile: Path) -> None:
    """Play the person: open the sign-in page in the profile and close the window.
    Test harness only; the bot's own code never opens the sign-in page."""

    from playwright.sync_api import sync_playwright

    profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(profile), channel="chromium", headless=True)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(portal.base_url + "/login")
            page.wait_for_selector("#human-check-done")
        finally:
            context.close()
