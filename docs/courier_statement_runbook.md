# Courier statement downloader: runbook

The courier statement downloader (`courier-statement-downloader/`) files the courier's monthly statement (a PDF summary and an Excel breakdown) in a staging folder on the server PC. It reuses a sign-in the owner made by hand: the bot never signs in and never answers a human check. How it works, its guard and its result codes are in the [package README](../courier-statement-downloader/README.md).

**Status (30 Dec 2026):** daily downloading is on since 26 Dec 2026 (`session.keep_alive_only: false`). The task (09:30 SGT every day) visits once a day to keep the sign-in fresh, downloads last month's statement from the 2nd, and copies each filed statement into the courier's folder in **03 Utilities** on the shared drive. Every month the portal listed is filed and copied: January 2025 to November 2026. The sign-in alert email is on since 24 Dec 2026. **Not yet proven:** a download by the daily task itself; the first is due from 2 Jan 2027, for December 2026. **Still open:** L7. Every live step needs the owner's OK through the Controller at the time, and every step where the bot opens the portal gets an external-operation preflight first. Merging changes nothing live.

## For the owner

- You sign in once, with the desktop shortcut: a normal browser window opens on the courier's sign-in page. Sign in as usual (including the "I am human" check), and close the window when you see your account. A small window then says, for example, "Signed in as ***ltd. Courier is connected again." and closes by itself.
- After that the PC visits the statement page once a day so the sign-in stays fresh, and downloads last month's statement from the 2nd of the month. After a stop it also fetches any earlier month it missed that the portal still lists. You get no emails while all is well.
- When the courier ends the sign-in (it may do so every few days or weeks: the real number is measured in step L3), you get **one** email: "Courier needs you to sign in again". The PC stops visiting until you sign in. Double-click the shortcut and sign in; any statement that is due is fetched straight away.
- To stop it: ask Claude to disable the scheduled task. Nothing else depends on it.

## Parts and where they live

