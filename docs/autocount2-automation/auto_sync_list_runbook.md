# Auto-sync list: items the shops show as sold out by mistake

**Built, switched off.** Nothing here runs until the steps in "Switch on", each with its own OK.

Stock goes from AutoCount to the web shops through the plugin Unicart+ (SiteGiant), and only for items that are on the plugin's auto-sync list. An item that came in through an import, or whose shop side was made before its AutoCount side, stays off that list until somebody ticks it. The shops then show it as sold out while it stands in the shop. Once a day this job reads AutoCount and says which items those are. It also names items that SiteGiant does not have at a place where they stand, and shop options that are linked to the wrong item.

- **Job:** `scripts/autocount_auto_sync_list.py` (read-only SQL, the rules, the list, the email event). It uses the hourly stock export's own login check, settings check, lock, file writer and email POST.
- **Task installer:** `scripts/install_autocount_auto_sync_list_task.ps1` (`-DryRun` first). Task `\XB\XB Auto-sync List`, 06:55 every day.
- **Settings:** `config/autocount_auto_sync_list.example.json` (copy to a private `*.local.json` on the AutoCount server).
- **Email workflow:** `n8n-workflows/auto_sync_list_email.workflow.json` (`Auto-sync List - Daily Email`), through the shared `XB Ops Alert Email` as system `AUTO-SYNC`.
- **Tests:** `tests/test_autocount_auto_sync_list.py`, `tests/test_auto_sync_list_email_workflow.py`, and the health check's own.

## What it tells

| Part | What it is | In the email | What to do |
| --- | --- | --- | --- |
| `in_stock` | Linked to SiteGiant, stock at a place the shops sell from, not on auto-sync | Code, name with colour and size, pieces, and where they are | Tick auto-sync in Unicart+ (stock listing, Inquiry) |
| `no_stock` | The same without stock at those places | A number, and the new ones by name | Tick auto-sync, so it is right when stock comes |
| `switched_off` | Linked to SiteGiant and not on auto-sync, but Auto Sync is off on the item card: on purpose, or by mistake (row 84) | A number. By name once, the first time it has stock for the shops | If it is a mistake: switch Auto Sync on on the item card, and save |
| `no_item` | In SiteGiant, but no AutoCount item has that code (row 82) | A number, and the new ones by name; a kit is marked | Import the item into AutoCount |
| `no_item`, code starts with a space | To AutoCount that is another code (row 99). The email says whether AutoCount has the item without the space | The new ones by name, in their own table | Correct the code in SiteGiant. Never import it |
| `missing_place` | On auto-sync, with stock at a place whose SiteGiant warehouse the product is not set up in: SiteGiant refuses the stock there (row 86) | Code, name, pieces and the place. Once for each place | Add the product to that warehouse in SiteGiant (`add_to_place`), then send its stock once from Unicart+ |
| `wrong_link` | The newest order line of a shop option has the shop's SKU of one AutoCount item, and SiteGiant took another one (row 103) | Shop, both codes and names, and the day of that order | Link the shop option to the item with the shop's SKU in SiteGiant (`check_link`) |
| Order lines | No order line of a shop could be read in the last 3 days, so wrong links cannot be seen | The shop, or all of them | Look whether orders still come into Unicart+ |
| Places | A place that the shops sell from is gone from the plugin's table, or new in it (row 95) | By name, until an email was really sent | If it is a mistake: correct the places in Unicart+ |
| Consignment stock | AutoCount has none at all today, or has some again; or a place no longer includes it, or includes it now (row 106) | In one line each, until an email was really sent | If it is a mistake: correct it in AutoCount, or at the place in Unicart+ |
| Source | Whether the plugin's own list of SiteGiant products can be trusted today (row 85) | Only when it cannot | Refresh the SiteGiant products in Unicart+ |

**The rules:**

