# System map: the parts, how they connect, and where each can break

Status as of **24 Dec 2026**. This is the one-page picture. What is live, waiting or retired is kept in the [README](../README.md); each part's runbook is linked below. A pull request that adds, moves or switches a part updates this page too.

**In one sentence:** jobs on two machines (the AutoCount server and the server PC) read from Shopify, the shop tills, AutoCount and a few sheets and portals, write files, tags and member types, and report problems to the owner by email.

## The picture

```mermaid
flowchart LR
  subgraph IN[Where it starts]
    SHOP[Shopify web store]
    TILL[Shop tills]
    MKT[Shopee and Lazada orders]
    XTS[Trip code sheet]
    EG[EnergyGrid portal]
    COU[Courier portal]
  end
  subgraph AC[AutoCount server]
    AC2[(AutoCount 2)]
    MEM[Member sync, core, removals, tags]
    TS[XT till status]
    EXP[Stock, AR/AP and sales exports]
    POST[AP poster, dry run]
  end
  subgraph PC[Server PC]
    N8N[n8n workflows]
    PCJ[Bills, courier, weekly sales, health check]
  end
  subgraph OUT[Where people see it]
    DRIVE[Google Drive]
    HUB[XB Performance Hub and AR/AP tracker]
    MAIL[Owner's mailbox]
  end
  TILL --> AC2
  MKT -->|SiteGiant| AC2
  SHOP -->|orders through SiteGiant| AC2
  SHOP <-->|sign-ups, orders, tags| MEM
  MEM <--> AC2
  AC2 --> TS
  TS -->|lowers a code's uses| SHOP
  XTS --> N8N
  N8N -->|trip codes, kit tags| SHOP
  AC2 --> EXP --> DRIVE
  DRIVE --> HUB
  DRIVE --> PCJ
  EG --> PCJ
  COU --> PCJ
  PCJ -->|bills| DRIVE
  DRIVE -.approved invoices, not live.-> POST
  POST -.not live.-> AC2
  EXP --> N8N
  MEM --> N8N
  TS --> N8N
  PCJ --> N8N
  N8N --> MAIL
```

A dotted line is built but not running yet. If the picture does not show (for example in the Drive copy), the tables below say the same.

## The parts

| Part | What it does here | If it stops |
| --- | --- | --- |
| Shopify | Web orders, customers, discount codes, tags | No new sign-ups, trip codes or tags; jobs try again on their next run |
| SiteGiant (an outside service) | Brings Shopee, Lazada and Shopify orders into AutoCount as invoices | Sales look low but no job fails; the daily health check warns when no new marketplace or web invoice arrives |
| Shop tills | Till receipts, saved into AutoCount | In-store sales and trip code uses arrive late |
| AutoCount server | AutoCount 2 and its scheduled jobs | No new stock, AR/AP, sales or member updates; the last good files stay in Drive |
| Server PC | n8n and its own scheduled jobs; the Windows user must stay signed in | No alerts, bills, weekly sales, trip codes or health check; no heartbeat email at 07:00 |
| n8n (on the server PC) | Sends every email; makes trip codes; tags gear kits | The same, except that the PC's own jobs still run but cannot email |
| Google Drive | Carries files from the AutoCount server to the Hub, the server PC and staff | Files go stale; the exports report that the Drive copy was not updated |
| XB Performance Hub and AR/AP tracker | Private pages that read the Drive files when opened | Nothing else depends on them |

## The chains

Each chain runs left to right. A break early in a chain starves everything after it, often without an error further along.

### 1. Members

Shopify sign-up -> **member sync** (links it to the AutoCount member, or makes a `GUEST` the next morning) -> **member core** (`MEMBER` after an order of S$300 or more; paused) -> **member tags** (Shopify) -> online member and birthday discounts (not live). **Member removals** moves an expired `MEMBER` back to `GUEST`.

