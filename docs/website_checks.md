# Website checks

The website checks look at the web shop by themselves and email our own mailbox when a person has to do something. Five are here, in four n8n workflows that do not need each other:

| Workflow | Check | You get an email when |
| --- | --- | --- |
| `XB Website Checks - Same Day` | No stock | a web order was cancelled because there was no stock |
| `XB Website Checks - Orders And Checkouts` | High-risk orders | Shopify marks an order as high risk, at once or up to 14 days later |
| the same | Checkouts | many visitors go to the checkout and nobody buys, which can be somebody testing stolen cards, or a broken checkout |
| `XB Website Checks - Product Prices` | Small markdowns | an active product has a lowered price that clashes with the online member discounts, or an old price that was left behind |
| `XB Website Checks - Site Up` | Site down | the website does not open for customers, and when it is back |

More checks follow one by one.

**Status:** built, not live. Nothing runs until the [live steps](#live-steps) are done, each with the owner's OK.

## For the owner

**Cancelled without stock:**

- When a web order is cancelled with the reason "not enough stock", you get one email within the hour. It names the order, the item, its code, the shop, and how many the website still offers.
- What to do: look for the item, or pass the email to the shop. If the item is not there, set it to 0 in AutoCount, so that the next customer cannot buy it.
- When the website offers none at that moment, the email says so. Such an item can go back on sale by itself later, so the check keeps looking until 14 days after the cancellation, and emails you when the website offers it again. The same goes for an item that was set to 0.
- While the website still offers the item, one reminder comes each next morning, three in a row at most.
- **After the 14 days** nothing new starts. Reminders that have begun still finish. An item that came back before the check looked its last time is told once more, and that email says it is the last one. Then the order waits, and until the Monday email is built **nobody is reminded of it again**. To see which orders wait: the rows with the state `monday` in the n8n table `xb_orders_no_stock`.

**High-risk order:** do not send it. Open it in Shopify, read the fraud analysis, and cancel and refund it when the payment looks wrong. Each order is told once.

**Unusual checkouts:** look at that day's orders and abandoned checkouts in Shopify, and hold any order that looks strange. The email names each country once a day.

**Two days with checkouts but no order:** try the checkout yourself, up to the payment page. One email each morning while it lasts.

**Prices that clash with the member discount:** one email each morning while a product is wrong. The column "Lowered by" says what to do:

- **It shows a percentage:**
  1. In Shopify, set each price that is lowered by less than 20% back to the old price.
  2. Empty "Compare-at price" on every size, except where 20% or more is off. An old price that stays there keeps members from their discount, also when it is the same as the price.
  3. Make no automatic discount yet. It waits for [the sale label](#the-sale-label).
- **It shows "not lowered":** only empty "Compare-at price" on every size. Leave the price as it is.

**Big markdowns on some sizes only:** a markdown of 20% or more stays as it is. Each product is told once, and again when its sizes or prices change.

- **No member discount on that product:** as long as one of its sizes has an old price, members get nothing off the other sizes. That stays so when the sale label is live.
- **It says "Old price left behind":** empty "Compare-at price" on each size that is not lowered. Leave the prices as they are.

See [small markdowns](#small-markdowns).

**Website is down:** open the website on a phone, without our own wifi.

- **It does not open there either:** look at [Shopify's status page](https://www.shopifystatus.com), then forward the email to Claude.
- **It opens there:** forward the email to Claude too. The trouble may be on our side only.
- One email comes when it goes down and one when it is back, never one in between. "Partly down" means that one of the two pages opened and the other did not.

See [site down](#site-down).

**All of them:**

- If a check itself could not look, you get one email that day. It names what it could not finish. Forward it to Claude.
- To stop one, ask Claude to switch it off. Nothing else depends on it.

## How the no-stock check works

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
| `watch` | Told, and the website offers none of its items now | An item is offered again: "still on the website" email at once -> `open`, reminder 1. When the email must wait or does not leave -> `back` | At the first look after the 14 days that finds none offered -> `closed`, no email |
| `open` | Told, and the website offers an item | Each next morning from 08:00: a reminder; with the third -> `monday`. None offered any more -> `watch` (`closed` after the 14 days), no email. Another item comes back: email at once, and the reminders count from 1 again; when that email must wait or does not leave -> `back` | With the third reminder, or when none is offered |
| `back` | The check saw an item come back, and that was not told yet: today's email about the order had left already, or the sender was down | The check looks every hour, **also after the 14 days**. When the email leaves -> `open`, reminder 1; after the 14 days it is the last email -> `monday`. The item left again before it was told -> no email, and the order goes on as before | When it was told, or when the item is gone |
| `monday` | Told for the last time, and the website still offers an item: three reminders were sent, or the item came back too late for a new count | Until the 14 days are over the check still looks: none offered -> `watch`; an item comes back -> email, `open`, reminder 1 (or `back`) | After the 14 days this workflow is finished with it. It waits for a later Monday email. **Until that email is built, nobody is reminded again** |
| `closed` | Finished | Nothing | It is the end |

Two rules for every state:

- At most one "still on the website" email a day for one order, and three in a row. An item that comes back later the same day is told by the first run of the next day, if it is still offered then.
- After the 14 days no new count starts. So two items that take turns cannot bring an email a day for weeks: after the last day an order gets at most the reminders that had begun and one last email.
- An order that Shopify no longer shows (deleted, or more than 60 days old) gets one last email with what to do, and is `closed`. "No such order" is believed only when Shopify gave no page of the order at all. It is not believed for an order that Shopify has just listed as cancelled, nor when another order could not be read in the same run: that run says `order_not_read` or the other fault, and the next one looks again.

## High-risk orders and checkouts

The n8n workflow is `XB Website Checks - Orders And Checkouts` ([`xb_website_checks_orders_checkouts.workflow.json`](../n8n-workflows/xb_website_checks_orders_checkouts.workflow.json)). It runs every hour at 40 past, day and night, and looks at the last three days each time, so missed runs heal. For high-risk orders it also asks Shopify for the orders of the last 14 days that are marked as high risk **now**, because Shopify can change its mark days after the order.

| Check | Email when | How often |
| --- | --- | --- |
| **High-risk orders** | An order is not cancelled, and Shopify's fraud analysis says "high", or advises to cancel it (this advice alone is seen for three days only) | Each order once |
| **Checkouts, one country** | **20 or more** visitors at the checkout and no order from that country on one day | Each country once a day |
| **Checkouts, all together** | **more than 50** visitors at the checkout on one day, whether anybody bought or not | Once a day |
| **Checkouts, no order** | Two full days in a row on which visitors went to the checkout and nobody bought. Judged from 08:00 the next morning, when the day's counts are complete. One such day alone is normal | Once a day while it lasts |

- **All visitors count, bots too.** Card testing is done by bots. A count of people only would show a normal day while it goes on, so no question to Shopify may ever leave a kind of visitor out. A test guards this.
- **What was told already** is read from the log of `XB Ops Alert Email` (`xb_alert_email_log`), by the email's key. There is no second list. An email that did not leave is not in that log, so the next run sends it.
- **How long that log is kept:** it is an n8n data table of its own, not n8n's list of executions, and nothing in this repository cleans it (step C1 looks at the live table). The check needs its rows for `LATE_RISK_DAYS` plus one day (15 days; the checkouts alone need 4); the rule for a later clean-up is 30 days ([housekeeping](ops_alert_email_log.md#housekeeping)). What happens when something is wrong with it:

  | The log | What the check does |
  | --- | --- |
  | Cannot be read | `told_not_read`, one "did not run" email that day at 09:40, and WARN in the daily health check. Never `ok` |
  | Is empty, or was cleaned too early | Sends once again what still stands, then remembers it |
  | Cannot be written by the sender | Sends the same email every hour until it can. Too many is better than none |

- **Each check stands alone:** its own switch, its own Shopify app, its own row and its own code. A fault in one never stops the other.
- It only reads from Shopify and never asks for a buyer's name, phone, email or address, nor for the reasons that Shopify gives for a risk, because those can hold such details.

## Small markdowns

The n8n workflow is `XB Website Checks - Product Prices` ([`xb_website_checks_product_prices.workflow.json`](../n8n-workflows/xb_website_checks_product_prices.workflow.json)). It runs once a day, at 07:10.

**The rule (owner, 24 Dec 2026):** a markdown under 20% is made as an automatic discount in Shopify, not as a lowered price; a bigger one stays. That discount waits for [the sale label](#the-sale-label). A product with one lowered size gets no online member discount at all (15%, and 20% in the birthday month). So a small lowered price makes members pay too much.

**An old price that was left behind does the same harm:** the shop leaves a product out of the member discounts as soon as one of its sizes has an old price ("compare-at price"), however high that is.

The check reads every active product with the price and the old price of each size. "Lowered" means that the old price is higher than the price.

| A size, or a product | In the email |
| --- | --- |
| Less than 15% lower | `Members pay too much` |
| 15% to under 20% lower | `Birthday members pay too much` |
| Some sizes lowered by less than 20%, and others not lowered | Also `2 sizes are at full price, and members get nothing off` |
| Some sizes lowered, each by 20% or more, and others not lowered | An email of its own, once: `Big markdowns on some sizes only` |
| The same, and a size that is not lowered has an old price, 0.00 too | In that same email also `Old price left behind: ` with the first such size and how many more |
| 20% lower or more, on every size | Not named: the lowered price is at least as good as the member price |
| No size lowered, but one or more with an old price that is the same as the price or lower, 0.00 too | `An old price is still filled in, so members get nothing off` |
| No old price on any size | Not named |

- **To the cent:** a price that Shopify rounded up to a cent still counts as 15% or 20%. A whole cent more does not.
- **The daily email** has one row for each product: those under 15% first, the ones that are not lowered last. It counts both kinds, names up to 24 products, and names the rest when the first ones are right. For a long list at once: a product export from Shopify shows every "Compare-at price".
- **A product with both kinds,** a size lowered by less than 20% and another one by more, comes in the daily email. When the small one is put right and the big one stays, the product is told once as a big markdown. Until the big one ends, the size that was put back sells at its full price and gets no member discount.
- **Big markdowns are told once.** The row of each run keeps, in the column `told`, the big markdowns that were told and still stand; the next run reads it first. Another size, price or old price on the product makes it a new one, and so does a markdown that ended and came back. One email names 13 at most, the rest follow the next morning. An email that did not leave does not count as told. When the row of the last run cannot be read, they are told once more, and the run says `told_not_read`.
- **Nothing is missed in silence:** Shopify's own count of active products, and of the sizes of each, must agree with what was read. If not, the check did not run (`answer_cut`).
- It changes no price, discount or product, and reads nothing about buyers or orders.
- **A workflow of its own**, because it runs once a day and needs only the right to read products. So it can start before the trials of the other checks are done.
- **When the low price comes back after it was put right:** the price sync may have written it again. Put it right where the price comes from too.
- **The daily health check** says when this check is switched off, missed a morning or could not look (from step P4).
- **Not built yet:** a lowered price under a running sale, and a sale that does not combine. That needs the right to read discounts, and belongs in this workflow.

### The sale label

A Shopify automatic discount shows no crossed-out price on the product page by itself. The sale label does: it shows the normal price crossed out and the sale price, for every sale on one short list in Shopify.

**It is not live yet.** Until it is, step P4 says what to do instead. **From the day it is live,** a small markdown takes these steps, after the price is back and "Compare-at price" is empty:

1. Make the automatic discount, with "combine with product discounts" on: which items, the percentage, the start and the end.
2. Then put the sale on the list of the sale label: the same four. The label only shows a price and the discount charges it, so the two must be the same. An entry on the list shows at once; the other way round, the page would show a price that the cart does not give.
3. Put one of the items in the cart. The cart must show the price that the product page shows.

**What else changes on that day:** the email of this check that comes each morning, step P4 and [the part for the owner](#for-the-owner). They all say that there is no automatic discount yet.

**Big markdowns on some sizes only do not change on that day:** the sale label shows a sale, it does not empty an old price. A product with a markdown of 20% or more on some sizes stays out of the member discount as long as one of its sizes has an old price.

## Site down

The n8n workflow is `XB Website Checks - Site Up` ([`xb_website_checks_site_up.workflow.json`](../n8n-workflows/xb_website_checks_site_up.workflow.json)). It looks every 10 minutes, day and night.

1. It opens the home page and, 10 seconds later, the list of collections, as any visitor can. It needs no key, opens no checkout and sends no form. Its client name is plain and does not name us.
2. It asks two well-known sites, one of Google and one of Cloudflare, whether this computer has internet.
3. It reads its own earlier rows, decides, sends one email when the table below asks for one, and writes one row.

**What a page shows:**

| The page | In the email | Counts as |
| --- | --- | --- |
| Opens, and its code names Shopify | `Opens` | Up |
| Gives no answer within 20 seconds | `No answer` | Down |
| Answers with an error, such as 404 or 503 | `Shows an error` | Down |
| Sends visitors on to another address | `Sends visitors to another page` | Down |
| Opens, but is not a page of the shop, such as the notice of a domain that ran out | `Shows a page that is not our shop` | Down |
| Answers 403, 429 or 430, or with Cloudflare's test for robots | `Turned our check away` | Nothing: it says nothing about visitors |

**What follows from it:**

| What the looks show | What happens |
| --- | --- |
| A page is down at one look, and not at the next | No email. One slow or lost answer is not an outage |
| A page is down at two looks in a row, up to 30 minutes apart | One email, within about 20 minutes of the start: `Website is down`, or `Website is partly down` when the other page opened |
| Only one page was down, and later no page opens at two looks in a row | One more email: `Website is down`. It names both times |
| It stays down, or a part of it opens again | Nothing more |
| Both pages open again | One email: `Website is back`, with the time when the trouble began |
| The shop and both well-known sites give no answer | `no_internet`: this computer has no internet. **Never "the website is down"** |
| No page is down, but the shop turned our check away | `check_blocked`. Never "the website is down" |

- **A look that did not work is told when it happens twice in a row, once a day for each code:** `Site check did not run`. Once alone is normal: the shop sometimes answers one request with "too many". Until the check works again **an outage would not be seen**, so the email asks to open the website yourself.
- **Without internet no email can leave.** The first look that works again says between which times the check could not see the website. A line that drops many times a day gives one email about missed looks a day for each code, about the first time; the other times stand in the rows only. The row of the look that sent it keeps the code in the column `told`. When that day already had an email that the check does not work, about the same code, none leaves. The other way round one does: that email says "It works again now", so when the same fault comes back at two looks in a row, one email says that the check does not work, once that day.
- **An email that did not leave** is sent by the next look, also when it is about an outage. The row then has the code `email_not_sent`. A row `ok` or `found` with that code saw the website as it says; only its email about missed looks is still due.
- **Rows:** one row an hour while all is well, one for every look that is not `ok`, and one for the first look after that. They are its only memory, and it reads about two weeks of them. When they cannot be read (`runs_not_read`), one email a day leaves at 09:00; when a page does not open at that moment as well, it leaves at once, and once an hour at most. The sender never holds that one back because of the email at 09:00, which said nothing of a page that is down. A look that could not read them saw the website all the same, so the next looks count it.
- **When the row cannot be written,** the look waits five seconds and tries once more, and then the run ends as failed in n8n. The next look does not know what this one saw. So **when a page is down and no email about it left at that look, one leaves at once** (`row_not_saved`), about a single failed look too, and once an hour at most. When the email of that look said already that the rows cannot be read and that a page is down, no second one leaves. The daily health check says the next morning that the rows stopped.
- **The one case with more than one email an hour:** when all n8n tables are full, the sender cannot write its log either, so it cannot see that the same email left already. While a page is down, one email can then leave at every look, every 10 minutes. Make space for n8n's tables first.

## When a check did not run

Every run ends as `ok` (it looked, nothing to do), `found` or `did_not_run`; the checks of the second workflow also as `off` (switched off in `Run Settings`). A refusal, a busy shop, an answer with an error inside or with a part missing, and a step that n8n could not run are all `did_not_run`, never `ok`. The first such run of a day sends one email. The next hour tries again; the small-markdown check looks again the next morning. The site check has [rules of its own](#site-down), because it looks every 10 minutes. An email that the sender held back as a repeat counts as not sent (`emailed` is `false`), so a fault that begins just before midnight still gives the new day its own email. When n8n's own note of that email cannot be read (the table of runs, or for the second workflow the sender's log), the email of an hourly check leaves at 09:20 or 09:40 only, so that it never comes every hour; the daily health check says the same at 07:30.

| Code | What happened | First look |
| --- | --- | --- |
| `could_not_sign_in` | The sign-in to Shopify failed | The credential in n8n, and whether the app is still installed |
| `shop_refused` | Shopify refused the read | The rights of the app and its access to customer data (steps W2 and W3, or C5 and C6) |
| `shop_busy` | Too many requests at once | Hourly checks: nothing if the next hour is fine. Small markdowns: run it by hand, because the next look is a day later |
| `shop_error` | Shopify answered with another error | Shopify's status page; then whether version `2026-10` of its interface still answers |
| `no_answer` | No usable answer | The server PC's internet; then as `shop_error` |
| `answer_cut` | A part of the answer was missing or had another shape. When it is about one order, the email names it. Small markdowns: also when the shop has more than 15,000 sizes, or when a product was added or archived during the read | Run by hand with `DRY_RUN` on and look at the answers. Small markdowns: run it by hand first; a product that changed during the read is no fault the second time |
| `query_refused` | Shopify did not understand the question about visitors, or warned about it | The two questions in `Work Out Dates` against Shopify's documentation |
| `no_visitors` | Shopify showed a whole day without a visitor, which cannot be right | Shopify's own visitor report for that day |
| `search_ignored` | Shopify ignored the search and sent other orders, or products that are not active | The search text against Shopify's documentation: in `Work Out Dates`, and for small markdowns in `Read Prices Of Active Products` |
| `no_orders_14_days` | Shopify showed no order at all for 14 days, which cannot be right | The app's right `read_orders` and the shop name in `Run Settings` |
| `order_not_read` | Shopify gave no answer that fits an order; the others were handled. The email names it | The order in Shopify |
| `list_not_read` | The table `xb_orders_no_stock` could not be read | The table and its ID in `Read No-Stock List` |
| `told_not_read` | The log of sent emails could not be read, so nobody knows what was told. No email about an order or a checkout leaves until it can | The table `xb_alert_email_log` and its ID in `Read Told Emails`. Small markdowns: what could not be read is the row of the last run, so the emails did leave, and a big markdown may be told twice. Look at the table `xb_website_check_runs`, its column `told` and its ID in `Read Last Look` |
| `list_not_saved` | An order could not be written in that table | The table's columns, and n8n's space for tables |
| `email_not_sent` | An email did not leave | The newest `WEBSITE` rows in `xb_alert_email_log` |
| `no_internet` | Site check: the shop and two well-known sites gave no answer, so this computer had no internet | The server PC's internet and the router |
| `check_blocked` | Site check: the website answered our check with a refusal or a test for robots. That says nothing about visitors | The website on a phone. When it opens there and this lasts for a day, the check needs a slower pace or another page |
| `runs_not_read` | Site check: its earlier rows could not be read, so nobody knows what was told | The table `xb_website_check_runs` and its ID in `Read Earlier Looks` |
| `row_not_saved` | Site check: a page did not open, and the row about it could not be written, so the next look will not know | The website on a phone; then the table `xb_website_check_runs`, its column `told`, its ID in `Save This Look` and in `Save This Look Again`, and n8n's space for tables |
| `step_not_run` | n8n could not run a Code step and handed on its input | n8n's task runner; restart n8n with the owner's OK |

When a run cannot even write its own row, it ends as failed in n8n, and no email about that leaves; only the site check sends one, when a page is down (`row_not_saved`). The daily health check sees that as "no new run" after three hours, under [Website checks](daily_health_check.md#website-checks).

## The two tables in n8n

Both are n8n data tables. The other three workflows need only the first one, and the second reads the sender's `xb_alert_email_log`, which is there already. Create them with exactly these columns (n8n adds `id`, `createdAt` and `updatedAt`).

**`xb_website_check_runs`**: one row per check and run (site check: [fewer](#site-down)).

| Column | Type | Holds |
| --- | --- | --- |
| `check_name` | string | `no_stock`, `high_risk`, `checkouts`, `small_markdowns` or `site_up` |
| `ran_at` | string | When the run started (UTC) |
| `day` | string | The day in Singapore, `YYYY-MM-DD` |
| `result` | string | `ok`, `found`, `did_not_run` or `off` |
| `found` | number | What needs a person, told before or not. No stock: orders told for the first time, still offered, or not readable. High risk: orders. Checkouts: lines over a limit in the last three days. Small markdowns: the products in the daily email, and all big markdowns on some sizes only, told before or not. Site check: the pages that are down |
| `looked_at` | number | Orders that Shopify returned; for `checkouts` the days, for `small_markdowns` all active products, for `site_up` the two pages |
| `code` | string | The code above, or empty |
| `emailed` | boolean | This run's "did not run" email left. `false` when there was none, or the sender held it back or could not send it. On a row `ok` or `found` of the site check: the email that the website is down or back left, which is how the next look knows |
| `told` | string | Small markdowns: the big markdowns that were told and still stand, each as the product's number and a sum of its sizes and prices. Site check: the code of the missed looks that the email of this look was about, else empty. Empty for the other checks |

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

The two hourly workflows write three rows an hour, about 26,000 small rows a year; the third writes one row a day, and the site check about 9,000 a year. Rows older than a year may be deleted.

## Settings

All in `Run Settings` of each workflow. `XB Website Checks - Product Prices` has only the first three, and `XB Website Checks - Site Up` only `DRY_RUN` and `SITE_DOMAIN`:

| Name | Value |
| --- | --- |
| `DRY_RUN` | `true` in this file: nothing is written or sent. Only `false` switches the writing and sending on |
| `API_VERSION` | `2026-10` |
| `SHOP_DOMAIN` | The store's myshopify domain, set privately |
| `SITE_DOMAIN` | Site check only. The domain that customers type, and nothing else. It must open by itself, without sending visitors on to another address |
| `LOOK_BACK_DAYS` | 3. The trials use 60, and 89 for the checkouts |
| `LATE_RISK_DAYS` | Second workflow only. 14: how old an order may be when Shopify marks it as high risk later |
| `HIGH_RISK_ON` | Second workflow only. `true` in this file |
| `CHECKOUTS_ON` | Second workflow only. `false` in this file, until the second Shopify app is there |
| `COUNTRY_LIMIT` | Second workflow only. 20 |
| `DAY_LIMIT` | Second workflow only. 50 |

## Live steps

Each step needs the owner's OK of its own. Steps marked **owner** are done by the owner; the rest by Claude.

**The workflows do not wait for each other.** W1 to W9 switch on the no-stock check and need nothing of the second workflow. C1 to C9 come after W5; C1 to C4 (high-risk orders) use the app of W2 and do not wait for the second app. P1 to P4 switch on the small-markdown check. They need only W1, W2, W4 and the table `xb_website_check_runs` of W5. S1 to S5 switch on the site check. They need only W1 and that same table: no Shopify app and no key.

### The no-stock check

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

The text of the credential in steps W4 and C7:

```json
{ "body": { "client_id": "<the app's client ID>", "client_secret": "<the app's client secret>" } }
```

**When the no-stock check was already imported from an older version** (before this version: the state `back` was not in the table of states, or a held back "did not run" email counted as sent): update it from `main` before C1. Backup, drift check, a private import copy with the live settings, credential, table and workflow IDs, save only if nobody changed it meanwhile, read back. No table changes, and orders on the list go on as they are. Undo: put the backup back.

### High-risk orders and checkouts

| # | Step | Undo |
| --- | --- | --- |
| C1 | **Import, switched off.** Needs W1 to W5. Bind the credential of W4 on `Get Token For Orders` only. Set `SHOP_DOMAIN`, the ID of `xb_alert_email_log` in `Read Told Emails`, the ID of `xb_website_check_runs` in `Save The Runs`, and the ID of `XB Ops Alert Email`. Look at the oldest row of `xb_alert_email_log`: it must be more than **15 days** old, which is as far back as this workflow reads (`LATE_RISK_DAYS` plus one day), and shows that nothing cleans the live table earlier. When it is younger, wait with C4 until it is that old. Read back: switched off, `DRY_RUN` `true`, `HIGH_RISK_ON` `true`, `CHECKOUTS_ON` `false`, no saved executions | Archive the workflow |
| C2 | **The 60-day trial for orders, read only.** `LOOK_BACK_DAYS` 60, `DRY_RUN` `true`, run by hand. `Decide What To Tell` must name exactly the orders that Shopify's own order list shows as high risk and not cancelled. **Then prove the search for late marks:** run by hand again with `LOOK_BACK_DAYS` 3 and `LATE_RISK_DAYS` 60: it must name the same orders, except those that Shopify only advises to cancel. When Shopify's list has no high-risk order older than three days, nothing is proven: write that down, and look again at the first one. The order numbers stay private; the public record gets a yes or no. Then `LOOK_BACK_DAYS` 3 and `LATE_RISK_DAYS` 14 | Nothing was written |
| C3 | **The first real run, by hand.** `DRY_RUN` `false`, run once: the high-risk orders of the last 14 days if there are any (up to eight in one email), one row `high_risk` and one row `checkouts` with `off`. Run once more: no email | `DRY_RUN` `true` |
| C4 | **Switch on for high-risk orders.** When C3 was more than two days ago, first run once by hand with `LOOK_BACK_DAYS` the days since C3 plus one, then set it back to 3: else an order placed in between is seen only when it is marked "high", and not when Shopify only advises to cancel it. Activate. After the next 40 past: two new rows. The same day step HW3 of the [daily health check](daily_health_check.md#website-checks) | Deactivate the workflow, and undo HW3 |
| C5 | **Owner: the second Shopify app.** As W2, but named `XB Website Reports` and with exactly one right: `read_reports`. A second app is needed because Shopify gives visitor counts only to an app with the highest level of access to customer data; so the app with that level cannot read orders, and the app that reads orders does not get that level. **The first app gets no new right.** Release the version and install the app on the store | Uninstall and delete the app |
| C6 | **Owner: access to visitor counts.** As W3, for the new app: ask for **level 2** of protected customer data. That level is asked for by selecting name, email, phone and address; select them there and nothing more. The app still cannot read any of them: it has no right to orders or customers, and its two questions ask only for counts per day and country | Take the access back on the same page |
| C7 | **Owner: the second key.** As W4, saved as `XB_SHOPIFY_WEBSITE_REPORTS_CLIENT_ID` and `XB_SHOPIFY_WEBSITE_REPORTS_CLIENT_SECRET`, with an n8n credential of its own of type **Custom Auth**, named `XB Website Reports (Shopify, visitor counts only)`. Never put the values in a chat, a file or an issue | Delete the credential and the two names |
| C8 | **The 90-day trial for checkouts, read only.** On a copy of the workflow that is switched off, so that the live one keeps running: bind the new credential on `Get Token For Visitor Counts` only, `HIGH_RISK_ON` `false`, `CHECKOUTS_ON` `true`, `LOOK_BACK_DAYS` 89, `DRY_RUN` `true`, run by hand. `Decide What To Tell` must name exactly the days that the private plan lists (those of them that lie in the last 89 days), and no two days without an order. The figures stay private. Then archive the copy | Nothing was written |
| C9 | **Switch on the checkouts.** In the live workflow: bind the new credential on `Get Token For Visitor Counts`, `CHECKOUTS_ON` `true`, `LOOK_BACK_DAYS` 3. After the next 40 past: the row `checkouts` says `ok` or `found`. Then a look at the rows every day for the first week | `CHECKOUTS_ON` `false` |

### The small-markdown check

Done before the online member discounts are switched on.

| # | Step | Undo |
| --- | --- | --- |
| P1 | **Import, switched off.** Needs W1, W2, W4 and the table `xb_website_check_runs` of W5; not W3, because it reads no order. Bind the credential of W4 on `Get Shopify Access Token` only. Set `SHOP_DOMAIN`, the ID of `xb_website_check_runs` in `Read Last Look` and in `Save This Run`, and the ID of `XB Ops Alert Email`. When that table was made from an older version of this page, add its column `told` (string) first. Read back: switched off, `DRY_RUN` `true`, no saved executions | Archive the workflow |
| P2 | **The trial, read only.** `DRY_RUN` `true`, run by hand (it can take some minutes: 100 sizes every four seconds). In the output of `Find Small Markdowns`, `looked_at` must be the number of active products that Shopify's product page shows, and the products named must be exactly those that the rule above gives on a product export from Shopify of the same hour. The names stay private; the public record gets the counts and a yes or no | Nothing was written |
| P3 | **The first real run, by hand.** `DRY_RUN` `false`, run once: one row `small_markdowns`, one email when the trial named a product to put right, and one when it named a big markdown on some sizes only. Run once more within the hour: a second row and no second email. When a big markdown was named, both rows hold the same text in `told`, and `xb_alert_email_log` has no `folded` row for it: the check itself remembered, not the sender | `DRY_RUN` `true`; delete the rows |
| P4 | **Switch on.** Activate. After the next 07:10: one new row with `ok` or `found`. The same day step HW4 of the [daily health check](daily_health_check.md#website-checks), so that somebody is told when this check stops. Then a look at the rows every day for the first week. **Until [the sale label](#the-sale-label) is live,** staff leave out the automatic discount: they set the price back and empty "Compare-at price". The product then sells at its normal price and members get their discount. A small markdown that cannot wait for the label is the owner's decision. **A markdown of 20% or more on some sizes only stays as it is.** Its product stays out of the member discount as long as one of its sizes has an old price, also after the label is live, and the check tells such a product once | Undo HW4, then deactivate the workflow |

### The site check

| # | Step | Undo |
| --- | --- | --- |
| S1 | **Import, switched off.** Needs W1 and the table `xb_website_check_runs` of W5. No credential. Set `SITE_DOMAIN`, the ID of the table in `Read Earlier Looks`, in `Save This Look` and in `Save This Look Again`, and the ID of `XB Ops Alert Email` in the three sending steps. When that table was made from an older version of this page, add its column `told` (string) first. Read back: switched off, `DRY_RUN` `true`, no saved executions | Archive the workflow |
| S2 | **The trial, read only.** `DRY_RUN` `true`, run by hand twice, ten minutes apart. `Decide What To Tell` must show `ok`, `looked_at` 2 and no alert both times; `Ask Google` must show 204 and `Ask Cloudflare` 200 | Nothing was written |
| S3 | **The first real emails, by hand, on a copy** that is switched off. In the copy: `SITE_DOMAIN` `website.invalid` (a name that never exists), `DRY_RUN` `false`. Run it twice within 30 minutes: nothing after the first run, one email `Website is down` after the second. Set the right `SITE_DOMAIN` and run once more: one email `Website is back`. **Then the email about the check itself:** also set the addresses in `Ask Google` and `Ask Cloudflare` to `https://google.invalid/` and `https://cloudflare.invalid/` and `SITE_DOMAIN` back to `website.invalid`, so that the copy believes that there is no internet. Run it twice: nothing after the first run, one email `Site check did not run` with `no_internet` after the second. **Delete the rows** `site_up` of this trial, then archive the copy | Delete the rows; archive the copy |
| S4 | **Switch on.** Needs S3 done and its rows deleted, else an outage of the trial can stay open. `DRY_RUN` `false`, activate. After the next full 10 minutes: one new row `site_up` with `ok`, and one more an hour later. Then a look at the rows every day for the first week: more than a few rows `check_blocked` means that the shop turns us away too often | Undo HW5, then deactivate the workflow |
| S5 | **The daily health check learns the row,** the same day: step HW5 of the [daily health check](daily_health_check.md#website-checks) | Undo HW5 |

## What is proven, and what only the trial proves

**Proven here, offline:** all four whole workflows and the committed sender run in tests the way n8n 3.6.4 runs them, against a made-up shop: every row of the code table, repeats, reminders, missed runs, long lists, and the email at phone and computer width.

**Proven only by steps W7 and W8:**

- that the four rights and level 1 are enough for these two reads, and that no query names a field this shop refuses;
- that the search for cancelled orders finds the ones we already know of, and that the shop's staff do choose "not enough stock" when they cancel;
- that the number for the website agrees with what a customer sees;
- (after the switch-on) that an item which goes back on sale after the first look is told: the trial only sees how the items stand on that day;
- that n8n's own tables take the rows, and that the sign-in works with the credential's exact shape.

**Proven only by steps C2, C3, C8 and C9:**

- that `read_orders` is enough to read the fraud analysis, and which words Shopify uses for the orders we know of;
- that Shopify's order search takes `risk_level:high` and finds the orders marked now (step C2);
- that `read_reports` with level 2 is enough for the visitor counts, that Shopify takes both questions without a warning, and that it lists every day, today too;
- that Shopify's days are days in Singapore (they follow the time zone of the store's settings);
- that the limits fire on the known days and on no other. By the hour they can fire more often than on a finished day, see the limits below.

**Proven only by step P2:**

- that the app of W2 may read prices and sizes, that Shopify takes the question, and that its counts agree with the sizes it lists;
- how long the whole list takes.

**Proven only by steps S2 to S4:**

- that n8n's request step gives an answer without a status when a name does not exist or nobody answers, and never follows an address that sends visitors on;
- that the shop lets a look every 10 minutes through for days. In a few requests on 31 Dec 2026 both pages opened, and one larger page of the shop once answered "too many";
- that the wait of 10 seconds, the two emails and the rows work in n8n itself.

**Not tried at all, only in the offline tests:** a real outage of the shop, and a table in n8n that takes no row.

## Limits

- **A cancellation without the reason "not enough stock" is not seen.** Shopify only knows the reason that staff choose.
- **Orders older than 60 days are not seen.** The app has no right to older ones, so an order placed more than 60 days before its cancellation is missed.
- **Up to an hour late**, and later when n8n or the server PC is down. After more than three days down, set `LOOK_BACK_DAYS` higher for one run by hand.
- **The email shows the stock at that moment.** Someone may already have changed it.
- **An item that goes back on sale more than 14 days after the cancellation is not told**, except when the check was still looking at the order that day, because a reminder or an email was due. The first email names the last day.
- **A high-risk mark that comes more than 14 days after the order is not seen**, and after three days a mere advice to cancel is not: Shopify's search knows only the mark.
- **A country can be told before its first order of the day.** The check looks at the count so far: 20 visitors at noon and the first order at 15:00 give an email all the same.
- **An order or a country is told again every hour while the sender cannot write its log**, a high-risk order for up to 14 days and a country for up to four. The email leaves, but nothing says so. When n8n's tables are full, the rows of the runs fail as well, and the daily health check sees that.
- **Small markdowns are seen once a day**, at 07:10. A price lowered at 08:00 is told the next morning.
- **The small-markdown check does not know why a price is low**, and does not look at running sales yet.
- **When the small-markdown check itself stops** (switched off, or its row could not be written), the daily health check says so at 07:30, but only from step P4 on. Before that, look for its newest row in `xb_website_check_runs`.
- **An outage shorter than about 10 minutes is not told**, nor one that comes and goes between the looks.
- **The site check looks from the server PC only**, at two pages. The website can be down in another country, or a product page or the checkout can be broken, while both pages open.
- **Two pages that fail in turn count as one outage:** the home page at one look and the collections at the next.
- **While n8n or the server PC is off nobody looks.** The daily health check says so the next morning, not at once.
- **A sale that hides the shop behind a password page** is told as down, because visitors are sent on to that page.
- **A bot that never reaches the checkout page is not seen**, nor one that Shopify does not count at all.

## Changing it

- Edit [`shared/xb_website_checks.js`](../n8n-workflows/shared/xb_website_checks.js) for the shared parts, then run `python n8n-workflows/scripts/generate_website_checks_code.py`. The email helper comes from `generate_email_render.py`.
- Tests: `python -m unittest tests.test_xb_website_checks tests.test_xb_website_checks_same_day`.
