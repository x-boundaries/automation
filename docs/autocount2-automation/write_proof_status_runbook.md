# Write proof file for the daily health email

The daily health email lists each switched-on write tool whose real-use proof is not met yet ("Not yet proven", owner, 18 Dec 2026, INT-AUT268-B4-DAILY). The proof lives in the tools' own SQLite ledgers on the AC2 VM, which the server PC cannot read. This small read-only job on the VM reads those ledgers once an hour and writes one codes-only file, `write_proof_status.json`, into a Drive-synced folder. The daily health check on the server PC reads that file at 07:30 and judges the proof itself ([daily health check](../daily_health_check.md#not-yet-proven-list)). No chat needs to run for any of it.

- Script: [`directlocal/xb_write_proof_status.py`](../../directlocal/xb_write_proof_status.py) (standard library only; it imports none of the write tools).
- Settings: a private JSON file on the VM, copied from [`config/write_proof_status.example.json`](../../config/write_proof_status.example.json).
- Task installer: [`scripts/install_write_proof_task.ps1`](../../scripts/install_write_proof_task.ps1) (dry run by default), task `\XB\XB-WriteProof`, hourly at :25.
- Shared file contract: [`tests/fixtures/write_proof_status.fake.fixture`](../../tests/fixtures/write_proof_status.fake.fixture); the writer and the daily health check are both tested against it.
- Tests: [`tests/test_write_proof_status.py`](../../tests/test_write_proof_status.py), [`tests/test_write_proof_installer_ps.py`](../../tests/test_write_proof_installer_ps.py) (offline, fake data).

Building this changes nothing live. The live steps below each need their own OK.

## What it reads

| Tool | Ledger (in the tool config's `state_root`) | Counted (state `DONE` writes that still stand, below) | Write switch read from the tool config |
| --- | --- | --- | --- |
| Member core (`member_core`) | `member_benefits.sqlite3` | `upgrade`, `extend` | `benefits_write_enabled` |
| Member tags (`member_tags`) | `member_tags.sqlite3` | `add`, `remove` | `tags_write_enabled` |
| Member removals (`member_removals`) | `member_removals.sqlite3` | `expire`, `revoke`, `restore` | `expire_write_enabled`, `revoke_write_enabled` (on when either is) |
| XT till limits (`xt_till`) | `xt_till_status.sqlite3` | `limit_lowered`, `limit_raised`, `closed`, `undo` (a limit set to the same value is not counted; a limit with no earlier value was 3) | `shopify_write_enabled` |

`DONE` is set by the tool itself: member core and member removals after reading the AutoCount record back; member tags and XT on Shopify's own reply to the write showing the new tag or limit (a separate read only settles a write whose reply was unclear). A write the tool later put back does not stand and is not counted: a removal with a `DONE` restore (the ledger's own `undo_list` rule), or an XT limit (lowered or raised) with a later `DONE` `undo_limit` on the same code (`undo-shopify` puts the code back to the limit the tool first found). The restore or undo still counts as its own kind; a close stands (undo never reopens a code).

A ledger counts only when its `user_version` and its `meta` row name that tool. The book (`AED_XBOUNDARIES` live, `AED_TESTINGAPI` test) is copied into the file; a test-book ledger is never proof.

## Read only

- Each ledger is opened read only (`mode=ro`: SQLite refuses every write and never creates a missing file) with `PRAGMA query_only=ON`. The tools keep their ledgers in WAL mode. A plain read-only open of an idle WAL ledger would leave SQLite's `-wal` and `-shm` files in the private state root, so an idle ledger (no `-wal` or `-journal` next to it) is opened `immutable` too (no lock and no file at all), and the read counts only if the ledger did not change while it was read; otherwise it is read once more, and a second change in a row gives `ledger_unreadable`. A ledger a tool has open (its `-wal` and `-shm` are there already) is read with SQLite's normal read locks and sees the tool's committed writes.
- It never takes a tool's lock or the type move lock, never runs a tool, and needs no AutoCount, Shopify or Credential Manager access.
- It writes one file only: `write_proof_status.json` in the status folder, in place (a verified temp, then the same bytes into the existing file, so Drive keeps no stray copies). The status folder must exist and sit outside every tool's state root.

## The file

```json
{"schema": "xb.directlocal.write_proof.status.v1", "written_at": "2026-12-19T07:25:03+08:00",
 "tools": {"member_core": {"read": "ok", "book": "live", "write_switch": true,
                           "actions": {"upgrade": {"count": 1, "first_at": "2026-12-18T23:07",
                                                   "times": ["2026-12-18T23:07"]}, "extend": {...}}}, ...}}
```

- `read`: `ok`, `not_configured` (no config path in the settings), `config_unreadable`, `ledger_missing`, `ledger_unreadable` or `ledger_not_recognised`. Anything but `ok` carries `null` for `book`, `write_switch` and `actions`.
- Per kind: the whole count, the first time, and the newest 20 times, as Singapore time to the minute. Dates and counts only: no member number, customer, order, code name, value or path is ever in the file (tests check this).

## Settings

| Key | Value |
| --- | --- |
| `schema` | `xb.directlocal.write_proof.settings.v1` |
| `status_dir` | The Drive-synced folder on the VM that gets `write_proof_status.json`. An existing full path, outside every tool's state root. |
| `tool_configs` | One entry per tool: the full path of that tool's private live config (the one its own task runs with), or `null` when the tool is not installed. |

Commands (read-only):

```powershell
python directlocal\xb_write_proof_status.py check-config --config <settings>
python directlocal\xb_write_proof_status.py run --config <settings>
```

