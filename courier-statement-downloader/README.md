# Courier statement downloader

Downloads the courier's monthly statement (a PDF summary and an Excel
breakdown) from the courier's business portal and files it in a local staging
folder on the server PC. A later step copies the staged files to the accounts
Drive folder; a scheduled task runs it each month. Neither is part of this
package yet, and nothing here runs on its own.

## Why it needs a guard

The courier portal has no read-only role, so the bot logs in with an Admin
login that could place orders or top up the prepaid wallet. Every request the
browser starts is decided by a read-only guard before it is sent:

| Request | Rule |
|---|---|
| Writes (anything but GET, HEAD, OPTIONS) | Refused unless they match an exact entry in the config **and** that entry's step is open. An entry may also pin the request's operation query key (for example `_m=login` on a shared API gateway path); the write must then carry exactly that key and value. The login entry must pin one. The login entry is open only from the bot's submit click until the login outcome, for one request whose body carries the bot's own username. The statement export entry, if the portal needs one, is open only inside one file download, for one request. Refused even then if the path or query names an order, wallet, top-up, payment, team, user or similar action. |
| Page loads (main page and popups) and in-page route changes | Only the login page, the statement page, any listed landing page and the statement download paths. |
| Reads (scripts, styles, data) | Only the portal host and the hosts listed in the config. A read to the portal host is allowed whatever its path: this assumes the portal never changes anything on a GET request. A GET to any other host is allowed only as a listed read operation (see Config): exact path, a pinned `name=value` operation key, and an exact host or one whose first label starts with `{region}`. HEAD, OPTIONS, writes and page loads to those hosts follow the rules above. |
| Bot-check hosts (reCAPTCHA, hCaptcha, Turnstile and similar) | Always refused; the run stops with `LL_CAPTCHA`. |
| Websockets | Taken by the guard and never connected onward. |

Redirects:

- Writes and page loads are sent by the bot itself with redirects turned off.
  A redirect is handed back to the browser only when the guard allows its
  target. A write redirected with its method kept (307 or 308) is always
  refused, so a write is never sent to a second address.
- Other reads go out through the browser, which follows their redirects on its
  own. If a response then arrives for a target the guard refuses, the run
  stops afterwards. That read (a GET) will already have reached its target.

A refused page load or write stops the run with `LL_GUARD_BLOCKED`, so a
portal change is noticed instead of worked around. Writes the portal fires by
itself (for example usage tracking) can be listed under `quiet_writes`: they
stay refused, but no longer stop the run. A quiet entry may use `{n}` once
for a run of 1-12 digits: in one path segment (`/api/v{n}/collect`,
`/api/{n}/envelope/`), or once in the first label of its host
(`o{n}.ingest.example.net`). Nothing broader is accepted: allowed writes,
download paths, page paths and read hosts take no `{n}`.

## What a run does

1. Takes the single-run lock (a second run exits with `LL_RUN_IN_PROGRESS`).
2. For `download`: if both files for the month are already filed, stops with `LL_ALREADY_FILED` without opening the portal.
3. If an earlier run the same day (Singapore time) was refused at login, met a one-time code or a bot check, or ended with any result other than `LL_OK` after the login was submitted, stops with that result without opening the portal. An unclear result may have sent a one-time code, so the bot never retries a submitted login the same day. Just before it clicks the login button, the bot writes a login record to disk; if the run is killed or crashes after that, the record stays as `LL_RUN_INTERRUPTED` and still counts.
4. Opens a fresh headless browser (no saved session) set to Singapore English (`en-SG`) and Singapore time, as the owner's Chrome is, and logs in once with the username and password. The courier's login uses username and password only, so no one-time code step is expected; if a code page ever shows, the run still stops with `LL_OTP_REQUIRED`. It then reads the statement rows. Where a row shows the month name only, the year comes from the page's year picker; `list` reads the year picker's year and, while fewer than 12 months are listed, the year before; `download` switches the picker to the month's year first. An error the code does not expect ends the run with `LL_UNEXPECTED_ERROR` and its JSON line (the error's type name only, never its text). A run stopped by hand (Ctrl+C) or killed can still end with a traceback and no JSON line; the day's login stop holds either way, because the login record was written before the click.
5. `list` reports the months shown and which are filed. `download` takes each file as a browser download (a link, a navigation or a file the page builds itself), files it under its own name, and deletes the browser's copy. If the portal's own file name carries the statement's dates, both the from-date and the to-date must be in the month asked for, or the run ends with `LL_FILE_INVALID` and files nothing; that name is never printed, and each filed file's `server_month_checked` says whether the check ran. It then checks they are a real PDF and a real Excel workbook (no macros), checks the guard refused nothing during the run, and only then stages both.
6. Staged files are never overwritten. A second copy of a month with different contents goes to `_review` and the run ends with `LL_DUPLICATE_CONFLICT`.