| Part | Where | Notes |
|---|---|---|
| Code | a pinned clone `C:\XB\golive\automation-courier-<sha7>` | The task and the shortcut run from it, never from a shared checkout. From step L3 on, the clone must be at or after the commit that adds the daily status file (`courier-statement-downloader\courier_statement_downloader\status.py`); an older clone writes no `last_run_status.json`. |
| Python and its browser | a runtime folder outside the repository | `python -m pip install -r requirements.txt`, then `python -m playwright install chromium` as the task's Windows user (or set `PLAYWRIGHT_BROWSERS_PATH` for that user). Keep Windows' usual access on the browser folder (Users may read and run): the sign-in window runs Chrome's sandbox, which cannot start from a folder only one user may read. Never put the browser inside the private sign-in folder. |
| Config | a private `courier.local.json` beside the runtime | From `config/courier.example.json`. Holds no secret. `account.expected_sha256` is computed on the PC from the company name as the portal's Business details page shows it. `account.source` names where the bot reads the account: the pinned profile operation (`_m=get_corporate`) and the answer field holding the company name. |
| Sign-in folder | `session.profile_dir` | Made private by `scripts/setup_courier_session.ps1` (only the task's Windows user and SYSTEM). Holds the session: never copied, printed or backed up. `check-config` refuses it inside, around or equal to the state folder, the staging folder or the repository clone, and the sign-in window refuses a browser kept inside it. |
| State and staging | `paths.state_dir`, `paths.staging_dir` | The run record (sign-ins, visits, the latch and its alert, what was copied) and the staged files. |
| Shared drive folder | `paths.drive_dir` | The courier's own folder in 03 Utilities, which Google Drive for desktop syncs on this PC. Set since 25 Dec 2026 (step L6a). Its path stays in the private config only. |
| Shortcut | the owner's desktop on the server PC | Made by the set-up script; runs `sign-in`. |
| Daily task | `\XB\Courier Statements`, 09:30 | Made disabled by `scripts/install_courier_statement_task.ps1`; Password logon as the same Windows user. |
| Alert email | n8n `Courier Statements - Sign-in Alert Email` -> `XB Ops Alert Email` (system `COURIER`) | Webhook on 127.0.0.1 with its own Header Auth credential; the secret is also in the Windows Credential Manager entry `alert.credential_target`. |

## Live steps

Do them in order. Each needs its own OK; the step says what reaches the courier portal.

| Step | What | Reaches the portal |
|---|---|---|
| P0 (local prep) | Make the pinned clone at the merge commit (at or after the commit that adds `courier-statement-downloader\courier_statement_downloader\status.py`; see "Re-pin before L3" below), the runtime (Python, `chromium`), and the private config with `alert.enabled: false` and `session.keep_alive_only: true`; run `check-config`. Check the browser folder: it sits outside the private sign-in folder, and `icacls` on its `chrome.exe` lists `BUILTIN\Users` with read and execute (`RX`); if not, grant it on the browser folder only (`icacls <browser folder> /grant *S-1-5-32-545:(OI)(CI)(RX) /T`) and check again. Without it the sign-in window cannot load the page. Run `scripts\setup_courier_session.ps1` dry, then with `-Apply -NoCheckRun` (private folder, and a shortcut that saves the sign-in with no check visit). Back up the config and record its SHA-256. | nothing |
| L1a (agent, just before L1) | Check that the sign-in window works on this PC with Chrome's sandbox on, as the owner will use it (CI tests the window without the sandbox, because the hosted runner's sandbox fails now and then). As the task's Windows user, start the bot's `chrome.exe` the way the shortcut does (`--user-data-dir=<a new empty temporary folder> --no-first-run --no-default-browser-check <the sign-in page URL>`), with no other flag. Confirm the sign-in page shows, close the window without signing in, then delete the temporary folder. If the page does not load, stop: check the browser folder (P0) before the owner tries. | the sign-in page only, no sign-in |
| **L1** | **The owner signs in** with the shortcut. The shortcut's check visit is off for L1 (`-NoCheckRun`); after L2, run the set-up script again with `-Apply -ReplaceShortcut` so later sign-ins check and catch up at once. Then `session-info`: the numbers (cookie count and expiry dates, `client_expires_in`, hours since the sign-in), nothing else. | the owner's own sign-in only |
| L2 | Same day: one supervised `keep-alive` (headless). It must end `LL_OK` with `account.match` true. If it stops at once with a sign-in reason, decide with the Controller whether to try `session.headed: true`. If it ends `LL_LAYOUT_DRIFT` with `drift.key` `account_source`, fix `account.source.field` from the drift note (see below) and run it once more. | one visit |
| L3 | First check the pinned clone has `courier-statement-downloader\courier_statement_downloader\status.py` (see "Re-pin before L3" below); if not, re-pin before anything else. Measuring: install the daily task from that clone (`scripts\install_courier_statement_task.ps1`, dry run first), run it once by hand, then enable it with `keep_alive_only: true`. It visits once a day and never downloads. Check that the run by hand left `last_run_status.json` in `paths.state_dir`, and add `Courier Statements` to the daily health check's `known_tasks` the same day (or next morning's health email shows WARN `unknown_task`); the health job itself is switched on at [daily health step HC2](daily_health_check.md#courier-statements). Report `session-info` at day 14 and at the session's first natural end (the latch). If the courier ends sessions within hours even with daily visits, stop and take it back to the owner. | one visit a day |
| L4 | One supervised `download --month 2026-11`; check the two staged files. | one visit |
| L5 | Alert path, under the n8n safety router: re-import `XB Ops Alert Email` with system `COURIER` (it keeps its published state and credentials), import `Courier Statements - Sign-in Alert Email` inactive, set its webhook path, create its own Header Auth credential, save the same secret in the Credential Manager entry, send one test event to the owner, then activate. Set `alert.enabled: true`. | none (n8n and Gmail) |
| L3b | Let the page's token request pass without ending the run: see "Step L3b" below. Before L6. | none |
| L6 | Switch the task to full mode: `keep_alive_only: false` (download from the 2nd plus the daily visit). Done on 26 Dec 2026. | daily |
| L6a | Copy each statement into the shared drive folder: see "Step L6a" below. Done: first copy by the daily task on 26 Dec 2026. | nothing extra: the ordinary daily run makes the first copy |
| L7 | The owner removes the courier password from the PC's secret store (no longer used by anything). | none |

While `alert.enabled` is `false` (before L5), a stop still latches (no further visits) but sends no email: check `session-info`.

### Account check from the profile answer: executor re-run

The statement page never shows the company name, so the account comes from the portal's own answer to `_m=get_corporate` on the gateway host (already an answer host; no guard change). The bot hashes one field of a `ret` 0 answer in memory and keeps only whether it matched. After the change that added `account.source` is merged:

1. Re-pin the task clone and the sign-in shortcut to a fresh clone at the merge commit. The shortcut stays `-NoCheckRun` until L2 passes.
2. Config (back up and record the SHA-256 before and after): add `account.source` as `{"operation": "_m=get_corporate", "field": "data.<key>"}`, with the key from the change's notes or the drift note below; set `account.expected_sha256` to the hash of the Business details COMPANY NAME and `account.masked` to `***` plus its last 3 characters; remove `selectors.account_marker` (it is refused now). `check-config` must be `LL_OK` and shows `account_source`.
3. Human check first: the statement page preloads the hCaptcha SDK script on every visit (waiting 24 hours did not stop it). The guard refuses that script and counts it in the result's `guard.captcha_script_refused` (3 per visit so far) without stopping. Never allow `web_user.php`. If a visit still stops `LL_SIGN_IN_NEEDED` `human_check`, that is a real human-check sign (a challenge frame or marker, another hCaptcha path or bot-check host): stop and report to the Controller. That stop **latches** like any sign-in stop: no further visits until the owner signs in again with the shortcut, which clears it.
4. L2: one supervised `keep-alive`. It must end `LL_OK` with `account.match` true. If it ends `LL_LAYOUT_DRIFT` `account_source`, read `drift.account_source` (counts and key names only, never values):
   - `operation_seen` 0: the page did not ask for the profile in one step's time. Report it; do not change the field.
   - `ret_zero` 0: the answers were not `ret` 0 (or too large or not JSON). Report it.
   - `field_present` false: `data_keys` lists the plain key names of the object at `keys_at`; pick the company-name key, set `field` to `keys_at` plus that key, then back up, `check-config` and repeat L2 once.
   - `field_type` `object`: the field holds an object; its keys are in `data_keys`, so add one more level the same way.
   - Pick the key with care: a key that holds some other text or number (not the company name), or a company name written differently from the one that was hashed (beyond spaces and capitals), ends `LL_WRONG_ACCOUNT`, not a drift. That stop **latches**, so the next visit needs the owner's sign-in. If it happens, fix the key or the hash, then ask the owner to sign in again before repeating L2.
5. Make the shortcut again with `-Apply -ReplaceShortcut` (check visit on), then carry on with L4.

**Re-pin before L3.** The daily task and the shortcut must run from a pinned clone at or after the commit that adds the daily status file (`courier-statement-downloader\courier_statement_downloader\status.py`, the daily health check's courier change). A clone made at an earlier merge commit has no status writer: its runs leave no `last_run_status.json`, so the L3 check fails and the daily health step HC2 can never pass. If P0's clone is older, wait until that change is on `main`, then make a new pinned clone `C:\XB\golive\automation-courier-<sha7>` at its merge commit or later, run `check-config` from it, and run `scripts\setup_courier_session.ps1` from it with `-Apply -ReplaceShortcut` (keep `-NoCheckRun` while step L2 is not done yet, as in L1), so the shortcut runs from the new clone too. Do this before L1 where possible, so the shortcut the owner uses already runs from the new clone; at the latest, before L3. Then install the task from the new clone. The installer never replaces or moves an existing task, so fixing the clone after L3 needs the task deleted first (an owner-OK step).

### Step L3a: move the task to the version that records a refused request

Why: on 23 Dec 2026 the daily run ended `LL_GUARD_BLOCKED` with only the reason `write_not_allowed`. The page tried to send something the guard does not know, and nothing kept which request it was. From this change on the state file keeps its method, host and shape. The guard refuses exactly what it refused before.

Not between 09:15 and 09:45. Needs an OK for the task, and the task account's Windows password typed by the owner. The bot does not open the portal in this step.

1. Make the pinned clone `C:\XB\golive\automation-courier-<sha7>` at this change's merge commit or later. Keep the runtime folder, its browser and the private config as they are: this change needs no new package, and a newer browser could upgrade the saved sign-in's profile so that the old one can no longer open it.
2. From the new clone, with the runtime's Python: `check-config` ends `LL_OK`. Write down its `keep_alive_only` and the config's SHA-256.
3. **Dry run first, while the old task still exists:** run the new clone's `scripts\install_courier_statement_task.ps1` with the same user, config and Python, plus `-DryRun -TaskName "Courier Statements Check"`. The spare name is needed because the installer refuses a name that exists, also in a dry run. It registers nothing. If it does not end with "Dry run: would register", stop here: the old task is untouched.
4. Save the task's current definition (`Export-ScheduledTask`) in a private backup folder. `scripts\xb_repoint_task_clone.ps1` cannot move this task (its arguments start with `-m`, not with a script path), so delete `\XB\Courier Statements`, then run the new clone's installer under the real name (no `-DryRun`, no `-TaskName`) and enable the task.
5. Run the new clone's `scripts\setup_courier_session.ps1` with `-Apply -ReplaceShortcut`, so the sign-in shortcut uses the same version.
6. Check: the task is `Ready`, its working folder is in the new clone, and its next run is 09:30. `keep_alive_only` and the config's SHA-256 are the same as in step 2. `session-info` ends `LL_OK` and shows `last_guard_stop` (`null` until the guard stops a run).
7. After 15 minutes, check that no run started by itself: the task has no new last run, and `last_run_status.json` is as old as before.

**Undo:** the same steps with the old clone: its `check-config` and its installer's dry run under the spare name first, then delete the task, install, enable, and make the shortcut again. If its `check-config` refuses the config, take out what the older version does not know (see the undo of steps L3b and L6a) before the task is deleted. The state file works with both versions; the old one ignores the extra table. Keep the old clone until the new one has had a good daily run.

### Step L3b: let the page's token request pass

Why: since 23 Dec 2026 the page also renews a token of its Google Firebase component (`POST`, `firebaseinstallations.googleapis.com`, a path ending in `authTokens:generate`). It names no order, wallet or payment, but the guard did not know it, so every daily run stopped. Once it is listed as quiet it is still refused before it leaves the PC; it only stops ending the run.

Not between 09:15 and 09:45. The bot does not open the portal in this step. The new version comes first: an older one refuses a config with a colon in a quiet path, and every run would then end `LL_CONFIG_INVALID`.

1. Move the task and the shortcut to a clone at the commit that adds this step, or later, as in step L3a (all its steps).
2. Back up the private config. Add one entry to `guard.quiet_writes`, exactly as in `config/courier.example.json`, with the project name that the config's own `/installations` entry already holds. Keep `{n}` and `{id}` as written: `{id}` stands for the browser profile's own installation id, which never goes into the config.
3. From the new clone, `check-config` ends `LL_OK` and lists the entry under `quiet_writes`. That entry is the only difference from the backup.
4. **After the next 09:30 run:** `last_run_status.json` shows `LL_OK`, and `last_guard_stop` in `session-info` is still an older day. If the run stopped on another request, `last_guard_stop` holds its method, host and path. In the path plain words show, also two joined by a colon (`authTokens:generate`, `accounts:signUp`), while the project name after `projects`, the installation id (both also after a doubled slash) and anything else that is not plain words are `{x}`. Some request names are `{x}` too: one with a digit (`oauth2`) or with capitals side by side (`getURL`), one with a word over 16 letters, one of more than four words, one over 24 characters, and one with a two-letter word after a capital (`getMe`). At the start of a name a two-letter word shows (`accounts:me`), and so do At, By, Id, In, Of, On, To and Up after a capital when the name starts with a small letter (`signUp`, but not `SignUp`). A task still at 9fe4b1d also hides every name with a colon, `signUp` and plain names with a word of 13 to 16 letters (`registrations`), and can show a project name made of plain words, so keep its stops private. What to do then: a supervised run by hand, with the Controller's OK, prints the path, and that output stays private. A name over 24 characters is `{x}` even there: it needs a reviewed change to the mask first. Report the request to the Controller, and do not add it by yourself.

Steps L6 and L6a and the older months waited for that good run (25 Dec 2026).

**Undo:** take the entry out of the config first, then go back as in step L3a's undo.

### Step L6a: copy each statement into the shared drive folder

From this step on, every filed statement is copied into the courier's folder in 03 Utilities by itself, the two November 2026 files first. This step is done (26 Dec 2026); the text below stays for a new PC or a new folder. The daily task itself makes the first copy, in its ordinary 09:30 run; nothing else in this step opens the portal. Not between 09:15 and 09:45 (the daily run), and between 08:15 and the next 07:30 for the health check.

Readers come first: the health check must know the new status file, and the alert workflow the new event, before `paths.drive_dir` is set. Until it is set, the new version writes the same status file as before and copies nothing, so steps 1 to 4 change nothing the owner sees.

1. **Health email (n8n):** back up the live `XB Daily Health`, compare it with the export of the version that is live, and update it from the export at this change's merge commit or later, the same way as [HC1](daily_health_check.md#courier-statements) (private values and node ids carried in, workflow kept active, `staticData` never sent).
2. **Health checker:** move its pinned clone to the same commit; `check-settings`, then `run --no-send`: `courier_statements` stays `OK`.
3. **Courier alert (n8n):** if step L5 is done, update `Courier Statements - Sign-in Alert Email` from the same export with its webhook path, credential and called workflow carried in, and read it back. If L5 is not done, import this version there. Without it the copy still runs, but a failed copy's email is refused (`COURIER_KEYS`, HTTP 400; the run shows `send_failed` and sends it again the next day).
4. **Downloader:** move the task and the shortcut to a clone at the same commit, as in step L3a, with all its checks: the new installer's dry run under a spare name before the old task is deleted, `keep_alive_only` and the config unchanged, and no run started by itself after 15 minutes. If the task already runs from a clone that has `courier-statement-downloader\courier_statement_downloader\drive_copy.py` (for example since step L3b), there is nothing to move.
5. **The folder:** in File Explorer on this PC, as the task's Windows user, confirm that the courier's folder in 03 Utilities opens and that a file made there by hand shows in the shared drive on the web; delete that file. Back up the private config, set `paths.drive_dir` to the folder, and run `check-config`: `LL_OK` with `shared_drive_copy` true.
6. **First copy, by the daily task itself:** wait for the next 09:30 run. Until then run no `run` or `download` by hand and do not use the sign-in shortcut: they copy too, but from the signed-in Windows session. The task runs under a stored password, where a Google Drive letter may not be there, so only its own copy proves that it can reach the folder.
7. **After that run:** `last_run_status.json` is from that run and has `schema` `xb.courier_statements.status.v2` and `copies_waiting` 0, and `session-info` lists nothing under `shared_drive.waiting`. Both November files are in the folder, made at the time of the run; compare their SHA-256 with the staged ones, and check that both show in the shared drive on the web. The next 07:30 health check shows `courier_statements` `OK`.
8. **If the task cannot see the folder,** the run ends `LL_COPY_FAILED` with `folder_missing` and one email, and the statements stay safe on this PC. Set `paths.drive_dir` back to `null` and report it to the Controller. Do not make the copy by hand instead: every later month would fail the same way.

**Undo:** set `paths.drive_dir` back to `null`. Nothing more is copied, and files already copied stay. That is enough only while the task stays on this version. **To go back to a version without `drive_copy.py`, remove the whole `drive_dir` line from the config first:** the older version refuses the key even as `null` (`LL_CONFIG_INVALID`). Then go back as in step L3a's undo. The state file works with the older version too.

**Older months.** Done on 26 Dec 2026 for every month the portal listed (January 2025 to October 2026). If a month ever has to be fetched again, it is by hand, each with the Controller's OK for the portal visit: `list` shows which months the portal still has, then one `download --month <YYYY-MM>` per month, in any order. Fetch them after step 7, so that the task's own first copy is already proved. Each is then filed and copied in the same run. Fetching an older month does not change what the daily run looks for. At the end, compare the months `list` showed with `session-info`: `shared_drive.waiting` names every filed month that is not in the folder and why. A month the portal does not list ends `LL_NOT_YET_AVAILABLE`: name it in the report as not available.

## Day-to-day checks

```powershell
python -m courier_statement_downloader --config <courier.local.json> session-info
```

- `latch` not null: the session ended on `since` for `reason`; `alert` says whether the email went out (`sent`, `send_failed`, `pending`, `disabled` or `shown`; `shown` means the stop was on the sign-in console's screen only, and the next daily run sends the email). The fix is always the owner's sign-in.
- `last_guard_stop`: the newest run the guard stopped, with the day, the code and, for each refused request, the reason, method, host, masked path, query names and count (see below); never the installation id, the project name after `projects`, or a query value except the operation name (`_m`). The host is shown with only its digits masked and can itself hold a project name, so do not copy a stop into public text. A request name can be `{x}`: step L3b says when, and what to do. A stop kept by an older version is masked the same way when it is shown. `null` when there was none since step L3a.
- `shared_drive`: `null` while no folder is set; otherwise how many months are in the shared drive folder (`copied_months`) and which filed months are not yet, with the reason (`waiting`).
- `next_action`: `download`, `keep_alive`, `none` or `latched`.
- `numbers`: how long the session may last (see the package README). `"busy"` means a run or the sign-in window holds the profile.

| Daily run ends | Means | Who acts |
|---|---|---|
| `LL_OK`, `LL_ALREADY_FILED`, `LL_NOTHING_DUE` | Fine | Nobody |
| `LL_NOT_YET_AVAILABLE` | Last month is not listed yet; the next day tries again | A builder, if it lasts past the 12th |
| `LL_SIGN_IN_NEEDED`, `LL_WRONG_ACCOUNT` | Latched; one email sent | The owner signs in with the shortcut |
| `LL_GUARD_BLOCKED`, `LL_LAYOUT_DRIFT`, `LL_FILE_INVALID`, `LL_STATE_ERROR`, `LL_UNEXPECTED_ERROR`, `LL_DUPLICATE_CONFLICT` | Stopped without filing; the portal or the PC changed. `LL_LAYOUT_DRIFT` with `drift.key` `account_source`: the profile answer's field moved; fix it from the drift note (see the executor re-run above). `download button not clicked` or `download did not start`: the click did not work, or the page asked for no file after it. `LL_FILE_INVALID`: the file did not come within `timeouts.download_ms` (60 s by default), or it is not a valid statement file; `detail` says which. With `request not answered`, the page asked for something after the click and got no answer; its `drift` counts say whether the page still looks the same. The next daily run tries again | A builder looks before the next run (disable the task if it repeats) |
| `LL_COPY_FAILED` | The portal step was fine, but a filed statement could not be copied to the shared drive folder; one email sent, and each run tries again (see below) | A person or a builder, by the reason |
| `LL_BROWSER_UNAVAILABLE`, `LL_CONFIG_INVALID` | Set-up problem | A builder |

### After a failed copy

The statement itself is filed on this PC; only its copy is missing. `session-info` names each month that waits and why:

| Reason | What to do |
|---|---|
| `folder_missing` | Google Drive is not running or not signed in on this PC, or the folder was moved or renamed. Start Google Drive, or correct `paths.drive_dir`. The bot never makes the folder. |
| `different_file` | A different file with the same name is in the folder. The bot never overwrites it: a person compares the two and renames or moves theirs away. |
| `staged_file` | The staged file on this PC is missing or has changed since it was filed. A builder finds out why and puts the filed version back (same SHA-256). |
| `write_failed`, `readback_mismatch` | The folder refused the write, or the copy did not match. Check free space and Google Drive's own messages; a builder looks if it repeats. |

The next daily run copies it. To try at once without a portal visit, run `download --month <YYYY-MM>` for a month that is already filed.

### After `LL_GUARD_BLOCKED`

A refused request is stopped before it leaves the PC (one exception: with `reason` `response_after_refusal`, a redirected read had already reached its address). The run does not latch, and the next daily run tries again. A run stopped while the page opens does not count as a visit, so if it repeats for days the courier may end the sign-in.

1. Read `last_guard_stop` in `session-info`. `reason` `write_not_allowed` means the page tried to send something not on the list; `forbidden_action` means its address names an order, wallet, payment or account action; `page_not_allowed` means the page tried to open another page.
2. If it is a harmless call the page makes by itself (usage tracking, a trial or banner check), a reviewed change to the private config may add it to `guard.quiet_writes`, pinned to that one method, host and path. It stays refused; it only stops ending the run. Its path is written out in full, and a fixed part may hold one colon (`authTokens:generate`).
3. On the shared gateway path (the `refresh` entry's path) a quiet entry must also pin the one operation (`operations`, for example `_m=<name>`); without the pin it would hide every other write sent there. Never add anything that signs in, orders, tops up or pays. When unsure, leave it stopping and ask the Controller.

## Safety rules

- The bot never signs in, never opens a sign-in page and never loads, answers, skips or fakes a human check. A sign-in page, a human check or a refused answer stops the run at once, with no retry.
- Only the page's own token renewal may write, once a run, pinned to its operation key. Orders, top-ups and every other write are refused before they are sent.
- The session stays in the private folder. It is never copied, printed, logged or sent anywhere, and no cookie or token appears in any output, state file or email.