`check-config` reads each tool config and checks the status folder; it opens no ledger and writes nothing. It prints one line, for example `{"status": "ok", "status_dir": "ok", "tool_configs": {"member_core": "ok", ...}}`, and exits 0, or 2 with `refused` and the code. `run` prints one codes-only line and exits 0 (`written`) or 1 (`not_written` with `status_dir_invalid`, `write_failed` or `internal_error`). A run that writes nothing leaves the old file, so it grows old and the daily health email shows every tool as "can't read" (`file_stale`) once it is over the stale limit.

## Failure and recovery

Every row below starts "Can't read its proof:" and still lists what the tool needs; a tool that cannot be read is never shown as proven.

| What the 07:30 email row says | Cause | Who acts |
| --- | --- | --- |
| Every tool: "the proof file from the VM is missing" | No readable file in the folder the daily health settings name (`proof.folder`): the task is not installed, the folder path differs, or the file is not readable JSON (the checker reads it as it reads every status file). | Controller: check the task and the folder (steps P2-P5). |
| Every tool: "the proof file from the VM is out of date" | The file is older than `proof.stale_hours` (or dated ahead of the server's clock): the task stopped, the VM is off, or Drive sync stopped. | Controller: the task's last result, then Drive sync on the VM. |
| Every tool: "the proof file from the VM is not in the expected shape" | The file does not match the contract, or holds a write dated after the check day (a wrong VM clock). | Controller: read the file; check the VM clock. |
| One tool: "its ledger cannot be read on the VM", "its ledger is missing on the VM" or "its ledger is not the expected version" | That tool's state root moved, its ledger is not a ledger of that tool, or it changed during two reads in a row. | Controller: compare the tool config path in the settings with the tool's own task; one more `run` by hand. |
| One tool: "its config cannot be read on the VM" or "the VM proof writer has no config for it" | The path in `tool_configs` is wrong or `null`. | Controller: fix `tool_configs` (P3), or, while that tool is not installed, leave it out of the daily health `proof.tools` (HW2). |
| One tool: "its ledger is for the AutoCount test book" | The settings point at a test config. | Controller: point `tool_configs` at the live config. |

## Live steps

Readers before writers: the n8n update and the daily health clone go first (daily health step HW1), so the server accepts the event's new `proof` key before anything relies on it. The steps are HW1, P1-P5, HW2 and HW3, in that order. P1-P5 run on the AC2 VM (VM Claude, in a chat started in `C:\XB\vm-work`). HW1, HW2 and HW3 run on the server PC.

| # | Step | Who, OK | Check | Rollback |
| --- | --- | --- | --- | --- |
| HW1 | Daily health: n8n re-import of `XB Daily Health` and the server clone at this change's merge commit ([daily health step HW1](../daily_health_check.md#not-yet-proven-list)). | Controller (standing OK for a merged re-import with backup, drift check and rollback) | Read-back as written there; `run --no-send` unchanged (no `proof` block yet). | As written there. |
| P1 | Pinned clone `C:\XB\golive\automation-writeproof-<sha7>` at this change's merge commit (detached HEAD; `Get-XbPinnedCloneProblem` prints nothing). | VM Claude (standing OK: read-only code, nothing runs) | `git rev-parse HEAD` equals the merge commit. | Remove the folder. |
| P2 | Status folder: create `write_proof_status` inside the Drive-synced report folder on the VM (the same Drive tree as the removals status folder), outside every tool's state root. | VM Claude | The folder appears on the server PC through Google Drive for desktop. | Remove the empty folder. |
| P3 | Private settings next to the other tools' private configs (never in a clone): `status_dir` from P2; `tool_configs` = the full paths of the live configs the four tasks run with (`null` for a tool not installed). Then `check-config` with the task's `python.exe`. | VM Claude | `status` `ok`, `status_dir` `ok`, each installed tool `ok`. | Delete the settings file. |
| P4 | One `run` by hand with the task's `python.exe`, from the P1 clone. Before and after, list each tool's state root (names, sizes, times). | VM Claude | Exit 0, `written`; the state roots are unchanged (no new file); `write_proof_status.json` is in the folder and on the server PC within minutes; report each tool's `read`, `book` and counts (counts and dates only). | Delete the file. |
| P5 | Task: installer dry run from the P1 clone (`-UserId`, `-SettingsPath`, `-PythonExe` as for the removals task), then the same with `-Register` in an owner admin window (owner password H5). | VM Claude, owner types the password | `Get-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-WriteProof'` Ready; after the next :25 run, the file's `written_at` is new. | `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-WriteProof'`; unregistering needs the owner's OK. |
| HW2 | Daily health settings: add the `proof` block ([daily health step HW2](../daily_health_check.md#not-yet-proven-list)) with each tool's real `switched_on` and `proof_from`. Leave a tool out of `proof.tools` while its `tool_configs` entry here is `null`, or the email shows "the VM proof writer has no config for it" for it every weekday. The `XB-WriteProof` task runs on the VM, so the server's `known_tasks` does not change. | Controller | `check-settings` ok; `run --no-send` shows the list. | Remove the `proof` block; `check-settings`. |
| HW3 | Observe the next three weekday mornings: the email lists the tools not yet proven; a tool leaves once its proof is met. | Controller (records) | No `HEALTH_*` rejection, no dead-man FAIL. | None. |

Off switch: `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-WriteProof'` on the VM, and remove the `proof` block from the daily health settings (otherwise the list shows every tool as "can't read" once the file is over its stale limit).
