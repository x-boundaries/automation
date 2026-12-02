# XT intake sheet script

`Code.js` is the Apps Script bound to the Google Sheet "XT discount codes - intake" (the consultant's intake sheet for the XT trip discount codes; see [the runbook](../../docs/xt_trip_discount_codes.md)). In the sheet it is the only file of the project "XT intake - Row no. and Participant no. auto-fill" (Extensions > Apps Script). This folder is its source of truth: change it here, review it, then paste it into the sheet.

## What it does

It is one simple `onEdit(e)` trigger. It runs for any editor who edits the **Travellers** tab in the browser (not for API or app edits, not on a sort). It finds every column by its header text in row 1.

- **Row no.:** when a row has a `Guest name` and no `Row no.`, it writes the next number (highest on the tab + 1). A filled `Row no.` never changes.
- **Participant no. on booking:** when a row has an `Invoice no. (deposit)` and no participant no., it writes the next number for that invoice: the larger of the highest on the tab and the highest ever given (kept in the sheet's document properties as `pmax|<invoice>`), + 1. So a deleted traveller's number is never given again. A filled number never changes, with one exception kept from before: a row **without** a `Discount code` whose invoice is changed gets a new number for its new invoice (the invoice it was stamped for is kept as `inv|<Row no.>`). An edit of the invoice cell decides this from the remembered invoice, the cell's old value, or a clash with another row; an edit of any other cell of the row decides it from the remembered invoice only.
- **One run at a time:** each run takes the document lock (`LockService.getDocumentLock()`, waiting up to 15 seconds) before it reads anything, reads the rows and the stored numbers inside the lock, writes, flushes, and only then releases the lock. Typing several cells of a new row within a second starts several runs; they now queue, so the row is stamped once.
- **Busy sheet:** if a run cannot get the lock within 15 seconds, it writes no number. It never writes over an existing note, and it leaves:
  - the note "Not filled yet: the sheet was busy ..." on each blank `Row no.` or participant no. cell the edit would have filled;
  - the note "Not updated yet: the invoice changed while the sheet was busy ..." on the participant no. of a codeless row whose invoice this edit changed away from its remembered invoice.

  The next edit of any cell in that row fills or re-stamps the number, and the note is removed. If the row is ticked `Ready` before that edit, the XT workflow holds a blank participant no. as `CHECK_ROW` (never guessed), but an old invoice's number only when it duplicates a number on the new invoice. So a noted row is edited again before `Ready` is ticked.
- **A note that is already out of date:** a busy run writes its note without the lock, so the note can land just after another run has filled the cell. The next run anywhere on the tab removes it (every run checks the whole column), so it needs no action.

Why the lock: before it, two overlapping runs could both see the new row as unstamped. One run read the row before the other had written participant no. 1, then read the stored highest number after it had been saved as 1, and wrote 2 over the 1. A skipped number gives the wrong code name, and made codes are final.

The script needs no authorisation: no installable trigger, no extra scopes, no outside calls. The n8n XT workflow does not run it and does not depend on it.

## Apply (owner OK first)

Changing the live sheet's script is a live change and needs the owner's OK for that exact step. The private live-apply prompt holds the sheet's real address; this README uses none.

1. Open the sheet, then Extensions > Apps Script. There must be exactly one script file.
2. **Back up** the current text: copy it whole into a private file and note its sha256 (UTF-8, exactly as in the editor).
3. Replace the file's whole text with `Code.js` from the reviewed commit, and save. Google must not ask for authorisation; if it does, stop and roll back.
4. **Read back:** the editor text's sha256 equals `Code.js`'s sha256 at that commit (the file is stored with LF line endings).
5. **Quick-typing test** on a new scratch row at the bottom of Travellers, with `Ready` left unticked: type a made-up guest name, then within about a second a made-up invoice number. Expect `Row no.` = next number, participant no. = 1, the participant cell's edit history shows only one change, and Executions shows every `onEdit` run as Completed. Then delete the scratch row.

## Roll back

Paste the backed-up text from step 2 back into the script file, save, and check its sha256 equals the backup's. Nothing else needs undoing: the stored numbers in the document properties are the same format, and a "sheet was busy" note left on a cell can be deleted by hand.

## Tests

`tests/stamp_lock.test.cjs` runs the script on a fake sheet, fake document properties and a fake document lock (`tests/fake_apps_script.cjs`). Each `onEdit` run is its own worker thread, so runs really overlap; the test places one run's steps between another's at every possible point.

- `tests/onedit_before_lock.js` is the script as it was live before the lock (1 Dec 2026). On it the test reproduces the double stamp ("Added 1", then "Replaced 1 with 2").
- On `Code.js` every interleaving stamps once; a busy lock leaves the cells blank with a note that the next edit clears; an invoice change on a codeless stamped row during a busy lock is noted and re-stamped at the next edit of that row (not by an edit of another row); a stamped row is never stamped again; an edit that does not touch the invoice still fills a blank number; and one edit at a time gives the same sheet and stored numbers as the old script.

Run: `node --test apps-script/xt_intake_sheet/tests/` (Node 20 or later). CI runs it in `xt-trip-discount-codes-tests`.
