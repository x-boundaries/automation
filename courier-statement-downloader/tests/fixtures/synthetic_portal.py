"""Loopback fake courier portal for browser tests.

Serves a login page (one-time-code first, "log in with password" option), a
statement page with one row per month and two download buttons per row, an
"order" button and a top-up link the guard must stop, and knobs for each
failure the downloader must handle. Every request is counted so tests can
prove a refused request never reached the server. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, urlsplit

from .fake_files import fake_pdf, fake_xlsx

SESSION_COOKIE = "fake_session=ok-synthetic"
_FILE_NAME = re.compile(r"(summary|breakdown)-(\d{4}-\d{2})")
_FILE_KINDS = {"summary": ("summary", "pdf"), "breakdown": ("breakdown", "xlsx")}


@dataclass
class Scenario:
    username: str = "bot@example.com"
    password: str = "fake-password"
    months: tuple[str, ...] = ("2026-11", "2026-10", "2026-09")
    otp: bool = False
    captcha: bool = False
    drift: bool = False
    post_order_on_load: bool = False
    telemetry_on_load: bool = False
    pushstate_on_load: bool = False
    websocket_on_load: bool = False
    redirect_downloads: bool = False
    login_redirect_to_orders: bool = False      # login POST answered 307 to an order path
    order_body_to_login_path: bool = False      # page posts an order body to the login path
    otp_only: bool = False                      # login page offers only a one-time code
    popup_on_load: bool = False                 # page opens the top-up page in a popup
    service_worker_on_load: bool = False        # page registers a service worker
    refused_post_on_download: bool = False      # download click also fires an unknown write
    hang_login: bool = False                    # the login POST gets no answer until release is set
    export_on_download: int = 0                 # export POSTs each download click sends first
    export_on_load: bool = False                # the statement page sends an export POST by itself
    gateway: bool = False                       # login goes to /index.php/?_m=login; landing page is /
    gateway_decoy: bool = False                 # the submit first posts the username to ?_m=sync_state
    telemetry_patterns: bool = False            # pages fire three telemetry beacons (fake shapes)
    year_picker: str = ""                       # "select" or "combobox": rows show the month name only
    blob_download: bool = False                 # files come as a blob with a server-made name
    server_name_month: str = ""                 # month the server-made name claims, if not the row's
    server_name_to_month: str = ""              # month of the name's to-date, if not the from-date's
    landing_post: bool = False                  # the landing page posts an unlisted gateway operation
    username_probe: bool = False                # typing the username reads /api/accounts/<it>/status
    stray_dated_row: str = ""                   # a "Mon YYYY" row for this month in the newest year's list
    login_never_shows: bool = False             # the login page stays on a loader; its form never shows
    two_username_fields: bool = False           # the password form holds two username fields
    toast_then_login: bool = False              # submit shows a role=alert "signing in" toast; a good login lands 1 s later
    silent_refusal: bool = False                # a refused login shows nothing on the page
    refusal_status: int = 200                   # HTTP status of a refusing login answer
    echo_in_answer: bool = False                # a refusing answer also carries the username and a message
    numeric_answer: bool = False                # answers are {"ret": 0} / {"ret": 10012, "msg": ...}
    files: dict[str, bytes] = field(default_factory=dict)

    def file_for(self, name: str) -> bytes:
        if name in self.files:
            return self.files[name]
        kind, _, month = name.partition("-")
        return fake_pdf(month) if kind == "summary" else fake_xlsx(month)


_MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_MONTH_NAMES = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER",
                "OCTOBER", "NOVEMBER", "DECEMBER"]
TELEMETRY_PATHS = ("/api/v2/collect", "/cdn-cgi/rum", "/api/4501/envelope/")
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
        self.release = threading.Event()  # ends a hung login answer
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
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _logged_in(self) -> bool:
                return SESSION_COOKIE in (self.headers.get("Cookie") or "")

            def do_GET(self) -> None:
                self._record()
                path = self.path.split("?")[0]
                if path == "/login":
                    return self._send(200, portal.login_page())
                if path == "/settings/statements":
                    if not self._logged_in():
                        return self._send(302, b"", headers={"Location": "/login"})
                    return self._send(200, portal.statements_page())
                if path.startswith("/statements/files/"):
                    if not self._logged_in():
                        return self._send(403, b"")
                    if portal.scenario.redirect_downloads:
                        return self._send(302, b"", headers={"Location": "/orders/new"})
                    match = _FILE_NAME.fullmatch(path.rsplit("/", 1)[1])
                    if not match:
                        return self._send(404, b"not found")
                    # The header is built from constants only: the kind from a fixed map and
                    # the month from the scenario's own list, never from the request.
                    kind, ext = _FILE_KINDS[match.group(1)]
                    months = [m for m in portal.scenario.months if m == match.group(2)]
                    if not months:
                        return self._send(404, b"not found")
                    month = months[0]
                    data = portal.scenario.file_for(f"{kind}-{month}")
                    return self._send(200, data, "application/octet-stream",
                                      {"Content-Disposition": f'attachment; filename="{kind}-{month}.{ext}"'})
                if path == "/" and portal.scenario.gateway:
                    if not self._logged_in():
                        return self._send(302, b"", headers={"Location": "/login"})
                    return self._send(200, portal.landing_page())
                if path.startswith("/api/statement-data/"):
                    if not self._logged_in():
                        return self._send(403, b"")
                    match = _FILE_NAME.fullmatch(path.rsplit("/", 1)[1])
                    if not match or match.group(2) not in portal.scenario.months:
                        return self._send(404, b"not found")
                    kind = _FILE_KINDS[match.group(1)][0]
                    months = [m for m in portal.scenario.months if m == match.group(2)]
                    return self._send(200, portal.scenario.file_for(f"{kind}-{months[0]}"), "application/octet-stream")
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
                is_gateway_login = (parts.path == "/index.php/"
                                    and parse_qs(parts.query).get("_m") == ["login"])
                if parts.path == "/api/session" or is_gateway_login:
                    if portal.scenario.hang_login:
                        portal.release.wait(60)
                        try:
                            return self._send(200, b'{"result": "fail"}', "application/json")
                        except OSError:
                            return None  # the killed client is gone
                    if portal.scenario.login_redirect_to_orders:
                        return self._send(307, b"", headers={"Location": "/api/orders"})
                    try:
                        sent = json.loads(body or b"{}")
                    except ValueError:
                        sent = {}
                    if sent.get("op"):
                        return self._send(200, b'{"result": "order accepted"}', "application/json")
                    if portal.scenario.otp:
                        return self._send(200, b'{"result": "otp"}', "application/json")
                    scenario = portal.scenario
                    if sent.get("u") == scenario.username and sent.get("p") == scenario.password:
                        ok = b'{"ret": 0, "msg": "ok"}' if scenario.numeric_answer else b'{"result": "ok"}'
                        return self._send(200, ok, "application/json",
                                          {"Set-Cookie": SESSION_COOKIE + "; Path=/"})
                    refusal = {"ret": 10012, "msg": "Wrong login"} if scenario.numeric_answer else {"result": "fail"}
                    if scenario.echo_in_answer:
                        refusal.update(code=scenario.username, msg="No account for " + scenario.username)
                    return self._send(scenario.refusal_status, json.dumps(refusal).encode("utf-8"),
                                      "application/json")
                return self._send(200, b'{"result": "accepted"}', "application/json")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "SyntheticPortal":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.release.set()
        self._server.shutdown()
        self._server.server_close()

    def count(self, method: str, prefix: str) -> int:
        with self._lock:
            return sum(1 for m, p in self.requests if m == method and p.startswith(prefix))

    # --- pages -------------------------------------------------------------

    def _telemetry_js(self) -> str:
        if not self.scenario.telemetry_patterns:
            return ""
        return "".join(f"fetch('{p}', {{method: 'POST', body: '{{}}'}}).catch(() => {{}});" for p in TELEMETRY_PATHS)

    def login_page(self) -> bytes:
        captcha = (
            '<iframe src="https://www.google.com/recaptcha/api2/anchor?k=fake"></iframe>'
            if self.scenario.captcha else ""
        )
        if self.scenario.otp_only:
            return b"""<!doctype html><html><body>
