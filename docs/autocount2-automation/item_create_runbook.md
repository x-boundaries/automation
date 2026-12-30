# AutoCount item create: the test-book probe for the product sheet item sync

Tool: `autocount-item-probe/xb_item_probe.py` and its AutoCount bridge `ac2_item_probe_bridge.ps1`. It builds on the [AP poster](../../autocount-ap-poster/README.md)'s settings, login, DLL pin and refusal code.

**Status: passed on the test book (24 Dec 2026, second run, with the order below).** Every field is proved, group, type and unit included; for `Rate`, AutoCount's own value is enough. AutoCount refuses a duplicate code, and the delete works. The first run that day could not tell a group, type or unit that was sent from one that AutoCount filled in by itself; the order below can. No code in these runs had a blank at its start or end. The probe works on the test book `AED_TESTINGAPI` and has no live switch. This probe answers the questions that the [item poster](item_poster_runbook.md) (product sheet to AutoCount) is built on.

## What it does

`run --write` makes **one** fake stock item, named `XB PROBE FAKE ITEM` with a code like `XBPROBE-20270110100005`, through AutoCount's own API, then:

1. saves it with only its code, adding fields until AutoCount accepts it (the needed-fields part). SQL shows what was really saved, and which values AutoCount fills in by itself;
2. deletes that item. When AutoCount will not delete it, makes it inactive and ends the run here;
3. saves the same code again with every field. Its group, type and unit are **other ones than the first item got**, because AutoCount may reuse the last ones. It reads the item and its unit back by SQL and compares every field;
4. saves a second item with the same code but its own description and barcode, and records what AutoCount answers;
5. deletes the item, or makes it inactive.

