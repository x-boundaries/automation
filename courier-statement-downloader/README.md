# Courier statement downloader

Downloads the courier's monthly statement (a PDF summary and an Excel
breakdown) from the courier's business portal and files it in a local staging
folder on the server PC. Each filed statement is then copied by itself into the
shared drive folder that `paths.drive_dir` names (see "The copy to the shared
drive"). The daily run is a Windows scheduled task; the installer makes it
disabled, and switching it on is a step of its own. The
[runbook](../docs/courier_statement_runbook.md) says what is on now.

## How the sign-in works

The bot never signs in. The portal's sign-in page shows a human check, which
only a person may answer, so:

1. **The owner signs in once**, with the desktop shortcut (`sign-in`). It opens
   the bot's own Chromium build as a plain browser window on the portal's
   sign-in page, using the bot's private profile folder. The bot does not
   control that window: no automation connection, no DevTools port, nothing
   typed, clicked or read. The owner signs in as usual, including any human
   check, and closes the window. The browser saves the sign-in in the profile.
2. **The console then** records the sign-in (this ends any stop, see below),
   reads the session's numbers (see `session-info`) and runs the bot once: a
   download if one is due, otherwise one keep-alive visit. It shows one line,
   for example `Signed in as ***ltd. Courier is connected again.`, and closes
   itself after 15 seconds.
3. **Every day after that** the scheduled `run` reuses the saved sign-in,
   headless:
   - from the 2nd of the month, if last month is not filed yet: the download.
     It catches up: every month the portal lists from the one after the
     newest filed month up to last month, oldest first, at most 12 in a run
     (with nothing filed yet, last month only). Older months of the gap that
     are past the cap or no longer listed are named in `missed`;
   - otherwise, if no visit was made in the last `session.check_days` days
     (default 1): a **keep-alive visit**. It opens the statement page, lets the
     page renew its own sign-in token if it wants to (one pinned request, at
     most once a run), checks the account, waits for the page to settle, and
     closes, so the browser saves the renewed token. It reads nothing else and
     downloads nothing;
   - otherwise nothing (`LL_NOTHING_DUE`, no browser).
4. **When the sign-in stops working** the run stops at once, with no retry and
   no second page: on a sign-in page (a redirect, a page load or an in-page
   route), a human check, a refused or failed answer, a failed renewal, a
   signed-out page or an unexpected page. It **latches**: one alert event goes
   to n8n, which sends the email "<portal> needs you to sign in again", and
   every later run opens no browser and sends nothing (it resends only if the
   first send failed). The owner double-clicks the shortcut and signs in; the
   console catches up at once. If the console's own check stops, the stop is
   shown on screen and the next daily run sends the one email.

The account check reads the account from the portal's own answer, not from the
page (the statement page never shows the company name). `account.source` pins
one read operation on an answer host (for example `_m=get_corporate`) and one
field path in its JSON answer. From each HTTP 2xx, `ret` 0 answer to that
operation the bot reads that one field, a string or number, and compares its
SHA-256 (trimmed, single-spaced, lower case) with `account.expected_sha256` in
memory, keeping only whether it matched. Nothing is listed or downloaded, and a
keep-alive is not `LL_OK`, until a matching answer came in the same run. Any
answer for a different account stops with `LL_WRONG_ACCOUNT` and latches the
same way; a session stop or a guard refusal wins over it. No matching answer
within one step's time (no call, a non-zero `ret`, a missing field or one of
another type) stops with `LL_LAYOUT_DRIFT`, `drift.key` `account_source`, and a
count-only note in `drift.account_source`: `operation_seen`, `ret_zero`,
`field_present`, `field_type`, and the plain key names (`data_keys`) of the
last object on the field path (`keys_at`), other names only counted
(`other_keys`). That is enough to fix the field in one config edit. The value
itself is never printed or stored: output shows only the masked form from the
config (`***` and the last 3 characters).

The profile folder holds the session, so its access list is the protection:
inheritance off, and only the Windows user that runs the bot and SYSTEM may
have entries. Every run and the sign-in console check that first and refuse to
start otherwise (`LL_STATE_ERROR`, `acl` names the reason). The folder's
contents are never printed or copied. The daily task must run as the same
Windows user that signed in, with a password logon: Chromium protects the
saved cookies with a key that only that user's logon can open.