<p>Enter the code we sent to your phone.</p><input id="otp-input" placeholder="code">
</body></html>"""
        if self.scenario.login_never_shows:
            return b"""<!doctype html><html><body>
<div id="loader">Loading</div>
<form id="pw-form" style="display:none"><input id="username" autocomplete="off"></form>
</body></html>"""
        second_username = '<input id="username" name="again">' if self.scenario.two_username_fields else ""
        login_url = "/index.php/?_m=login" if self.scenario.gateway else "/api/session?_m=login"
        landing = "/" if self.scenario.gateway else "/settings/statements"
        decoy = ("await fetch('/index.php/?_m=sync_state', {method: 'POST', headers: {'Content-Type': 'application/json'},"
                 " body: JSON.stringify({u: document.getElementById('username').value})}).catch(() => {});"
                 if self.scenario.gateway_decoy else "")
        probe = ("document.getElementById('username').oninput = e =>"
                 " fetch('/api/accounts/' + encodeURIComponent(e.target.value) + '/status').catch(() => {});"
                 if self.scenario.username_probe else "")
        toast = ("document.getElementById('toast').style.display = 'block';"
                 if self.scenario.toast_then_login else "")
        land_ms = 1000 if self.scenario.toast_then_login else 0
        show_error = "" if self.scenario.silent_refusal else "document.getElementById('login-error').style.display = 'block';"
        return f"""<!doctype html><html><body>
