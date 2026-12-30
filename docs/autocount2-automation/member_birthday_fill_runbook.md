# Birthday month fill runbook: empty Shopify birthday months from AutoCount

Tool: `directlocal/xb_member_birthday_fill.py`. It fills an **empty** Shopify birthday month (`membership.birthday_month`) from the birth date in AutoCount, for customers already linked to an active member.

It is a one-off, run by hand on the AutoCount VM. It has no schedule. Nothing in this file is live until the owner approves the live steps in section 6.

## 1. What it does and never does

- **Reads** the two link ledgers (member sync and member core, read only), the AutoCount member list (`sync-member-scan`, read only) and the birthday field of each linked customer.
- **Writes** one thing: the English month name into `membership.birthday_month`, and only when that field does not exist.
- **Never changes a month that is there.** Every write carries `compareDigest: null`, so Shopify itself refuses it when any value exists, also one typed after the tool read the field.
- **Never writes to AutoCount.** Its AutoCount client can start one operation, the member read.
- **Never fills the same customer twice.** If a filled month is later undone, or cleared by a person, it stays empty (`held_filled_before`). The one exception is a lost answer, see section 7.
- **Never prints** a name, phone, email, customer ID, month or birth date. Output has codes, counts, keyed refs (`c-...`) and member numbers masked to the last 3 characters.

## 2. Which customers get a month

All of these must be true:

1. The customer has exactly one clean link to one AutoCount member, by the same rule as the member tags tool.
2. That member is type `MEMBER`, active, and not past the expiry date (Singapore date).
3. AutoCount has a birth date. A date before 1 January 1901 is an AutoCount placeholder and counts as no date. Only the month matters, so a date in the future (a wrong year typed by staff) still gives its month. The member sync decides this in one shared rule (`birthday_metafield_value`), and this tool only uses it.
4. The field does not exist in Shopify.

| State | Dry run | `run --apply` | `undo --apply` |
|---|---|---|---|
| Field empty, good date | `would_fill` | write, read back: `filled` | removed only if the value is still ours: `undone` |
| Field has any value | `month_present` | not touched | not touched: `undo_value_changed` |
| No date, or a placeholder | `dob_missing`, `dob_placeholder`, `dob_unreadable` | not touched | nothing to undo |
| Link conflict, or a link that was voided or undone in one of the two ledgers | `link_conflict_customer`, `link_conflict_member`, `link_voided_or_undone` | not touched | not touched: `undo_link_not_clean` |
| Not an active, in-date `MEMBER` | `member_not_member`, `member_inactive`, `member_expired` and similar | not touched | removed only if still ours |
| Customer gone | `customer_not_found` | not touched | not touched |
| Answer unknown (timeout) | `write_unresolved` | never sent again; settled by reading | refused until settled: `undo_refused_unsettled` |

"Still ours" means the same month, type, created time and updated time as the write in the tool's ledger. Any later save by anyone, also of the same month, makes the value theirs.

## 3. Commands

```
python directlocal\xb_member_birthday_fill.py check-config --config <config>   # no network, no ledger
python directlocal\xb_member_birthday_fill.py init         --config <config>   # once: makes the ledger
python directlocal\xb_member_birthday_fill.py run          --config <config>   # dry run: counts only
python directlocal\xb_member_birthday_fill.py run          --config <config> --apply --max 5
python directlocal\xb_member_birthday_fill.py settle       --config <config>   # settles unknown answers by reading
python directlocal\xb_member_birthday_fill.py status       --config <config>
python directlocal\xb_member_birthday_fill.py undo         --config <config> --all            # dry run
python directlocal\xb_member_birthday_fill.py undo         --config <config> --run <run_id> --apply
python directlocal\xb_member_birthday_fill.py undo         --config <config> --ref <c-ref> --apply
```

Exit codes: 0 clean; 2 refused (nothing written); 3 finished with alerts, or stopped early.

`run` and `undo` print `status`, `command`, `mode`, `run_id`, `counts`, `alerts`, `refs` and `stopped`. In a `run`, `linked_customers` is the total, and each of those customers is in exactly one class.

## 4. Settings

One private JSON file outside the repository. Replace `store_gid` and `shop_domain` with the values in the member core's live settings, and the paths with the real ones on the VM.

```json
{
  "schema": "xb.directlocal.member_birthday_fill.config.v1",
  "state_root": "C:\\XB\\xb268-member-birthday-fill-live",
  "autocount_book": "AED_XBOUNDARIES",
  "member_sync_state_root": "C:\\XB\\xb155-member-sync-live",
  "member_core_state_root": "C:\\XB\\xb268-member-benefits-live",
  "ac2_credential_target": "XB-AC2-MemberSync",
  "ac2_login_mode": "owner_shared",
  "shopify": {
    "store_gid": "gid://shopify/Shop/1",
    "shop_domain": "example.myshopify.com",
    "api_version": "2026-10",
    "auth": {
      "method": "client_credentials",
      "client_id_env": "XB_SHOPIFY_IMPORT_CLIENT_ID",
      "client_secret_env": "XB_SHOPIFY_IMPORT_CLIENT_SECRET"
    },
    "token_cache": "none"
  },
  "fill_write_enabled": false,
  "undo_write_enabled": false,
  "max_writes_per_call": 5,
  "max_writes_per_hour": 60
}
```