| Where it can break | What you see | Who notices |
| --- | --- | --- |
| Member sync stops, or cannot reach Shopify or AutoCount | New sign-ups have no AutoCount member | The sync emails its own errors, and the daily health check sees a task that did not run |
| Sign-up and AutoCount record keyed more than a day apart, or an older member signs up online | The two are not linked, so no tag | The owner, by the missed-match email |
| Member core paused (now) | No one moves to `MEMBER` by online order | Known; its new start is done (26 Dec 2026), and it waits for the owner's OK to upgrade the first members. The daily health check does not watch it yet |
| Member removals fails | An expired member stays `MEMBER` | The daily health check |
| Member tags stops | Tags go out of date; the birthday tag does not change with the month | The daily health check |

Runbooks: [member sync](autocount2-automation/member_sync_phase1.md), [member core](autocount2-automation/member_benefits_runbook.md), [member removals](autocount2-automation/member_removals_runbook.md), [member tags](autocount2-automation/member_tags_runbook.md).

### 2. Trip codes

Row ticked in the trip code sheet -> **trip discount codes** (n8n makes a Shopify code with 3 uses) -> the traveller uses it online or in a shop -> **XT till status** counts the shop uses and lowers what is left on the code.

| Where it can break | What you see | Who notices |
| --- | --- | --- |
| The row has no mobile number of the traveller's own | The row waits as `NEEDS_PHONE` | The trip consultant, in the sheet |
| n8n is stopped, or cannot read the sheet or Shopify | No new codes | An error email if the run started; the heartbeat email if n8n is down |
| XT till status stops, or a till sends its receipts late | Shop uses are counted late; it catches up on its next good run | The tool emails its own errors and late tills, and the daily health check sees a task that did not run |

Runbooks: [trip discount codes](xt_trip_discount_codes.md), [XT till status](xt_till_status.md).

### 3. Reports

