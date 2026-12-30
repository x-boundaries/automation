# Website checks

The website checks look at the web shop by themselves and email our own mailbox when a person has to do something. The first one is here: **a web order that was cancelled because there was no stock.** More checks follow one by one.

**Status:** built, not live. Nothing runs until the [live steps](#live-steps) are done, each with the owner's OK.

## For the owner

- When a web order is cancelled with the reason "not enough stock", you get one email within the hour. It names the order, the item, its code, the shop, and how many the website still offers.
- What to do: look for the item, or pass the email to the shop. If the item is not there, set it to 0 in AutoCount, so that the next customer cannot buy it.
- When the website offers none at that moment, the email says so. Such an item can go back on sale by itself later, so the check keeps looking until 14 days after the cancellation, and emails you when the website offers it again. The same goes for an item that was set to 0.
- While the website still offers the item, one reminder comes each next morning, three in a row at most.
- If the check itself could not look, you get one email that day. It names the orders it could not finish. Forward it to Claude.
- To stop it, ask Claude to switch it off. Nothing else depends on it.

## How it works

The n8n workflow is `XB Website Checks - Same Day` ([`xb_website_checks_same_day.workflow.json`](../n8n-workflows/xb_website_checks_same_day.workflow.json)). It runs every hour at 20 past, day and night.

1. It reads from Shopify the cancelled orders that changed in the last three days, and keeps those with the reason `INVENTORY` ("not enough stock"). Missed runs heal: the next run finds the same orders.
2. It writes each new order on its list first, then reads the items of every order on the list that is not finished, and what the website offers of each now, per shop. An order that cannot be read stays on the list as `new`, is named in the email of that day, and is tried every hour.
3. For each order it writes down what it saw, sends an email when the table below asks for one, then writes down that it was told. An email that did not leave is sent by the next run. An order that cannot be written on the list is not mailed, so nobody gets the same email every hour. When the email left but the note after it failed, the next run sends the email **once more** (the sender holds it back when that is within the hour): one too many is better than a lost one.
4. It writes one row about the run.

It only reads from Shopify. It changes nothing in Shopify or AutoCount, and never asks for a buyer's name, phone, email, address or note.

**What the website offers** is Shopify's own number for the online shop. An item that is a draft, archived, deleted or not published counts as 0. Shops that do not send online orders are left out. An item that Shopify sells without a stock limit shows `No limit`: 0 in AutoCount does not stop that one, and its email says so.

## The states of an order

The check watches an order until **14 days** after its cancellation, that day included (days in Singapore). "Offered" means that the website offers at least one of its items. The list remembers which items were offered at the last look, so an item that comes back is noticed as long as the check still looks at the order, also when another item of the same order never left.

| State | What it means | What moves it on | When it ends |
| --- | --- | --- | --- |
| `new` | On the list, first email not sent yet | The first look that can read it sends the first email: offered -> `open`; none offered -> `watch`, or `closed` when the 14 days are over | With the first email |
| `watch` | Told, and the website offers none of its items now | An item is offered again: "still on the website" email at once -> `open`, reminder 1 | At the first look after the 14 days that finds none offered -> `closed`, no email |
| `open` | Told, and the website offers an item | Each next morning from 08:00: a reminder; with the third -> `monday`. None offered any more -> `watch` (`closed` after the 14 days), no email. Another item comes back: email at once, and the reminders count from 1 again | With the third reminder, or when none is offered |
| `monday` | Three reminders sent, and the website still offers an item. No fourth reminder | Until the 14 days are over the check still looks: none offered -> `watch`; an item comes back -> email, `open`, reminder 1 | After the 14 days this workflow is finished with it. It waits for a later Monday email. **Until that email is built, nobody is reminded again** |
| `closed` | Finished | Nothing | It is the end |

Two rules for every state:

- At most one "still on the website" email a day for one order. An item that comes back later the same day is told by the first run of the next day, if it is still offered then.
- An order that Shopify no longer shows (deleted, or more than 60 days old) gets one last email with what to do, and is `closed`. "No such order" is not believed for an order that Shopify has just listed as cancelled, nor when another order could not be read in the same run: that run says `order_not_read` or the other fault, and the next one looks again.

## When a check did not run

Every run ends as `ok` (it looked, nothing to do), `found` or `did_not_run`. A refusal, a busy shop, an answer with an error inside or with a part missing, and a step that n8n could not run are all `did_not_run`, never `ok`. The first such run of a day sends one email. The next hour tries again. When the table of runs itself cannot be read, that email leaves at 09:20 only, so that it never comes every hour; the daily health check says the same at 07:30.

| Code | What happened | First look |
| --- | --- | --- |
| `could_not_sign_in` | The sign-in to Shopify failed | The credential in n8n, and whether the app is still installed |
| `shop_refused` | Shopify refused the read | The app's four rights, and its access to customer data (steps W2 and W3) |
| `shop_busy` | Too many requests at once | Nothing if the next hour is fine |
| `shop_error` | Shopify answered with another error | Shopify's status page; then whether version `2026-10` of its interface still answers |
| `no_answer` | No usable answer | The server PC's internet; then as `shop_error` |
| `answer_cut` | A part of the answer was missing or had another shape. When it is about one order, the email names it | Run by hand with `DRY_RUN` on and look at the answers |
| `search_ignored` | Shopify ignored the search and sent other orders | The search text in `Work Out Dates` against Shopify's documentation |
| `no_orders_14_days` | Shopify showed no order at all for 14 days, which cannot be right | The app's right `read_orders` and the shop name in `Run Settings` |
| `order_not_read` | Shopify gave no answer that fits an order; the others were handled. The email names it | The order in Shopify |
| `list_not_read` | The table `xb_orders_no_stock` could not be read | The table and its ID in `Read No-Stock List` |
| `list_not_saved` | An order could not be written in that table | The table's columns, and n8n's space for tables |
| `email_not_sent` | An email about an order did not leave | The newest `WEBSITE` rows in `xb_alert_email_log` |
| `step_not_run` | n8n could not run a Code step and handed on its input | n8n's task runner; restart n8n with the owner's OK |

When a run cannot even write its own row, it ends as failed in n8n and no email leaves. The daily health check sees that as "no new run" after three hours, under [Website checks](daily_health_check.md#website-checks).

## The two tables in n8n

Both are n8n data tables. Create them with exactly these columns (n8n adds `id`, `createdAt` and `updatedAt`).

**`xb_website_check_runs`**: one row per check and run.

| Column | Type | Holds |
| --- | --- | --- |
| `check_name` | string | `no_stock` |
| `ran_at` | string | When the run started (UTC) |
| `day` | string | The day in Singapore, `YYYY-MM-DD` |
| `result` | string | `ok`, `found` or `did_not_run` |
| `found` | number | Orders that need a person: told for the first time, still offered, or not readable |
| `looked_at` | number | Cancelled orders Shopify returned |
| `code` | string | The code above, or empty |
| `emailed` | boolean | This run sent the day's "did not run" email |

**`xb_orders_no_stock`**: the one list of orders cancelled without stock.

| Column | Type | Holds |
| --- | --- | --- |
| `order_id` | string | Shopify's number of the order. One row per order |
| `order_name` | string | The order number people use |
| `cancelled_at` | string | When it was cancelled (UTC) |
| `items` | string | The items in words. Empty until they were read once |
| `items_object` | string | The items with code, quantity, what the website offered at the last look that was written down, and the count per shop, as JSON |
| `state` | string | See [the states of an order](#the-states-of-an-order) |
| `told_at` | string | When the newest email left (UTC) |
| `reminders` | number | "Still on the website" emails since the item was last seen to come back, 0 to 3 |
| `last_told_day` | string | The day of the newest email |
| `closed_at` | string | When the check finished with the order (UTC). Empty until `closed` |
| `cause` | string | Why the stock was wrong. Empty: a later job fills it, and this workflow never writes it |

One row an hour is about 8,800 small rows a year. Rows older than a year may be deleted.

## Settings

All in `Run Settings`:

| Name | Value |
| --- | --- |
| `DRY_RUN` | `true` in this file: nothing is written or sent. Only `false` switches the writing and sending on |
| `API_VERSION` | `2026-10` |
| `SHOP_DOMAIN` | The store's myshopify domain, set privately |
| `LOOK_BACK_DAYS` | 3. The trial uses 60 |

## Live steps

Each step needs the owner's OK of its own. Steps marked **owner** are done by the owner; the rest by Claude.

| # | Step | Undo |
| --- | --- | --- |
| W1 | **The sender learns the name `WEBSITE`.** Update the live `XB Ops Alert Email` from `main`: backup, drift check, a private import copy with the live table, credential and recipient values, save only if nobody changed it meanwhile, read back. Without this step every email of this workflow is refused | Put the backup back |
| W2 | **Owner: the Shopify app.** In Shopify's Dev Dashboard, in our own organisation: create an app named `XB Website Checks`, for this job only. In its first version choose exactly four rights: `read_orders`, `read_products`, `read_inventory` and `read_locations` (Shopify gives the name of a shop only with the last one). No other right, and none that writes. Release the version and install the app on the store | Uninstall and delete the app |
| W3 | **Owner: access to orders.** Shopify counts orders as customer data, so the rights alone are not enough. Dev Dashboard, the app, Settings, Access requests, Manage: ask for **level 1** of protected customer data. Leave name, email, phone and address **not selected** | Take the access back on the same page |
| W4 | **Owner: the key.** Save the app's client ID and secret in `toolkit env` on the server PC as `XB_SHOPIFY_WEBSITE_CHECKS_CLIENT_ID` and `XB_SHOPIFY_WEBSITE_CHECKS_CLIENT_SECRET`. Then make a new n8n credential of type **Custom Auth**, named `XB Website Checks (Shopify, read only)`, with the text below this table. If the form offers "Allowed HTTP Request Domains", enter only the store's myshopify domain. Never put the values in a chat, a file or an issue | Delete the credential and the two names |
| W5 | **The two tables** above, with exactly those columns | Delete the empty tables |
| W6 | **Import, switched off.** Bind the credential on `Get Shopify Access Token` only. Set `SHOP_DOMAIN`, the two table IDs and the ID of `XB Ops Alert Email`. Read back: switched off, `DRY_RUN` `true`, no saved executions | Archive the workflow |
| W7 | **The 60-day trial, read only.** `LOOK_BACK_DAYS` 60, `DRY_RUN` `true`, run by hand. `Decide What To Do` must show exactly the orders we already know of (they are in the private plan), with the items, shops and numbers that Shopify's own pages show. Save only the counts and a yes or no in the public record; the order numbers stay private. Then set `LOOK_BACK_DAYS` back to 3 | Nothing was written |
| W8 | **The first real emails, by hand.** `LOOK_BACK_DAYS` 60, `DRY_RUN` `false`, run once: one email in our mailbox and one row on the list for each order of the trial, and one `found` row. Run once more: no email, no new order row. Set `LOOK_BACK_DAYS` back to 3 | `DRY_RUN` `true`; delete the rows of the trial |
| HW1 | **The daily health check learns the row** ([steps HW1 and HW2](daily_health_check.md#website-checks)), any day between W6 and W9 | As written there |
| W9 | **Switch on.** The first run must look back to W8, else the orders cancelled in between are never seen: when W8 was more than two days ago, first run once by hand with `DRY_RUN` `false` and `LOOK_BACK_DAYS` the days since W8 plus one. Then `LOOK_BACK_DAYS` 3, `DRY_RUN` `false`, activate. After the next 20 past: one new row with `ok` or `found`. The same day step HW2. Then a look at the rows every day for the first week | Deactivate the workflow, then set `website_checks` to `off` in the health settings |

The text of the credential in step W4:

```json
{ "body": { "client_id": "<the app's client ID>", "client_secret": "<the app's client secret>" } }
```

## What is proven, and what only the trial proves

**Proven here, offline:** the whole workflow and the committed sender run in tests the way n8n 3.6.4 runs them, against a made-up shop: every row of the code table, repeats, reminders, missed runs, long lists, and the email at phone and computer width.

**Proven only by steps W7 and W8:**

- that the four rights and level 1 are enough for these two reads, and that no query names a field this shop refuses;
- that the search for cancelled orders finds the ones we already know of, and that the shop's staff do choose "not enough stock" when they cancel;
- that the number for the website agrees with what a customer sees;
- (after the switch-on) that an item which goes back on sale after the first look is told: the trial only sees how the items stand on that day;
- that n8n's own tables take the rows, and that the sign-in works with the credential's exact shape.

## Limits

- **A cancellation without the reason "not enough stock" is not seen.** Shopify only knows the reason that staff choose.
- **Orders older than 60 days are not seen.** The app has no right to older ones, so an order placed more than 60 days before its cancellation is missed.
- **Up to an hour late**, and later when n8n or the server PC is down. After more than three days down, set `LOOK_BACK_DAYS` higher for one run by hand.
- **The email shows the stock at that moment.** Someone may already have changed it.
- **An item that goes back on sale more than 14 days after the cancellation is not told.** The first email names the last day.

## Changing it

- Edit [`shared/xb_website_checks.js`](../n8n-workflows/shared/xb_website_checks.js) for the shared parts, then run `python n8n-workflows/scripts/generate_website_checks_code.py`. The email helper comes from `generate_email_render.py`.
- Tests: `python -m unittest tests.test_xb_website_checks tests.test_xb_website_checks_same_day`.
