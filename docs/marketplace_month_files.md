# Shopee and Lazada: the five files of each month

Each month one person saves five files from the seller sites. They show what Shopee and Lazada paid us, and the accountant needs them to match the payouts with the bank statement. The first month is December 2026.

- **When:** from the 3rd to the 7th of the next month. Not earlier: Lazada pays for the last day of the month one day later
- **How long:** about 25 minutes the first time
- **Login:** your own Seller Centre login. No program signs in for you

[Part 1](#part-1-save-the-files) is for the person who saves the files, [part 2](#part-2-the-list-of-payouts) for the accountant, [part 3](#part-3-the-check) for whoever starts the check, [part 4](#part-4-the-file-desk) for the program that names and files the files.

## Part 1: save the files

### Three rules

1. **Do not open and save a file in Excel.** Excel rounds the long order numbers. To look inside, open a copy.
2. **Keep the names of the table.** The check finds the files by their names. Or press **Import files** on the Hub's page [Monthly files](autocount2-automation/sales_margin_runbook.md#monthly-files-on-the-hub) and pick the files under any name. Then the rest is done for you, and the page has a short guide to the five files beside the button.
3. **Never put a bank statement in this folder.**

### December 2026

| # | Where | Dates to choose | Name of the file | Folder |
| --- | --- | --- | --- | --- |
| 1 | Shopee: **Finance > My Income**, part **Income Statements**, **More** | Month: December 2026, then **Download** | `monthly_report_20261201.pdf` | `Shopee` |
| 2 | Shopee: **Finance > My Income > Released** | 25 November to 31 December 2026, then **Export** | `Income.released.sg.20261125_20261231.xlsx` | `Shopee` |
| 3 | Shopee: **Finance > My Balance > Transactions** | 25 November to 31 December 2026, then **Export** | `my_balance_transaction_report.shopee.20261125_20261231.xlsx` | `Shopee` |
| 4 | Lazada: **Finance > My Income > Income Overview > Released** | 1 to 31 December 2026, then **Download > Order details** | `Lazada_IncomeReport_Dec2026.csv` | `Lazada` |
| 5 | Lazada: **Finance > My Balance** | **25 November 2026 to 2 January 2027**, then **Export > Transactions details** | `Lazada_MyBalance_Dec2026.xlsx` | `Lazada` |

Both folders are in `Automation Source Data/Marketplace`.

- **Shopee** is at [seller.shopee.sg](https://seller.shopee.sg). It names the files itself. It may ask for your password again.
- **Lazada** is at [sellercenter.lazada.sg](https://sellercenter.lazada.sg). Give the files the names above, and keep the ending Lazada gives, `.csv` or `.xlsx`.
- **Why 25 November for Shopee:** the files we have end on that day, and their last day is not whole.
- **Why file 5 is longer than the month:** Lazada pays each day's sales into the balance on the next day, so the money of 31 December arrives on 1 January. And the check needs a line from before the month, or from its first day, to know that nothing is cut off.

### Every month after that

- **Files 1 to 4:** from the first to the last day of the month.
- **File 5:** from the 25th of the month before to the 2nd of the next month. The name still has the month itself, as in `Lazada_MyBalance_Jan2027.xlsx`.

### The five screens

The two Lazada screens are from a guide of another country, so the words can be a little different. **On 4 January, take one screenshot of each screen** before you press the last button. Cover names of buyers and bank account numbers. When a button is not there, take a screenshot too and tell us.

1. **Shopee, Income Statements**

   > SCREENSHOT 1 GOES HERE (January 2027): the list of months, with Download

2. **Shopee, Released**

   > SCREENSHOT 2 GOES HERE (January 2027): the two dates and Export

3. **Shopee, My Balance**

   > SCREENSHOT 3 GOES HERE (January 2027): the two dates and Export

4. **Lazada, Income Overview**

   > SCREENSHOT 4 GOES HERE (January 2027): the dates, Download and Order details

5. **Lazada, My Balance**

   > SCREENSHOT 5 GOES HERE (January 2027): the dates, Export and Transactions details

### When a file has to be saved again

Save it with the same name. When the old one is still there and the new one ends in ` (1)`, leave both: the newest counts, and the check names the one it did not use.

## Part 2: the list of payouts

The check makes `<month>_XB_Marketplace_Payouts_v1.csv`, for example `2026-12_XB_Marketplace_Payouts_v1.csv`. It has one line for each time Shopee or Lazada sent money to the bank.

| Column | Who fills it |
| --- | --- |
| Date, Platform, Reference, Amount per platform | The check |
| Amount per bank, Difference, Matched (Y/N) | The accountant |

- **A list is never written over.** When a withdrawal is new, changed or gone, there is a new list with `_v2`, and the screen names every one of them. Go on in the newest list and copy what you typed for the lines that are the same.
- **There is a new list too when a platform becomes `NOT COMPLETE` or `NOT IN THIS LIST`, or stops being so.** So an older list is never taken for a complete one. When the withdrawals of a platform could be read last time and not now, they stay in the list before, and the screen names it.
- **A platform that could not be read last time is compared with the newest reading that had it,** however many readings lie between. So a withdrawal that is gone meanwhile is named too. The screen says `Not read last time, so compared with the newest reading that had it`. Without any such reading every withdrawal is new, and the days are not compared. A list that was refused, for example because a line is missing, counts as not read.
- **When only `NOT PROVEN YET` or a reason changes,** for example because Shopee's PDF came a day later, the list stays as it is, and the screen says what is not sure now.
- **A minus amount** is a Shopee withdrawal that came back into the balance. How Lazada shows one is not known yet, so the check stops at it.
- **A line without an amount** says what is not sure:

| Reference starts with | What it means |
| --- | --- |
| `NOT IN THIS LIST` | The withdrawals of this platform are not here, and why, for example because a file is missing |
| `NOT COMPLETE` | The platform has a new kind of line, which may be a withdrawal too |
| `NOT PROVEN YET` | The withdrawals are here, but the month's total is not checked or does not add up |

## Part 3: the check

`scripts/marketplace_month_files.py` is started by hand, on the server PC. It has no schedule, sends no email and never changes one of the five files.

Only look, and write nothing:

```powershell
python scripts\marketplace_month_files.py --month 2026-12 --folder "<path>\Automation Source Data\Marketplace"
```

Look, and make the list. `--records` is a private folder in the backup. It keeps days, sums and withdrawals, so that the next reading can say what changed. It has no order numbers:

```powershell
python scripts\marketplace_month_files.py --month 2026-12 --folder "<path>\Automation Source Data\Marketplace" --list-to "<path>\Automation Source Data\Marketplace" --records C:\private\marketplace_months
```

| Check | OK means |
| --- | --- |
| Monthly statement and balance list | The total in Shopee's PDF is the order income of the balance list, to the cent |
| Income file and balance list, day by day | Both have the same order income on every day of the month |
| Every order | For each Shopee order, price, vouchers and fees add up to what was paid out |
| The balance | Start + order income + other lines - top-ups - withdrawals = end, with no line missing |
| Daily statements and My Balance | Each of Lazada's daily statements arrived in the balance in full, and nothing arrived without a statement |

| Word | What to do |
| --- | --- |
| `OK` | Nothing |
| `NOT CHECKED` | The words behind it say why: a file is missing or has something nobody has seen, or days are not covered. It is never counted as OK |
| `DOES NOT ADD UP` | Do not close the month. Save the files of that platform again. When it stays, look at the day it names |

Exit codes: 0 everything OK, 1 something does not add up, 2 not everything was checked, or stopped.

- **New fees, other rates and changed files** are found by [the checks on the files](marketplace_checks.md), which read the same folder.
- **Read a month again whenever files were saved again.** The same command says what changed for each day, and makes a new list only when a withdrawal is new, changed or gone, or when [a platform is less or more sure than before](#part-2-the-list-of-payouts).
- **The last day of the Shopee files** counts only when the PDF has the same total. The PDF is made after the month has ended. It proves the order income only: a withdrawal late on the last evening is missing when the balance list was saved before the month was over. So save from the 3rd.
- **`My Balance starts on` or `ends on`** (file 5): save it again with the dates of part 1.
- **The PDF** is read with `pdftotext`, which comes with Git for Windows. Without it the total is `NOT CHECKED`.
- **`nobody has seen these headings yet`** (file 5): nobody had saved a My Balance list from Lazada when this was built, so its headings are assumed. Any other heading stops the check, because it could say that a line does not count, such as a failed withdrawal. In `scripts/marketplace_statements.py`, put the real headings into `LAZADA_BALANCE_COLUMNS`, the real words for a payment and a withdrawal into `LAZADA_BALANCE_KINDS`, and a heading that changes nothing into `LAZADA_BALANCE_NOT_NEEDED`, after someone has looked at what it holds.
- **`a withdrawal without a minus`** (file 5): look in Lazada whether this is money to the bank or money that came back, before the reader is changed.

## Part 4: the file desk

`scripts/marketplace_file_desk.py` takes the files that people send with the Hub's import button, or put by hand into `Automation Source Data/Marketplace/Upload here`, under any name. It tells each file by its content, gives it the name of part 1 and moves it to `Shopee` or `Lazada`. Then it writes the list that the Hub's page [Monthly files](autocount2-automation/sales_margin_runbook.md#monthly-files-on-the-hub) shows.

**Live since 31 Dec 2026.** For now a loop on the server PC starts it every 15 minutes. After the [live steps](#live-steps) the [month job](#the-month-job) runs it on a schedule, and one email a day asks for the files that are missing.

Only look, and change nothing:

```powershell
python scripts\marketplace_file_desk.py look --settings C:\private\marketplace_file_desk.json
```

File what fits, and write the list:

```powershell
python scripts\marketplace_file_desk.py run --settings C:\private\marketplace_file_desk.json
```

- **Before the first run:** make the folder `Upload here` and a private work folder that is in the backup. Copy `config/marketplace_file_desk.example.json` to a private folder and fill in every `REPLACE` value.
- **What it never does:** delete a file, write over one, change one, or sign in anywhere. A file is moved once or not touched.
- **When it is not certain, the file stays** in `Upload here`, and the list says why.
- **Only files as the platform made them.** A joined, tidied or saved-again copy is refused, because the checks would believe it. Shopee's files and Lazada's workbooks name the program that made them. Lazada's CSV does not, so one thing cannot be told at the door: a CSV in which somebody changed an amount, or took whole lines out, without another trace. The check with My Balance finds that.
- **When a fuller file comes later,** it goes beside the old one with ` (1)` in its name. The newest counts, as in part 1.
- **"You already have this one"** is said only when all that is in the file counts: it is in the newest file of its days, that one can be read, and it has its proper name. A right file that a damaged or shorter one hides is filed again beside them.
- **When a file that is in cannot be opened,** or changes or goes away during a look, nothing of its kind is filed or judged. Its months say "In, not checked", and the next look tries again.
- **Working copies** are in `xb-file-desk-...` in the temp folder of the PC, only during a look, and not in the backup. What a run left that was ended by force, the next run clears. What a look left, the next look or run clears after an hour.
- **When the PC stops in the middle,** run it again. It remembers nothing and tells everything from the folders.

| Exit code | Meaning |
| --- | --- |
| 0 | Done. Nothing waits for a person |
| 1 | A person has to look at a file: read the list |
| 2 | Stopped, or something is wrong on the PC. The screen says what. After a stop the list is the one from before |

### The month job

`scripts/marketplace_month_job.py` is one look of the file desk and then the reminder email. The Windows task `\XB\XB-MonthlyFiles` starts it.

- **How often:** every 5 minutes from 07:00 to 22:55, and every 15 minutes at night. By day a person who has just sent a file waits for the answer: the page says "Sent, being checked" until the next look. A look takes well under a minute. The page says at any time that a new file is checked within about 15 minutes, and it calls the list old after 2 hours. So whoever makes the night slower changes those words too.
- **Never two at once:** a run takes the lock `run.lock` in the work folder. The file desk by hand takes the same lock. The second one says "another run is still going" and does nothing.
- **What it uses:** the settings file and the work folder of the file desk, as they are.
- **No window:** what the last run said is in `last_run.txt` in the work folder.

```powershell
python scripts\marketplace_month_job.py check-settings --settings C:\private\marketplace_file_desk.json
python scripts\marketplace_month_job.py run --settings C:\private\marketplace_file_desk.json
python scripts\marketplace_month_job.py send-test --settings C:\private\marketplace_file_desk.json
```

The exit codes are the ones above. `send-test` sends one made-up reminder, with `Test, Nothing to Do` in its subject.

**The reminder**

- **When:** once a day, also on a weekend, from the 3rd of the next month while a file is missing or has to be downloaded again. It goes at the first look after 09:00. While a file is still arriving, or one that is in is open in another program, it waits until 12:00 at most.
- **What it says:** each file that is missing or not good, the days to choose, where to click, and the address of the Hub. Below that, each file that was sent and not used, or is in and cannot be read, with the reason. No amount, order number or person.
- **What it does not ask for:** a file that is left out on purpose (`left_out`, whether it is there or not) or waits for another one, a [My Balance of Lazada](#when-lazadas-my-balance-is-known-4-january-2027) that is there while the job does not know its form, and the month that is still running. A wrong file in the upload folder sends no email when nothing is missing; the page shows it.
- **Told once:** when every file is in and one has a new kind of line or is still open in another program at 12:00, or a month does not add up, a daily email would not help. Then one email "to check" goes, and the page goes on showing it. When a file is missing at the same time, it stands in that email instead.
- **An email that n8n did not take** is tried again at every look of the day. The day is in the email's key, so n8n does not send a second one within the hour.
- **Who gets it** is set in `XB Ops Alert Email` in n8n, never here.
- **Off:** without the block `reminder` in the settings no email goes, and the file desk works as before.

**In the daily health check**

After every run the job writes `last_run_status.json` in the work folder: codes, a day and a count, no file name. The row "Monthly files" of the [daily health check](daily_health_check.md#monthly-files) reads it. `reminder_state.json` beside it holds the day of the last reminder and what was told once: do not change it.

| Code | What to do |
| --- | --- |
| `run_failed` (`stopped`) | A folder or the list for the Hub is not there, for example because Google Drive does not run. `last_run.txt` says which |
| `run_failed` (`pc_problem`) | A file or folder could not be opened, or the list not written. The next look tries again. When it stays, read `last_run.txt` |
| `run_failed` (`internal_error`) | Look at the job with `last_run.txt` |
| `alert_send_failed` | n8n did not take the reminder. Look at the workflow `Marketplace Net Sales - Alert Email`, and that its address and secret are the ones in the settings |
| `last_run_old`, `last_run_too_old`, `status_missing` | Look at the task: switched on, last result, and that its user is signed in. Then run `check-settings`: with a wrong setting a run stops before it writes anything |

### Live steps

In this order. Until step 4 the loop goes on with the file desk of the old clone.

| # | Step | Owner's OK | Undo |
| --- | --- | --- | --- |
| 1 | **The Hub's page first:** publish it with this version of `hub_inputs.js` and `hub_import.js`. It reads the new `parts` on a row of a wrong file; the page from before would not show the reason there | No: an update of the page | Publish the version before |
| 2 | **Pinned clone** of the merge commit, `C:\XB\golive\automation-month-job-<sha7>`. With the settings file as it is: `marketplace_month_job.py check-settings` (it says that the reminder is off), then `marketplace_file_desk.py look` | No: it only reads | Remove the clone |
| 3 | **Dry run** of `install_marketplace_month_task.ps1` from the clone, with `-DryRun`, `-PythonExe`, `-UserId` (the user who is signed in to Google Drive) and `-ConfigPath` (the settings file). It must say `Pinned clone: yes` | No | Nothing to undo |
| 4 | **Have the OK for step 5 first, and do steps 4 and 5 in one sitting:** in between nobody looks at new files. **Stop the runs by hand:** end the loop that starts the old file desk every 15 minutes. Then one `marketplace_month_job.py run` from the new clone. The file `run.lock` is always there, so it says nothing by itself: while an old run still goes on, this one says "another run is still going" and does nothing. Then wait a minute and start it again. `last_run_status.json` says `done`, and the page shows the time of this look. Settings file, work folder, log and list stay where they are | No: the same work as by hand, but the OK for step 5 must be there | Start the loop again from the old clone |
| 5 | **The task:** the installer without `-DryRun`. It registers the task switched off. Add `XB-MonthlyFiles` to `known_tasks` of the daily health check the same day. Then `Enable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-MonthlyFiles'`. After 10 minutes `last_run_status.json` is new, no window opened, and the last result is 0 or 1 | **Yes** | `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-MonthlyFiles'`, then the loop again. To remove it: `Unregister-ScheduledTask` |
| 6 | **The email in n8n:** step B1 of [marketplace returns](marketplace_returns.md#switching-the-job-on-live-steps), with the export of this version or later. When B1 was done with an older one: backup, drift check, update the workflow, read `Validate Alert Event` back | **Yes**; the owner types the secret | As B1 |
| 7 | **The reminder:** back up the settings file. Add the block `reminder` of `config/marketplace_file_desk.example.json`, with the webhook address, header name and Credential Manager entry of step 6. `check-settings` says that the reminder is on. Then `send-test`: one test email arrives. From the next look the real one goes when a file is missing. `left_out` needs no entry for Lazada's My Balance: once that file is there, nobody is asked for it again | **Yes**: it emails people | Put the backup back. The file desk from before this version refuses the block, so do this too before going back to an old clone |
| 8 | **The health row:** steps HF1 and HF2 of the [daily health check](daily_health_check.md#monthly-files). HF1 goes in one sitting with the weekly member check's HV1 when that is still open | **Yes** | As HF1 and HF2 |

### Undo

`file_desk_log.csv` in the work folder has a row for each move: the time, the name before, the new place and the sha256. The row is written before the move, so a move that failed has one too. To undo, move the file back by hand and give it its old name.

### Why a file stays

`code` is what the page shows, `reason` says it exactly. Both are in the list.

| `code` | `reason` | What the person reads |
| --- | --- | --- |
| `arriving` | `arriving` | Arrived, being checked. |
| `arriving` | `in_use` | Another program has it open. The next look tries again. |
| `arriving` | `not_sure` | A file that is in could not be opened, or changed just now. The next look tries again. |
| `arriving` | `parts_arriving` | Arriving: {have} of {of} parts are here. |
| `arriving` | `not_finished` | The download was not finished. Download the file again and delete this one. |
| `have_it` | `is_in` | You already have this one. You can delete it. |
| `less` | `has_less` | The one that is in has more. You can delete this one. |
| `less` | `has_other` | The one that is in has lines that this one lacks. Choose all days of the month and download it again. When that does not help, leave it here and tell the owner. |
| `less` | `other_total` | Another statement of this month is in, with another total. Leave both and tell the owner. |
| `less` | `is_older` | It is older than the one that is in, so it would not count. Export it again: a copy of the old export does not help. When that does not help, leave it here and tell the owner. |
| `wrong_days` | `not_a_whole_month` | This is the statement of {days}, not of a whole month. |
| `wrong_days` | `two_months` | It has the days {days}. Download each month by itself. |
| `wrong_days` | `not_over` | It was saved before {month} was over. Export it again from the 3rd of the next month. A copy of the old export does not help. |
| `wrong_days` | `no_date` | It does not say when it was saved, so nobody can tell whether {month} was over by then. Export it again. A copy of the old export does not help. |
| `wrong_days` | `before_the_list` | It has only days from before {month}, the first month of the list. You can delete it. |
| `changed` | `google_file` | Google changed this file. Import it on the Hub's page instead, just as it was downloaded. |
| `changed` | `zipped` | This is a zip file. Import the file that is in it. |
| `changed` | `empty` | The file is empty. Download it again. |
| `changed` | `cut_off` | The file is not whole. Download it again. |
| `changed` | `saved_again` | This file was opened and saved again, so it is not as downloaded. Import the file just as it came. |
| `changed` | `joined` | This is a joined or edited copy, not a file as downloaded. Import the file just as it came. |
| `changed` | `not_adding_up` | Its own amounts do not add up, so something is missing in it. Download it again. |
| `changed` | `not_readable` | It cannot be read in full. Download it again. When that does not help, leave it here and tell the owner. |
| `changed` | `new_form` | The platform changed this kind of file. Leave it here and tell the owner. |
| `cannot_tell` | `hidden` | It is in already, but another file of this month is damaged, so nothing of it counts. Leave it here and tell the owner. |
| `changed` | `contradicts` | It says something else about an order than a file that is in. Leave it here and tell the owner. |
| `other_shop` | `another_shop` | This file is from another shop. |
| `unknown` | `not_on_the_list` | Not a file from this list. Move it to where it belongs, or delete it. |
| `unknown` | `folder` | This is a folder. Put the files themselves here. |
| `unknown` | `too_large` | It is too large for a file from this list, so it was not opened. |
| `unknown` | `not_known_yet` | This may be {label}. The job does not know that kind of file yet. Leave it here and tell the owner. |
| `changed` | `long_name` | This PC cannot open it, because its name is too long. Give it a shorter name, or import it on the Hub's page. |
| `unknown` | `part_name` | This is a part of an import with a wrong name. Delete it and import the file again. |
| `unknown` | `no_name_left` | There are too many copies of this file already. Leave it here and tell the owner. |
| `cannot_tell` | `pc_problem` | This file could not be checked. It stays where it is and is looked into. |
| `cannot_tell` | `no_right` | This PC has no right to open or move this file. It stays where it is and is looked into. |
| `unknown` | `parts_missing` | Only {have} of {of} parts have arrived. Import the same file again. |
| `changed` | `checksum_wrong` | The parts do not make the file that was sent. Import the file again. |
| `have_it` | `parts_left_over` | The file is in. Its parts are put away at the next look. |

Words in braces are filled in: days, a month, a count or the name of a kind of file. They never hold a word of the file.

### A file in parts

A call from the Hub's page to Google Drive holds 1 MiB, so the page sends every file in parts of at most 720 KB, a small one as part 1 of 1. Each part is a file in `Upload here` with this name:

`<name>.<sha256 of the whole file>.<when it was saved>.<n>-of-<number of parts>.xbpart`, for example `Order details.csv.<64 letters and digits>.20270104-090000.2-of-4.xbpart`

- `<name>` is the first 40 characters of the file's own name: with more, Windows could not open the path. The sha256 is in small letters, and the first part is 1. At most 99 parts and 25 MB in all.
- **When it was saved** is the time of the file on the person's computer, in Singapore. The desk judges and files the whole file by it, so an old file that is sent late does not count as the newest. A time after the arrival of a part is not believed: then the arrival counts. The same content can come again, saved later, for example when nothing was added to the month since an early download. Then the **latest** time counts, and the parts of that download are the ones that are joined. A file without a time stays, with the reason `no_date`.
- The desk waits until all parts are there, joins them on the PC, and goes on only when the sha256 is right. Then it files the whole file and moves the parts to `Marketplace/Joined parts`. They can be deleted there at any time.
- **The parts of a file that does not count,** for example of a wrong month, need no hand: after 7 days the desk moves them to `Joined parts` too, and the reason leaves the page. The parts of a file that waits for the owner stay.
- When parts are still missing 15 minutes after the newest one came, the list says so. Importing the same file again sends only the missing ones. A new download of it, with another save time, goes in full.

### The list for the Hub

`marketplace_files.json` (`xb.marketplace_files.v1`). The head of `dashboards/hub/hub_inputs.js` is the one home of its form, and the tests give every list to that page's own reader. What the import button needs of it:

| Key | What it says |
| --- | --- |
| `takes` | `endings` and `most_bytes`: which files the page sends at all. Out of the same table as the names, so the page has no second list |
| `name`, `path`, `choose` of a row | The short guide beside the button: which file, where to click, for which days |
| `sha256` of a row | Every file of the row of which all counts. The page says of a file that it is in only when its sha256 is here, and does not send it again |
| `reason` of a file in `loose` | The exact reason of the table above |
| `parts` of a file in `loose` | `have`, `of` and `sha256`: how many parts are here, how many there are, and of which file. Each part has its own line, and the page shows them as one |
| `parts` of a row | On a row with the status `wrong_file`, when the wrong file came by the button: `have`, `of` and `sha256` as above. The page then shows the reason on the row, once |
| `not_readable` | Every file in `Shopee` and `Lazada` that a check needs and cannot read, also one that somebody else put there: `platform`, `name`, `code`, `reason`, `words`. An empty `name` means that the income files of the platform contradict each other |

- **Google Drive's id** of a file in `Upload here` is in the list, so that the page can put a reason beside the right file. It is private: it is not in the log or on the screen.
- **The status `not_checked`:** a file that is in could not be opened in this look, or a check has no result and none of its files says why.
- **It is written in place.** Replacing the file would leave a second one in Google Drive.

### When Lazada's My Balance is known (4 January 2027)

Until then such a file stays with "The job does not know that kind of file yet", or reads "In, cannot be read" when somebody put it into `Lazada` under its name. Either way it counts as in for the reminder: no email asks for it again, and nothing has to be changed in the settings. The row on the page stays as it is. Once the job knows the form, a file that cannot be read is asked for every day, like the others. The names, days and places to click of all five files are in one table, `FILES` in `scripts/marketplace_file_kinds.py`.

1. Look at a copy of the first real file: its headings, its words, and the program it names inside (`docProps/app.xml`).
2. In the last row of `FILES`, put `look=LazadaBalance(made_by="...")` in place of `None`.
3. When the headings or words differ from the assumed ones, change them in `scripts/marketplace_statements.py` (the last points of part 3).
