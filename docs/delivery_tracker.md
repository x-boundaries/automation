# Delivery tracker: expected deliveries of open purchase orders

A private page for purchasing. It lists what is still to arrive on open purchase orders, by vendor and by order, and
several people can enter expected delivery dates on it at the same time. Goods received in AutoCount come off by
count, every hour, the earliest expected delivery first. Units only: no price or cost.

Status (24 Dec 2026): **the hourly order file is on; the page is not published yet**, and the Sheet is not made. Every live step below needs its own owner OK ([Live steps](#live-steps)).

```text
AutoCount 2 --> hourly stock export (purchase_orders.enabled) --> purchase_orders_open.json.gz (Drive) --+
                                                                                                         +--> the page
people enter dates on the page --> rows added to the Google Sheet `Expected deliveries` -----------------+
```

No server, n8n workflow or AI model is involved in the page: it reads and saves with the viewer's own Google Drive and
Google Sheets connections in claude.ai. Nothing is ever written to AutoCount.

## Files

| File | Purpose |
| --- | --- |
| `dashboards/delivery_tracker/delivery_tracker.html` | The page. Holds no Sheet id, order or vendor. Fill its `EMBED` lines before publishing (step P1). Its titles and headings look as on the Hub (`dashboards/shared/xb_headings.css`). |
| `dashboards/shared/xb_deliveries.js` | The rules: units open, what a receipt comes off, the check before a save, two changes at once. Pure functions. |
| `dashboards/shared/xb_sheet.js` | Reading a Google Sheet and adding rows to it, through the viewer's own connectors. Shared with the Hub's [Sales targets](autocount2-automation/sales_margin_runbook.md#sales-targets-on-the-hub). |
| `scripts/autocount_purchase_orders.py` | The order file: three fixed SELECTs and the builder. Run by the hourly stock export, see [Hourly purchase order file](autocount2-automation/stock_balance_hourly_runbook.md#hourly-purchase-order-file). |
| `tests/test_xb_deliveries.py`, `tests/test_delivery_tracker_page.py`, `tests/test_autocount_purchase_orders.py` | Offline tests with fake data. The page tests run two real copies of the page saving to one fake Sheet at the same moment. `tests/fixtures/delivery_tracker_random_play.js` plays thousands of made-up sequences of saves, arrivals, order changes and hand edits, and checks that the page always opens and every count adds up. |

## The page

- **By vendor** (opens first): each item still to arrive, with size, colour, units open, units with no date, the orders it
  is on (`order: open (dated / no date)`) and its next date.
- **By order**: each order's expected deliveries, with **Add expected delivery**, **Change**, **Remove** and **Mark as not
  coming**, and its items. Items that need a check are listed with **Mark as checked** ([Checks](#checks)).
- **History**: every saved change, who and when, before and after.
- Filters: text, vendor, brand, no date yet, late. Every view exports to Excel. 300 rows at a time.
- The top shows how old the AutoCount data is. After 70 minutes a warning says so.

### How units are counted

| Rule | Detail |
| --- | --- |
| Still to arrive | Ordered minus received, per order and item, never below 0. Received is AutoCount's own count on the order line (`PODTL.TransferedQty`), which includes purchase invoices made straight from an order. |
| Which order | An order is known by its AutoCount key, never by its number. A renumbered order keeps its dates, and its receipt is not counted twice. |
| Receipt with no order | A goods receipt AutoCount did not link to an order goes to the oldest open order of the same item and vendor dated on or before the receipt. The order and its item say how many units were counted this way, also in the Excel file, so a wrong match can be seen. What no order can take is listed once under "Received with no order" and changes nothing. What people enter never moves such a receipt to another order; where the data cannot tell, both orders show a [check](#checks). |
| Which delivery | Units received after a delivery was saved come off the earliest expected date of that order (same date: the one saved first), then the next, then the units with no date. Units that came off a delivery stay with it when someone later changes or removes that delivery or another one, also when one of its items arrived in full. |
| Invoices | Units from a purchase invoice are named on the item and in the Excel file. |
| Late | From the day after the expected date, Singapore time, with no grace, while units are still to come. |
| Not coming | Recorded on this page only, with a reason. AutoCount has no usable "closed short" mark. The units leave "No date yet" and are shown apart. |
| Order cancelled or removed | Its dates count nowhere. They stay listed until someone removes them; History keeps them. |
| Units that come although they were marked as not coming | They come off "Not coming", with no warning, however many entries there are. |
| Order quantity cut, or a receipt reversed | Nothing is deleted or given back. The item shows a [check](#checks). |

### Checks

Where the data cannot tell, the page does not guess in silence: the item shows a check, until someone settles it. A save
for another item never clears it, and neither does a change of only a date or a note. First correct the entries that are wrong, then
select **Mark as checked** beside the item (By order). It stops the question and nothing else: it changes no count, now or
when more units arrive. It settles only the check it stands beside, and is kept in History with the person's name. If the
item's counts changed while the question was open, nothing is saved and the page shows the new counts.

| Check on the item | Why | What clears it |
| --- | --- | --- |
| Receipt reversed in AutoCount | AutoCount's received count went down. The page puts no units back by itself: the entry they came off still shows them as arrived. | The receipt keyed again: it counts where it did before. If it stays reversed, put the units on the delivery they will come with: they are then to come again. If neither fits, **Mark as checked**. It asks again only when more is reversed. |
| Goods arrived, but it is not clear for which entry | The item or its whole order was missing from AutoCount's file when an entry holding it was changed or removed, and it is back with more received. Or two people saved in the same moment while the hourly file was replaced, and the later save did not know of the units that had just arrived. | **Mark as checked**, also when the item is received in full and no entry holds it. |
| Goods with no order link used up units marked as not coming here, but may be for another order | The receipt stays on the oldest open order, which has more units marked as not coming than are still open, while another order of the same vendor still waits for units of the item that are not marked as not coming. That order shows "may be for this one". | If it belongs here: **Mark as checked**, or correct the "not coming" entry. If it belongs to the other order: have the receipt corrected in AutoCount so that it comes from that order; the next hour counts it there. If that is not possible, mark those units as not coming on the other order with a note that says so, then **Mark as checked** if the check still shows. The check on the other order goes with this one. |
| Entries cover more than is still open | The entries never fitted together: two people saved in the same moment, or the order was cut. | Change or remove an entry. There is no button. |

### Two people at once

Nothing is ever overwritten: each save adds rows. Before a save the page reads the orders and the Sheet again.

- Someone else saved a newer version of the same delivery: the save is refused, their version is shown, and the person can
  load it and go on.
- The units no longer fit in what is open: the save is refused, item by item.
- Goods arrived after the screen was opened: a save that rests on the old count is refused, and both counts are shown.
  This covers **Change**, **Keep this**, **Remove** and units typed for a new delivery. The form then holds the new count.
  A save sent again after another refusal is still checked against the count the person last saw.
- Both changed one delivery in the same moment: both versions stay. The page says "Two changes at once", the later one
  counts, and either person picks the right one.
- Both saved separate entries for the same units in the same moment (two dates, a date and "not coming", or "not coming"
  twice): both stay. The item and the order show "Entries cover more than is still open: check", and the later save says so.
  While a date and "not coming" clash, the date counts.
- After every save the page reads the Sheet back and says whether the save is really there.

## The Sheet `Expected deliveries`

One private spreadsheet owned by digital@, titled exactly `Expected deliveries`, with two tabs. **Format both tabs as plain
text** (Format > Number > Plain text on the whole tab) before the first save, or Google Sheets turns codes like `0012`
into numbers. The page notices that after a save and says so. Row 1, tab separated, in this order:

`Deliveries`, one row per saved change:

```text
delivery_id	version	based_on	po_key	po_no	vendor	expected_date	note	state	units	item_rows	saved_by	saved_at	data_as_of	change_id
```

`Delivery items`, the units per item of that change:

```text
change_id	delivery_id	item	units	received_at_save
```

- `po_key` is AutoCount's order key; `po_no` is only for people reading the Sheet. `state` is `active`, `not_coming` or `removed`.
  A row with state `checked` is a **Mark as checked**: no units, one item row, and in `note` the check it settles
  (`reversed`, `unsure` or `no_link`).
- `based_on` holds the change ids this one replaces. `units` are the units still to come when it was saved, and
  `received_at_save` is what AutoCount had received by then.
- `saved_by` is an id, not a name. The page looks the name up each time.
- The item rows are written first and the `Deliveries` row last. Item rows without it (a save that broke off) do not count.
- **Never leave an empty row between rows.** Google Sheets adds new rows after the first block of rows, so they would land
  on other people's rows. The page refuses to save while a tab has such a row, and names it.
- **Do not edit rows by hand.** A row that no longer adds up is left out and named on the page. To repair it, restore it from
  the Sheet's version history.

## When something is wrong

| What the page says | What to do |
| --- | --- |
| AutoCount data is old | The hourly export did not publish the order file. Read `last_run_status.json` in `AC2 Stock Balance (daily)`: `po_status` and `po_failure_class` ([failure classes](autocount2-automation/stock_balance_hourly_runbook.md#failure-classes-what-the-owner-sees-in-drive)). |
| No Sheet called "Expected deliveries", or several | Share the Sheet with the person as an editor, or rename the extra copies. The page never guesses. |
| The folder or the file is not in your Google Drive | Share the folder `AC2 Stock Balance (daily)` with the person as a viewer. The file is `purchase_orders_open.json.gz`. |
| You can look, but not save | The person is not an editor of the Sheet, or is not signed in to claude.ai. |
| Sheet rows were changed by hand | Restore the named rows from the version history. |
| Saving is off: the Sheet has an empty row | Delete the whole empty row it names (right-click the row number > Delete row), then select **Reload**. |
| This delivery is no longer in the Sheet | Someone deleted or changed its row by hand. Restore it from the version history, then select **Reload**. |
| Orders are left out: the page could not work out their counts | A fault of the page, for the named orders only. The other orders are right and can be used. Nothing can be saved for a named order until it is fixed; its rows stay in the Sheet. Send the order numbers to whoever maintains the page. |
| The page could not work out the counts | A fault of the page, not of a connection. Reloading and reconnecting do not help. The browser console names the line. If it began after a new version was published, publish the version before it. |
| An item needs a check | See [Checks](#checks). |
| The Sheet changed what was saved | Set both tabs to plain text, remove that delivery and enter it again. |

## Live steps

V1, V2 and V3 are done, so the switch-on goes on at S1. Do the rest in this order, each with its own owner OK. An agent does the
work of S1 and P1. Only these parts need a person's own hands:

| Step | Who | What only they can do |
| --- | --- | --- |
| S1, P1, P2 | Owner | Say OK to each step. |
| P1 | Owner | If claude.ai asks at the first open, allow the page to use the Google Drive and Google Sheets connections of digital@. |
| P2 | Owner | Name the people, and share the published page with them in claude.ai (its **Share** menu). |
| P2 | Each person | Sign in to claude.ai, connect their own Google Drive and Google Sheets there, and allow the page to use them at the first open. |
| After P2 | Owner and one colleague | The [owner test](#owner-test-after-p2). |

- [x] **V1 Check the live book, read only.** Done 23 Dec 2026: AutoCount's received count equals the linked units on every order line.
- [x] **V2 Pull the code on the AC2 server, still off.** Done 24 Dec 2026, 01:00: the stock export runs from a commit that has the order file, the run was good, the `settings_sha256` is unchanged and there is no `po_status`. Later changes to the page or its rules need no new pull; only a change to `scripts/autocount_purchase_orders.py` or the export does.
- [x] **V3 Switch the order file on.** Done 24 Dec 2026, 12:00. It needs no new code on the server, and no page reads the file until P1. No other settings change may be under way. Run step 13 of `sql/autocount2/stock_balance_hourly_live_check.readonly.template.sql`: no NULL in 13a, only `F`, `T` or NULL in 13b, `DifferentLines` 0 in 13c. Back up the settings file, add the block `"purchase_orders": {"enabled": true, "recent_days": 30}` (not between :55 and :05), check that `--dry-run-config` says valid, then one supervised run. Pass: `po_status: published`, every other status as before, `po_seconds` under 2, and `open_orders` and `open_units` in `purchase_orders_manifest.json` equal to step 13d run straight after. Undo: set `enabled` to `false`. The last order file stays in Drive but goes stale; delete it only with the owner's OK.
- [ ] **S1 Make the Sheet.** As digital@, create `Expected deliveries` with the two tabs and headers above, both tabs as plain text, shared with nobody. Make a test copy titled `Expected deliveries TEST`. Undo: move both to the bin, with the owner's OK.
- [ ] **P1 Publish the page privately.** Fill the embeds: `python scripts/dashboard_embed.py dashboards/delivery_tracker/delivery_tracker.html --out <folder outside the repository>/index.html`. Publish that file as a private claude.ai artifact and declare its capabilities: connectors Google Drive (`search_files`, `download_file_content`) and Google Sheets (`get_values`, `append_values`), `user` with the `profile` scope, and `downloads`. Choose the test copy with **Use a different Sheet**, enter one fake delivery with a code that starts with 0, change it, remove it. Pass: each save says "Saved." or "Removed.", the rows are in the test copy as written, and the totals equal the manifest. Then test the empty row on the test copy, once per tab: insert an empty row between two rows and try to save; the save is refused, names the row, and no row is added or changed. Delete the empty row, save again, and check that the new rows are at the very end and no other row changed. Then test a part delivery on the test copy: enter a delivery for some units of an item that already has goods received, lower `received_at_save` of its row on the `Delivery items` tab by 1 and select **Reload** (1 unit comes off it), then add a date for some of the other units and mark some as not coming. Both say "Saved." and the page still opens after **Reload**. Then test an item that arrived in full on the test copy: on an order where two items have goods received, enter a first delivery with 1 unit of item A and 2 of item B, and a later one with 1 unit of item A. Lower `received_at_save` by 1 on both item A rows and select **Reload**: the first delivery shows 1 arrived, the later one 1 to come. Change the date of the first delivery to a day after the later one. After **Reload** the first still shows 1 arrived and 2 to come, and the later one still 1 to come and none arrived. Then test a check on the test copy: enter a delivery with 1 unit each of two items that have goods received, raise `received_at_save` of the first item's row by 1 and select **Reload**: the first item says "Receipt reversed in AutoCount: check". Change only the date: the check stays. Select **Mark as checked**: the page says "Marked as checked.", the check is gone after **Reload**, and the `Deliveries` tab has one more row, with state `checked`. Then choose **Find it automatically again**. Undo: unpublish the page.
- [ ] **P2 Share with purchasing.** The owner names the people. Give each: the page (viewer), the Sheet (editor), the folder `AC2 Stock Balance (daily)` (viewer; it also holds the stock files). Undo: remove those shares.

Not built yet: emails about late deliveries, and a daily health check warning for `po_status` (until then a failed order file
shows as a failed task run and as the "old data" warning on the page).

## Owner test after P2

1. Open the page. The totals look right and the time at the top is less than 70 minutes old.
2. By order: pick an order, **Add expected delivery**, a date, **All items with no date yet**, **Save**. "No date yet" drops by those units.
3. Add a second delivery on the same order with more units than are left. It is refused and names the item.
4. A colleague and you open the same delivery and change it. The second to save is told and sees the first one's version.
5. After a goods receipt is keyed in AutoCount, wait for the next hour and select **Reload**. The units came off the earliest date.
6. On that same item, add a second delivery for some of the units with no date, and mark some as not coming. Both say "Saved.", and after **Reload** the page still opens with all three entries.
7. When one item of a delivery arrived in full and others are still to come, change the date of the rest. The arrived units stay on that delivery, and the other deliveries of the order do not change.
8. A date that has passed with units still to come shows "Late".
9. If an item says "check", read it, correct the entry if it is wrong, and select **Mark as checked**. The check goes and no count changes.
10. History shows each change with the right name.