## Why it needs a guard

The courier portal has no read-only role, so the saved sign-in belongs to an
Admin login that could place orders or top up the prepaid wallet. Every request
the bot's browser starts is decided by a read-only guard before it is sent:

| Request | Rule |
|---|---|
| Writes (anything but GET, HEAD, OPTIONS) | Refused unless they match an exact entry in the config **and** that entry's step is open. Each entry may pin the request's operation query key (for example `_m=refresh_token` on a shared API gateway path); the write must then carry exactly that key and value. The renewal entry (`purpose: refresh`) is open for one request per run; a second renewal is refused and stops the run (`refresh_refused`). The statement export entry, if the portal needs one, is open only inside one file download, for one request. Refused even then if the path or query names an order, wallet, top-up, payment, team, user or similar action. There is no sign-in write. |
| Page loads (main page and popups) and in-page route changes | Only the statement page, any listed landing page and the statement download paths (`guard.download_hosts` and `guard.download_paths`). A statement file reached this way always goes to the download step, even when the server answers a plain or inline PDF that a browser would otherwise open; a file name the server gives is kept, so its month is still checked. A sign-in path (`login_paths`) is never opened: reaching one stops the run as `login_page`. |
| Reads (scripts, styles, data) | Only the portal host and the hosts listed in the config. A read to the portal host is allowed whatever its path: this assumes the portal never changes anything on a GET request. A GET to any other host is allowed only as a listed read operation (see Config). |
| Bot-check hosts (reCAPTCHA, hCaptcha, Turnstile and similar) | Always refused; the run stops as `human_check`. The bot never loads, answers, skips or fakes a human check. One exception to the stop, not to the refusal: the portal's app preloads the hCaptcha SDK script on its pages, so a GET loaded as a script to exactly `js.hcaptcha.com/{n}/api.js` is refused, counted (`captcha_script_refused`) and does not stop the run. The script never runs, so no challenge can show. Any other path or bot-check host, a fetch or frame load of that URL, a captcha frame or marker on the page, the sign-in page or a refused session answer still stops. |
| Websockets | Taken by the guard and never connected onward. |
| Service workers | Blocked, so no request can leave the guard's sight. |

Answers: for requests to an `answer_hosts` host, the bot reads only the
top-level JSON number `ret` (bodies over 256 KiB are not read). `ret` 10001,
10004, 42401 or 42402, or HTTP 401 or 403, means the portal no longer accepts
the sign-in (`session_refused`). A renewal answered with anything but 2xx and
`ret` 0 is `refresh_refused`. A nonzero `ret` on a `session.needed_operations`
request (for example the statement list) is `unexpected_response`; on any other
request (a banner, a widget) it is only counted. Message texts, tokens and the
rest of the body are never read.

Redirects:

- Writes, page loads and answer-host requests are sent by the bot itself with
  redirects turned off. A redirect is handed back to the browser only when the
  guard allows its target; a redirect to a sign-in path stops the run as
  `login_page`. A write redirected with its method kept (307 or 308) is always
  refused, so a write is never sent to a second address.
- Other reads go out through the browser, which follows their redirects on its
  own. If a response then arrives for a target the guard refuses, the run
  stops afterwards. That read (a GET) will already have reached its target.