So there is never more than one fake item in the book. The master codes (group, type, brand, category, class) and the units are taken from the test book itself. The ones the probe sends are never shown, but `defaults` in the result can show the unit code that AutoCount filled in by itself (see [Reading the result](#reading-the-result)). The book needs at least two groups, two types and two units in use.

- **Who starts it:** a person or VM chat, by hand. Nothing runs on a schedule.
- **What it writes:** the fake item, a result file in `<state_root>\results\`, and empty claim files in `<state_root>\claims\`.
- **What it never does:** write by SQL, open another book, or touch an item whose code is not `XBPROBE-` and 14 digits.

## Fields

The letters are from before 24 Dec 2026, when the sheet got more columns. The tools go by the heading, never by the letter.

| Sheet column | Field | AutoCount column |
| --- | --- | --- |
| S to V | `ItemCode`, `Description`, `Desc2`, `ItemGroup` | the same names in `Item` |
| W to Z | `ItemType`, `ItemBrand`, `ItemCategory`, `ItemClass` | the same names in `Item` |
| AA, AB | `LeadTime`, `StockControl` | the same names in `Item` |
| AC to AF | `UOM`, `Rate`, `Price`, `Cost` | the same names in `ItemUOM` |
| AG to AI | `UDF_StockColour`, `UDF_StockSize`, `UDF_StockGender` | the same names in `Item` |
| AJ | `UDF_UOM_AutoSync` | `ItemUOM.UDF_AutoSync` |
| (not in the sheet) | `BarCode` | `ItemUOM.BarCode` |

## What it refuses

| Refusal | Code |
| --- | --- |
| a book other than `AED_TESTINGAPI` | `settings_book_not_allowed`; again in the bridge: `target_book_not_allowed`, `book_environment_mismatch`, `book_identity_mismatch` |
| `sa` as the AutoCount user | `ac2_credential_sa_refused` |
| `sa` as the SQL login | `sql_identity_sa_refused` |
| AutoCount's `ADMIN` user | `ac2_user_refused` |
| a user in the `ADMINS` group | `ac2_user_is_admins_member` |
| no DLL hashes in the settings | `assembly_pins_required` |
| a DLL that is missing or does not match its hash | `autocount_build_not_qualified`; in `members`, a missing one: `autocount_assembly_missing` |
| the item class comes from a DLL whose hash was not checked | `sdk_surface_item_unpinned` |
| an item that does not hold the fake code just before a save | `item_not_ours` |
| the book has no code for a master field, or no unit | `master_code_missing:<field>` |
| the book has only one group, type or unit, so a value that was sent cannot be told apart | `second_code_missing:<field>`: add a second one by hand in the test book (OK), or report it |
| the fake code, or one of its two barcodes, is already in the book | `item_code_in_use` |
| another run is going | `probe_already_running`, exit 4 |
| no `--write` | not an error: it is a dry run |
| a `STOP` file in the state folder | result `stopped`, exit 3 |
| a user without the two rights | `ac2_right_missing:<right>` |
| an active fake item from an earlier run | `probe_item_left_over`: run `cleanup --write` first |

## VM steps

Each step that changes something (marked **OK**) needs the owner's OK. Close AutoCount clients that are not needed: the login takes one licence seat for a few seconds per call. Start a few minutes away from the member sync times (:00, :15, :30, :45).

1. **Clone (OK).** Make a pinned clone of the merged commit in `C:\XB\golive`, as in the [pinned clones runbook](vm_pinned_clones_runbook.md).
2. **AutoCount user (OK).** This is saved by hand in AutoCount: [check the book](#check-the-book-before-every-save-by-hand) before each save. On the test book only, use a user that is not in `ADMINS` and give it:
   - `STK_ITEM_NEW` and `STK_ITEM_EDIT`, which the probe checks;
   - the stock item delete right, if the test should prove deletion. The probe does not check it; without it the first item ends inactive, the full item is not made and the run exits 2.

   If this is `AUTOPOST`, its rights then differ from the AP poster's `expected_rights` on the test book until step 10.
3. **Credential (OK).** The person who knows the password stores it in Windows Credential Manager as a generic entry named `XB-AC2-ItemProbe-Test`, for the Windows account that runs the probe. Never put it in a file or a chat.
4. **Settings.** Copy `autocount-item-probe\settings.example.json` to a private folder outside every clone. Fill in the two server names and a new, private `state_root`. Keep `book` as it is.
   - If the reads use a Windows login that is a SQL Server administrator, the probe stops with `sql_identity_privileged`. Either use the read-only SQL login (`auth_mode` `sql_login`), or set `allow_privileged_identity` to `true` for this test.
5. **Check the settings,** from the clone's folder:

   ```powershell
   python autocount-item-probe\xb_item_probe.py check-config --settings C:\example\item_probe.json
   ```

6. **Read the DLLs.** No login, no database:

   ```powershell
   python autocount-item-probe\xb_item_probe.py members --settings C:\example\item_probe.json
   ```

   - `supported` must be `true`. `false` means that the item class is not in the files the probe loads, or that a call it needs is missing: stop and report it. `sdk_surface_item_unpinned` means that the class came from another file than the four: stop and report that too.
   - Copy all four `assembly_sha256` lines (`AutoCount.dll`, `AutoCount.Stock.dll`, `AutoCount.StockMaint.dll`, `AutoCount.Accounting.dll`) into `ac2.assembly_pins`. With one missing, `run` answers `assembly_pins_required`. In the installed build (2.2.0.0) the item class is in `AutoCount.Accounting.dll`.
   - `fields` shows the member each field would use. `no_member` or `read_only` means that field needs another way: keep the `members` list for the report.
7. **Dry run.** SQL reads only, no AutoCount login. It must say `"ok": true` with an empty `problems` list:

   ```powershell
   python autocount-item-probe\xb_item_probe.py run --settings C:\example\item_probe.json
   ```

8. **The test (OK).** Say to the owner: one fake item on the test book, deleted or made inactive at the end.

   ```powershell
   python autocount-item-probe\xb_item_probe.py run --write --settings C:\example\item_probe.json
   ```

9. **Look for an item under another code,** after every `run --write`, also when `item_left` is `none`: follow [Find an item saved under another code](#find-an-item-saved-under-another-code). It only reads.
10. **Finish,** in this order:
    1. `item_left` must be `none` or `inactive`, and step 9 must have found nothing, or what it found must be cleaned up. If `item_left` is anything else, do the clean-up below first: it needs the credential and both rights.
    2. While the credential and the rights are still there, end with a dry `cleanup`. It only reads, and it also lists what an **earlier** run left, which `run --write` does not count:

       ```powershell
       python autocount-item-probe\xb_item_probe.py cleanup --settings C:\example\item_probe.json
       ```

       Read `problems` first: it must be empty. Then `items` and `unit_rows` must be empty too (exit 0), or hold only what you report as left.
    3. Take away the rights given in step 2, with the same [check of the book](#check-the-book-before-every-save-by-hand) before the save, and remove the credential entry.
    4. Send both result files as the report: they hold codes, field names and fake item codes only.

## Check the book before every save by hand

The live book and the test book show the same company name in AutoCount, so that name does not say which book is open. The title bar can add `[TEST]`, but do not rely on it. Before **each** save or delete in an AutoCount window, look at that window's own SQL session:

1. Have only **one** AutoCount window open, so that the window you check is the one you save in. On the AutoCount server, list the windows of your own sign-in:

   ```powershell
   Get-Process Accounting | Where-Object SessionId -eq (Get-Process -Id $PID).SessionId | Select-Object Id, MainWindowTitle
   ```

   When the list shows more than one, close the others first and list again. Save only when it shows exactly one. Its `Id` is the process number.

2. Ask SQL Server which book that process has open, with that number in place of `1234`. It only reads. Run it on the same computer, never as `sa`:

   ```sql
   SELECT session_id, DB_NAME(database_id) AS book, program_name, login_time
   FROM sys.dm_exec_sessions
   WHERE is_user_process = 1 AND host_name = HOST_NAME() AND host_process_id = 1234;
   ```

3. There must be at least one row, and every row must say `AED_TESTINGAPI`. With no row, or any other book, do not save. No row can also mean that the login may not see other sessions: use one that may.

The probe does this for its own saves: after its login it asks for the name of the open book, and stops with `book_identity_mismatch` before anything is written.

## Find an item saved under another code

If AutoCount gives the fake item a code of its own while saving it, `cleanup` does not list it, and an item saved with only its code has no description to search for. The time it was made still finds it.

1. Run this on the test book with a read-only login, never `sa`. It only reads. It shows the 20 newest items, so it does not depend on how AutoCount's clock is set:

   ```sql
   SELECT TOP (20) ItemCode, Description, IsActive, CreatedUserID, CreatedTimeStamp
   FROM AED_TESTINGAPI.dbo.Item
   ORDER BY CreatedTimeStamp DESC;
   ```

2. Compare `CreatedTimeStamp` with the run: `at` in the result file is when it started (Singapore time), and the time the file was last changed is when it ended. Allow a few minutes on both sides. If the times look shifted by whole hours, the column is not in Singapore time: shift the run's times by the same amount. If the oldest of the 20 rows is newer than the start of the run, raise the 20 until it is not.
3. An item is the probe's when all of these are true:
   - it was made during the run;
   - `CreatedUserID` is the probe's AutoCount user;
   - its description is empty or starts with `XB PROBE FAKE ITEM`;
   - nobody else was making items as that user at that time.

   If one of them is not certain, change nothing and report it.
4. **Clean it up (OK).** `cleanup` never touches an item with another code, so this is done by hand. Tell the owner the item code first. In AutoCount, signed in to `AED_TESTINGAPI` ([check the book](#check-the-book-before-every-save-by-hand) before the delete or save) with a user that may delete stock items, never `sa`: open that one item in stock item maintenance, compare its code and description with the row above, and delete it. If AutoCount will not delete it, make it inactive. Never remove it by SQL.
5. Run the query again: the item must be gone, or have `IsActive` `F`. Report that AutoCount changed the code, because the item sync must then read back the code of every item it saves.

The rows can hold real item codes and descriptions from the test book: keep them out of GitHub and report only the probe's own item.

## Reading the result

| Exit | Meaning |
| --- | --- |
| 0 | `run --write`: every question has its answer, SQL agrees and nothing is left of **this run's item**. It says nothing about an inactive item or a unit row of an earlier run: the dry `cleanup` of step 10 lists those. `cleanup`, with or without `--write`: nothing is left in the book, not even an inactive item. `ok` is `true` |
| 1 | bad settings, or `--write` with a command that never writes |
| 2 | needs a look: a refusal, a question without a clear answer, an item left behind (an inactive one too), a missing right or DLL hash (named under `problems`), or a delete that AutoCount refused or did not answer although the item is gone. A finished run with exit 2 is still a useful answer. A mistyped command line also exits 2, with usage text and no result |
| 3 | stopped by the `STOP` file |
| 4 | another run is going |

**`item_left`** says what is left of this run's item: `none`, `inactive`, `active` (run `cleanup --write`), `unit_row` (the item is gone but its unit row is not) or `unknown`.

- `unit_row`: `cleanup` lists the code under `unit_rows` and exits 2, but cannot remove it. Report it.
- `unknown`: the run ended early, or AutoCount said it saved an item that SQL does not find under the fake code. Look with `cleanup`, then [look for an item under another code](#find-an-item-saved-under-another-code): it is not in the `cleanup` list.
- `none` means that nothing is left under the fake code. A save that ended without an answer can still have made an item under another code, so step 9 is for every run.

**`saved` and `done`** are what SQL found, not what AutoCount said. `error` is a failure of the call, or `answer_and_book_differ` when AutoCount and SQL disagree; `refusal` is AutoCount saying no. The one exception is `saved` inside `tries`: that is AutoCount's own answer to each try.

**`facts.fields`**, one entry per field:

| `outcome` | Meaning for the item sync |
| --- | --- |
| `proved` | set through the API and read back the same, and AutoCount did not fill in that value by itself in the first item. A blank at the end of a code is ignored, as in AutoCount's database; a blank at the start that is lost reads as `reads_back_different`. `set` names the member (`property:...` or `udf:...`) |
| `default` | AutoCount fills in the same value by itself, so the setter is not proved. Enough for `Rate` only |
| `reads_back_different` | the API took the value and stored something else. For group, type or unit, AutoCount may have kept its own value |
| `not_set` | nothing took it. `set` says why: `no_member`, `read_only` or `refused` (with the refusal) |

`not_proved` lists the fields that need another way. `defaults` shows what a new item gets for costing method, flags and units that the sheet does not carry; `as_sent` is the unit the probe sent. When the book kept another unit, its own unit code is shown there, for example `PAIR`; a code that is not up to 8 letters and digits shows as `other`.

**`facts.create`** is the save of the full item. `reason` says why it was not made: `own_values_unknown` (the needed-fields part gave no clear item, so nothing could be told apart) or `item_not_deleted` (the first item is still there, and there is never a second one).

**`facts.duplicate`**, the second save with the same code. Its barcode and description are new, so a refusal can only be about the code:

| `outcome` | Meaning |
| --- | --- |
| `refused` | AutoCount protects the code: it refused a duplicate, named nothing but the item code, and the first item is unchanged; `refusal` holds the code to expect |
| `refused_unclear` | the save was refused, but not clearly because of the code: `hints` also names something else (a barcode, a right, a unit), or the refusal is a missing right or a failed call. Read `refusal` before relying on it. A message like "already been used" also gives the hint `in_use`, so it lands here too |
| `saved_over_the_first`, `saved_no_change`, `refused_but_changed` | AutoCount does **not** protect the code: the item sync must check by SQL before every save |
| `second_item` | two items share a code: stop and report |
| `no_answer` | the call failed; `error` says why |

**Not known, and not tested:** whether AutoCount refuses a barcode that another item already has. That needs a second fake item, and this probe keeps to one.

**`facts.required_fields`**, which fields a new item needs:

| `outcome` | Meaning |
| --- | --- |
| `accepted` | `accepted_with` is the shortest of the four lists that AutoCount saved, SQL found the item with those values, and every shorter list was refused because a field was missing |
| `refused_unclear` | a list was saved, but a shorter one was refused for another reason, such as a right, a failed call or a duplicate, so it may have been enough. `tries` shows which list was saved and why each other one was refused |
| `all_tries_refused` | none of the four lists was enough |
| `answer_and_book_differ` | AutoCount's answer and SQL disagree: do not use it |
| `answer_incomplete`, `no_answer` | the call failed or answered only in part |
| `not_tried` | the run was stopped before it |

A `refusal` holds a fixed code, the .NET exception name, the call, and `hints`: what AutoCount's message was about (for example `duplicate,item_code`). The message itself is never kept.

## Undo and stop

- **Before any clean-up:** the credential entry must be there, for the dry run too. The user also needs both rights from step 2: with `--write` nothing is cleaned without them, and a dry run without them never exits 0. If step 10 removed them, put them back first.
- **See what is left** (writes nothing): `cleanup --settings <path>`. `items` lists each fake item as `active` or `inactive`, and `unit_rows` each unit row without its item. It exits 0 when both are empty and nothing is missing. **Read `problems` first:** when a right or a DLL hash is missing, it exits 2 on an empty book too, with the reason there (`ac2_right_missing:<right>`, `assembly_pins_required`).
- **Remove it (OK):** `cleanup --write --settings <path>` deletes every item whose code is `XBPROBE-` and 14 digits, or makes it inactive. It touches no other item. `left` says how each one ended. An item made inactive stays in the test book and does not block the next run; the exit code is then 2, and running `cleanup --write` again only helps if AutoCount would now delete it.
- **Stop:** create a file named `STOP` in the state folder. The run ends before its next AutoCount call, which can leave the fake item. The needed-fields part is one call with up to four tries, and `STOP` is not read between them. Afterwards delete `STOP`, run `cleanup` to see what is left, then `cleanup --write` (OK) to remove it.
- **AutoCount refuses the login** (`ac2_login_refused`): no free licence seat, or a wrong password or inactive user. That call wrote nothing, but each call logs in again: check `item_left` for an item from an earlier call. Do not repeat it more than once; check the entry and the seats first.
- **No answer** (`bridge_no_answer`): SQL still decides whether the item is there. Run `cleanup` to see, then `cleanup --write` (OK) if it lists one.

## Tests

```
python -m unittest tests.test_autocount_item_probe tests.test_autocount_item_probe_bridge_ps
```

The second module needs Windows PowerShell 5.1: it runs the engine and the real bridge against small stand-in AutoCount DLLs it compiles itself. The stand-ins' user fields, barcode and refusals are assumptions; only a run on the test book proves them. CI: `autocount-item-probe-tests.yml`.
