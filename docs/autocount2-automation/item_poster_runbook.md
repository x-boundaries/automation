# AutoCount item poster: new stock items from the product sheet

Tool: `autocount-item-poster/xb_item_poster.py`, its rules `xb_item_rows.py` and its AutoCount bridge `ac2_item_poster_bridge.ps1`. It builds on the [AP poster](../../autocount-ap-poster/README.md)'s settings, login and file checks, and on the item calls the [item probe](item_create_runbook.md) proved on the test book.

**Status: built and tested offline (31 Dec 2026). Not installed, never run against AutoCount.** Nothing on this page is switched on by a merge.

## What it does

Every 15 minutes, on the AutoCount server:

1. The **[sheet reader](../item_sheet_reader.md)** (n8n on the server PC, built, switched off) reads the product sheet and leaves one file, `rows\item_rows.json`, in a shared folder.
2. This tool reads the file and AutoCount, and decides for each row: create it, wait, or hold it with a reason.
3. It creates the items through AutoCount's own API, one at a time, and reads each one back.
4. It writes `results\item_results.json`. A second n8n workflow sends [the emails](../item_sheet_reader.md#the-emails) from that file.
5. It writes `status\last_run_status.json`, in codes only. The [daily health check](../daily_health_check.md#item-poster-and-item-import) reads it every morning.

- **Who starts it:** Task Scheduler, `\XB\XB-ItemPoster`, at :12, :27, :42 and :57.
- **What it writes:** new items, the results file, the status file, and its own private state folder.
- **What it never does:** delete an item, write by SQL, write to the sheet, send an email, or make a purchase order.
- **This version makes new items only.** An item AutoCount already has is not touched: it is listed as `EXISTS`, or as `DIFFERS` with each field that is not the same. The next version will also write those fields, and then the sheet always wins over a value changed directly in AutoCount.
- **Barcodes:** the item code is the barcode here. AutoCount's separate barcode field stays empty, as on today's items.
- **Auto-sync to the web shops stays a separate step.** The tool writes `UDF_UOM_AutoSync` as the sheet says. A change of Auto Sync on the item card (off to on, or a new item saved with it on) puts the item on the plugin's list. An import that brings it does not. This tool saves items without the plugin, so its items are not expected on that list either: somebody still ticks them in Unicart+, as today. The [auto-sync list](auto_sync_list_runbook.md) names those that wait.

## When a row becomes an item

All of these must be true:

- **Complete:** all 18 AutoCount columns are filled. `may_be_empty` in the settings can name exceptions.
- **Settled:** two readings of the sheet, at least 10 minutes apart, show the same values. Any change starts the wait again. Moving the row does not.
- **Correct:** no rule below holds it.
- **New:** AutoCount has no item with that code, inactive ones included, and the row is not on the list of older rows, nor nearly the same as one there.
- **Not an item that is there under another code:** see [the same item under another code](#the-same-item-under-another-code).

The rows that have waited longest go first, at most **20 a run**. The rest follow in the next runs.

| Reason | Then | What it says |
| --- | --- | --- |
| `seen_once` | waits | New or just changed: waits until two readings of the sheet show the same row. |
| `empty` + `:<heading>` | waits | The value is empty. |
| `sheet_error` + `:<heading>` | waits | The value shows an error in the sheet. |
| `code_has_blanks` | held | The item code has a blank before or after it. |
| `code_is_a_rounded_number` | held | The sheet turned the item code into a rounded number. Type it again as text. |
| `wrong_check_digit` | held | The last digit does not fit, so a digit is wrong. |
| `code_characters` | held | The item code is longer than 30 characters or has a character AutoCount codes do not use. |
| `example_code` | held | This is a made-up test code. It never goes into the real book. |
| `hidden_character` + `:<heading>` | held | The value has a hidden character or a line break in it. |
| `duplicate_in_sheet` | held | The same item code is on more than one row of the sheet. |
| `same_item` + `:<other code>` | held | This item is there already, under the code named. The line says where, and its stock. |
| `barcode_clash` | held | Another item in AutoCount has this code as its barcode, or has nearly the same code. |
| `like_an_older_row` | held | The code is nearly the same as that of a row from before the start. Correct it, or have that row taken off the list of older rows. |
| `not_a_number` + `:<heading>` | held | The value is not a plain number. |
| `zero` + `:<heading>` | held | The value is 0. |
| `rate_not_1` | held | Rate is not 1. |
| `not_t_or_f` + `:<heading>` | held | The value is neither T nor F. |
| `unknown` + `:<heading>` | held | AutoCount does not know this value. Add it in AutoCount or correct the sheet. |
| `too_long` + `:<heading>` | held | The value is longer than AutoCount allows. It is never cut. |
| `code_changed` + `:<old code>` | made | The sheet had this item under the code named before. No reason to hold: the item is made, and the email says what stock still stands under the old code. One reason for each old code. |
| `save_not_confirmed` | waits | AutoCount gave no answer to the save. The next run looks whether the item is there. |
| `save_failed` | waits | The item could not be saved this time. The next run tries again, three times in all. |
| `refused_by_autocount` | held | AutoCount refused this item. Correct the row; a changed row is tried again. |
| `saved_but_not_found` | stops everything | AutoCount saved an item, but no item has this code. A person must look for it: it may be there under another code, or in another book. |
| `also_under_another_code` | stops everything | AutoCount has this item, and one more item appeared under another code at the same time. A person must compare that one with the sheet. |
| `not_taken` + `:<heading>` | held | AutoCount did not take the value, so nothing was saved. |
| `could_not_save` | held | The item could not be saved in three tries. |
| `made_before_and_gone` | held | This tool made the item before and somebody deleted it in AutoCount. It is not made again. |
| `already_there` | not touched | AutoCount already has this item, the same as the sheet. |
| `differs` + `:<heading>` | not touched | AutoCount holds another value than the sheet. This version changes nothing in it. |
| `older_row` | not touched | The row is from before the start, so no item is made of it. |
| `reads_back_different` + `:<heading>` | stops everything | The item was created, but AutoCount holds another value than the sheet. |

- A row that misses something waits quietly for 24 hours, then it is held, so a half-typed row bothers nobody.
- A held row is checked again on every run. Correct the sheet or AutoCount, and it goes on by itself.
- `barcode_clash` also catches the same code with zeros in front or a blank anywhere in it. `like_an_older_row` and `duplicate_in_sheet` compare codes the same way.
- **An older row itself stays quiet.** Only a row with that very code is `older_row`; one whose code merely looks like it is held and told once, never skipped without a word.
- **Capitals:** `ab-1` and `AB-1` are one code to AutoCount. For group, type, brand, category, class and unit the tool sends AutoCount's own spelling.
- **A new style number** (`ItemClass`) is held as `unknown:ItemClass` while `new_item_class` is `hold`. What AutoCount does with an unknown one is not known yet; step 5 finds out.

### The same item under another code

Decided with INT-AUT117-073, INT-AUT546-18 and INT-AUT546-20: a program finds this out by itself, and nobody keeps a list of old and new codes. **Only a line that would become an item is judged.** Items that share a description already, older rows and lines whose code AutoCount has are left in peace.

- **Wrong digit:** a code of 12, 13 or 14 digits is a barcode, and its last digit must fit the others. Any other code (letters, another length) is not judged. The rule is in `scripts/barcodes.py`.
- **Same item:** brand (`ItemBrand`), style number (`ItemClass`), style name (`Desc2`), size, colour and gender are those of another code, in AutoCount or on another line of the sheet. Capitals, full-width letters and extra blanks make no difference. Price, group and description do not count.
  - **Without one of them,** or with `DEFAULT` as size or colour, the whole description must be the same too. The gender may be empty.
  - The style name counts, because goods can differ in it only (a left and a right zip). So a name spelled in another way is not noticed.
  - An inactive item counts too, and the email calls it inactive.
- **One line for an item** (INT-AUT546-20) decides between a new code and a second line:

  | On the sheet | What the tool does |
  | --- | --- |
  | The new line is the only one of its item, and the item stood there under another code before | Makes the new item. The email names the old code and its stock in all places together. The stock stays there until somebody moves it |
  | Another line of the item stands too | Holds the new line and names the other one, also when a code was changed. When the other line goes, the new one goes in by itself |

  - The tool knows this from its own memory of the sheet (`state.json`): what the line of each code said last, and when the code went. Row numbers play no part, so a sorted sheet changes nothing.
  - Of several old codes it names the one that went last. When two went in the same reading, it names both.
  - An old code counts after two readings without it, so a row that is cut and pasted lets nothing in.
  - A line whose cells still load, or show an error, counts with what it said before.
- **Not certain, so held, and the email says so:** the tool does not remember the item on the sheet (its memory is new or lost), or more than 10 other codes went in the same reading and their items have no other line (a sheet that lost rows).
- **Not seen:** the code and one of the six values changed within the same quarter of an hour. Then the line is a new item without a word about the old code.

**What a person does with a held line:**

| The line is | Do this |
| --- | --- |
| The same item, typed again or typed wrong | Correct the code, or delete the line |
| The same item with the vendor's new code | Write the new code over the old one, or delete the old line. One line stays, and it goes in by itself about half an hour later |
| Another item | Write on the line what makes it another one: its name, colour or size |
| Still held, and everything on it is right | Add the item with this code in AutoCount by hand. The tool then sees that it is there and asks no more |

### Statuses

| Status | Meaning | Event |
| --- | --- | --- |
| `WAITING` | Not settled, not complete, or a save to try again | No |
| `HELD` | A person must correct something | Once |
| `WOULD_CREATE` | Dry run only: a real run would create it | No |
| `READY` | Passed every rule; its turn comes in a later run | No |
| `CREATED` | This tool made it, and it reads back the same | Once |
| `CHECK` | This tool saved it, and AutoCount holds something else than the sheet, has no item with this code, or got one more item under another code. Nothing more is made until a person has looked | Once |
| `EXISTS` | AutoCount had it already, the same as the sheet. An inactive item stays inactive | No |
| `DIFFERS` | AutoCount has it, and holds another value in the fields named; not touched in this version. An empty cell in the sheet never counts | No |
| `OLDER_ROW` | From before the start; never created | No |

### What stops a run

| Problem | What it says |
| --- | --- |
| `rows_file_missing` | The sheet reader has not written its file. |
| `rows_file_too_old` | The sheet reader's file is old: the sheet is not being read. |
| `rows_file_kind` | The sheet reader's file has a kind of line that this version does not know. |
| `rows_file_went_back` | The sheet reader's file is older than the one before. |
| `older_rows_not_listed` | The rows from before the start are not listed yet, so nothing is created. |
| `ac2_rights_differ` | The tool's AutoCount user has other rights than expected, so nothing is created. |
| `ac2_login_refused` | AutoCount refused the login. The next runs try again, after three refusals once a night. |
| `three_failures_in_a_row` | Three items in a row could not be saved, so the run stopped there. |
| `check_first` | An item reads back different from the sheet, was saved and is not there, or was made under another code. Nothing more is created until a person has looked at it. |

A code that is not in this table is a failure code of a file, the settings, SQL or the bridge, and is shown as it is. After three failures in a row, the run budget (150 seconds) or the cap, a run starts no further item.

## The files between the sheet reader and this tool

They are in the queue folder, which both computers see. Write each file **in place**, never by renaming another file over it: Drive for desktop keeps a copy of every file a rename replaces.

### `rows\item_rows.json`, written by the sheet reader

One file, always the newest reading of the sheet:

```json
{
  "schema": "xb.item_rows.v1",
  "payload": {
    "read_at": "2027-01-11T10:10:00+08:00",
    "scope": "new",
    "headings": [
      "ItemCode", "Description", "Desc2", "ItemGroup", "ItemType", "ItemBrand", "ItemCategory", "ItemClass",
      "LeadTime", "StockControl", "UOM", "Rate", "Price", "Cost", "UDF_StockColour", "UDF_StockSize",
      "UDF_StockGender", "UDF_UOM_AutoSync"
    ],
    "rows": [
      {"row": 7, "kind": "new", "values": [
        "2000000000015", "EX_1234_Example Jacket_M_L_Blue", "Example Jacket 1", "GRP-EX", "TYPE-EX", "BRAND-EX",
        "CAT-EX", "CLASS-EX", "GRP-EX", "T", "UNIT", "1", "129.9", "61.25", "Blue", "L", "M", "T"
      ]}
    ],
    "known_headings": [
      "ItemCode", "Description", "ItemBrand", "ItemClass", "Desc2", "UDF_StockSize", "UDF_StockColour", "UDF_StockGender"
    ],
    "known": [
      [6, "2000000000022", "EX_1234_Example Jacket_M_L_Blue", "BRAND-EX", "CLASS-EX", "Example Jacket 2", "L", "Blue", "M"]
    ]
  },
  "payload_sha256": "61a6273cbf4dc0378ee4c367f6d6fdb89eb2c85cc0ce22537fd347d89cbb7c45"
}
```

| Part | Rule |
| --- | --- |
| `read_at` | When the sheet was read, with the time zone. Every new reading has a later one. A file older than 60 minutes, more than 5 minutes in the future, or older than the one before is refused |
| `scope` | `new`: every row with a code that AutoCount's item list does not have. `all`: every row with a code, for `compare` only |
| `headings` | The 18 headings, spelled exactly like the sheet's. **Find each column by its heading, never by its letter.** The sheet has `UOM` and `Rate` twice: take the ones from `ItemCode` onwards. Any order is fine here |
| `rows[].row` | The sheet's row number |
| `rows[].kind` | What the line is for. This version knows only `new`, also in a file with `scope` `all`; any other kind refuses the whole file (`rows_file_kind`) |
| `rows[].values` | One text for each heading, in that order. An empty cell is `""` |
| `known_headings`, `known` | The sheet's other lines, whose code AutoCount's item list has: `[row, one text for each of these 8 headings]`. No price and no cost. They only serve to compare with. With `scope` `all` the list is empty |
| `payload_sha256` | SHA-256, in small hex letters, of `payload` as JSON in UTF-8 with every object's keys sorted, no blanks between parts, and non-English letters left as they are |

- **Values are the cells' values, not how they look.** A number has a point and at most 8 decimals, no thousands comma and no exponent: `1299.5`, not `1,299.50`. A code stays exactly as it is, blanks included. An error cell is its error text, such as `#REF!`.
- **Send every copy** of a code that is on two rows, so that both are held.
- Leave out rows without a code. At most 5,000 rows (`all`: 100,000). One wrong row refuses the whole file.
- A reading that failed writes nothing. The tool then says `rows_file_too_old` after an hour.

### `results\item_results.json`, written by this tool

Rewritten on every run, also when the run ends early or `STOP` is there. Only bad settings, a damaged `audit.jsonl` or a crash leave the old file, so its age counts (see the end of this section):

| Part | Meaning |
| --- | --- |
| `schema` | `xb.item_results.v1` |
| `written_at`, `read_at` | When this run ended, and which reading of the sheet it used (`null`: none) |
| `book`, `dry_run` | Which AutoCount book, and whether anything could be created |
| `result` | `ok`, `attention` or `stopped` |
| `problems` | `code` and `message` of everything that stopped the run |
| `counts` | How many rows have each status |
| `rows` | Every row now: `row`, `kind`, `item_code`, `copy` (1, or 2 and up for a code that is on more rows), `description`, `status`, `reasons`, `message` (the reasons as sentences) and `fields` |
| `series`, `events` | What a person should be told. See below |

**`fields`** has one entry for each field: `field` (the heading), `sheet` (the sheet's value), `autocount` (what AutoCount holds) and `before` (the value that was replaced; always `null` in this version, because a new item had none). For example `{"field": "Price", "sheet": "129.9", "autocount": "129.9", "before": null}`.

| Status | `fields` |
| --- | --- |
| `CREATED`, `CHECK` | All 18, as written and as read back. `autocount` is `null` where the tool read no item of its own back: always for `saved_but_not_found`, and for `also_under_another_code` when somebody else made the row's item |
| `WOULD_CREATE`, `READY` | All 18, with `autocount` `null` |
| `DIFFERS` | Only the fields that differ |
| Any other | Empty: the reason says why nothing went in |

**To email each thing once:** an event has a number, `no`, that only goes up.

1. Remember `series` and the highest `no` that was emailed.
2. Email every event with a higher `no`, then remember the new number.
3. When `series` is another one, start again from 0.

**Held rows:** the email after an import lists the lines that are held at that moment, from `rows`. A newly held line is emailed also when nothing was imported, once for each reason (owner decision INT-AUT546-9, 30 Dec 2026): that is its `held` event. A run with nothing new to say sends no email. The line itself is read from `rows` then, too, so one whose item is in AutoCount by now is not told. One that is not `HELD` there, or missing, is told from its event, because the tool does not say it a second time.

An event also has `at`, `event` (`held`, `created`, `check` or `problem`), `dry_run`, `reasons` and `message`; the first three also have `row`, `kind`, `item_code`, `copy`, `description` and `fields`. All events of one run have the same `at`, so one email can list a whole run. Every item that went in gives one event, also when the run stopped right after the save. A held row gives one event for each reason: another edit, fewer reasons, or a reading without the row gives no second one. **The same reason is never told twice for one item code**, also when the row was put right in between, was away from the sheet, or was freed with `resolve`. Only when AutoCount has the item does the tool forget what it told. What a dry run told is told once more by the real runs. Events stay in the file for 14 days. If the state file is lost, a new series tells the items of the last 14 days again, and a code that is changed right then is held instead of made.

**The email workflow also warns when `written_at` is more than 45 minutes old:** then this tool is not running, and it cannot say so itself.

### `status\last_run_status.json`, written by this tool

Written after the results, for the daily health check. It holds no item, no code of an item and no price, so the health check never opens the two files with cost prices.

```json
{
 "schema": "xb.item_poster.status.v1",
 "finished_at": "2027-01-11T10:12:41+08:00",
 "book_live": true,
 "dry_run": false,
 "result": "attention",
 "code": "rows_file_too_old"
}
```

- `result` is the same as in the results file, unless that file could not be written (`results_not_written`). `code` is the first problem of the run, or `null`. A code in no known form is `unknown`.
- A run that breaks off leaves the old file, and the health check tells by its age.

## Settings

Copy `autocount-item-poster\settings.example.json` to a private folder outside every clone.

| Setting | Default | Meaning |
| --- | --- | --- |
| `book`, `live_ok` | test book, `false` | The live book needs `live_ok` `true`; no other book is taken |
| `dry_run` | `true` | `true`: nothing is created, no password is read, AutoCount is not opened |
| `queue_root` | | The shared folder with `rows`, `results` and `status` in it. **The rows and the results hold cost prices** (the results file that of every new item): only the two tools' accounts and people who may see cost prices get access |
| `state_root` | | A private folder on this computer, **one for each book**, never in Drive. Back it up: `audit.jsonl` is what stops a second item |
| `max_new_items_per_run` | 20 | 1 to 100 |
| `settle_minutes`, `wait_hours` | 10, 24 | The two waits above |
| `rows_max_age_minutes`, `run_budget_seconds` | 60, 150 | |
| `new_item_class` | `hold` | `send`: a style number AutoCount does not know is sent all the same |
| `may_be_empty` | none | Any of `Desc2`, `ItemBrand`, `ItemCategory`, `ItemClass`, `LeadTime`, `UDF_StockColour`, `UDF_StockSize`, `UDF_StockGender`. Not `ItemGroup`, `ItemType` or `UOM`: AutoCount fills in an empty one by itself |
| `ac2.server` | | The server name AutoCount itself signs in to |
| `ac2.credential_target` | | The name of the Windows Credential Manager entry with the AutoCount user and password |
| `ac2.assembly_pins` | | The four file hashes from the item probe's `members` command |
| `ac2.expected_rights` | `STK_ITEM_NEW` | The AutoCount rights the user must have, exactly these |
| `sql.server` | | The SQL Server the tool reads from. **It must be the one behind `ac2.server`**: with another one the tool saves in one place and looks in the other, and stops with `saved_but_not_found` |
| `sql.identity` | the Windows login | `auth_mode` `sql_login` with `sql_login` and `credential_target` is the read-only SQL login. A login that is a SQL Server administrator is refused (`sql_identity_privileged`) unless `allow_privileged_identity` is `true` |

## Switch-on, in order

Each step marked **OK** changes something and needs the owner's OK. Run on the AutoCount server, from a [pinned clone](vm_pinned_clones_runbook.md) of the merged commit, never as `sa`. In the commands, `$p` is `autocount-item-poster\xb_item_poster.py` and `$s` the full path of the settings.

### On the test book `AED_TESTINGAPI`

1. **Folders and settings.** A test queue folder with `rows`, `results` and `status` in it, a private state folder, and the settings with `dry_run` `true`: the two folders, both server names, the name of the credential and the four hashes from the probe's [`members`](item_create_runbook.md#vm-steps).
   - The SQL login must be able to read `ItemBatchBalQty` (the stock), besides the item tables. `check-schema` names it under `missing_columns` when it cannot.
   - If `check-schema` says `sql_identity_privileged`, the Windows login is a SQL Server administrator. Use the read-only SQL login (`auth_mode` `sql_login`), or set `allow_privileged_identity` to `true` for this test.
   - **Read back:** `check-config` and `check-schema` both say `"ok": true`.
   - **Undo:** delete the two folders.
2. **User (OK).** A test-book user that is not in `ADMINS`, with the rights to add, edit and delete stock items (edit and delete are for the clean-up). [Check the book](item_create_runbook.md#check-the-book-before-every-save-by-hand) before every save by hand. The person who knows the password stores it in Windows Credential Manager under the name in `ac2.credential_target`.
   - **Read back:** `python $p check-rights --user <user> --settings $s` lists what the user has. Copy `granted` into `expected_rights` once it is right; then the command says `"ok": true`.
   - **Undo:** make the user inactive and remove the credential.
3. **Dry run** with 32 made-up rows, read twice. On this book `example-rows` also starts the list of older rows, empty:

   ```powershell
   python $p example-rows --settings $s
   python $p run --settings $s
   # at least 10 minutes later
   python $p example-rows --again --settings $s
   python $p run --settings $s
   ```

   - `example_rows_no_good_code`: one of the lists for group, type, brand, category, class or unit has no code that the rules let through. Add one in AutoCount.
   - **Read back:** the second run says 21 `WOULD_CREATE`, 10 `HELD` and 1 `WAITING`, and the test book has no `XBPROBE-` item. Three of the held rows are for the rules above: two lines for one item, each naming the other with its row (`same_item`), and a barcode with a wrong last digit (`wrong_check_digit`).
4. **Create (OK).** Set `dry_run` to `false`. Run `example-rows --again` and then `run`, and repeat both until every good row is there.
   - **Read back:** the first run makes 20 at most and leaves the rest `READY`; in the end 21 `CREATED`, 10 `HELD`, 1 `WAITING`, none `CHECK`. Compare one item with the sheet row by eye in AutoCount.
   - **Write down which exception really comes** when AutoCount refuses an item: `exception_type` in the last lines of `audit.jsonl`. The offline tests use a stand-in; see the second [known limit](#two-known-limits).
   - **Write down:** the seconds per item (does the budget of 150 seconds fit 20?), and what AutoCount puts in the columns the sheet does not have (`IsCalcBonusPoint`, `AutoUOMConversion`, costing method, flags).
   - **Then a changed code.** Write another code over that of the first row, whose item is there by now:

     ```powershell
     python $p example-rows --changed --settings $s
     python $p run --settings $s
     # at least 10 minutes later
     python $p example-rows --again --settings $s
     python $p run --settings $s
     ```

     - **To see a stock figure,** give the first item (the lowest `XBPROBE-` code) a few pieces with a stock adjustment in the test book before the last run.
     - **Read back:** the first row is `CREATED` under the new code, and its `message` names the old code with the stock that AutoCount itself shows for it. Both items are in the book, and the old one is unchanged. The other rows are as before.
     - **Undo:** delete the stock adjustment first. AutoCount can refuse to delete an item that has stock movements.
   - **Undo:** the probe's `cleanup --write` deletes every `XBPROBE-` item.
5. **A new style number (OK).** Set `new_item_class` to `send`, then run `example-rows --again` and `run`: one held row has the class `NEW-CLASS`. Without `--again` the rows are too old after an hour (`rows_file_too_old`).
   - **Read back:** `CREATED` means AutoCount took it: look whether `NEW-CLASS` is now in the list of item classes. `refused_by_autocount` means that staff must add a style number in AutoCount first: set it back to `hold`.
   - **Decide here, before the switch-on:** `hold` or `send` for the live book. New products come with a new style most of the time, so `hold` would hold most of them until somebody has added the style in AutoCount. It is only the safe value to start with. If AutoCount refuses an unknown style, agree on who adds the styles, and when.
   - **Undo:** the probe's `cleanup --write`, and delete the class by hand.
6. **Stopped halfway (OK).** Make new example rows and let them settle: `example-rows`, `run`, 10 minutes later `example-rows --again`, `run`. End the Python and PowerShell processes of that last run while it saves. Wait 5 minutes, then `example-rows --again` and `run`, until every good row is there.
   - **Read back:** every code is in the book once, and the results file agrees.
   - **Undo:** as in step 4. Then remove the edit and delete rights and the test credential.

### On the live book

7. **Compare, reads only (OK, it opens the live book for reading).** New settings for the live book: `dry_run` `true`, its own state folder and the real queue folder. The sheet reader writes one file with `scope` `all`, `item_rows_all.json`, when it is [run by hand](../item_sheet_reader.md#the-sheet-reader):

   ```powershell
   python $p compare --rows C:\example\all_rows.json --since 2026-08-01 --settings $s
   ```

   - It takes every item made since that date and compares, field by field, what the tool would have written with what AutoCount holds. This replaces two days of dry runs.
   - **Read back:** the screen shows counts only. The items are in `compare_<time>.json` in the state folder: keep that file private.
   - **Look at:** `differs_by_field` (each difference needs an explanation), `rules_would_hold` (a rule that would have held many good items is too strict: `may_be_empty` is the answer for fields staff leave empty; `wrong_check_digit` and `same_item` show how many of those items the two rules would have held, and `same_item` also counts vendors' new codes, which go in when the item has one line), and `columns_the_sheet_does_not_carry`, next to what step 4 wrote down.
   - **What it cannot say:** how many products a new style number would hold. `rules_would_hold` never shows `unknown`, because by now AutoCount's lists have everything that was added for those items. A missing line there is no good news: step 5 decides that.
   - **Undo:** nothing to undo; delete the file when done.
8. **Older rows (OK).** `python $p older-rows --settings $s` counts the rows AutoCount lacks today; with `--write` it lists them, and they are never created. **Do this once.** A second `--write` after the start also lists the new rows that are waiting at that moment, and then they are never made either. The rows file must be younger than an hour: with the reader's timer still off, run the reader by hand right before this step.
   - **Read back:** the next dry run shows them as `OLDER_ROW`.
   - **Undo:** put the codes to free in a text file, one a line: `older-rows --release <file> --write`. A code frees the older row also when it is spelled with other zeros in front.
9. **Dry run by the task (OK).** Register the task. Without `-Register` it only shows what it would do:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autocount_item_poster_task.ps1 -UserId "EXAMPLE-PC\example-user" -SettingsPath "C:\example\item_poster.live.json" -PythonExe "C:\example\python.exe"
   ```

   - **Read back:** the results file is new every 15 minutes, with `result` `ok`. Read every `WOULD_CREATE` and `HELD` row next to the sheet.
   - **Undo:** `Disable-ScheduledTask -TaskPath \XB\ -TaskName XB-ItemPoster`.
10. **Live user (OK).** Its own user on the live book with **only** the right to add stock items, and its credential.
    - **Read back:** `check-rights` says `"ok": true`.
    - **Undo:** make the user inactive and remove the credential.
11. **Create on the live book (the owner's OK, on the dry run's list).** Set `dry_run` to `false`.
    - **Read back:** after the first run every new item is `CREATED`, none `CHECK`; open two of them in AutoCount.
    - **Undo:** set `dry_run` to `true`, or create `STOP`. An item that should not be there is deleted by hand in AutoCount while nothing uses it; after that, make it inactive. The tool does not make it again (`made_before_and_gone`).

## When something is wrong

- **Stop it:** make the file `STOP` in the state folder with this command. Notepad often makes `STOP.txt`, and that stops nothing. The run ends before its next item. Delete the file to go on.

  ```powershell
  New-Item -ItemType File -Path "C:\example\item_poster_state\STOP"
  ```

- **`CHECK`, `reads_back_different`:** open the item in AutoCount, compare it with the sheet and correct it by hand. Then `python $p resolve --item-code <code> --settings $s`. Until then no further item is made.
- **`CHECK`, `saved_but_not_found`:** AutoCount saved something, and the code is not there. Nothing is tried again.
  1. Look for the item under another code: `other_codes` in the last lines of `audit.jsonl` names what the tool's user made at that moment, and [this search](item_create_runbook.md#find-an-item-saved-under-another-code) finds it by its time.
     - **First compare that item with the row:** description, group, unit, price and cost. **Delete it only when it is that product.** It can be another item of this tool whose code staff changed at that moment: that one stays.
     - Then find out why AutoCount changed the code.
  2. Nothing there? Then compare `ac2.server` with `sql.server`: they may point to two different AutoCounts, and the item is in the other one.
  3. Only when the cause is gone: `resolve` as above. The row is then judged again, and the tool makes the item again if AutoCount still lacks it.
- **`CHECK`, `also_under_another_code`:** AutoCount has the item of the row, and one more item of the tool's user appeared under another code at that moment. `other_codes` in the last lines of `audit.jsonl` names it.
  1. **Compare that other item with the row** as above. Delete it only when it is the same product a second time; keep it when it is another product whose code staff changed.
  2. **About an hour after the save the row is no longer in the results,** because the sheet reader leaves out what is in AutoCount's hourly item list. Then nothing below names a difference, so compare the item with the row by hand before `resolve`.
  3. Then `resolve` as above. While the reader still sends the row, it is judged again:
     - **The tool made both:** the item's values were read back, so they are in `fields`. The row becomes `CREATED`.
     - **Somebody else made the row's item:** `autocount` is `null` in `fields`. The row becomes `EXISTS`.
     - **Either way** it becomes `DIFFERS` when AutoCount holds another value than the sheet. It names the fields to correct by hand.
- **`could_not_save`, `refused_by_autocount`, `not_taken`:** a time-out or a broken connection is `could_not_save` after three tries, and says nothing about the row. The reason is in `audit.jsonl` in the state folder (codes and field names, never AutoCount's own message). A changed row is tried again by itself; the same row after `resolve`.
- **`ac2_login_refused`:** no free licence, or a wrong password. Every run tries once; after three refusals in a row only the 00:12 run does.
- **`autocount_build_not_qualified`:** AutoCount was updated. Run the probe on the test book again, then put the new hashes in.
- **`audit_line_invalid` or `state_of_another_book`:** nothing runs. Do not edit `audit.jsonl`: report it.
- **A lost state folder:** put it back from the backup. Without it the tool still never makes a code AutoCount has, but it no longer knows the older rows, so it creates nothing until step 8 is done again. It also knows no line of the sheet from before, so a code that was changed right then is held, not made.

### Two known limits

- **Another AutoCount server together with a lost answer:** when `ac2.server` and `sql.server` point to two AutoCounts and the answer to a save is lost too, the row says `refused_by_autocount` or `could_not_save` instead of `saved_but_not_found`, so compare the two server names in the settings before you believe either.
- **A database fault inside AutoCount's own exception:** when AutoCount wraps a broken connection in its own error, the row says `refused_by_autocount` although the row is right, and `resolve` lets it try again.

| Exit | Meaning |
| --- | --- |
| 0 | Fine; held rows are fine too |
| 1 | Bad settings or options |
| 2 | Needs a look: see `problems` |
| 3 | Stopped by `STOP` |
| 4 | Another run is going |

## Tests

```
python -m unittest tests.test_autocount_item_poster tests.test_autocount_item_poster_bridge_ps tests.test_autocount_item_poster_installer_ps
```

The last two need Windows PowerShell 5.1. The bridge runs against the item probe's stand-in AutoCount; only the test book proves the real one. In CI they run in `windows-full-suite.yml`, which does not start by itself for a change to this tool's own files alone.