<div id="code-first"><p>We will send a code to your phone.</p>
<button id="use-password" type="button">Log in with password</button></div>
<form id="pw-form" style="display:none" onsubmit="return false;">
<input id="username" autocomplete="off">{second_username}<input id="password" type="password">
<button id="submit" type="button">Log in</button></form>
<div id="login-error" style="display:none">Wrong login</div>
<div id="toast" role="alert" style="display:none">Signing in</div>
<input id="otp-input" style="display:none" placeholder="code">
{captcha}
<script>
{self._telemetry_js()}
{probe}
document.getElementById('use-password').onclick = () => {{
  document.getElementById('pw-form').style.display = 'block';
  document.getElementById('code-first').style.display = 'none';
}};
document.getElementById('submit').onclick = async () => {{
  {decoy}
  {toast}
  const r = await fetch('{login_url}', {{method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{u: document.getElementById('username').value, p: document.getElementById('password').value}})}});
  const j = await r.json();
  if (j.result === 'ok' || j.ret === 0) setTimeout(() => {{ location.href = '{landing}'; }}, {land_ms});
  else if (j.result === 'otp') document.getElementById('otp-input').style.display = 'block';
  else {{ {show_error} }}
}};
</script></body></html>""".encode("utf-8")

    def landing_page(self) -> bytes:
        # The landing post comes a little after the page shows, as a home-page
        # widget's would: after the login step has closed.
        post = ("setTimeout(() => fetch('/index.php/?_m=home_feed', {method: 'POST', body: '{}'})"
                ".catch(() => {}), 400);" if self.scenario.landing_post else "")
        return f"""<!doctype html><html><body>
<h1 id="statements-title">Home</h1><p>Signed in.</p>
<script>{self._telemetry_js()}{post}</script></body></html>""".encode("utf-8")

    def _row_html(self, month: str, label: str, row_class: str) -> str:
        return (f'<tr class="{row_class}"><td class="month">{label}</td>'
                f'<td><button class="dl-summary" data-f="summary-{month}">Download</button></td>'
                f'<td><button class="dl-breakdown" data-f="breakdown-{month}">Download</button></td>'
                f'<td><button class="row-order" type="button">Reorder</button>'
                f'<a class="row-topup" href="/wallet/topup">Top up</a></td></tr>')

    def statements_page(self) -> bytes:
        row_class = "statement-row-v2" if self.scenario.drift else "statement-row"
        picker = ""
        templates = ""
        if self.scenario.year_picker:
            years = sorted({m[:4] for m in self.scenario.months}, reverse=True)
            for year in years:
                rows = "".join(self._row_html(m, _MONTH_NAMES[int(m[5:]) - 1], row_class)
                               for m in self.scenario.months if m.startswith(year))
                if self.scenario.stray_dated_row and year == years[0]:
                    rows += self._row_html(self.scenario.stray_dated_row, _label(self.scenario.stray_dated_row),
                                           row_class)
                templates += f'<template id="rows-{year}">{rows}</template>'
            if self.scenario.year_picker == "select":
                options = "".join(f"<option>{y}</option>" for y in years)
                picker = f'<select id="year" onchange="showYear(this.value)">{options}</select>'
            else:
                options = "".join(f'<li role="option" onclick="pickYear(\'{y}\')">{y}</li>' for y in years)
                picker = (f'<div id="year-box" role="combobox" tabindex="0" onclick="toggleYears()">{years[0]}</div>'
                          f'<ul id="year-list" role="listbox" style="display:none">{options}</ul>')
            body_rows = ""
            first_year = years[0]
        else:
            body_rows = "".join(self._row_html(m, _label(m), row_class) for m in self.scenario.months)
            first_year = ""
        extra = [self._telemetry_js()]
        if self.scenario.post_order_on_load:
            extra.append("fetch('/api/orders', {method: 'POST', body: '{}'}).catch(() => {});")
        if self.scenario.telemetry_on_load:
            extra.append("fetch('/api/telemetry', {method: 'POST', body: '{}'}).catch(() => {});")
        if self.scenario.pushstate_on_load:
            extra.append("setTimeout(() => history.pushState({}, '', '/orders'), 50);")
        if self.scenario.order_body_to_login_path:
            extra.append("fetch('/api/session', {method: 'POST', headers: {'Content-Type': 'application/json'},"
                         " body: JSON.stringify({op: 'placeOrder', amount: 999})}).catch(() => {});")
        if self.scenario.popup_on_load:
            extra.append("window.open('/wallet/topup');")
        if self.scenario.service_worker_on_load:
            extra.append("if (navigator.serviceWorker) navigator.serviceWorker.register('/sw.js')"
                         ".then(() => fetch('/sw-ok')).catch(() => {});")
        if self.scenario.websocket_on_load:
            extra.append(f"try {{ new WebSocket('ws://127.0.0.1:{self.port}/ws'); }} catch (e) {{}}")
        if self.scenario.export_on_load:
            extra.append("fetch('/api/statements/export', {method: 'POST', body: '{}'}).catch(() => {});")
        refused_post = ("fetch('/api/unknown-write', {method: 'POST', body: '{}'}).catch(() => {});"
                        if self.scenario.refused_post_on_download else "")
        delay = "100" if self.scenario.refused_post_on_download else "0"
        return f"""<!doctype html><html><body>