AutoCount -> **stock** (hourly), **AR/AP** (hourly) and **sales** (nightly) exports -> Google Drive (the company shared drive) -> the XB Performance Hub, the AR/AP tracker, the **weekly sales emails** and the **AR/AP emails** (both to the owner's mailbox only for now).

| Where it can break | What you see | Who notices |
| --- | --- | --- |
| An export fails its own checks | Nothing new is published; the last good files stay | An error email, and the daily health check |
| Drive for desktop stops on the AutoCount server | Files in Drive go stale | An error email ("Drive Copy Not Updated"), and the daily health check |
| Drive for desktop is late on the server PC | The health check or the weekly sales emails see old files | The health check; a held weekly report emails the owner and is tried again hourly until 12:00 |
| SiteGiant stops sending orders | Marketplace and web sales look low | The daily health check (Shopee and Shopify after 48 and 72 hours, Lazada after 96) |
| A shared folder is moved or its access changes | The Hub, or an export, cannot find its files | The Hub says so when opened; the export emails an error |

The hourly stock export also writes what is still to arrive on open purchase orders. The pages and lists that will use it, or build on the same files, are built and off: the [delivery tracker](delivery_tracker.md) page, the [restock list](restock_list.md) and its Monday email, and the consignment and [monthly stock issue](stock_issues_monthly.md) files.

Runbooks: [stock](autocount2-automation/stock_balance_hourly_runbook.md), [AR/AP](autocount2-automation/arap_aging_runbook.md), [sales extract](autocount2-automation/sales_extract_runbook.md), [weekly sales](sales_weekly.md), [how to read the files](autocount2-automation/AC2_DATA_GUIDE.md).

### 4. Bills and statements

EnergyGrid portal -> **EnergyGrid bills** (daily) -> Drive and an email. Courier portal -> **courier statements** (daily visit; last month's statement from the 2nd) -> a folder on the server PC, copied to 03 Utilities on the shared drive.

| Where it can break | What you see | Who notices |
| --- | --- | --- |
| The EnergyGrid portal changes or the run fails | No new bill in Drive | A failure email from the run; the run monitor if it has not reported by 14:00; the daily health check |
| The courier portal ends the owner's sign-in | The visit stops until the owner signs in again | One "please sign in again" email, and the daily health check the next morning |
| The courier portal's page changes (seen on 23 and 24 Dec 2026) | The run stops at its page guard and downloads nothing | The daily health check the next morning |

Runbooks: [EnergyGrid daily run](../energygrid-bill-downloader/docs/native_daily_claude_free.md), [run monitor](../n8n-workflows/energygrid_local_failure_monitor/README.md), [courier statements](courier_statement_runbook.md).

### 5. Supplier invoices into AutoCount (not running yet)

Supplier's email -> **invoice check** (n8n, off) -> **AP approvals** sheet, where a person ticks Approve (off) -> **AP poster** (dry run) -> AutoCount Purchase Invoice.

| Where it can break | What you see | Who notices |
| --- | --- | --- |
| The invoice check has no mailbox login yet and is off | Nothing enters the chain (true today) | Known; it is a later step |
| An approval is not picked up or AutoCount refuses the login | The invoice waits; the poster tries a refused login again once a night | The daily health check watches the poster |

The sheet and the queue between the two machines are in the company shared drive; a made-up consignment invoice passed from the sheet to the poster and back in dry run on 24 Dec 2026. The Town Council notice and SIMBA invoice intakes, the check of supplier bills for stock and the reader that turns a bill into a form are built beside this chain and are off too, and so are the [item poster](autocount2-automation/item_poster_runbook.md), which makes new stock items from the product sheet, and the [three n8n workflows](item_sheet_reader.md) that bring it the sheet's rows, email what went in and tell when a run breaks off. The [auto-sync list](autocount2-automation/auto_sync_list_runbook.md) (off too) follows on that: it reads AutoCount once a day and tells which items the web shops show as sold out because nobody ticked auto-sync for them. Runbooks: [consignment invoice check](consignment_invoice_check.md), [AP approvals](ap_approvals.md), [AP poster](../autocount-ap-poster/README.md), [Town Council notices](town_council_notice_intake.md), [SIMBA invoices](simba_invoice_intake.md), [stock bills](stock_bills.md), [bill reader](ap_bills_read_invoice.md), [the approvals page](arap_pages.md).

### 6. The safety net

Most jobs -> an error event or a status file -> **`XB Ops Alert Email`** in n8n -> the owner's mailbox. The **daily health check** (07:30) reads the status files and the task results. The **heartbeat email** (07:00) shows that the email route itself works.

| Where it can break | What you see | Who notices |
| --- | --- | --- |
| The server PC, n8n or the email route is down | No heartbeat email by 07:00, and no other email | A small Google script outside the PC: it emails the owner when no heartbeat came by about 09:00 |
| The health check itself stops | No `[ Daily Health ]` email on Monday by 09:00 | The owner; n8n also checks at 08:15 that the 07:30 result arrived |
| A task never starts | Nothing is sent by the task itself | The health check, for the jobs it watches: all of them except the member core, which is paused |

Built and off: the [website checks](website_checks.md) (n8n, hourly) will email when a web order is cancelled because there was no stock, when an order is high risk, and when the checkouts look wrong. The daily health check will see when they stop. A fourth check, once a day, will name lowered prices, and old prices left behind, that clash with the online member discounts; the health check will see when that one stops too, from the day it is switched on. A fifth looks every 10 minutes whether the website is up, and emails when it is down and when it is back.

Runbooks: [daily health check](daily_health_check.md), [heartbeat watch](../apps-script/xb_heartbeat_watch/README.md), [alert log table](ops_alert_email_log.md), [accounts notice email](accounts_notice_email.md).

## What many chains share

If several things go quiet at once, look here first.

1. **The server PC:** it runs n8n, so all emails and the health check depend on it.
2. **The one email route:** alerts, reports and the heartbeat all leave through n8n.
3. **The AutoCount server:** the member, trip code, report and supplier invoice chains all pass through it.
4. **Google Drive:** it carries every file between the two machines.
5. **The member lock:** member core, member removals and XT till status take turns to write members in AutoCount. If one holds the lock, the others wait for their next run.

## Checking a problem quickly

1. Is there a heartbeat email from 07:00 today? If not, start with the server PC and n8n.
2. Is there an email whose subject starts with the job's name in brackets, for example `[ Stock Export ]` or `[ Daily Health ]`? It names the problem and the next step ([all the names](email_subjects.md)).
3. No email but old figures? Open `latest_manifest.json` in the report's Drive folder and read its as-of time ([how fresh each file should be](autocount2-automation/AC2_DATA_GUIDE.md#rules-for-reading)).
4. Then open that job's runbook above.
