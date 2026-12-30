# The AR AP Tracker and AP Approvals pages

**Status:** both pages are live in this design since 24 Dec 2026.

Two private claude.ai pages for accounts, in the dashboards' shared design. They only show and record what is
described here; the AR/AP export and the AP approvals automation do the rest.

| Page | Source | Reads | Writes |
|---|---|---|---|
| AR AP Tracker | `dashboards/arap_tracker/arap_tracker.html` | The hourly AR/AP file, found in the viewer's Google Drive | The start dates and the notes, in the page's own database |
| AP Approvals | `dashboards/ap_approvals/approval_page.html` | The `AP approvals` Sheet, found in the viewer's Google Drive | One approve or undo cell, one code cell of a waiting bill, or one supplier-table row, as the viewer |

Neither source holds a customer, supplier, document, amount or Sheet id.

## AR AP Tracker

- **Money in** and **Money out:** what is owed, how long it has been owed (by month as AutoCount counts it, by days late
  or by days old), when it falls due (by week or day by day) and each customer or supplier. Press a name for its
  documents and notes. The filter bar picks one customer or supplier, and can leave the online shop out of every total.
- **Notes:** the follow-ups that are due, then every note. The filters choose the side, the account and open or settled.
- **Start dates:** count only documents from a date, per side. Saving is for the page's owner.
- Every view says how old the file is, and warns when it is late, too old or from before a failed run.
- **Ask Claude** answers from the page's own figures. Notes are never sent. Its rules are private: the `askRules` slot is
  empty in this repository and is filled at publish. With an empty slot Ask Claude is off and says so.

## AP Approvals

- **To approve:** bills with no matching supplier first, then the waiting invoices, each with **Approve**.
  **Approve all** takes only the invoices on screen. When a filter hides others that are ready to approve, the page and
  the confirmation both say how many, and those are left as they are. It takes the rows as they were drawn, so a page
  left open past midnight, when a due date moves to another filter, still approves only what it shows. An invoice marked
  "Number over 30 characters: key by hand" says **Do not approve** instead of the button, and is left out and not counted.
- When the supplier table or the AutoCount lists cannot be read (a tab is missing or a header was renamed), no bill can be
  approved or have its codes changed. Consignment invoices go on. The page checks both again before it writes to a bill.
- **Posted** (with **Undo**, and the reason when an undo was refused), **Held and other**, and **Supplier table**.
- The confirmation's button works half a second after the box opens, so a double tap on a phone never confirms.
- The approval rules, the checks before each write and what happens after a tick are in the
  [AP approvals runbook](ap_approvals.md).

## Shared parts, building and tests

- Both pages take their look from `dashboards/shared/`: `xb_dash_top.*` (band and tabs), `xb_ap_pages.css`, `xb_look.css`,
  `xb_headings.css` (how titles and headings look, the same as on the Hub), `xb_filterbar.js` and `xb_columns.js`; the tracker also takes `xb_ask.js`. The sources hold `EMBED` lines for them.
- Fill the lines before publishing: `python scripts/dashboard_embed.py <page> --out <folder outside the repository>/index.html`.
  The publish and undo steps are kept in the private store.
- Tests, in headless Chrome on made-up data: `tests/test_arap_tracker_page.py` and `tests/test_ap_approval_page.py`. The
  `*_page_before.fake.fixture` files hold what the pages showed and wrote before the shared design. A change to a figure, a
  message or a saved document fails there: update them only when that change is the purpose.
