# AutoCount item poster: new stock items from the product sheet

Tool: `autocount-item-poster/xb_item_poster.py`, its rules `xb_item_rows.py` and its AutoCount bridge `ac2_item_poster_bridge.ps1`. It builds on the [AP poster](../../autocount-ap-poster/README.md)'s settings, login and file checks, and on the item calls the [item probe](item_create_runbook.md) proved on the test book.

**Status: tried twice on the test book (1 Jan 2027), and compared with the live book, reading only. Not installed, no live item made yet.** Proven there: new items, a changed code, a new style number, and the two settings. Built after that and tested offline only: the cost in cents, blanks around a code, an empty size, colour, gender or style number, and when a near style number is asked about. Steps 4, 7 and 9 below prove those. Nothing on this page is switched on by a merge.

## What it does

Every 15 minutes, on the AutoCount server:

1. The **[sheet reader](../item_sheet_reader.md)** (n8n on the server PC, built, switched off) reads the product sheet and leaves one file, `rows\item_rows.json`, in a shared folder.
2. This tool reads the file and AutoCount, and decides for each row: create it, wait, or hold it with a reason.
3. It creates the items through AutoCount's own API, one at a time, and reads each one back. With `new_item_class` `send` it first adds [a style number that AutoCount lacks](#a-new-style-number).
4. It writes `results\item_results.json`. A second n8n workflow sends [the emails](../item_sheet_reader.md#the-emails) from that file.
5. It writes `status\last_run_status.json`, in codes only. The [daily health check](../daily_health_check.md#item-poster-and-item-import) reads it every morning.

- **Who starts it:** Task Scheduler, `\XB\XB-ItemPoster`, at :12, :27, :42 and :57.
- **What it writes:** new items, new style numbers (only with `send`), the results file, the status file, and its own private state folder.
- **What it never does:** delete an item, write by SQL, write to the sheet, send an email, or make a purchase order.
- **This version makes new items only.** An item AutoCount already has is not touched: it is listed as `EXISTS`, or as `DIFFERS` with each field that is not the same. The next version will also write those fields, and then the sheet always wins over a value changed directly in AutoCount.
- **Two settings the sheet does not carry:** `IsCalcBonusPoint` (F, no bonus points) and `AutoUOMConversion` (empty) are set as the bulk import sets them, so that a new item equals the others. An item made one by one would have both on.
- **The cost goes in with two decimals,** rounded half up, as the bulk import does. It is compared the same way, so a third decimal on either side is never a difference. A price is never rounded.
- **Barcodes:** the item code is the barcode here. AutoCount's separate barcode field stays empty, as on today's items.
- **Auto-sync to the web shops stays a separate step.** The tool writes `UDF_UOM_AutoSync` as the sheet says. A change of Auto Sync on the item card (off to on, or a new item saved with it on) puts the item on the plugin's list. An import that brings it does not. This tool saves items without the plugin, so its items are not expected on that list either: somebody still ticks them in Unicart+, as today. The [auto-sync list](auto_sync_list_runbook.md) names those that wait.

## When a row becomes an item

All of these must be true:

- **Complete:** all 18 AutoCount columns are filled, but for those that `may_be_empty` in the settings names. Size, colour, gender and style number are sometimes empty on purpose, so none of them holds a line by itself (INT-AUT546-25): the example settings name these four. **Fill in size, colour, gender and style number together with the rest.** A line is complete without them, so its item goes in about half an hour later. What somebody types after that does not reach AutoCount, and nobody is told: this version changes no item. Then type it in AutoCount too.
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
| `code_has_blanks` | held | The item code has a blank inside it. One in front or at the end is cut off before any check, and holds nothing. |
| `code_is_a_rounded_number` | held | The sheet turned the item code into a rounded number. Type it again as text. |
| `wrong_check_digit` | held | The last digit does not fit, so a digit is wrong. |
| `code_characters` | held | The item code is longer than 30 characters or has a character AutoCount codes do not use. |
| `example_code` | held | This is a made-up test code. It never goes into the real book. |
| `hidden_character` + `:<heading>` | held | The value has a hidden character or a line break in it. |
| `duplicate_in_sheet` | held | The same item code is on more than one row of the sheet. Every line counts, also one whose item AutoCount has: the held line then names that row. |
| `same_item` + `:<other code>` | held | This item is there already, under the code named. The line says where, and its stock. |
| `not_certain` + `:<other code>` | held | This item may be there already, under the code named, and no other line of it stands on the sheet. The line says why that is not certain. |
| `barcode_clash` | held | Another item in AutoCount has this code as its barcode, or has nearly the same code. |
| `like_an_older_row` | held | The code is nearly the same as that of a row from before the start. Correct it, or have that row taken off the list of older rows. |
| `not_a_number` + `:<heading>` | held | The value is not a plain number. |
| `zero` + `:<heading>` | held | The value is 0. For the cost: 0 once it is rounded to two decimals. |
| `rate_not_1` | held | Rate is not 1. |
| `not_t_or_f` + `:<heading>` | held | The value is neither T nor F. |
| `unknown` + `:<heading>` | held | AutoCount does not know this value. Add it in AutoCount or correct the sheet. |
| `too_long` + `:<heading>` | held | The value is longer than AutoCount allows. It is never cut. |
| `near_class` + `:<other style>:<own style>` | held | The style number is new, and looks like [a typing mistake](#a-new-style-number) of the one named. The line says where that one is. It waits at first, as for an empty cell, while a cell of that other line still loads. Only with `send`. |
| `class_without_digit` + `:<style>` | held | The style number has no digit in it, and AutoCount does not know it. Only with `send`. |
| `new_class` + `:<style>` | made | The style number is new. AutoCount gets it together with this item. In a dry run or for a line whose turn comes later. |
| `code_changed` + `:<old code>` | made | The sheet had this item under the code named before. No reason to hold: the item is made, and the email says what stock still stands under the old code. One reason for each old code, those with stock first. |
| `save_not_confirmed` | waits | AutoCount gave no answer to the save. The next run looks whether the item is there. |
| `save_failed` | waits | The item could not be saved this time. The next run tries again, three times in all. |
| `refused_by_autocount` | held | AutoCount refused this item. Correct the row; a changed row is tried again. |
| `new_class_refused` + `:<style>` | held | AutoCount refused the new style number. Correct it, or add it in AutoCount by hand. |
| `new_class_right` + `:<right>` | waits | The tool's AutoCount user may not add a new style number: it lacks the right named. AutoCount asked for no such right on the test book. |
| `class_saved_but_not_found` + `:<style>` | stops everything | AutoCount saved the new style number, but its list does not have it. A person must look: it may be in another book. When `saved_but_not_found` stands beside it, the item was saved too. |
| `saved_but_not_found` | stops everything | AutoCount saved an item, but no item has this code. A person must look for it: it may be there under another code, or in another book. |
| `also_under_another_code` | stops everything | AutoCount has this item, and one more item appeared under another code at the same time. A person must compare that one with the sheet. |
| `not_taken` + `:<heading or setting>` | held | AutoCount did not take the value, so nothing was saved. |
| `could_not_save` | held | The item could not be saved in three tries. |
| `made_before_and_gone` | held | This tool made the item before and somebody deleted it in AutoCount. It is not made again. |
| `already_there` | not touched | AutoCount already has this item, the same as the sheet. |
| `differs` + `:<heading>` | not touched | AutoCount holds another value than the sheet. This version changes nothing in it. |
| `older_row` | not touched | The row is from before the start, so no item is made of it. |
| `reads_back_different` + `:<heading>` | stops everything | The item was created, but AutoCount holds another value than the sheet. |
| `setting_different` + `:<setting>` | stops everything | The item was created, but AutoCount did not keep one of the two settings as the import sets it. |
| `class_made` + `:<style>` | told | AutoCount has the new style number now. Only in the `new_class` event. |
| `class_is_near` + `:<other style>` | told | It is nearly the same as the style number named, and the rules let it in. Also on the line of a dry run or of an item whose turn comes later. |
| `class_without_item` | told | Its item is not in AutoCount yet. Only in the `new_class` event. |

- A row that misses something waits quietly for 24 hours, then it is held, so a half-typed row bothers nobody.
- A held row is checked again on every run. Correct the sheet or AutoCount, and it goes on by itself.
- `barcode_clash` also catches the same code with zeros in front or a blank anywhere in it. `like_an_older_row` and `duplicate_in_sheet` compare codes the same way.
- **An older row itself stays quiet.** Only a row with that very code is `older_row`; one whose code merely looks like it is held and told once, never skipped without a word.
- **Capitals:** `ab-1` and `AB-1` are one code to AutoCount. For group, type, brand, category, class and unit the tool sends AutoCount's own spelling.
- **A new style number** (`ItemClass`) is held as `unknown:ItemClass` while `new_item_class` is `hold`. With `send` the tool adds it: next section.

### A new style number

AutoCount refuses an item whose style number (`ItemClass`) is not in its list, and nearly every new product has a new one. With `new_item_class` `send` the tool adds it by itself, as the bulk import does:

- **How:** AutoCount's own API (`ItemClassCommand`), with the style number only, never by SQL.
- **When:** right before the first item that has it, and only when everything else on the line is good. A dry run adds nothing and names it (`new_class`).
- **Once:** right before each save the tool looks in AutoCount's list. So two items of one new style in one run add it once, and the next run finds a style whose item was refused, or whose run stopped in between.
- **Told:** the email names each new style number with its first item, and the other one when it is nearly the same as another (`class_is_near`), so a typing mistake is seen the same day. When the item is not in yet, the email says that too.
- **Asked about first (held):** nobody keeps a list for this. The tool compares with the style numbers and items in AutoCount and with the other lines of the sheet.

  | The new style number | Is held when |
  | --- | --- |
  | Looks the same as another one: only capitals, blanks, signs, `O` and `0`, or `I`, `L` and `1` differ | Always |
  | Is one typing mistake away: one character more, less or another, or two neighbours swapped | Brand, style name and gender are the same as well, or one of them is empty, **and** the rest points to the same product: see below |
  | Has no digit in it, such as `TBC` | Always |

  - A brand's next style number is often one digit away, so that alone holds nothing: with another style name, or for the other gender, it is another product and goes in.
  - **The rest points to the same product** in either of these cases:
    - **One more size or colour:** the other number has several sizes already, and the new line brings one more in the same colour. Or it has several colours, and the new line brings one more.
    - **Not how this brand numbers its styles:** some brands give each colour or each size a style number of its own. The tool sees that in the brand's own items in AutoCount: three products whose numbers are as near, and differ in the same way (only the colour, only the size, both, or neither). One product counts once, however many numbers it has. Fewer than three, and the line is held. Two digits that changed places are counted by themselves, because numbers that go up by one rarely give such a pair.
  - A new number with a size and colour that the other one has too is a new edition, not one more size of it.
  - The new lines on the sheet never count as a habit: a number that somebody dragged down the sheet looks the same. So for most brands dragged numbers are held, on every line.
  - **All lines of one new number are held or go in together.**
  - **The first products of a brand that numbers each colour or size apart** are held, as AutoCount knows nothing of that brand yet. Add the style numbers of three such products in AutoCount by hand. Once their items are in, the others go in by themselves.
  - **What goes in all the same, for a brand that really numbers each colour or size apart:** there a mistake looks just like a good number. The email names the other number beside most of them (not when two digits changed, as from 1239 to 1240), and a person must look:
    - one wrong number on all lines of a new colour, when the right number has one colour so far;
    - numbers that somebody dragged down the sizes or colours of one product;
    - a wrong digit on some of the lines of a product that is all new;
    - a wrong digit in one line, when the right number has only one other line.
  - Two new lines whose style numbers are nearly the same hold each other.
  - **A cell of the other line that still loads or shows an error** (brand, style name, gender, colour or size) could be anything. The new line then waits for it, and is held after 24 hours. That counts also for a line whose item AutoCount has under another style number. While the style number itself is still loading, nothing can be compared, so a new line that is nearly the same can go in at that moment. The other one is held afterwards and names it.
  - **Corrected to a number that is nearly the same again:** held again, and told again.
- **Held, and it is right?** Add the style number in AutoCount by hand. The line then goes in by itself.
- **Refused:** when AutoCount does not take the style number, nothing is saved, and the line is held until it is corrected or the style is there.
- **No right is needed for it:** on the test book AutoCount added a style number for a user without the right to add item classes (1 Jan 2027). So that right does not protect the list. What holds a wrong style number back is `new_item_class` and the rules above. Should AutoCount ask for the right one day, the import says which one, lines with a new style wait, and all other lines go on.
- **A wrong one that went in** is corrected by a person, in AutoCount and on the sheet. The tool never changes or deletes a style number.

### The same item under another code

Decided with INT-AUT117-073, INT-AUT546-18 and INT-AUT546-20: a program finds this out by itself, and nobody keeps a list of old and new codes. **Only a line that would become an item is judged.** Items that share a description already, older rows and lines whose code AutoCount has are left in peace.

- **Wrong digit:** a code of 12, 13 or 14 digits is a barcode, and its last digit must fit the others. Any other code (letters, another length) is not judged. The rule is in `scripts/barcodes.py`.
- **Same item:** brand (`ItemBrand`), style number (`ItemClass`), style name (`Desc2`), size, colour and gender are those of another code, in AutoCount or on another line of the sheet. Capitals, full-width letters and extra blanks make no difference. Price, group and description do not count.
  - **Without one of them,** or with `DEFAULT` as size or colour, the whole description must be the same too. The gender may be empty. `DEFAULT` and an empty size or colour are the same.
  - A line whose code AutoCount has as this item is a line of the item, also when the sheet spells one of its words in another way.
  - The style name counts, because goods can differ in it only (a left and a right zip). So a name spelled in another way is not noticed.
  - An inactive item counts too, and the email calls it inactive.
- **One line for an item** (INT-AUT546-20) decides between a new code and a second line:

  | On the sheet | What the tool does |
  | --- | --- |
  | The new line is the only one of its item, and the item stood there under another code before | Makes the new item. The email names the old code and its stock in all places together. The stock stays there until somebody moves it |
  | Another line of the item stands too | Holds the new line and names the other one, also when a code was changed. When the other line goes, the new one goes in by itself |

  - The tool knows this from its own memory of the sheet (`state.json`): what the line of each code said last, and when the code went. Row numbers play no part, so a sorted sheet changes nothing.
  - Of several old codes it names the one that went last. When two went in the same reading, it names both in one sentence, each with its stock, those with stock first.
  - An old code counts after two readings without it, so a row that is cut and pasted lets nothing in.
  - A line whose cells still load, or show an error, counts with what it said before.
- **Not certain, so held, and the email says so:** the tool does not remember the item on the sheet (its memory is new or lost), or more than 10 other codes went in the same reading and their items have no other line (a sheet that lost rows). The reason is `not_certain` then, not `same_item`. So a line that was held for a second line, and still is when that one goes, is told again with the new reason.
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
| `CHECK` | This tool saved it, and AutoCount holds something else than the sheet, did not keep a setting, has no item with this code or no such style number, or got one more item under another code. Nothing more is made until a person has looked | Once |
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
| `ac2_rights_differ` | The tool's AutoCount user has other rights than expected, so nothing is created. The email adds which are missing and which are not expected. |
| `new_class_right` | The tool's AutoCount user lacks the right STK_ITEMCLASS_NEW, so items with a new style number wait. |
| `ac2_login_refused` | AutoCount refused the login. The next runs try again, after three refusals once a night. |
| `three_failures_in_a_row` | Three items in a row could not be saved, so the run stopped there. |
| `check_first` | An item or its style number reads back different, was saved and is not there, or was made under another code. Nothing more is created until a person has looked at it. |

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

- **Values are the cells' values, not how they look.** A number has a point and at most 8 decimals, no thousands comma and no exponent: `1299.5`, not `1,299.50`. A code stays exactly as it is, blanks included: this tool cuts off those around it. An error cell is its error text, such as `#REF!`.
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

An event also has `at`, `event` (`held`, `created`, `check`, `new_class` or `problem`), `dry_run`, `reasons` and `message`; all but `problem` also have `row`, `kind`, `item_code`, `copy`, `description` and `fields`. All events of one run have the same `at`, so one email can list a whole run. Every item that went in gives one event, also when the run stopped right after the save. So does every style number that the tool added: `new_class` belongs to its first item, and its `fields` hold only `ItemClass` and `ItemBrand`. A held row gives one event for each reason: another edit, fewer reasons, or a reading without the row gives no second one. **The same reason is never told twice for one item code**, also when the row was put right in between, was away from the sheet, or was freed with `resolve`. Only when AutoCount has the item does the tool forget what it told. What a dry run told is told once more by the real runs. Events stay in the file for 14 days. If the state file is lost, a new series tells the items of the last 14 days again, and a code that is changed right then is held instead of made.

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
| `new_item_class` | `hold` | `send`: the tool adds [a style number that AutoCount lacks](#a-new-style-number). `hold`: the line waits until somebody has added it |
| `may_be_empty` | none; in the example: size, colour, gender and style number | Any of `Desc2`, `ItemBrand`, `ItemCategory`, `ItemClass`, `LeadTime`, `UDF_StockColour`, `UDF_StockSize`, `UDF_StockGender`. Not `ItemGroup`, `ItemType` or `UOM`: AutoCount fills in an empty one by itself |
| `ac2.server` | | The server name AutoCount itself signs in to |
| `ac2.credential_target` | | The name of the Windows Credential Manager entry with the AutoCount user and password |
| `ac2.assembly_pins` | | The four file hashes from the item probe's `members` command |
| `ac2.expected_rights` | `STK_ITEM_NEW` | The AutoCount rights the user must have, exactly these, by itself or through a group. A user without a group is fine; one in `ADMINS` never is. The same with `send`: leave `STK_ITEMCLASS_NEW` out, as AutoCount asks for no right to add a style number |
| `sql.server` | | The SQL Server the tool reads from. **It must be the one behind `ac2.server`**: with another one the tool saves in one place and looks in the other, and stops with `saved_but_not_found` |
| `sql.identity` | the Windows login | On the AutoCount server always the read-only SQL login: `auth_mode` `sql_login` with `sql_login` and `credential_target` (step 1 shows them). A login that is a SQL Server administrator is refused (`sql_identity_privileged`) unless `allow_privileged_identity` is `true` |

## Switch-on, in order

Each step marked **OK** changes something and needs the owner's OK. Run on the AutoCount server, from a [pinned clone](vm_pinned_clones_runbook.md) of the merged commit, never as `sa`. In the commands, `$p` is `autocount-item-poster\xb_item_poster.py` and `$s` the full path of the settings.

### On the test book `AED_TESTINGAPI`

1. **Folders and settings.** A test queue folder with `rows`, `results` and `status` in it, a private state folder, and the settings with `dry_run` `true`: the two folders, both server names, the name of the credential and the four hashes from the probe's [`members`](item_create_runbook.md#vm-steps).
   - **The four hashes of an earlier `members` run** may be used, after comparing them with the files of the day (`Get-FileHash` on each of the four files). One differs: run `members` again.
   - The SQL login must be able to read `ItemBatchBalQty` (the stock), besides the item tables. `check-schema` names it under `missing_columns` when it cannot.
   - **Use the read-only SQL login.** The Windows login on the AutoCount server is a SQL Server administrator, so `check-schema` always refuses it (`sql_identity_privileged`). `sql.identity` in the settings, with your own two names:

     ```json
     "identity": {
       "auth_mode": "sql_login",
       "sql_login": "example_reader",
       "credential_target": "EXAMPLE-SQL-Reader",
       "allow_privileged_identity": false
     }
     ```

     `credential_target` is the name of the entry in Windows Credential Manager that holds this login and its password. It is not the one of `ac2.credential_target`.
   - **Read back:** `check-config` and `check-schema` both say `"ok": true`.
   - **Undo:** delete the two folders.
2. **User (OK).** Step 3 needs no user, so it can be done first. A test-book user that is not in `ADMINS`, in a group or in none, with the rights to add, edit and delete stock items (edit and delete are for the clean-up). [Check the book](item_create_runbook.md#check-the-book-before-every-save-by-hand) before every save by hand. The person who knows the password stores it in Windows Credential Manager under the name in `ac2.credential_target`.
   - **Read back:** `python $p check-rights --user <user> --settings $s` lists what the user has. Copy `granted` into `expected_rights` once it is right; then the command says `"ok": true`. When it does not, `reasons` says why: `in_admins`, `missing:<right>`, `not_expected:<right>` or `expected_rights_not_set`.
   - **Leave out the right to add an item class** (`STK_ITEMCLASS_NEW`): step 5 works without it.
   - **Undo:** make the user inactive and remove the credential.
3. **Dry run** with 34 made-up rows, read twice. On this book `example-rows` also starts the list of older rows, empty:

   ```powershell
   python $p example-rows --settings $s
   python $p run --settings $s
   # at least 10 minutes later
   python $p example-rows --again --settings $s
   python $p run --settings $s
   ```

   - `example_rows_no_good_code`: one of the lists for group, type, brand, category, class or unit has no code that the rules let through. Add one in AutoCount.
   - **Read back:** the second run says 21 `WOULD_CREATE`, 12 `HELD` and 1 `WAITING`, and the test book has no `XBPROBE-` item. Three rows are held for a style number that AutoCount lacks (`unknown:ItemClass`), and three for the rules above: two lines for one item, each naming the other with its row (`same_item`), and a barcode with a wrong last digit (`wrong_check_digit`).
4. **Create (OK).** Set `dry_run` to `false`. Run `example-rows --again` and then `run`, and repeat both until every good row is there.
   - **Read back:** the first run makes 20 at most and leaves the rest `READY`; in the end 21 `CREATED`, 12 `HELD`, 1 `WAITING`, none `CHECK`. Compare one item with the sheet row by eye in AutoCount.
   - **The second row** has a cost of 41.245 and a blank after its code on the sheet. **Expected:** the item has the code without the blank and the cost 41.25, and is `CREATED`, not `CHECK`.
   - **The third row** has no size, colour, gender and style number. **Expected:** `CREATED`, and the four are empty in AutoCount. `WAITING` with `empty:` means that `may_be_empty` in the settings is not as in the example.
   - **Write down which exception really comes** when AutoCount refuses an item: `exception_type` in the last lines of `audit.jsonl`. The offline tests use a stand-in; see the second [known limit](#two-known-limits).
   - **Write down:** the seconds per item (does the budget of 150 seconds fit 20?), and what AutoCount puts in the other columns the sheet does not have (costing method, flags).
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
   - **The two settings:** in the test book, `SELECT IsCalcBonusPoint, AutoUOMConversion FROM Item WHERE ItemCode LIKE 'XBPROBE-%'` with the read-only login.
     - **Expected:** `F` and `NULL` for every item, the same as for the items of the bulk import.
     - `not_taken:AutoUOMConversion` or `setting_different` means that AutoCount does not take the empty value this way. Nothing goes live before that is solved.
   - **Undo:** the probe's `cleanup --write` deletes every `XBPROBE-` item.
5. **A new style number (OK).** Three of the held example rows have one: two sizes of one new style, `XBPROBE-` with 12 digits, and one with the word `NEW-CLASS`. Set `new_item_class` to `send`. Without `--again` the rows are too old after an hour (`rows_file_too_old`).
   - **Run** `example-rows --again`, then `run`. The user keeps the rights of step 2.
   - **Expected:** both rows `CREATED`, and the style once in AutoCount's list, with its code only. The results file has one `new_class` event, with the first of the two items. The row with `NEW-CLASS` is held: `class_without_digit`. In the end 23 `CREATED`, 10 `HELD`, 1 `WAITING`.
   - **Another run** changes nothing and gives no second event.
   - **Another answer?** `new_class_right`: this AutoCount does ask for the right. Report it, before giving the user any right. `new_class_refused`: `exception_type` and `hints` in the last lines of `audit.jsonl` say what AutoCount answered. Report it before going on.
   - **Decide here, before the switch-on:** `hold` or `send` for the live book. New products come with a new style most of the time, so `hold` holds most of them until somebody has added the style in AutoCount.
   - **Undo:** the probe's `cleanup --write` for the items. Then delete the item class by hand in AutoCount: the probe deletes items only.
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
   - **Expected since the comparison of 1 Jan 2027:** no `Cost` under `differs_by_field` that is only a third decimal. Under `rules_would_hold` no `empty:` for the four fields of `may_be_empty`, and `code_has_blanks` only for a code with a blank inside.
   - **What it cannot say:** how many products a new style number would hold. `rules_would_hold` never shows `unknown` or `near_class`, because by now AutoCount's lists have everything that was added for those items. A missing line there is no good news.
   - **Undo:** nothing to undo; delete the file when done.
8. **Older rows (OK).** `python $p older-rows --settings $s` counts the rows AutoCount lacks today; with `--write` it lists them, and they are never created. **Do this once.** A second `--write` after the start also lists the new rows that are waiting at that moment, and then they are never made either. The rows file must be younger than an hour: with the reader's timer still off, run the reader by hand right before this step.
   - **Read back:** the next dry run shows them as `OLDER_ROW`.
   - **Undo:** put the codes to free in a text file, one a line: `older-rows --release <file> --write`. A code frees the older row also when it is spelled with other zeros in front.
9. **Dry run by the task (OK).** Register the task. Without `-Register` it only shows what it would do:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autocount_item_poster_task.ps1 -UserId "EXAMPLE-PC\example-user" -SettingsPath "C:\example\item_poster.live.json" -PythonExe "C:\example\python.exe"
   ```

   - **Read back:** the results file is new every 15 minutes, with `result` `ok`. Read every `WOULD_CREATE` and `HELD` row next to the sheet.
   - **With `new_item_class` `send`,** look at each `near_class` line: is it a typing mistake, or a good number? **Expected:** few of the new styles have one. Many good ones of one brand: AutoCount has too few items of it yet (see [a new style number](#a-new-style-number)).
   - **Undo:** `Disable-ScheduledTask -TaskPath \XB\ -TaskName XB-ItemPoster`.
10. **Live user (OK).** Its own user on the live book, not in `ADMINS`, in a group or in none, with **only** the right to add stock items (`STK_ITEM_NEW`), also with `send`. And its credential.
    - **Read back:** `check-rights` says `"ok": true`; else `reasons` says why.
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
- **`CHECK`, `setting_different`:** the item is right but for that setting. Correct it in AutoCount by hand, then `resolve` as above. When it happens at every item, set `dry_run` to `true` and report it: AutoCount works in another way than on the test book.
- **`CHECK`, `class_saved_but_not_found`:** AutoCount said that the new style number is saved, and its list does not have it. Compare `ac2.server` with `sql.server`, as in point 2 below: most likely the style number is in the other AutoCount. **An item can be there as well.** The line then also says `saved_but_not_found`: look for both, and do for the item what the point `saved_but_not_found` below says. Only when the cause is gone: `resolve`.
- **`new_class_right`:** AutoCount asks for a right that it did not ask for on the test book. Give the user the right named, and put it into `expected_rights`. Or set `new_item_class` to `hold`.
- **`ac2_rights_differ`:** `python $p check-rights --user <user> --settings $s` names every reason.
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

- **Another AutoCount server together with a lost answer:** when `ac2.server` and `sql.server` point to two AutoCounts and the answer to a save is lost too, the row says `refused_by_autocount` or `could_not_save` instead of `saved_but_not_found`, so compare the two server names in the settings before you believe either. A new style number can be in the other one then, too.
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
