# Auto-sync list: items the shops show as sold out by mistake

**Built, switched off.** Nothing here runs until the steps in "Switch on", each with its own OK.

Stock goes from AutoCount to the web shops through the plugin Unicart+ (SiteGiant), and only for items that are on the plugin's auto-sync list. An item whose shop side was made before its AutoCount side stays off that list until somebody ticks it. The shops then show it as sold out while it stands in the shop. Once a day this job reads AutoCount and says which items those are.

- **Job:** `scripts/autocount_auto_sync_list.py` (read-only SQL, the rules, the list, the email event). It uses the hourly stock export's own login check, settings check, lock, file writer and email POST.
- **Task installer:** `scripts/install_autocount_auto_sync_list_task.ps1` (`-DryRun` first). Task `\XB\XB Auto-sync List`, 06:50 every day.
- **Settings:** `config/autocount_auto_sync_list.example.json` (copy to a private `*.local.json` on the AutoCount server).
- **Email workflow:** `n8n-workflows/auto_sync_list_email.workflow.json` (`Auto-sync List - Daily Email`), through the shared `XB Ops Alert Email` as system `AUTO-SYNC`.
- **Tests:** `tests/test_autocount_auto_sync_list.py`, `tests/test_auto_sync_list_email_workflow.py`, and the health check's own.

## What it tells

| Part | What it is | In the email | What to do |
| --- | --- | --- | --- |
| `in_stock` | Linked to SiteGiant, stock in AutoCount, not on auto-sync | Code, name with colour and size, pieces, and where they are | Tick auto-sync in Unicart+ (stock listing, Inquiry) |
| `no_stock` | The same without stock | A number, and the new ones by name | Tick auto-sync, so it is right when stock comes |
| `no_item` | In SiteGiant, but no AutoCount item has that code (row 82) | A number, and the new ones by name | Import the item into AutoCount |
| Source | When the plugin last wrote its own list of SiteGiant products into AutoCount (row 85) | Only when it is too old, or its age is not known | Refresh the SiteGiant products in Unicart+ |

**The rules:**

- **Linked** means that the code is in the plugin's list of SiteGiant products (`TD_SG_ISku`). **On auto-sync** means a row in `TD_SG_AutoSyncItem` with `IsActive` `T`.
- Capitals and spaces at the ends of a code do not matter, except between two items whose codes differ in nothing else.
- Only active stock items count (`IsActive` and `StockControl` both `T`). Stock at any location counts, and the email shows each location.
- **An item leaves the list when it is on auto-sync.** One that drops out for another reason is told once by name: `link_gone` (no longer linked to SiteGiant), `item_inactive`, or `not_a_stock_item`. A SiteGiant product that never had an AutoCount item and is gone from SiteGiant needs nobody.

**How old the source is.** The plugin writes its list of SiteGiant products only when somebody uses its screens, and it keeps no date with it. The job asks SQL Server when that table was last written.

| State | When | What the job says |
| --- | --- | --- |
| `fresh` | Not older than the newest item, and not older than `rule.source_max_age_days` | The list is complete |
| `old` | `older_than_newest_item` or `older_than_limit` | It cannot know whether something is missing, and asks for a refresh |
| `unknown` | SQL Server has no time, and the job remembers none | The same |

SQL Server forgets this time when it restarts. The job then uses the last time it saw. So at worst it asks for a refresh too early; it never takes an old list for a new one.

## When it emails

One email to the operations inbox when at least one of these is true. Nothing to do, no email.

- An item with stock is on the list and was not told in the last `rule.repeat_days` days.
- Something new came onto the list, in any part.
- An item left the list without being on auto-sync.
- The source is `old` or `unknown`, and that was not told in the last `rule.repeat_days` days.

An item counts as told only after the email was really sent. A lost email is therefore tried again the next morning. A table names at most 20 items; items with stock that did not fit come the next day.