- **State folder:** its own private folder, shared with no other tool (`birthday_state_root_shared`).
- **Shopify app:** the member import app, with exactly `read_customers` and `write_customers`. Any other set of scopes is refused. Fix the app, never the code. The token is never saved to disk.
- **Caps:** at most `max_writes_per_call` sends in one call (1 to 100) and `max_writes_per_hour` in any 60 minutes (1 to 300). Fills and removals share both. `--max` can only lower the call cap.

## 5. Stopping, unknown answers and undo

- **Stop:** create a file named `STOP` in the state folder. It is checked before each write. Remove it to go on.
- **The tool stops itself** at the first `write_uncertain`, `read_back_mismatch` or `shopify_user_error`, or any failed read. Find out why before the next call.
- **Unknown answer:** the tool never sends that write again on its own. The next `run --apply`, or `settle`, reads the field. If the month was made at that moment and not saved again since, it is recorded as ours. If someone has saved the field since, also with the same month, it is theirs: `undo` leaves it alone, and the tool never fills that customer again. If the field is still empty after 10 minutes, the write is recorded as not written, and a later run may fill it.
- **What settling prints** (`settle`, and the start of `run --apply`):

  | Code | Meaning | What to do |
  |---|---|---|
  | `write_settled_done` | The write landed (a fill), or our month is gone (an undo) | Nothing |
  | `write_settled_not_written` | The write never landed, or the customer is gone | Nothing. A later run may try again |
  | `write_settled_other_value` | The field holds a month that a person saved, so it is theirs. `refs` names the customer (`c-...`) and the last 3 characters of the member number | Check the month if you are undoing: `undo` leaves it, so clear it by hand if it must go |
  | `write_unresolved` | Still unknown, under 10 minutes old | Run `settle` again after 10 minutes |

  To find the customers behind `write_settled_other_value`, now or later, list them from the ledger on the VM (read only). The output is private: customer IDs and member numbers. Never paste it into a ticket, PR or chat.

  ```powershell
  $ledger = "<state_root>\member_birthday_fill.sqlite3"
  python -c "import sqlite3, sys, pathlib; c = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True); print(c.execute('SELECT customer_gid, member_no, created_at FROM month_writes WHERE code = ?', ('other_value_found',)).fetchall())" $ledger
  ```

- **To undo:**
  1. Set `fill_write_enabled` to false and `undo_write_enabled` to true.
  2. Remove the `STOP` file, if there is one.
  3. Run `settle`, then `undo` without `--apply`, and check the counts.
  4. Run the same `undo` with `--apply`. Repeat until `would_undo` is 0.
- **Undo the month before you undo a link.** The tool does not touch a customer whose link is no longer clean. If the link is already gone, clear the month by hand in the Shopify admin.
- **One small gap:** Shopify's delete has no "only if unchanged" check. The tool reads the field again right before each delete, so only a value saved in that short moment could be lost. Do not run `undo` while staff are editing birthdays.

## 6. Live steps (each needs the owner's OK)

| Step | What | Check, or stop if |
|---|---|---|
| 1 | Pull the merged commit on the VM. Make the settings file with both switches false. Run `check-config`, then `init`. | Any exit code 2 |
| 2 | Dry run. Compare `would_fill` with the count in the plan. | `linked_customers` is far from the number of links; many `dob_placeholder` or `member_not_found` |
| 3 | Set `fill_write_enabled` to true. Run `run --apply --max 5`. Open the 5 customers in the admin. | A wrong month, an alert, or `filled` is not 5 |
| 4 | Raise `max_writes_per_call` if wanted, then repeat `run --apply` until `would_fill` is 0. | Any alert or `stopped` |
| 5 | Set `fill_write_enabled` back to false. Final dry run. | `would_fill` is not 0 |

**What customers may notice:** the member tags tool reads this field. If its birthday tag is switched on, a member whose filled month is the current month gets the `member-bday-month` tag on its next run, and with it any birthday offer tied to that tag. Check the tag switch before step 3.

## 7. Known limits

- The tool uses the VM's clock for "today" and for settling, and does not compare it with the AutoCount server's clock. Check the VM's date before step 3.
- After an unknown answer, the same month first saved by someone else within 10 minutes of our send looks the same as ours, and is recorded as ours. Nothing changes in Shopify, but a later `undo` would remove it.
- If our write landed without an answer and a person cleared the month before it was settled, the field looks as if we never wrote it, and a later run fills it. Run `settle` before anyone edits that customer.
- After an unknown answer, a month counts as ours only if Shopify gives it the same created and updated time. If Shopify ever gave a new month two different times, `undo` would leave it alone and it would have to be cleared by hand.
- A write that Shopify refused (`shopify_user_error`) is not tried again for that customer (`held_rejected`). Set that month by hand.
- The ledger `member_birthday_fill.sqlite3` holds customer IDs, member numbers and the months written. It stays in the private state folder.

## 8. Shopify facts (shopify.dev, Admin GraphQL 2026-10, read 22 December 2026)

- [`metafieldsSet`](https://shopify.dev/docs/api/admin-graphql/2026-10/mutations/metafieldsSet): with `compareDigest` null it creates only when no value exists; otherwise it answers `STALE_OBJECT` and changes nothing.
- [`metafieldsDelete`](https://shopify.dev/docs/api/admin-graphql/2026-10/mutations/metafieldsDelete): takes owner, namespace and key. It has no compare field.