Every run prints one JSON line: the result code, a plain message, the files
(name, size, SHA-256) and a summary of what the guard refused (host and path
shape, never queries). It never prints the login, portal text or file contents.
With `--shapes` (and always for `capture-shapes`) it also prints a `shapes`
list: every request the guard decided, as method, host, path shape and query
shape. A query name or value shows only when it is a short plain word, such as
an operation name (`login`, `sync_state`, `getTrialRecords`): one letter, or up
to four words of lower-case letters joined by `_`, `.`, `-` or a capital, at
most 32 characters. Other names show as `{k}` and other values as `{v}`. A path
segment shows as `{x}` when it is long or looks like an id or token, and digit
runs show as `{n}`. Anything holding an `@`, `%40` or the bot's username (in
any case or encoding) is masked in paths and queries alike. No body or other
value is ever printed.

### How the login result is decided

After the submit click the bot waits (at most `step_ms`) for one clear result:

| Seen | Result |
|---|---|
| The logged-in marker (`logged_in`) | Logged in. This wins over any alert on the page. |
| The code field (`otp_marker`) or a bot check | `LL_OTP_REQUIRED` or `LL_CAPTCHA`, as before. |
| The login request's answer is a refusal: HTTP 401 or 403, or the `login_result` field (see Config) holds another value than its success values | `LL_LOGIN_FAILED`. When the error marker is not showing, the bot first waits up to 2 more seconds for a code page or the landing page. |
| None of these by the end of the wait | `LL_LOGIN_UNCLEAR`. |

The wrong-login marker (`login_error`) alone never decides the result: a
portal may show other alerts (a banner, a "signing in" toast) while it logs in,
and on 11 Dec a `role=alert` marker matched one before the landing page showed.
`LL_LOGIN_UNCLEAR` stops the day's logins like any other result after a
submit.

Once the login was submitted, the line holds a `login` block:

- `reason`: `logged_in_shown`, `code_page_shown`, `bot_check`,
  `guard_refused`, `answer_refused`, or one of the unclear reasons:
  `no_login_answer` (the login request got no answer), `answer_accepted_no_logged_in`
  (the answer said yes but the logged-in marker never showed: check that
  selector), `error_shown_answer_unclear` (the error marker showed but the
  answer did not say no: set `login_result`, or check the login by hand) and
  `answer_unclear_nothing_shown`;
- `answer`: the login answer's HTTP `status` and its `fields`: only the
  top-level JSON fields `ret`, `code`, `status`, `result`, `errno`,
  `error_code` and `success`. A field value shows when it is a number of at
  most 6 digits, true/false or a short plain word, and as `{v}` otherwise (or
  when it holds the username). Message texts, tokens and the rest of the
  body are never read or printed;
- `login_error_shown`: whether the error marker showed during the wait;
- `first_seen_ms`: for `login_error` and `logged_in`, how many milliseconds
  after the submit click each marker first showed (`null` if it never did),
  so a toast that came and went before the landing page can be told apart
  from an error that stayed;
- `selectors`: matched and visible counts for `logged_in`, `login_error` and
  `otp_marker` at the end of the wait (numbers only).

When a run ends with `LL_LAYOUT_DRIFT`, the line also holds a `drift` block:
`key` names the step that did not match (`login form`, `submit`,
`no statement rows`, or a selector's config key such as `username` when it
matched more or fewer than one element), and `selectors` gives, for each login
selector (or, on the statement page, each statement selector) in the config,
how many elements `matched` and how many were `visible` (at most 50 checked).
For example, `"username": {"matched": 1, "visible": 0}` with `password` at 0
means the login form was on the page but never shown. Only config key names and
numbers are printed: never the selector text, page text, values or a
screenshot.

## Commands

```powershell
python -m courier_statement_downloader --config <config.json> check-config
python -m courier_statement_downloader --config <config.json> capture-shapes
python -m courier_statement_downloader --config <config.json> list
python -m courier_statement_downloader --config <config.json> download
python -m courier_statement_downloader --config <config.json> download --month 2026-11
```

`check-config` reads the config only (no browser). `--headed` on
`capture-shapes`, `list` or `download` shows the browser window, and `--shapes`
on `list` or `download` adds the shape list. `download` without `--month` takes
last month in Singapore time.