A refused page load or write stops the run with `LL_GUARD_BLOCKED` (it does
not latch: a builder looks first). Each request that stopped the run is kept in
the state file (table `refused_requests`, at most 20 different ones a run):
category, reason, method, host, path shape, query key names, and how many
times. Of the query values only the operation name (`_m`) is kept; the body is
never read. What could hold a value is masked: digits in the host name (`{n}`),
a path part that is not made of plain words (`{x}`), a query word without a value
(`{k}`) and a method outside the usual ones (`{m}`). Two plain words joined by a
colon show (`authTokens:generate`); the part after `projects` or `installations`
is an id and never shows, also after a doubled slash, and neither does a part of
more than 24 characters.
`session-info` shows the newest such run as `last_guard_stop`, with the same
masks on a stop that an older version stored.
Writes the portal fires by itself (for
example usage tracking) can be listed under `quiet_writes`: they stay refused,
but no longer stop the run. A quiet entry may use `{n}` once for a run of 1-12
digits: in one path segment (`/api/v{n}/collect`, `/api/{n}/envelope/`), or
once in the first label of its host (`o{n}.ingest.example.net`). A fixed part of
its path may also hold one colon (`authTokens:generate`, the token renewal of the
page's Google Firebase component, listed in the example config); no other kind of
entry may. Nothing broader is accepted.

When the session ends in several ways at once, the reason is chosen in this
order: `human_check`, `login_page`, `session_refused`, `refresh_refused`,
`unexpected_response`, then a guard refusal.

## What a run does

1. Takes the single-run lock (a second run, or a run while the sign-in window
   is open, exits with `LL_RUN_IN_PROGRESS`).
2. If the run is latched, stops with that code (`action: latched`) without
   opening the browser; it resends the alert only if its last send did not go
   out.
3. Checks the profile folder (missing or never signed in: `LL_SIGN_IN_NEEDED`
   `no_session`, which latches; a wider access list: `LL_STATE_ERROR`).
4. For a download: if both files for the month are already filed, stops with
   `LL_ALREADY_FILED` without opening the portal.
5. Opens the saved profile headless, set to Singapore English (`en-SG`) and
   Singapore time, on the statement page, waits for the signed-in marker and
   checks the account from the portal's own profile answer.
6. Keep-alive: waits for the page to settle and closes. Download: reads the
   statement rows (where a row shows the month name only, the year comes from
   the page's year picker), takes each file as a browser download, files it
   under its own name and deletes the browser's copy. If the portal's own file
   name carries the statement's dates, both must be in the month asked for, or
   the run ends with `LL_FILE_INVALID`. It checks the files are a real PDF and
   a real Excel workbook (no macros), checks the guard refused nothing, and only
   then stages both. A file may be slow: `timeouts.download_ms` starts again
   when the click is done, when the page asks for the file and when the file has
   arrived. A file that was asked for and does not come ends the run with
   `LL_FILE_INVALID`, and so does a wait that ends while another request that
   the page sent after the click has no answer. A click after which the page asks
   for nothing is `LL_LAYOUT_DRIFT`.
7. Staged files are never overwritten. A second copy of a month with different
   contents goes to `_review` and the run ends with `LL_DUPLICATE_CONFLICT`.
8. `run` and `download` then copy every filed statement that the shared drive
   folder does not have yet, whatever the portal step ended with.

Every run prints one JSON line: the result code, a plain message, the action
(`download`, `keep_alive`, `latched` or `none`), the reason for a stop, the
alert outcome, the masked account, the files (name, size, SHA-256) and a
summary of what the guard refused (host and path shape, never queries, and
`captcha_script_refused`: how many hCaptcha SDK script loads it refused). It
never prints a cookie, token, portal text or file contents. With `--shapes`
(on `list` or `download`) it also prints every request the guard decided, as
method, host, path shape and query shape (short plain operation words only;
other names `{k}`, values `{v}`, ids `{x}`, digits `{n}`, anything holding an
`@` masked).

A `LL_LAYOUT_DRIFT` line holds a `drift` block: `key` names the step that did
not match, and `selectors` gives, for each selector in the config, how many
elements `matched` and how many were `visible`. Only config key names and
numbers are printed: never the selector text, page text or a screenshot. An
`account_source` drift also holds the count-only `account_source` note (see
"How the sign-in works").

A `LL_FILE_INVALID` line gives the reason in `detail`: `file did not come`,
`request not answered` (no file was asked for yet; this one also holds the
`drift` block, since the page may have changed), `download broke off`,
`not a valid summary file`, `not a valid breakdown file` or
`statement month mismatch`. `run`, `keep-alive`, `list` and
`download` print these blocks; `sign-in` prints plain lines only.

## The copy to the shared drive

`paths.drive_dir` names a folder that Google Drive for desktop keeps in step
with the shared drive. While it is `null` or left out (the default), nothing is
copied. Once it is set, each daily `run` and each `download` copies every filed
statement that is not there yet, oldest month first, in whatever order the
months were downloaded. It needs no portal visit, so a day with nothing due and
a day that waits for the owner's sign-in copy too.

- Only a staged file that still has the SHA-256 it was filed with is copied. It
  is written straight under its own name (never by a rename, which leaves stray
  copies in Drive) and read back by SHA-256. A bad copy is removed again.
- A file that is already there is never overwritten: the same bytes count as
  copied, other bytes are `different_file`. Only the unfinished part of a copy
  this job itself began (a run that was killed) is completed.
- The folder is never made. A missing folder usually means Google Drive is not
  running on the PC.
- One file that fails does not hold back the others, and is tried again by the
  next run. Once a file is copied, people may move or delete it: it does not
  come back. A new `paths.drive_dir` gets every filed month.

The output line's `copy` block lists the months `copied` and `failed`, each
failure with its reason: `folder_missing`, `staged_file` (missing or changed on
this PC), `different_file`, `write_failed` or `readback_mismatch`. A failed copy
turns a good run into `LL_COPY_FAILED`; a run that stopped for another reason
keeps its own code. It also sends one event (`xb.courier.copy_alert.v1`: the
date, up to 20 months with a reason each, how many more, the portal's display
name), once per failed copy, and again only if that send failed.

## Commands

```powershell
python -m courier_statement_downloader --config <config.json> check-config
python -m courier_statement_downloader --config <config.json> sign-in
python -m courier_statement_downloader --config <config.json> session-info
python -m courier_statement_downloader --config <config.json> run
python -m courier_statement_downloader --config <config.json> keep-alive
python -m courier_statement_downloader --config <config.json> list
python -m courier_statement_downloader --config <config.json> download --month 2026-11
```

- `check-config` reads the config only (no browser) and prints what the guard
  allows, without the account hash or any secret name.
- `sign-in` is the owner's console (the shortcut). `--no-run` saves the sign-in
  only (no check visit); `--close-after N` sets the auto-close (default 15).
  It prints plain lines, not JSON.
- `session-info` opens no portal page. It prints the profile state, the access
  list check, the last sign-in and last visit days, the latch (with its alert
  outcome), the last run the guard stopped with the shapes of the refused
  requests (`last_guard_stop`), the months copied and still waiting for the
  shared drive folder, each with its reason (`shared_drive`; `null` while no
  folder is set), the next action, and `numbers`: the portal's cookies (how many,
  how many end with the browser session, the earliest and latest expiry date,
  read from the cookie database's host and expiry columns only) and, from the
  page's own storage record, `client_expires_in` (seconds) and how many hours
  ago the sign-in was (`signed_in_hours_ago`). The storage numbers are read by
  a script on the portal's origin in a headless browser whose every request is
  answered locally or refused, so the portal is never contacted. A number the
  profile does not hold is `null`; `"busy"` means a run holds the profile.
- `run` is the daily task. After every daily run that holds the lock it also
  writes a codes-only `last_run_status.json` into `paths.state_dir` for the
  server's daily health check (`status.py`: the result code and exit status,
  what the run chose, `keep_alive_only`, the newest fully filed month and a
  count of missed months; while `paths.drive_dir` is set also a count of filed
  months not copied yet; no account, file name, path or page text). A failed
  write adds `"status_file": "write_failed"` to the output line and keeps the
  result code. `keep-alive`, `list` and `download` do one thing
  each, for supervised runs, and leave the status file as it was. `download` without `--month` takes last month in
  Singapore time.

## Config

Copy `config/courier.example.json` to a private folder outside the repository
and fill every `REPLACE_WITH_` value. The reader refuses unknown keys, leftover
placeholders, plain http (except a loopback test portal), and path patterns
other than these: literal segments, `{id}` or `{month}` as a whole segment, an
optional trailing slash, for quiet writes only `{n}` once and one colon inside a
fixed part and, for `guard.download_paths` only, exactly one leading `//` (a
file store's pre-signed file URL whose key itself starts with `/`, such as
`//statement/{id}/{id}/{id}/{id}`; such an entry matches only a path starting
with exactly `//` whose rest is plain, never `///`). Page paths are
literal. It also refuses page paths and allowed writes that name a money or
account action, write methods other than POST, a sign-in path among the page
paths, and a config with a password login (schema v1).

- `portal.login_paths`: the portal's sign-in page paths. The console opens the
  first; the bot treats reaching any of them as the end of the session.
- `guard.writes`: the renewal entry (`purpose: refresh`, pinned to its
  operation key) and, only if the portal needs one, a `statement_export` entry.
- `guard.answer_hosts`: the hosts whose JSON answers the bot reads `ret` from
  (and, from the `account.source` operation's answer, the account field).
- `session.profile_dir`: the private profile folder (made by the set-up
  script). `session.check_days`: days between keep-alive visits (1-7).
  `session.keep_alive_only`: true makes `run` visit but never download (the
  measuring step). `session.needed_operations`: the operation keys whose failure
  stops the run (for example the statement list). `session.headed` (default
  false): true shows the bot's browser window, a fallback if the portal turns
  out to refuse a headless browser with the saved sign-in (checked in live
  step L2).
- `account.expected_sha256` and `account.masked`: see "How the sign-in works".
  Compute the hash on the server PC from the company name as the portal shows
  it; never put the name itself in a file.
- `account.source`: exactly `{"operation": "<name>=<value>", "field":
  "<key>.<key>"}`. The operation is one pin of plain letters, digits and `_`;
  the field is 1-4 plain keys joined by dots. Neither may name a token,
  password, secret, key, cookie, session or auth, and the operation may not
  name an action the guard always refuses; anything else is
  `LL_CONFIG_INVALID`. `check-config` shows both.
- `alert`: the loopback n8n webhook, the Header Auth header name and the
  Windows Credential Manager entry that holds its secret (read at send time,
  never printed). `enabled: false` switches the email off (the latch still
  holds).
- `paths`: `state_dir` and `staging_dir` on this PC, and `drive_dir`, the
  shared drive folder (optional, default `null`: no copy). `drive_dir` may not
  be inside or around the profile, state or staging folder or the repository
  clone. `check-config` shows only whether it is set.
- `timeouts` (optional): `step_ms`, one page step (default 30 seconds), and
  `download_ms`, one step of a statement file's download (default 60 seconds).
- `selectors`: `logged_in`, `signed_out`, `captcha_marker`,
  the statement row and its parts. `year_picker` (optional) names the statement
  page's year control; for a picker that is not a `<select>`, `year_option`
  names one year's option and holds `{year}`.

`read_operations` (optional) lists GETs the portal's pages make to a host that
is not a read host, such as a regional gateway's country list. Each entry has
a `host`, an exact `path` and one or more `operations` pins written as
`name=value`; the GET must carry exactly one of them, once. The host is exact,
or starts with `{region}` (2-12 lower-case letters) followed by the exact rest
of the host, for example
`{"host": "{region}-gw.example.com", "path": "/index.php/", "operations": ["_m=country_list"]}`.

## Result codes

| Code | Exit | Meaning | Who acts |
|---|---|---|---|
| `LL_OK` / `LL_ALREADY_FILED` / `LL_NOTHING_DUE` | 0 | Done, or nothing to do | Nobody |
| `LL_NOT_YET_AVAILABLE` | 10 | The month is not listed yet; `alert_due` turns true after the 12th | Nobody; the daily run tries again |
| `LL_SIGN_IN_NEEDED` (with a `reason`) / `LL_WRONG_ACCOUNT` | 20 | The session ended or is for another account. Latched: one email, then no portal visit until a new sign-in | The owner double-clicks the shortcut and signs in |
| `LL_LAYOUT_DRIFT`, `LL_FILE_INVALID`, `LL_GUARD_BLOCKED`, `LL_STATE_ERROR`, `LL_UNEXPECTED_ERROR` | 30 | Stopped without filing anything new. A drift prints its `drift` block; `LL_FILE_INVALID` is a file that did not come or is not a valid statement file, with the reason in `detail` | A builder looks before the next run |
| `LL_COPY_FAILED` | 30 | The portal step was fine, but a filed statement is not in the shared drive folder. One email; the next run tries again | Whoever gets the email: Google Drive on the PC, or a different file with the same name |
| `LL_DUPLICATE_CONFLICT` | 30 | A different copy is kept in `_review` | A builder compares the copies |
| `LL_CONFIG_INVALID`, `LL_BROWSER_UNAVAILABLE` | 2 | Local set-up problem | A builder fixes the config or browser |
| `LL_RUN_IN_PROGRESS` | 40 | Another run or the sign-in window holds the lock | Nobody |

`reason` is one of `no_session`, `login_page`, `human_check`,
`session_refused`, `refresh_refused` or `unexpected_response`.

## Tests

```powershell
cd courier-statement-downloader
python -m pip install --requirement requirements.txt
python -m playwright install chromium
python -m unittest discover -s tests -t . -v
```

The browser tests run real Chromium against a fake portal on 127.0.0.1 with
synthetic data only. A test harness plays the person: it opens the fake
sign-in page once in the profile; the bot's code never does. Every token the
fake portal issues holds a canary that must never show in a result, the state
file, a staged file or an alert event. They show:

- each way a session ends (redirect, page load or in-page route to the sign-in
  page, a human check, `ret` 42401, HTTP 401, a signed-out page, a page server
  error, no signed-in page, a failing needed answer, a renewal answered 10001,
  10004, a refusal or a server error) stops with its reason, downloads nothing,
  latches, sends one alert event, and that the next runs contact the portal
  not at all and send nothing;
- that the page's renewal is allowed once and the renewed token reaches the
  profile (the fake portal accepts only its newest token, so a second visit
  passes only if the first saved it), and a second renewal stops the run;
- that a keep-alive visit makes the renewal and no other write and downloads
  nothing, that the daily `run` keeps alive on the 1st and downloads from the
  2nd, that a wrong account stops without showing the account, and that a new
  sign-in ends the latch and catches up every missed month, oldest first;
- every guard case, each checked against the fake server's own request count:
  an order POST fired by the page, the bot clicking an order button, a top-up
  link and popup, an unknown write, an order body posted to the renewal path,
  a renewal answered with a 307 to an order path, a download answered with a
  302 to an order page, an export write outside a download or twice in one, a
  service worker and a websocket;
- statement files on a second loopback host (a fake file store whose URL path
  starts with `//`): an attachment, a plain PDF, an inline PDF, a popup and a
  server-named file are all filed, the store gets the exact `//` path and no
  portal cookie; a `///` path and a config without the store's entries are
  refused before anything reaches the store;
- the account check from the profile answer: a match, another account, two
  answers that differ, a session-ending `ret` on that answer, and each drift
  (no call, a non-zero `ret`, too large, a missing field, a field that is an
  object, the field only in another operation's answer), with the count-only
  note and neither account name anywhere in the output;
- statement files that come late: one slower than a page step is still filed, a
  page that freezes for some seconds as the bot clicks is waited for, a file that
  never comes is `LL_FILE_INVALID`, and a click that asks for no file is a drift;
- the year picker, server-named downloads, invalid files and drift counts;
- the sign-in console end to end: a plain Chromium window (headless in the
  test, and without Chrome's sandbox, which fails now and then on the hosted
  CI runner) saves the sign-in, and the bot's own browser then uses it. The
  owner's window keeps the sandbox on; the runbook checks it on the server PC
  (step L1a);
- that `session-info` reads its numbers with no request reaching the portal;
- the set-up script on a real temporary folder (the access list it writes is
  one the downloader accepts) and the task installer's dry run.

The run matrix (`tests/test_run_matrix.py`) drives the run logic with a
scripted portal: every code and reason, the latch journey (one email, two
silent days, a failed send resent until it goes out, a stop shown only on the
console's screen emailed by the next run), the catch-up after a long stop (the
months chosen, the cap, a month no longer listed, last month not out yet),
`check_days` spacing and keep-alive-only mode. The copy to the shared drive
(`tests/test_drive_copy.py`) runs the same way against a real temporary folder.
Chromium blocks some loopback traffic from a page the bot
served itself, so redirects, websockets and answer reading are also tested by
driving the portal's handlers directly with stand-in objects
(`tests/test_portal_wiring.py`).