**The first run** has no "since last time": it names the items with stock, and gives the other two parts as numbers only.

## The list file

`auto_sync_list.json` in the Drive folder (`output.delivery_root`), written after every good read. **Later jobs read it** (the item import's email, row 83 of the item task, and the tick by itself, row 84), so its keys are a contract. A change of shape gets a new `schema`.

| Key | What it is |
| --- | --- |
| `schema` | `xb.ac2.auto_sync_list.v1`. Refuse any other value |
| `run_id`, `read_at`, `list_of` | The run, when AutoCount was read (Singapore time), and that day |
| `complete` | `true` only when the source is `fresh`. **When `false`, an item that is not on this list may still need auto-sync** |
| `source` | `state`, `reasons`, `written_at` and `newest_item_at` (the server's clock, to the minute, or `null`) |
| `counts` | `in_stock`, `no_stock`, `no_item`, `pieces` (of the items with stock), `linked`, `on_auto_sync` |
| `items` | Every open item of the parts `in_stock` and `no_stock`: `code`, `part`, `todo` (`tick_auto_sync`), `name`, `size`, `colour`, `pieces`, `places` (each `location`, `name`, `pieces`), `first_seen` |
| `without_item` | Every open `no_item` entry: `code` (as SiteGiant has it), `part`, `todo` (`import_item`), `first_seen` |
| `left` | What dropped out and was not told yet: `code`, `name`, `reason` |

`first_seen` is the day an entry came onto the list. A reader checks `schema`, `list_of` (today?) and `complete` before it says anything about an item that is not in the file.

**Beside it:** `last_run_status.json`, written after every run, good or failed, with codes, days and counts only; the daily health check reads it. **On the server only:** `auto_sync_state.json` in `output.archive_root`, the memory of what was told and since when.

## When something is wrong

A failed read changes neither the list nor the memory: the last good list stays with its date. The daily health check says so the same morning, and also when a run did not happen.

| Code | What it means | First look |
| --- | --- | --- |
| `config_invalid`, `timezone_unavailable` | The settings or the time zone data | `check-settings` |
| `already_running`, `stale_lock` | Another run holds the lock, or a dead one left it | The task's last runs |
| `identity_refused`, `credential_unavailable` | Another login, user or book than expected, a login with too many rights, or no password | "Login" below |
| `lock_timeout`, `source_error` | AutoCount was busy on every attempt, or a read failed (also: a plugin table or the right `VIEW SERVER STATE` is missing) | Run it again; then the plugin's version |
| `uom_guard` | Stock is kept in more than one unit, so pieces cannot be added up | As for the hourly stock export |
| `source_empty` | The items, the links or the auto-sync list came back empty, which cannot be true | Unicart+: was the plugin reinstalled? |
| `state_unreadable` | The memory file is damaged. The job stops, because starting afresh would call every open item old | Put back the file from the backup, or move it away on purpose: the next run is then a first run |
| `write_failed` | The work folder cannot be written. No email goes out, or it would repeat every day | The folder's rights and space |
| `delivery_failed` | The Drive folder cannot be written | Google Drive on the server |
| `internal_error` | Anything else | Forward to Claude |

The field `email` in the status file: `sent`, `nothing_to_tell`, `disabled` (switched off in the settings), `no_send` (run with `--no-send`), `send_failed`, `secret_unavailable`, `error`, or `run_failed` (the run stopped before the email). A lost secret shows on the first day, not on the first day with news.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `schedule.run_time` | `06:50` | After the hourly export's 06:30 run and before the health check at 07:30 |
| `schedule.logon_type` | `S4U` | `S4U` with `windows_integrated`; `Password` with `sql_login` |
| `source`, `identity`, `read`, `alert` | | As in the [hourly stock export](stock_balance_hourly_runbook.md); `alert` without `repeat_hours` |
| `output.archive_root` | required | Private folder on the server: the memory and the lock |
| `output.delivery_root` | required | Its own folder in "Automation Source Data": the list and the status file |
| `rule.source_max_age_days` | `7` | How old the plugin's list may be |
| `rule.repeat_days` | `7` | After how many days an item that is still open is told again |

## Commands

```powershell
python scripts\autocount_auto_sync_list.py check-settings --config C:\path\to\autocount_auto_sync_list.local.json
python scripts\autocount_auto_sync_list.py run --no-send --config C:\path\to\autocount_auto_sync_list.local.json
python scripts\autocount_auto_sync_list.py run --config C:\path\to\autocount_auto_sync_list.local.json
```

`check-settings` reads no data; it prints the hash of the settings and of each query. `run --no-send` makes the list and never emails: nothing counts as told. The console shows counts and codes, no item. Exit code `0` good, `1` failed.

## Login

The same read-only login as the other extract jobs ([read-only SQL login](readonly_sql_login_runbook.md)); the job refuses `sa`, and a `sysadmin` or `db_owner` login unless `identity.allow_privileged_identity` is `true`. It needs `SELECT` on the book and, new for this job, **`VIEW SERVER STATE`** (to read when the plugin's table was last written). That right shows server figures, not business data. Without it the read fails as `source_error`.

## Switch on

Each step needs its own OK. Nothing is written to AutoCount or to a plugin table at any step.

1. **Facts, read-only, on the server:** the columns the job reads exist (`dbo.Item`: `ItemCode`, `Description`, `UDF_StockColour`, `UDF_StockSize`, `IsActive`, `StockControl`, `CreatedTimeStamp`; `dbo.TD_SG_ISku.iSKU`; `dbo.TD_SG_AutoSyncItem`: `ItemCode`, `IsActive`); the login of the task can read them and has `VIEW SERVER STATE`; 06:50 is free of other tasks.
2. **Folders and settings.** Make the Drive folder and the work folder, and a pinned clone at the merged commit ([pinned clones](vm_pinned_clones_runbook.md)). Copy the example to a private `*.local.json` outside the clone and fill it; `alert.webhook_enabled` stays `false`. Run `check-settings`.
3. **By-hand run:** `run --no-send`. Compare the counts with Unicart+: pick three items from the list and look at each one's auto-sync tick, and three that are ticked and must not be on it. **Then the source:** refresh the SiteGiant products in Unicart+, run again, and see `written_at` move to that minute.
4. **Email workflow.** Update `XB Ops Alert Email` so that it knows system `AUTO-SYNC` and publish it, then import `auto_sync_list_email.workflow.json` inactive, set its two placeholders, bind its own Header Auth credential, and activate it.
5. **Email on.** Put the shared secret in the environment variable named by `alert.secret_env_var`, set `alert.webhook_url` and `alert.webhook_enabled` `true`, run `check-settings`, then one `run` by hand. An email arrives when there is something to tell; a second run on the same day sends none.
6. **Task.** `install_autocount_auto_sync_list_task.ps1 -DryRun`, then without `-DryRun`. Start it once and read `last_run_status.json`.
7. **Health check.** Step HL2 in the [daily health check](../daily_health_check.md#auto-sync-list), the same day.

**Undo:** `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB Auto-sync List'`, set `auto_sync_list` to `off` in the health check's settings, set `alert.webhook_enabled` to `false`, deactivate the n8n workflow. The job changes nothing in AutoCount or Unicart+, so there is nothing else to undo. The folders may stay.

## Known limits

- **Which Unicart+ screen refreshes the list of SiteGiant products is not proven yet.** Step 3 shows it. Write its name into the email's words then.
- **A write that changes nothing still counts as a write** in SQL Server's figure. If the plugin touches the table without fetching anything, the source looks newer than it is.
- **An old source hides only what is missing.** What stands on the list is true either way; `complete` says whether it is all.
- **Rows 83 and 84 are not built.** The item import's email does not mark new items yet, and nobody but a person ticks auto-sync.
