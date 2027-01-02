# Restock list and Monday email

Staff type reorder levels in the stock master sheet. Every hour the server PC compares them with AutoCount stock and writes one list: what is low, what can be solved by moving stock, and what to order. On Monday morning the same list goes out as one email. Units only: no price or cost.

**Status:** built, not live. The level columns are in the sheet. No task is installed, the two workflows are not in n8n, and the restock page is not built yet (see [Live steps](#live-steps)). This page holds no real place names, codes or figures.

## What it does

| Part | What | Where |
| --- | --- | --- |
| The levels | One column for the total and one for each place that wants its own: `Reorder Level: <name>`. An empty cell is not watched | Stock master sheet |
| The reader | `Reorder Levels - Read` ([export](../n8n-workflows/reorder_levels_read.workflow.json)) reads the `ItemCode` column and the level columns, and nothing else | n8n on the server PC |
| The stock | The hourly AutoCount files: `latest_manifest.json`, `stock_item_index.json.gz`, `purchase_orders_manifest.json`, `purchase_orders_open.json.gz` ([data guide](autocount2-automation/AC2_DATA_GUIDE.md)) | Google Drive |
| The task | `\XB\XB-RestockList` runs [`scripts/restock_list.py`](../scripts/restock_list.py) every hour at :15. It reads both, checks them, and writes `restock_list.json` (`xb.restock_list.v1`) | Server PC |
| The email | On Monday the task posts the email to `Stock Issues Monthly - Send`, which hands it to `XB Accounts Notice Email` (kind `RESTOCK_WEEKLY`, role BUYING_LEAD). What it may hold: [accounts_notice_email.md](accounts_notice_email.md#what-the-restock-job-sends) | n8n |

The task only reads the sheet and the AutoCount files. It never changes a level, never opens AutoCount and never sends an email itself.

## The rule

A place, or the total, is **low** when its stock is at or below its level.

- **The total** counts the places marked `in_total` in the settings: the main store, the shops, online and goods on the way. Wholesale is not in it. A count below zero is taken off.
- **On the way** always counts in the total. It counts for a single place only when it last moved 14 days ago or less (`way_days`): older goods may be a transfer nobody finished.
- **Each low place** needs enough to be one above its level, and gets one answer:

| Answer | When |
| --- | --- |
| On the way | What is on the way is enough |
| Move | What is on the way plus what the other places can spare is enough. The list says who can spare how much |
| Order | It is not enough. The list says how many could be moved now, for this place by itself |

- **What a place can spare:** its stock down to one above its own level. A place without a level can give everything it has. Wholesale never gives.
- **The place that needs least goes first,** and the same units are never promised twice in a Move. The main store is asked first.
- **"Could be moved now" is not a promise.** The list says it for each Order place by itself (`can_move_now`), so two places can show the same units. The page must say so beside the figure and never add them up. The email does not show it.
- **What to order:** low in total says order, once, for the total. Otherwise the places with the answer Order.
- **On order** (open purchase orders) is shown, never added to the stock.

**One item under an old and a new code is one item.** A vendor changes the code of an item now and then, and staff pick either one. Codes whose whole name in AutoCount is the same (description, brand, style number, style name, gender, size, length and colour) count together: their stock by place and what is on order are added up. The level can stand on the row of either code; on both rows it must be the same. The old code may be switched off in AutoCount, as long as one of them is active. Nobody keeps a list of codes, and AutoCount's codes stay as they are. A name with a blank part, another colour name or one other letter joins nothing, and consignment never joins. The Hub goes by the same rule ([one item under two codes](autocount2-automation/sales_margin_runbook.md#one-item-under-two-codes)). In `restock_list.json`, `code` is the first code and `codes` has all of them.

Made-up examples, with a level of 3 for the shop and 6 for the marketplaces:

| Main store | Shop | Marketplaces | On the way | Answer |
| --- | --- | --- | --- | --- |
| 4 | 5 | 4 | 0 | Move to the marketplaces: the main store can spare 4 and the shop 1 |
| 0 | 5 | 4 | 0 | Order for the marketplaces: only 1 can be moved now |
| 0 | 5 | 4 | 3, for 3 days | Nothing to do: it is on the way |
| 0 | 5 | 4 | 3, for 3 weeks | Order for the marketplaces |

## Levels that cannot be used

The sheet has its own rule for these cells, but a pasted value or a new row can get past it. So the job checks every cell. A cell it cannot use loses only that one level; the item's other levels still count. A row it cannot use loses only that row. The email and the list name the row and the column.

| The email says | Do |
| --- | --- |
| the level is not a whole number | Type a whole number, digits only |
| the level is below zero | Type 0 or more |
| the level is over 99,999 | Check the number |
| the level looks like a date | The sheet turned the number into a date: set the cell's format to Number and type it again |
| the level is a formula error | Replace the formula with the number |
| there is a level but no item code | Fill in the item code |
| the item code is not an active item in AutoCount | Check the code against AutoCount, also its leading zeros |
| a consignment item is not watched | Remove the level |
| AutoCount shows part of a unit for this item, in stock or on order | Correct the count or the order in AutoCount: it says 2.5, for example. The whole size is off the list until then |
| another row has a different level for this item | Keep one row for the item, or make the levels the same. That level is not used until then |
| the column had levels last week and has none now | Undo the change in the sheet's version history. If it was on purpose, do nothing: it stops after a Monday or two |

## The checks (all or nothing)

The list is written only when all of these hold. Otherwise the last good list stays, with its time on it. When the write itself fails, the run tries three times, puts the last good list back, prints `list_not_written` and ends with an error (exit code 1).

**What a failed write can leave behind.** When the disk also refuses the putting back, `restock_list.json` can be empty or half-written. When the last good list could not be read (damaged, or held by another program), there is nothing to put back: the third try writes the new list over it without a copy, so one bad file cannot stop the list for good. If the disk refuses that try too, the file can also be left empty or half-written. The run prints `list_not_written` each time, and the next good hour writes the list again.

**A run that is cut off while it writes** (the PC loses power, or the task is ended) can leave an empty or half-written `restock_list.json`. It cannot be read as a list, so nobody sees wrong figures; the page should then say that the list is being written. The next good hour replaces it.

1. The reader answers, for exactly this request, within the last few minutes. Each of the wanted headers is in the sheet exactly once.
2. At least one level can be used.
3. The stock file is there, at most 70 minutes old, matches its manifest and adds up to its own counts.
4. The open orders file is from the same AutoCount run, matches its manifest and adds up.
5. Every place code in the settings is in the stock file.

### The email checks itself

Before the job posts the email, it reads its own text back and counts again. An email that breaks a rule is held as `report_invalid` and never sent. `check` then prints one of these as `reason`:

| Reason | The rule that was broken |
| --- | --- |
| `price_or_cost` | No text of the email speaks of a price, a cost, a margin or money. Item names are not checked: an item may be a price tag |
| `blank_figure` | Every figure is there and is a whole number |
| `status` | The status is there and is the right one |
| `by_place` | By place is there with every watched place, and Low is Move plus Order plus on the way |
| `above_level` | No row has more stock than its level |
| `counts` | The subject's numbers and the tables' rows match the list |
| `sender_check` | The report passes the check of the sender |

## When the Monday email goes

| When | What the task does |
| --- | --- |
| Monday 08:15 to 11:15 | Sends the email as soon as the checks pass. A failed check or a failed send is tried again the next hour |
| Monday 12:15 | The last try by itself. **The check fails:** one alert to operations. **The send fails:** no alert, because it would use the same route. The task ends with an error every hour until the email is sent by hand |
| Monday 13:15 to 23:15 | Sends no email. Only an alert that did not go out is tried again |
| Tuesday to Sunday | Writes the list only. The email can be sent by hand: `run --email` |

If the PC was off at 12:15 on Monday, the first run after it on that Monday is the last try. **If it was off until Tuesday or later,** the email does not go by itself: the list is written, and every run ends with exit code 4 until the email is sent by hand (`run --email`) or the next Monday comes. A Monday before `send.enabled` was set to true does not count. **One exception:** when the task cannot read its own note (`unreadable`, `state`), only the 12:15 run sends the alert. With the PC off at that time, no alert goes at all that Monday, and no email either.

**When the task did not run, daily health says so the next morning** ([report jobs that did not run](daily_health_check.md#report-jobs-that-did-not-run)): the task is off or has not run for hours, the Monday email was missed (exit code 4), or the last run ended with an error, such as a send that n8n never answered. It looks only once `restock_list` is `on` in its settings (step 5 below).

## A held week

The alert is `[ Weekly Restock ] Email Not Sent`. Its last line reads `Code: <hold code> | Part: <part> | Run: <run id>`. Fix the cause, then run `check`; when it says `checked`, send the email with `run --email`, up to Sunday. If nobody does, the list waits for the next Monday.

| Code | Part | Usual cause | Do |
| --- | --- | --- | --- |
| `files_missing` | `stock`, `orders` | Google Drive has not synced, or the hourly export failed | Check Google Drive for desktop on the server PC, then the stock export's own alerts |
| `files_missing` | `levels` | n8n did not answer, the reader is not published, or Google refused (`LEVELS_GOOGLE_REFUSED`: the sheet, its tab or the account's access) | Check n8n, then the reader's `Sheet Settings` and credential |
| `stale_data` | `stock` | The hourly export has stopped | Check the stock export's own alerts |
| `unreadable` | `levels` | A header is missing or there twice (`LEVELS_HEADER_MISSING`, `LEVELS_HEADER_TWICE`), a column was moved while it was read (`LEVELS_SHEET_CHANGED`), or no level can be used (`no_levels`) | Put the headers back exactly as they were. Columns may be moved, not renamed |
| `unreadable` | `stock`, `orders` | A half-synced file, a file in a new form, or a place code that is not in the stock file (`place_code_unknown`): mistyped, or a new place that no goods have moved to yet | Wait for the next hour. If it repeats, check the place codes in the settings; take a new place out until it has stock. Then report it with the run id |
| `unreadable` | `state` | The task cannot read its own note of what it already sent (`restock_list_state.json` in the record folder). It sends no email, so nothing goes twice. The list is still written | Look at the file. Move it aside only if this week's email has not arrived |
| `tie_out` | `stock`, `orders` | A file does not match its manifest, or the two files are from different runs: usually a sync caught half-way | Wait for the next hour. If it repeats, report it with the run id |
| `report_invalid` | `report` | The built email broke one of its own rules: a bug | Report it with the run id and the `reason` |

The reasons in brackets are not in the alert: run `check` by hand to see them. Windows keeps nothing of what the task itself prints.

## Settings

Copy [`config/restock_list.example.json`](../config/restock_list.example.json) to a private folder outside every repository. The real place names, codes and column headers live only there.

| Key | Value |
| --- | --- |
| `stock_folder` | The Drive folder with the hourly AutoCount files |
| `list_folder` | The Drive folder where the list is written |
| `record_dir` | A private folder for the state file and one record per week |
| `max_age_minutes` | `70`: how old the stock may be |
| `way_days` | `14`: how long goods on the way count for a single place |
| `consignment_groups` | AutoCount item groups that are never watched, because the stock is not ours. `[]` only when there are none |
| `total` | The name of the total in the email, and its column header |
| `places` | One entry per place: `id`, `label` (at most 30 characters), `code` (AutoCount location), `header` (its level column, or `null`), `in_total`, `gives`, `on_the_way`. The order is the order in which they are asked to give stock |
| `levels` | The reader's address, header name and Credential Manager entry. `timeout_seconds` 60 |
| `send` | The send workflow's address, header name and Credential Manager entry. `enabled` stays `false` until step 4 |

**A new place:** add its column to the sheet with the header `Reorder Level: <name>`, then its entry to `places`. Add the entry only after goods have moved there: until then AutoCount's stock file does not name the place, and the list is held for every place (`place_code_unknown`). `check` shows whether it is known. The code does not change. A place that is in AutoCount but not in the settings is not counted anywhere, so add it here when it opens.

## Commands

Each prints one line of codes and counts, never an item or a place.

| Command | Does |
| --- | --- |
| `restock_list.py check-settings --config <file>` | Checks the settings file only |
| `restock_list.py check --config <file> [--write-event <private file>]` | Reads and checks. Writes no list, sends and records nothing. `--write-event` saves the built email data for a look |
| `restock_list.py run --config <file>` | What the task does |
| `restock_list.py run --email --config <file>` | Writes the list and sends this week's email, if it has not gone. It never posts an alert |

Exit codes: 0 the list is written and nothing is owed, 1 held, or the list, the email or an alert did not go out, 2 settings refused, 3 internal error, 4 the list is written, but nothing ran on Monday morning and that week's email is still owed.

## Live steps

Nothing here has been run by the build, except step 1. Each step is run through the Controller.

| Step | Do | Check | Undo |
| --- | --- | --- | --- |
| 1 | **The level columns** in the sheet. Done on 24 Dec 2026 | - | - |
| 2 | **The workflows:** run step 12 of [accounts_notice_email.md](accounts_notice_email.md#live-steps-each-needs-its-own-owner-ok-through-the-controller) (the senders, each with a saved copy first). Then fill the three placeholders of `Reorder Levels - Read` in a private import copy, import it inactive, bind the Header Auth and the Google credential, publish | Inactive on import, no saved executions, not available in MCP. A POST without the header is refused. The first `check` in step 3 reads the sheet | Senders: restore the saved copies. Reader: unpublish it |
| 3 | **The task, off:** make a pinned clone of the merge commit, the list folder, the record folder, the private settings file (`send.enabled` false) and the two Credential Manager entries. Run `install_restock_list_task.ps1 -DryRun`, then without it. First do step HJ1 of the [daily health check](daily_health_check.md#report-jobs-that-did-not-run), which adds this task to its settings as `not_installed` | The task is there and Disabled. `check` prints `checked` with no `reason` | `Unregister-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-RestockList'` |
| 4 | **One run by hand:** set `send.enabled` to true and `run --email` once | `restock_list.json` is in the list folder. Five sizes match AutoCount and the sheet. One `[ Weekly Restock Test ]` email in the operations inbox. A second run prints `already_sent` | Set `send.enabled` to false and delete the list file |
| 5 | **Switch on:** enable the task, and set `restock_list` to `on` in the daily health settings the same day (step HJ3 there). The email stays in test | The list's time moves every hour. On the next Monday the test email arrives after 08:15 | `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-RestockList'`, and set `restock_list` back to `not_installed` |
| 6 | **Email live, with the owner's OK and its recipient named.** First: the restock page is published, because a long email points to it, and daily health watches this task (step HJ3 done, the job `OK` in the morning record). Then fill `buying_lead` and `owner` in the sender's settings and add `RESTOCK_WEEKLY` to its `live_kinds` | The next subject has no `Test` | Take the kind out of `live_kinds` |

**Owner test, after step 5:** pick one size. Type a level above its stock for one selling place and 0 for the other. An hour later only the first place is on the list. Clear both. If a column held no other level, the list and the next Monday email then say that the column had levels last week and has none now: that is right here, and it stops by itself.

The installer refuses a task that already exists; move it to a newer version with `scripts/xb_repoint_task_clone.ps1`.

## Privacy

Units only. The reader refuses any request for another column, so a price, a cost or a margin can never leave the sheet through it. n8n saves no execution of either workflow. The list names items and places, so its folder is shared inside the company only. The settings, state and record files stay on the server PC, outside every repository.