`capture-shapes` is for setting up a new portal or a changed login. It follows
the same one-login-a-day rules, logs in once and stops on the first page after
the login once its requests settle, without opening the statement page. A write that matches no config
entry may still go out once, inside the login step, when it is a POST to the
portal host, a listed read host or an allowed write's host, its body carries
the bot's username, and its path and query name no money or account action.
Every other write is refused as usual, and a refused write on the landing page
ends the capture with `LL_GUARD_BLOCKED` (the day's login is then used). The
shape list then shows the login's host, path and operation key, which a person
copies into the login entry; `check-config` shows the pinned key as
`login_operations`. `list` and `download` refuse to start (`LL_CONFIG_INVALID`)
until the config has a login entry. Known limit: if the portal sends another request carrying
the username before the login itself, capture takes that one as the login and
the run stops when the real login is refused; the shape list still shows both.

The login comes from two environment variables, `COURIER_PORTAL_USERNAME` and
`COURIER_PORTAL_PASSWORD`, which the run removes from its own environment as
soon as it starts, so the browser never inherits them. On the server PC they
are kept in Windows Credential Manager through the Toolkit's `toolkit env` and
passed only to this command; they are never typed into a chat, a file or this
repository.

## Config

Copy `config/courier.example.json` to a private folder outside the repository
and fill every `REPLACE_WITH_` value. The reader refuses unknown keys, leftover
placeholders, plain http (except a loopback test portal), and path patterns
other than these: literal segments, `{id}` or `{month}` as a whole segment, an
optional trailing slash and, for quiet writes only, `{n}` once (see above).
Page paths are literal. It also refuses page paths and allowed writes that name
a money or account action, a login entry without an `operations` pin, and write
methods other than POST. The
one-time-code field (`otp_marker`) and the wrong-login message (`login_error`)
are required. `year_picker` (optional) names the statement page's year control;
for a picker that is not a `<select>`, `year_option` names one year's option and
holds `{year}` (for example `role=option[name="{year}"]`).

`portal.login_result` (optional) says how the login request's JSON answer
says yes: `{"field": "ret", "success": [0]}`. The `field` is one of `ret`,
`code`, `status`, `result`, `errno`, `error_code` or `success`; `success`
holds 1-5 numbers (at most 6 digits), true/false or plain words, matched
by type (`0` is not `"0"` or `false`). Any other value of that field is a
refusal (`LL_LOGIN_FAILED`). Without it, only HTTP 401/403 counts as a
refusal and a page error with no logged-in page ends `LL_LOGIN_UNCLEAR`.
To fill it, read the `login` block of a run: its `answer.fields` shows the
field and its value. `check-config` prints it as `login_result`.

A gateway login found by `capture-shapes` is pinned like this (fake host):
`{"purpose": "login", "method": "POST", "host": "sg-api.example.com", "path": "/index.php/", "operations": ["_m=login_by_email_pwd"]}`;
`check-config` then shows `"login_operations": ["_m=login_by_email_pwd"]`.

`read_operations` (optional) lists GETs the portal's pages make to a host
that is not a read host, such as a regional gateway's country list. Each
entry has a `host`, an exact `path` and one or more `operations` pins written
as `name=value`; the GET must carry exactly one of them, once. The host is
exact, or starts with `{region}` (2-12 lower-case letters) followed by the
exact rest of the host, for example
`{"host": "{region}-gw.example.com", "path": "/index.php/", "operations": ["_m=country_list"]}`.
That entry allows `br-gw.example.com` and `sg-gw.example.com`, never
`evil-gw.example.com.example.net`, `br-gw.evilexample.com`, `br-gw.x.example.com`, `x.br-gw.example.com` or any other
operation on the same path. The reader refuses a bare-name pin, `{region}`
anywhere but the start of the host, a first label that is only `{region}`
(such as `{region}.example.com` or `{region}.co.uk`, which would match any name
one level under the rest), a `{region}` label over a top-level domain alone, an entry
that could match a bot-check host, and an operation or path naming a money or
account action. `check-config` prints the entries as `read_operations`.

Known limits, both failing closed (such a portal needs a code change, not a
config change): a login or export path that holds the word `user` or
`password` (for example `/api/user/login`) cannot be allowed, because those
words are refused in every write path, and the same holds for an operation key
(for example `_m=user_login`). A login sent to a path with no operation key in
its query cannot be allowed either, because the login entry must pin one.

## Result codes

| Code | Exit | Meaning | Who acts |
|---|---|---|---|
| `LL_OK` / `LL_ALREADY_FILED` | 0 | Done, or nothing to do | Nobody |
| `LL_NOT_YET_AVAILABLE` | 10 | The month is not listed yet; `alert_due` turns true after the 12th | Nobody until the 12th, then the owner |
| `LL_LOGIN_FAILED`, `LL_OTP_REQUIRED`, `LL_CAPTCHA` | 20 | The login needs a person | The owner checks the login in a browser |
| `LL_LOGIN_UNCLEAR` | 20 | The login was sent but the portal neither showed the logged-in page nor refused it clearly; the `login` block says why | The owner or a builder reads the `login` block (and checks the login by hand if needed) before the next day's run |
| `LL_LAYOUT_DRIFT`, `LL_FILE_INVALID`, `LL_GUARD_BLOCKED`, `LL_STATE_ERROR`, `LL_UNEXPECTED_ERROR` | 30 | Stopped without filing anything new. A drift prints its `drift` block (see above) | The owner or a builder looks before the next run. After a drift in a supervised live run, the next login waits for the next Singapore day and the owner's go-ahead again, even when the code would allow a same-day retry (a drift before the submit does not use up the day's login) |
| `LL_RUN_INTERRUPTED` | 30 | An earlier run today was killed or crashed after the login was sent | The owner checks the portal; the bot tries again the next day |
| `LL_DUPLICATE_CONFLICT` | 30 | A different copy is kept in `_review`; the month's other file may already be filed | The owner or a builder compares the copies |
| `LL_CONFIG_INVALID`, `LL_CREDENTIALS_MISSING`, `LL_BROWSER_UNAVAILABLE` | 2 | Local set-up problem | The owner fixes the config, login or browser |
| `LL_RUN_IN_PROGRESS` | 40 | Another run holds the lock | Nobody |

