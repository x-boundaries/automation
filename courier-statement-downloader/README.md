# Courier statement downloader

Downloads the courier's monthly statement (a PDF summary and an Excel
breakdown) from the courier's business portal and files it in a local staging
folder on the server PC. A later step copies the staged files to the accounts
Drive folder; a scheduled task runs it each month. Neither is part of this
package yet, and nothing here runs on its own.

## Why it needs a guard

The courier portal has no read-only role, so the bot logs in with an Admin
login that could place orders or top up the prepaid wallet. Every request the
browser makes goes through a read-only guard first:

| Request | Rule |
|---|---|
| Writes (anything but GET, HEAD, OPTIONS) | Refused unless they match an exact entry in the config: the login request and, if the portal needs one, the statement export request. Refused even then if the path or query names an order, wallet, top-up, payment, team, user or similar action. |
| Page changes (new pages and in-page route changes) | Only the login page, the statement page, any listed landing page and the statement download paths. |
| Reads (scripts, styles, data) | Only the portal host and the hosts listed in the config. |
| Bot-check hosts (reCAPTCHA, hCaptcha, Turnstile and similar) | Always refused; the run stops with `LL_CAPTCHA`. |
| Websockets | Never connected. |

A refused page change or write stops the run with `LL_GUARD_BLOCKED`, so a
portal change is noticed instead of worked around. Writes the portal fires by
itself (for example usage tracking) can be listed under `quiet_writes`: they
stay refused, but no longer stop the run.

## What a run does

1. Takes the single-run lock (a second run exits with `LL_RUN_IN_PROGRESS`).
2. For `download`: if both files for the month are already filed, stops with `LL_ALREADY_FILED` without opening the portal.
3. If the login was refused, asked for a one-time code or met a bot check earlier the same day (Singapore time), stops with that code without opening the portal. The bot tries the login at most once a day after such a result.
4. Opens a fresh headless browser (no saved session), logs in once with the password option, and reads the statement rows.
5. `list` reports the months shown and which are filed. `download` downloads the month's two files, checks they are a real PDF and a real Excel workbook (no macros), and only then stages both.
6. Staged files are never overwritten. A second copy of a month with different contents goes to `_review` and the run ends with `LL_DUPLICATE_CONFLICT`.

Every run prints one JSON line: the result code, a plain message, the files
(name, size, SHA-256) and a summary of what the guard refused (host and path
shape, never queries). It never prints the login, portal text or file contents.

## Commands

```powershell
python -m courier_statement_downloader --config <config.json> check-config
python -m courier_statement_downloader --config <config.json> list
python -m courier_statement_downloader --config <config.json> download
python -m courier_statement_downloader --config <config.json> download --month 2026-11
```

`check-config` reads the config only (no browser). `--headed` on `list` or
`download` shows the browser window. `download` without `--month` takes last
month in Singapore time.

The login comes from two environment variables, `COURIER_PORTAL_USERNAME` and
`COURIER_PORTAL_PASSWORD`, which the run removes from its own environment as
soon as it starts, so the browser never inherits them. On the server PC they
are kept in Windows Credential Manager through the Toolkit's `toolkit env` and
passed only to this command; they are never typed into a chat, a file or this
repository.

## Config

Copy `config/courier.example.json` to a private folder outside the repository
and fill every `REPLACE_WITH_` value. The reader refuses unknown keys, leftover
placeholders, plain http (except a loopback test portal), path patterns other
than literal segments with `{id}` or `{month}`, and allowed writes that name a
money or account action.

## Result codes

| Code | Exit | Meaning | Who acts |
|---|---|---|---|
| `LL_OK` / `LL_ALREADY_FILED` | 0 | Done, or nothing to do | Nobody |
| `LL_NOT_YET_AVAILABLE` | 10 | The month is not listed yet; `alert_due` turns true after the 12th | Nobody until the 12th, then the owner |
| `LL_LOGIN_FAILED`, `LL_OTP_REQUIRED`, `LL_CAPTCHA` | 20 | The login needs a person | The owner checks the login in a browser |
| `LL_LAYOUT_DRIFT`, `LL_FILE_INVALID`, `LL_GUARD_BLOCKED`, `LL_DUPLICATE_CONFLICT`, `LL_STATE_ERROR` | 30 | Stopped without filing anything new | The owner or a builder looks before the next run |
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
synthetic files only. They prove that order, top-up, unknown and redirected
requests never reach the server, that one-time-code and bot-check pages stop
the run, and that the login never appears in the output, state or staged files.