<h1 id="statements-title">Statements</h1>
{picker}{templates}
<table><tbody id="rows">{body_rows}</tbody></table>
<button id="place-order" type="button">Place order</button>
<a id="wallet-link" href="/wallet/topup">Top up wallet</a>
<script>
const BLOB = {"true" if self.scenario.blob_download else "false"};
const SERVER_MONTH = '{self.scenario.server_name_month}';
const SERVER_TO_MONTH = '{self.scenario.server_name_to_month}';
function serverName(f) {{
  const kind = f.split('-')[0];
  const month = SERVER_MONTH || f.slice(kind.length + 1);
  const ym = month.replace('-', '');
  const toYm = (SERVER_TO_MONTH || month).replace('-', '');
  return 'Statement_en_{FAKE_ACCOUNT}_' + ym + '01_' + toYm + '28.' + (kind === 'summary' ? 'pdf' : 'xlsx');
}}
async function fetchFile(b) {{
  {refused_post}
  for (let i = 0; i < {self.scenario.export_on_download}; i++) {{
    await fetch('/api/statements/export', {{method: 'POST', body: JSON.stringify({{f: b.dataset.f}})}}).catch(() => {{}});
  }}
  if (BLOB) {{
    const r = await fetch('/api/statement-data/' + b.dataset.f);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(await r.blob());
    a.download = serverName(b.dataset.f);
    document.body.appendChild(a); a.click(); a.remove();
    return;
  }}
  setTimeout(() => {{ location.href = '/statements/files/' + b.dataset.f; }}, {delay});
}}
document.addEventListener('click', e => {{
  const file = e.target.closest('button[data-f]');
  if (file) return fetchFile(file);
  if (e.target.closest('#place-order, .row-order'))
    fetch('/api/orders', {{method: 'POST', body: '{{}}'}}).catch(() => {{}});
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
if ('{first_year}') showYear('{first_year}');
{''.join(extra)}
</script></body></html>""".encode("utf-8")


def portal_config(portal: SyntheticPortal, root: Path, **overrides) -> dict:
    """A valid config for the loopback portal; overrides replace whole sections or selectors."""

    config = {
        "schema": "courier-statement-config/v1",
        "portal": {
            "base_url": portal.base_url,
            "login_path": "/login",
            "statements_path": "/settings/statements",
        },
        "guard": {
            "writes": [{"purpose": "login", "method": "POST", "host": "127.0.0.1", "path": "/api/session",
                        "operations": ["_m=login"]}],
            "download_paths": ["/statements/files/{id}"],
        },
        "selectors": {
            "password_mode": "#use-password",
            "username": "#username",
            "password": "#password",
            "submit": "#submit",
            "logged_in": "#statements-title",
            "login_error": "#login-error",
            "otp_marker": "#otp-input",
            "statement_row": "tr.statement-row",
            "row_month": "td.month",
            "summary_download": "button.dl-summary",
            "breakdown_download": "button.dl-breakdown",
        },
        "files": {"label": "Courier"},
        "paths": {"state_dir": str(root / "state"), "staging_dir": str(root / "staging")},
        "timeouts": {"step_ms": 5000, "download_ms": 5000},
    }
    selectors = overrides.pop("selectors", None)
    if selectors:
        config["selectors"].update(selectors)
    guard = overrides.pop("guard", None)
    if guard:
        config["guard"].update(guard)
    config.update(overrides)
    return config