## Tests

```powershell
cd courier-statement-downloader
python -m pip install --requirement requirements.txt
python -m playwright install chromium-headless-shell
python -m unittest discover -s tests -t . -v
```

The browser tests run real Chromium against a fake portal on 127.0.0.1 with
synthetic files only. Each guard case checks the fake server's own request
count, and shows that none of these reached it:

- an order POST fired by the page;
- the bot clicking an order button;
- a top-up link, and a top-up popup;
- an unknown write;
- an order body posted to the login path after login;
- the login answered with a 307 to an order path;
- a download answered with a 302 to an order page;
- an export write sent outside a download, or twice in one download;
- a service worker script.

They also show that a pinned gateway login refuses another operation on the
same path, that shape capture logs in once and stops on the landing page, that
a refused landing-page write after the login ends the capture and uses up the
day's login, that the username never shows in the shapes (even sent before the
login step), that quiet telemetry patterns do not stop the run, that month-name
rows take the year from a `<select>` or a list-box picker and switch years, and
that a dated row from another year is drift. They show that a server-named
download is filed under the bot's own name with the browser's copy deleted, and
that a server name whose from- or to-date is in another month files nothing. They also show that one-time-code and bot-check pages stop the run, that a
submitted login with an unclear result is not retried the same day, that a run
killed (as a real process kill) between the login and its result still stops
a second login that day, that a websocket the page opens is taken by the
guard, and that the login never appears in the output, state or staged files.
They show that a login form that never shows, a doubled username field, a
statement page with no rows and a missing download button each print the drift
key and the selector counts (numbers only), that a run stopped by the day's
record, a refused login and a bot check print no drift block,
that a `role=alert` toast shown before the logged-in page is a login and not a
refusal, that a refusing login answer (HTTP 401, or a `login_result` field
such as `"result": "fail"` or `"ret": 10012`) is `LL_LOGIN_FAILED` even with no
error on the page, that an error with no clear answer, an answer that said yes
with no logged-in page, and an unknown code page are `LL_LOGIN_UNCLEAR` and stop
the day's logins, that a code page after a refusing answer is still
`LL_OTP_REQUIRED`, and that the `login` block masks an answer field holding the
username and never prints the answer's message,
and that the browser reports `en-SG` and `Asia/Singapore` and sends `en-SG` as
its language.

Chromium blocks some loopback traffic from a page the bot served itself: a
cross-host redirect to another loopback address, and a websocket to the fake
portal. A server count of zero is therefore no proof for those, so these are
tested by driving the portal's handlers directly with stand-in objects
(`tests/test_portal_wiring.py`): the follow-on check for redirected reads, the
exact redirect handling for writes and page loads, that a websocket is never
connected onward, and that the request, websocket, response and new-page
handlers are all registered on the browser context. A regional read operation
is tested the same way, because its `{region}` host cannot be served on
127.0.0.1: the country-list GET goes through, while another operation and a
POST to the same host are aborted, and the POST stops the run.