- **Linked** means that the code is in the plugin's list of SiteGiant products (`TD_SG_ISku`). **On auto-sync** means a row in `TD_SG_AutoSyncItem` with `IsActive` `T`; this is worked out from the data, the vendor has not confirmed it.
- **What puts an item on that list:** A change of Auto Sync on the item card (off to on, or a new item saved with it on) puts the item on the plugin's list. An import that brings it does not. Nor does saving an item that is on already. The tick in Unicart+ does it too, and that is what the email asks for.
- **Only stock at the places in `TD_SG_OnlineLocation` counts:** those are the ones the plugin sends to the shops (a row there means online; this too is our reading, not confirmed by the vendor). Wholesale, defective and in-transit stock never reaches them. The rule stands in the class `Book`.
- **Supplier goods (consignment) count too** (row 96), at the places where `IncludeConsignmentQty` is `T`, because the plugin sends them there. AutoCount keeps them in `CSGNItemBalQty`: a balance below 0 is what stands with us. Place by place, the shops get own stock plus supplier goods, and a place counts when that is above 0. When all pieces of an item are supplier goods, the email says "consignment stock only". Such an item is told every week like any other with stock.
- **Never type a stock number into SiteGiant.** The list asks nobody to. Stock comes from AutoCount through Unicart+ only.
- **Missing at a place** is worked out from the plugin's product list: each product names the SiteGiant warehouses it is set up in, and each place of the shops names its warehouse. The plugin's own log of refused sends is not used, because an old refusal stays there after it was solved. Only active items that are on auto-sync and not switched off on the card are looked at. The case is solved when the product list has the warehouse; the plugin writes that list when somebody refreshes it, so the email gives its date.
- **After the product was added to the warehouse, its stock must be sent once by hand:** Unicart+, stock listing, Inquiry, tick the item, Confirm. By itself the plugin sends only when the stock changes.
- **A wrong link** is judged by the newest order line of each shop option in the last 30 days, so one that was corrected is gone with the next order. Both codes must be AutoCount items. **A newer code of the same goods is no wrong link:** when brand, style, size, colour and gender in AutoCount say the same thing (the item import's own rule), the option is only counted, as `link_to_same_item`. When AutoCount says too little about one of them, the option is named, and the email says to leave it if both are the same goods. Lines that were cancelled, or whose order was, say nothing about a link. Each wrong link is told once, however many orders come in that way; it stays in the file, and the email's small print counts it. When a newer order showed the right link and it is wrong again later, it is told again.
- Capitals and spaces at the end of a code do not matter. A space in front makes another code, as in AutoCount.
- Only active stock items count (`IsActive` and `StockControl` both `T`).

**On the plugin's list and off on the item card are two separate facts.** "On auto-sync" always means the row in the plugin's list.

| Auto Sync on the item card | Row in the plugin's list | What the job does |
| --- | --- | --- |
| on, or empty | no | Asks for the tick: `in_stock` or `no_stock` |
| on, or empty | yes | Nothing |
| off, on every unit | no | `switched_off`: counted, never asked for, named once when it has stock |
| off, on every unit | yes | `switched_off_still_listed`: a number in the file only. Whether the plugin still sends its stock is not known |

When Auto Sync is switched on again on the card and there is still no row, the item starts anew: it is asked for at once.

**When an item is solved.** Products drop out of the plugin's list for hours and come back. So an open item that is not in it today **stays open**, marked "not in SiteGiant's list today". It is solved only when it is on auto-sync, inactive, or without stock at the places the shops sell from. What was solved only because it had no stock while it was out of the list stays in the memory: it is no news when it comes back, and it is open again when stock arrives.

**When the list cannot know.** The job never says "nothing missing" from a list it cannot trust.

| State | Reasons | When |
| --- | --- | --- |
| `fresh` | none | Complete up to `written_at`. A product that was linked after that is not known yet |
| `old` | `older_than_newest_item`, `older_than_limit` | Last written before the newest item was made, or more than `rule.source_max_age_days` days ago |
| `unknown` | `no_write_time` | SQL Server does not say when the table was last written. It forgets this at every restart, until the plugin writes again |
| `unknown` | `list_empty`, `list_fell` | The list is empty, or has at least `rule.clear_fall` products fewer than on the best of the last 7 days |
| `unknown` | `products_missing` | At least `rule.clear_fall` more items on auto-sync have no product in the list than on the best of the last 7 days (row 94). This sees products that left while as many others came |
| `unknown` | `no_warehouses` | For at least `rule.clear_fall` items in stock nobody can tell which warehouses SiteGiant has them in (`places_unknown`): the product names none, or a place has no warehouse that any product knows |

The plugin keeps no date with its list, so the time comes from SQL Server's own figures. What writes the list, and when, is not known for certain. A smaller fall is no reason to email; when an email goes out anyway, its small print names it. After 7 days a shorter list is the new normal, and so is a higher number of items without a product. **After a gap of a week or more without a run** there is no such day to compare with. The newest count before the gap is then used for a week more, so that a list that shrank in the meantime is never called complete (row 105).

## When it emails

One email to the operations inbox when at least one of these is true. Nothing to do, no email.

- An item with stock is on the list and was not told in the last `rule.repeat_days` days.
- Something new came onto the list, in any part. An item that is switched off on its card counts only when it has stock.
- An item is missing at a place that was not told yet.
- A shop option has a wrong link that was not told yet.
- The order lines of a shop cannot be read, and that was not told in the last `rule.repeat_days` days.
- A place of the shops is gone or new since the last email, or consignment stock counts in another way.
- The list cannot know, for a reason that was not told in the last `rule.repeat_days` days, or because it was written again since the last run and is old again.

An item counts as told only after the email was really sent. A lost email is therefore tried again the next morning. A table names at most 20 items (switched off: 10; missing at a place: 12; wrong links: 5; codes with a space in front: 4; these last three share one table), so that the email stays under the sender's size limit. Items with stock and wrong links that did not fit come the next day.

**The first run** has no "since last time": it names the items with stock, also those that are switched off or missing at a place, and the wrong links, and gives the other parts as numbers only. It names no change of a place or of consignment stock.

## The list file

`auto_sync_list.json` in the Drive folder (`output.delivery_root`), written after every good read. **Later jobs read it** (the item import's email, row 83 of the item task, and the tick by itself, row 84), so its keys are a contract. A change of shape gets a new `schema`.

| Key | What it is |
| --- | --- |
| `schema` | `xb.ac2.auto_sync_list.v1`. Refuse any other value |
| `run_id`, `read_at`, `list_of` | The run, when AutoCount was read (Singapore time), and that day |
| `complete` | `true`: complete up to `source.written_at` (only when the source is `fresh`); a product that was linked after that is not in the file yet. **When `false`, an item that is not on this list may still need auto-sync** |
| `source` | `state`, `reasons`, `written_at` and `newest_item_at` (the server's clock, to the minute, or `null`), `fell` (products fewer than on the best of the last 7 days), `rose` (items on auto-sync without a product, more than on the best of the last 7 days) |
| `counts` | `in_stock`, `no_stock`, `no_item`, `switched_off`, `pieces` (of the items `in_stock`), `linked` (products in the plugin's list), `on_auto_sync`, `without_product` (items on auto-sync that have no product in the plugin's list), `switched_off_still_listed`, `missing_place`, `places_unknown` (items with stock at a place where nobody can tell whether SiteGiant has them), `wrong_link`, `link_to_same_item` |
| `items` | Every open item of the parts `in_stock` and `no_stock`: `code`, `part`, `todo` (`tick_auto_sync`), `name`, `size`, `colour`, `pieces`, `consigned` (how many of them are supplier goods), `places` (each `location`, `name`, `pieces`, `consigned`), `linked` (`false`: not in the plugin's list today), `first_seen` |
| `without_item` | Every open `no_item` entry: `code` (as SiteGiant has it), `part`, `todo` (`import_item`, or `correct_code` when the code starts with a space), `name` (as SiteGiant has it), `kit`, `item_without_space` (the AutoCount code that it has without that space, else `null`), `first_seen` |
| `switched_off` | Every item that is switched off on its card, with the keys of `items` and `todo` `check_item_card`. It is not on auto-sync either, so a reader must not take it for one that is |
| `missing_place` | Every item that SiteGiant does not have at a place where it has stock, with the keys of `items` and `todo` `add_to_place`. `places` and `pieces` are those places only. It is on auto-sync |
| `wrong_link` | Every shop option with a wrong link: `channel`, `code`, `name`, `size` and `colour` (the item of the shop's SKU), `linked` (the same four of the item that SiteGiant took), `last_order_at`, `orders` (how many order lines in 30 days, without cancelled ones), `todo` (`check_link`). No order number, customer or price |
| `orders` | `complete` (`false`: **a wrong link may be missing from the file**), `unread` (the shops of which no order line could be read in the last 3 days; an empty name means all of them), `last_line_at` |

`first_seen` is the day an entry came onto the list. A reader checks `schema`, `list_of` (today?) and `complete` before it says anything about an item that is not in the file, and then only up to `source.written_at`.

**Beside it:** `last_run_status.json`, written after every run, good or failed, with codes, days and counts only; the daily health check reads it. **On the server only:** `auto_sync_state.json` in `output.archive_root`, the memory of what was told and since when. A memory from an older version of the job is taken over as it is.

## When something is wrong

A failed read changes neither the list nor the memory: the last good list stays with its date. The daily health check says so the same morning, and also when a run did not happen.

| Code | What it means | First look |
| --- | --- | --- |
| `config_invalid`, `timezone_unavailable` | The settings or the time zone data | `check-settings` |
| `already_running`, `stale_lock` | Another run holds the lock, or a dead one left it | The task's last runs |
| `identity_refused`, `credential_unavailable` | Another login, user or book than expected, a login with too many rights, or no password | "Login" below |
| `lock_timeout`, `source_error` | AutoCount was busy on every attempt, or a read failed (also: a plugin table or one of its columns is missing) | Run it again; then the plugin's version |
| `uom_guard` | Stock is kept in more than one unit, so pieces cannot be added up | As for the hourly stock export |
| `source_empty` | The items, their item cards, the auto-sync list or the places of the shops came back empty, or no item at all has stock of our own at those places. That cannot be true | Unicart+: was the plugin reinstalled? AutoCount: was a place renamed? |
| `state_unreadable` | The memory file is damaged. The job stops, because starting afresh would call every open item old | Put back the file from the backup, or move it away on purpose: the next run is then a first run |
| `write_failed` | The work folder cannot be written. No email goes out, or it would repeat every day | The folder's rights and space |
| `delivery_failed` | The Drive folder cannot be written | Google Drive on the server |
| `internal_error` | Anything else | Forward to Claude |

The field `email` in the status file: `sent`, `nothing_to_tell`, `disabled` (switched off in the settings), `no_send` (run with `--no-send`), `send_failed`, `secret_unavailable`, `error`, or `run_failed` (the run stopped before the email). A lost secret shows on the first day, not on the first day with news.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `schedule.run_time` | `06:55` | A free minute on the server, 35 minutes before the health check |
| `schedule.logon_type` | `S4U` | `S4U` with `windows_integrated`; `Password` with `sql_login` |
| `source`, `identity`, `read`, `alert` | | As in the [hourly stock export](stock_balance_hourly_runbook.md); `alert` without `repeat_hours` |
| `output.archive_root` | required | Private folder on the server: the memory and the lock |
| `output.delivery_root` | required | Its own folder in "Automation Source Data": the list and the status file |
| `rule.source_max_age_days` | `7` | How old the plugin's list may be |
| `rule.repeat_days` | `7` | After how many days an item that is still open is told again |
| `rule.clear_fall` | `10` | From how many products fewer, or how many more items on auto-sync without a product, or how many items whose warehouses nobody can tell, the plugin's list cannot be trusted that day |

## Commands

```powershell
python scripts\autocount_auto_sync_list.py check-settings --config C:\path\to\autocount_auto_sync_list.local.json
python scripts\autocount_auto_sync_list.py run --no-send --config C:\path\to\autocount_auto_sync_list.local.json
python scripts\autocount_auto_sync_list.py run --config C:\path\to\autocount_auto_sync_list.local.json
```

`check-settings` reads no data; it prints the hash of the settings and of each query. `run --no-send` makes the list and never emails: nothing counts as told. The console shows counts and codes, no item. Exit code `0` good, `1` failed.

## Login

The `source` and `identity` settings follow the same pattern as the other extract jobs ([read-only SQL login](readonly_sql_login_runbook.md)), and so do their checks: never `sa`. When SQL Server gives no write time, for whatever reason, the list says `no_write_time` and goes on.

From the plugin's product column `Value` only the product's name and the ids of its warehouses are read. The same column holds a cost price, which is never read, logged or sent. From the plugin's orders (`TD_SG_SalesOrder`) only the time, the shop, the status (cancelled or not) and two codes of each line are read: the shop's SKU and the linked product. Customer, order number, price and quantity are never read. Beside the plugin's tables the job reads `Item` (code, name, size, colour, brand, class, second description and gender), `ItemUOM` (the field Auto Sync only), `Location`, `ItemBatchBalQty` and `CSGNItemBalQty` (item, place and balance; never the supplier).

## Switch on

Each step needs its own OK. Nothing is written to AutoCount or to a plugin table at any step.

1. **Facts, read-only, on the server.** Done on 31 Dec 2026: the plugin's tables and columns, the places of the shops, the field on the item card, how supplier goods are kept, and the free minute 06:55. On 1 Jan 2027 also the warehouses of the products and the field names of the order lines. Check again only when the plugin was updated since.
2. **Folders and settings.** Make the Drive folder and the work folder, and a pinned clone at the merged commit ([pinned clones](vm_pinned_clones_runbook.md)). Copy the example to a private `*.local.json` outside the clone and fill it; `alert.webhook_enabled` stays `false`. Run `check-settings`.
3. **By-hand run:** `run --no-send`. Compare the counts with Unicart+: pick three items from the list and look at each one's auto-sync tick, and three that are ticked and must not be on it. Then look at these:
   - **`without_product`** in `counts`: how many items on auto-sync have no SiteGiant product. The first run takes this number as normal, so nobody is told when it is too high already. Look up a few of them in SiteGiant before going on. When it is far more than a handful, refresh the SiteGiant products and run again.
   - **`places_unknown`**: should be close to 0. When it is high, the warehouses could not be read and `missing_place` is not complete.
   - **`missing_place`**: open two of them in SiteGiant. The product must not be set up in that place's warehouse.
   - **`wrong_link`**: open each one in SiteGiant. `orders.complete` must be `true`, and `orders.last_line_at` today or yesterday.

   **Then the source:** refresh the SiteGiant products in Unicart+, run again, and see `written_at` move to that minute.
4. **Email workflow.** Update `XB Ops Alert Email` so that it knows system `AUTO-SYNC` and publish it, then import `auto_sync_list_email.workflow.json` inactive, set its two placeholders, bind its own Header Auth credential, and activate it.
5. **Email on.** Put the shared secret in the environment variable named by `alert.secret_env_var`, set `alert.webhook_url` and `alert.webhook_enabled` `true`, run `check-settings`, then one `run` by hand. An email arrives when there is something to tell; a second run on the same day sends none.
6. **Task.** `install_autocount_auto_sync_list_task.ps1 -DryRun`, then without `-DryRun`. Start it once and read `last_run_status.json`.
7. **Health check.** Step HL2 in the [daily health check](../daily_health_check.md#auto-sync-list), the same day.

**Undo:** `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB Auto-sync List'`, set `auto_sync_list` to `off` in the health check's settings, set `alert.webhook_enabled` to `false`, deactivate the n8n workflow. The job changes nothing in AutoCount or Unicart+, so there is nothing else to undo. The folders may stay.

## Known limits

- **The job cannot see whether the stock of an item really arrived** after it was added to a warehouse: a send by hand from the Unicart+ stock listing leaves no line in the plugin's log. So the email always says to send it once.
- **An added warehouse is only seen after the product list was written again.** Until then the item stays in the file; the email does not repeat it.
- **A wrong link is only seen when an order comes in.** An option without an order in 30 days is not checked. A line whose SiteGiant product has no AutoCount item is left to `no_item`.
- **Two items that differ in AutoCount only by the spelling of a colour or style** are named as a wrong link. That is the safe side: a person looks once.
- **Which Unicart+ screen refreshes the list of SiteGiant products is not proven yet,** nor what else writes it. Step 3 shows it. Write its name into the email's words then.
- **Many new items saved by hand at once** can look like missing products: each gets its row at once, but its product only later. From `rule.clear_fall` of them within 7 days the list says `products_missing`. That is the safe side: "cannot know", never "nothing missing".
- **A write that changes nothing still counts as a write** in SQL Server's figure, and it says nothing about what was written. The two counts catch a list that got shorter and one that lost products while others came.
- **A product taken out of SiteGiant for good** stays on the list while its item has stock, is active and is not on auto-sync. Its mark says so.
- **The pieces differ from the hourly stock export** when an item has supplier goods: that export counts own stock only.
- **An item that had a row and lost it** is told like any other that needs the tick. The job does not say that it was on the list before.
- **A list that cannot know hides only what is missing.** What stands on the list is true either way; `complete` says whether it is all, up to `source.written_at`.
- **Rows 83 and 84 are not finished.** The item import's email does not mark new items yet, and nobody but a person ticks auto-sync.
