"""Build the sales margin outputs from the AutoCount sales line dataset (#246).

Reads one or more line files (CSV or CSV.GZ, oldest first) written by the read-only VM extract,
and writes, under --out-dir:

  finance/sales_margin_feed.json                       the dashboard feed (cost and margin: finance only)
  finance/sales_margin_feed.json.gz                    the same feed bytes, gzipped (readers try it first)
  finance/sales_item_days.json.gz                      per day x channel x item sales, cost and fees (finance only)
  finance/sales_order_lines.json.gz                    the documents behind it off the marketplace, with cost (finance only)
  finance/<YYYY-MM>/Mkp Margin <Mon YY> - with totals.xlsx       Kar Han's margin workbook
  finance/<YYYY-MM>/Mkp Expenses <Mon YY> - with platform.xlsx   Kar Han's expenses workbook
  sales/sales_lines_<YYYY-MM>.csv                      all sales lines, no cost
  sales/marketplace_deductions_<YYYY-MM>.csv           marketplace vouchers and fees per document, no cost
  sales/marketplace_held_orders.csv                    orders Unicart+ has not posted (only with --pending-orders)
  sales/store_sales_week_ending_<YYYY-MM-DD>.xlsx      the last complete Monday-Sunday week, no cost

It changes nothing anywhere else: no AutoCount, Drive or network access. Prints a JSON summary.
Exit 0 = built; exit 2 = a hard error (`failure_class` in the JSON), nothing trustworthy written.

Usage:
  python scripts/sales_margin_build.py --settings config/sales_margin.example.json \
      --lines lines_2026-10.csv --lines lines_2026-11.csv --out-dir out \
      [--as-of 2026-12-01T09:00:00] [--pending-orders unicart_status.csv] [--previous-feed feed.json]
      [--changed-since-final changed.json] [--item-brands item_brands.json]
      [--cost-not-followed cost_not_followed.json]

Runbook: docs/autocount2-automation/sales_margin_runbook.md
"""

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from csv_safety import safe_csv_row  # noqa: E402
import sales_margin_model as model  # noqa: E402
import sales_margin_outputs as outputs  # noqa: E402

FEED_SCHEMA = "xb.ac2.sales_margin_feed"
FEED_VERSION = 1
FEED_NAME = "sales_margin_feed.json"
FEED_GZ_NAME = FEED_NAME + ".gz"
MAX_WEEKS_IN_FEED = 8
COST_NOTE_LIMIT = 400  # characters, as in the settings
NOT_FOLLOWED_POINTS = Decimal("0.05")  # the note names a month whose margin could be off by more than this


def money(value):
    return None if value is None else float(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def dollars(value):
    amount = money(value)
    return f"{'-' if amount < 0 else ''}S${abs(amount):,.2f}"


def rate(value):
    return None if value is None else round(value, 6)


def read_csv_file(path):
    raw = Path(path).read_bytes()
    if str(path).lower().endswith(".gz"):
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    rows = list(reader)
    return reader.fieldnames, rows, hashlib.sha256(raw).hexdigest()


class SalesMarginBuild:
    """One build run: owns the inputs it read and writes every output under out_dir."""

    def __init__(self, settings, out_dir, as_of, data_from=None):
        self.settings = settings
        self.out_dir = Path(out_dir)
        self.as_of = as_of
        self.data_from = data_from
        self.inputs = []
        self.pending = None
        self.pending_input = None
        self.previous = None
        # {month: {...}} from the extract: documents changed in AutoCount after a kept (Final)
        # month was last read. Shown, never acted on: re-reading needs an owner OK.
        self.changed_since_final = {}
        self.item_list, self.item_list_input = {}, None
        self.not_followed, self.estimates_jumped = {}, False
        self.receipts = None  # {till receipt number: (AutoCount's day, day rung or None)}, once the ring times are read
        self.delivered = None

    # -- inputs ---------------------------------------------------------------------------
    def read_lines(self, paths):
        files, seq = [], 0
        for path in paths:
            header, rows, sha = read_csv_file(path)
            lines = model.parse_lines(rows, header, Path(path).name, start_seq=seq)
            seq += len(lines)
            files.append(lines)
            self.inputs.append({"name": Path(path).name, "sha256": sha, "rows": len(lines)})
        self.lines = model.merge_files(files)
        if not self.lines:
            raise model.BuildError("no_lines", "the line files hold no rows")

    def read_pending(self, path):
        header, rows, sha = read_csv_file(path)
        self.pending = model.parse_pending_orders(rows, header, self.settings, Path(path).name)
        self.pending_input = {"name": Path(path).name, "sha256": sha, "rows": len(rows)}

    def read_previous_feed(self, path):
        try:
            prev = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise model.BuildError("previous_feed", f"cannot read the previous feed: {exc.__class__.__name__}")
        if not isinstance(prev, dict) or prev.get("schema") != FEED_SCHEMA or prev.get("version") != FEED_VERSION:
            raise model.BuildError("previous_feed", "the previous feed has another schema or version")
        self.previous = {m["month"]: m for m in prev.get("months", [])}

    def read_changed_since_final(self, path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise model.BuildError("arguments", f"cannot read --changed-since-final: {exc.__class__.__name__}")
        if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
            raise model.BuildError("arguments", "--changed-since-final must map months to objects")
        self.changed_since_final = data

    def read_item_brands(self, path):
        try:
            body = Path(path).read_bytes()
            data = json.loads(body.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise model.BuildError("arguments", f"cannot read --item-brands: {exc.__class__.__name__}")
        if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
            raise model.BuildError("arguments", "--item-brands must map item codes to brands")
        self.item_list = data
        self.item_list_input = {"name": Path(path).name, "sha256": hashlib.sha256(body).hexdigest(), "rows": len(data)}

    def read_cost_not_followed(self, path):
        """{"estimates_jumped": bool, "months": {month: {"not_followed": S$, "could_be_off": S$}}} from the extract."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.estimates_jumped = data["estimates_jumped"] is True
            self.not_followed = {month: {k: Decimal(entry[k]) for k in ("not_followed", "could_be_off")}
                                 for month, entry in data["months"].items()}
        except (OSError, ValueError, ArithmeticError, KeyError, TypeError, AttributeError) as exc:
            raise model.BuildError("arguments", f"cannot read --cost-not-followed: {exc.__class__.__name__}")

    def read_till_times(self, path):
        """{till receipt number: when it was rung} from the extract. Read after the lines."""
        try:
            times = {number: datetime.fromisoformat(at) for number, at in json.loads(Path(path).read_text(encoding="utf-8")).items()}
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise model.BuildError("arguments", f"cannot read --till-times: {exc.__class__.__name__}")
        self.lines, self.receipts = model.on_ring_day(self.lines, times)

    def read_delivered(self, path):
        """[{"month", "location", "debtor_code", "units"}] from the extract: delivered and not yet invoiced."""
        try:
            self.delivered = [(d["month"], d["location"], d["debtor_code"], Decimal(d["units"]))
                              for d in json.loads(Path(path).read_text(encoding="utf-8"))]
        except (OSError, ValueError, ArithmeticError, KeyError, TypeError) as exc:
            raise model.BuildError("arguments", f"cannot read --delivered: {exc.__class__.__name__}")

    # -- run ------------------------------------------------------------------------------
    def run(self):
        s = self.settings
        self.channel, self.members = model.assign_views(self.lines, s)
        self.kinds, self.warnings = model.classify_lines(self.lines, s)
        self.shares = model.share_discounts(self.lines, self.kinds)
        model.check_credit_note_signs(self.lines, self.kinds)
        market_view = next(v for v in s.views if v.allocate)
        self.market_channel = market_view.name
        market_lines = self.members.get(market_view.name, [])
        self.docs = model.build_documents(market_lines, s, self.kinds)
        for doc in self.docs.values():
            if not doc.order_id:
                raise model.BuildError("missing_order_id", f"{doc.doc_no}: marketplace document has no Order ID")
        self.allocation = model.allocate(self.docs)
        self._check_allocation_totals()
        self.brands = model.item_brands(self.lines, s.placeholder_item_codes, self.item_list)
        self.groups, unmatched = {}, defaultdict(set)
        for l in self.lines:
            group, matched = model.customer_group_of(l, self.channel[l.seq], s)
            self.groups[l.seq] = group
            if matched is False:
                unmatched["customers"].add(l.debtor_code)
                unmatched["documents"].add(l.doc_key)
        self.unmatched_customers = len(unmatched["customers"])
        if self.unmatched_customers:
            # Counts only: never a customer code or name in a warning.
            self.warnings.append(
                f"{self.unmatched_customers} customer(s) on {len(unmatched['documents'])} document(s) are not in "
                f"customer_groups.debtor_codes: counted as {s.customer_groups['default_group']}; add them to the list")
        first = min(l.doc_date for l in self.lines)
        if self.data_from is None:
            self.data_from = first.replace(day=1)
        elif first < self.data_from:
            # The per-day file counts days from data_from: a line before it has no valid day.
            raise model.BuildError("arguments", "--data-from is after the first line's date")

        finance = self.out_dir / "finance"
        sales = self.out_dir / "sales"
        finance.mkdir(parents=True, exist_ok=True)
        sales.mkdir(parents=True, exist_ok=True)
        months = sorted({d.month for d in self.docs.values()})
        self.cost_added = self._cost_added()
        month_entries = [self._month(m, finance) for m in months]
        stores = self._stores(sales)
        written = self._sales_csvs(sales)
        feed = {
            "schema": FEED_SCHEMA,
            "version": FEED_VERSION,
            "built_at": datetime.now().replace(microsecond=0).isoformat(),
            "as_of_local": self.as_of.isoformat(),
            "data_from": self.data_from.isoformat(),
            "settings_digest": s.digest,
            "inputs": {"lines": self.inputs, "pending_orders": self.pending_input, "item_brands": self.item_list_input},
            "platforms": s.platform_names,
            "months": month_entries,
            "stores": stores,
            "location_views": self._location_views(),
            "customer_groups": self._customer_groups(),
            "till_days": self._till_days(),
            "delivered_not_invoiced": self._delivered(),
            "placeholder_items": self._placeholder_items(),
            "cost_added": [{"month": m, "all_channels": money(e["all"]), "platforms": {p: money(v) for p, v in e["platforms"].items()},
                            "not_followed": money(e["not_followed"]), "points_at_most": rate(float(e["points"]))}
                           for m, e in self.cost_added.items()],
            "notes": [
                "Sales are ex-GST and net of vouchers and discounts; credit notes are included in their own month.",
                "Item and brand margins share each document's vouchers and fees pro rata to SubTotal; cost never moves.",
                "Marketing spend outside AutoCount is not included.",
            ],
        }
        cost_note = self._with_settings_note(self._overseas_note())
        if cost_note:
            # Shown by every reader beside a margin; absent when there is nothing to say.
            feed["cost_note"] = cost_note
        feed_path = finance / FEED_NAME
        feed_body = json.dumps(feed, indent=1, ensure_ascii=False).encode("utf-8")
        feed_path.write_bytes(feed_body)
        # The same bytes gzipped (5-6 MB -> well under 1 MB): readers try the .gz first and fall
        # back to the .json, which stays (readers before writers).
        (finance / FEED_GZ_NAME).write_bytes(gzip.compress(feed_body, compresslevel=9, mtime=0))
        item_days, order_lines = self._item_days(finance, month_entries)
        return {
            "status": "success",
            "as_of_local": self.as_of.isoformat(),
            "months": months,
            "feed": str(feed_path),
            "item_days": item_days,
            "order_lines": order_lines,
            "workbooks": [e["workbooks"] for e in month_entries],
            "sales_files": written,
            "status_by_month": {e["month"]: {p: e["status"][p]["reason"] for p in e["status"]} for e in month_entries},
            "customer_group_unmatched": self.unmatched_customers,
            "placeholder_item_lines": len(feed["placeholder_items"]),
            "warnings": list(self.warnings),
        }

    def _check_allocation_totals(self):
        """Every cent of every voucher and fee lands on a product line or in "unallocated"."""
        docs = self.docs.values()
        discounts = sum((d.total("discount") for d in docs), model.ZERO)
        fees = sum((d.total("fee") for d in docs), model.ZERO)
        got_d = sum((r.discount_share for r in self.allocation.products), model.ZERO)
        got_f = sum((r.fee_share for r in self.allocation.products), model.ZERO)
        got_d += sum((u["discounts"] for u in self.allocation.unallocated), model.ZERO)
        got_f += sum((u["fees"] for u in self.allocation.unallocated), model.ZERO)
        if got_d != discounts or got_f != fees:
            raise model.BuildError("allocation_mismatch", "allocated deductions do not add up to the documents")

    # -- goods from overseas suppliers ------------------------------------------------------
    def _cost_added(self):
        """Per month: what was added to AutoCount's cost, and how far the cost that could not be followed to a receipt
        could move the margin of all channels, in points at most."""
        months = {m: {"all": model.ZERO, "sales": model.ZERO, "platforms": dict.fromkeys(self.settings.platform_names, model.ZERO)}
                  for m in sorted({l.month for l in self.lines})}
        for l in self.lines:
            entry = months[l.month]
            entry["all"] += l.overseas_part
            if self.kinds[l.seq] != "fee":
                entry["sales"] += l.subtotal
            if l.doc_key in self.docs:
                entry["platforms"][self.docs[l.doc_key].platform] += l.overseas_part
        for month, entry in months.items():
            loose = self.not_followed.get(month, {})
            entry["not_followed"] = loose.get("not_followed", model.ZERO)
            entry["points"] = 100 * loose.get("could_be_off", model.ZERO) / entry["sales"] if entry["sales"] > 0 else model.ZERO
        return months

    def _overseas_note(self):
        """The line beside every margin, or nothing when no cost was added."""
        jumped = ("Many sales could not be followed this time, as happens while AutoCount's costs are being corrected, "
                  "so margins can read too high.")
        if not any(money(e["all"]) for e in self.cost_added.values()):
            return jumped if self.estimates_jumped else ""
        long = lambda m: f"{outputs.month_labels(m)[2]} {m[:4]}"  # noqa: E731
        first, last = min(self.cost_added), max(self.cost_added)
        note = ("Goods from overseas suppliers are at the supplier's full price. AutoCount's own stock cost is lower, by "
                f"{dollars(self.cost_added[last]['all'])} in {long(last)}")
        if first != last:
            note += f" and {dollars(sum(e['all'] for e in self.cost_added.values()))} since {long(first)}"
        note += ", all channels."
        if self.estimates_jumped:
            return f"{note} {jumped}"
        return note + self._not_followed_note(COST_NOTE_LIMIT - len(note), long)

    def _not_followed_note(self, room, long):
        """The months whose margin could be off by more than NOT_FOLLOWED_POINTS: the newest ones that fit."""
        loose = [(m, e) for m, e in self.cost_added.items() if e["points"] > NOT_FOLLOWED_POINTS]
        for start in range(len(loose) - 1):
            text = " Some cost could not be followed to a receipt, so margins could be off by up to: " + ", ".join(
                f"{outputs.month_labels(m)[1]} {e['points']:.2f} points ({dollars(e['not_followed'])})"
                for m, e in loose[start:]) + "."
            if len(text) <= room:
                return text
        if not loose:
            return ""
        month, e = loose[-1]
        return (f" In {long(month)}, {dollars(e['not_followed'])} of cost could not be followed to a receipt, so its "
                f"margin could be off by up to {e['points']:.2f} points.")

    def _workbook_note(self, month):
        """The same for one month's workbooks, whose cost is the marketplace's only."""
        added = self.cost_added[month]["platforms"]
        if not any(money(v) for v in added.values()):
            return ""
        parts = " and ".join(f"{dollars(v)} ({p})" for p, v in added.items())
        return f"Local Total Cost is {parts} above AutoCount's own, for goods from overseas suppliers."

    def _with_settings_note(self, note):
        """The settings' own note first. When both do not fit one line, the settings' note stays out and a warning says so."""
        own = self.settings.cost_note
        both = " ".join(part for part in (own, note) if part)
        if len(both) <= COST_NOTE_LIMIT:
            return both
        text = "cost_note in the settings left no room for the note on goods from overseas suppliers, so it is not shown: shorten it"
        if text not in self.warnings:
            self.warnings.append(text)
        return note

    # -- months ---------------------------------------------------------------------------
    def _month(self, month, finance):
        s = self.settings
        platforms = s.platform_names
        month_dir = finance / month
        month_dir.mkdir(parents=True, exist_ok=True)
        margin_name, expenses_name = outputs.workbook_names(month)
        cost_note = self._with_settings_note(self._workbook_note(month))
        margin = outputs.margin_workbook(month_dir / margin_name, self.docs, month, platforms, cost_note)
        expenses = outputs.expenses_workbook(month_dir / expenses_name, self.docs, month, platforms,
                                             margin["totals"], cost_note)
        figures = {p: model.platform_month_figures(self.docs, p, month) for p in platforms}
        # The workbooks and the feed must agree to the cent (they are built from the same lines).
        for p in platforms:
            t = margin["totals"][p]
            if t["subtotal"] != figures[p]["sales"] or t["cost"] != figures[p]["cost"]:
                raise model.BuildError("workbook_mismatch", f"{month} {p}: workbook totals differ from the feed")
            after = expenses["profit_after"][p]["profit"]
            if after != figures[p]["profit_after_fees"]:
                raise model.BuildError("workbook_mismatch", f"{month} {p}: profit after fees differs")

        status, held = {}, {}
        for p in platforms:
            rule = s.final_rules[p]
            pending = self._pending_for(p)
            st = model.month_status(self.docs, p, month, self.as_of, rule, pending)
            status[p] = self._sticky_status(month, p, st)
            if rule["rule"] == "settlement":
                held[p] = self._held_json(model.held_orders(
                    pending, p, month, self.as_of, s.pending_orders.get("amount_basis"),
                    rule["final_on_day_of_month_after_next"]))

        whole = self._whole(figures)
        items, brands = self._items_and_brands(month)
        return {
            "month": month,
            "label": outputs.month_labels(month)[1],
            "status": status,
            "platforms": {p: self._figures_json(figures[p]) for p in platforms},
            "whole": whole,
            "fee_items": self._item_breakdown(month, "fee"),
            "discount_items": self._item_breakdown(month, "discount"),
            "held_orders": held,
            "unallocated": self._unallocated(month),
            "items": items,
            "brands": brands,
            "orders": self._orders(month),
            "issues": self._issues(month),
            "workbooks": {"margin": margin_name, "expenses": expenses_name},
            # None when the month was read this run (nothing to compare); else the extract's count
            # of documents changed in AutoCount after the month's lines were last read, and under
            # "cost" how far AutoCount's cost of the month has moved since then.
            "changed_since_final": self.changed_since_final.get(month),
        }

    def _pending_for(self, platform):
        if self.pending is None or self.settings.pending_orders.get("platform") != platform:
            return None
        return self.pending

    def _sticky_status(self, month, platform, st):
        st = dict(st)
        st["fingerprint"] = model.month_fingerprint(self.docs, platform, month)
        st["final_since"] = None
        st["restated"] = []
        prev = ((self.previous or {}).get(month) or {}).get("status", {}).get(platform)
        if prev:
            st["restated"] = list(prev.get("restated") or [])
            if prev.get("state") == "final":
                # Final stays final. A later change is shown as "restated", never a new provisional.
                st["state"] = "final"
                st["reason"] = "Final"
                st["reasons"] = []
                st["final_since"] = prev.get("final_since")
                if prev.get("fingerprint") != st["fingerprint"]:
                    st["restated"].append({
                        "detected_at": self.as_of.isoformat(),
                        "previous_fingerprint": prev.get("fingerprint"),
                    })
        if st["state"] == "final" and not st["final_since"]:
            st["final_since"] = self.as_of.date().isoformat()
        return st

    @staticmethod
    def _figures_json(f):
        out = {}
        for key, value in f.items():
            if key == "no_fee_orders":
                out[key] = {"count": value["count"], "value": money(value["value"]),
                            "pct_of_sales": rate(value["pct_of_sales"])}
            elif key in ("orders", "documents"):
                out[key] = value
            elif key.startswith("margin") or key.endswith("pct_of_sales"):
                out[key] = rate(value)
            else:
                out[key] = money(value)
        return out

    def _whole(self, figures):
        keys = ("sales", "discounts", "cost", "profit_before_fees", "fees", "profit_after_fees")
        tot = {k: sum((figures[p][k] for p in figures), model.ZERO) for k in keys}
        orders = sum(figures[p]["orders"] for p in figures)
        return {
            "orders": orders,
            **{k: money(v) for k, v in tot.items()},
            "margin_before_fees": rate(model.ratio(tot["profit_before_fees"], tot["sales"])),
            "fees_pct_of_sales": rate(model.ratio(-tot["fees"], tot["sales"])),
            "margin_after_fees": rate(model.ratio(tot["profit_after_fees"], tot["sales"])),
        }

    def _item_breakdown(self, month, kind):
        sums = defaultdict(lambda: defaultdict(lambda: model.ZERO))
        for d in self.docs.values():
            if d.month != month:
                continue
            for l in d.of_kind(kind):
                sums[l.item_description][d.platform] += l.subtotal
        rows = []
        for name in sorted(sums, key=lambda k: (sum(sums[k].values(), model.ZERO), k)):
            rows.append({
                "name": name,
                "by_platform": {p: money(v) for p, v in sums[name].items()},
                "total": money(sum(sums[name].values(), model.ZERO)),
            })
        return rows

    @staticmethod
    def _held_json(held):
        held = dict(held)
        held["value"] = money(held["value"])
        held["orders"] = [dict(o, amount=money(o["amount"])) for o in held["orders"]]
        return held

    def _unallocated(self, month):
        out = defaultdict(lambda: {"discounts": model.ZERO, "fees": model.ZERO, "documents": 0})
        for u in self.allocation.unallocated:
            if u["month"] == month:
                b = out[u["platform"]]
                b["discounts"] += u["discounts"]
                b["fees"] += u["fees"]
                b["documents"] += 1
        return {p: {"discounts": money(b["discounts"]), "fees": money(b["fees"]), "documents": b["documents"]}
                for p, b in out.items()}

    def _items_and_brands(self, month):
        items, brands = {}, {}
        for r in self.allocation.products:
            if r.doc.month != month:
                continue
            line = r.line
            brand, source = self.brands[line.item_code]
            for bucket, key, extra in (
                (items, (r.doc.platform, line.item_code),
                 {"item_code": line.item_code, "description": line.item_description, "brand": brand}),
                (brands, (r.doc.platform, brand), {"brand": brand}),
            ):
                agg = bucket.setdefault(key, {
                    "channel": self.market_channel, "platform": r.doc.platform, **extra,
                    "units": model.ZERO, "orders": set(),
                    "gross": model.ZERO, "discount": model.ZERO, "cost": model.ZERO, "fees": model.ZERO,
                    "late_fees": model.ZERO, "giveaway_lines": 0,
                })
                agg["units"] += line.qty
                agg["orders"].add(r.doc.order_id)
                agg["gross"] += line.subtotal
                agg["discount"] += r.discount_share
                agg["cost"] += line.cost
                agg["fees"] += r.fee_share
                agg["late_fees"] += r.late_fee_share
                agg["giveaway_lines"] += 1 if "giveaway" in r.flags else 0
                agg["brand_source"] = source

        def finish(agg):
            net = agg["gross"] + agg["discount"]
            net_profit = net - agg["cost"]
            after = net_profit + agg["fees"]
            out = {k: v for k, v in agg.items() if k not in ("orders",)}
            out.update({
                "units": float(agg["units"]),
                "orders": len(agg["orders"]),
                "gross": money(agg["gross"]), "discount": money(agg["discount"]), "net_sale": money(net),
                "cost": money(agg["cost"]), "net_profit": money(net_profit),
                "net_margin": rate(model.ratio(net_profit, net)),
                "fees": money(agg["fees"]), "late_fees": money(agg["late_fees"]),
                "profit_after_fees": money(after), "margin_after_fees": rate(model.ratio(after, net)),
            })
            return out

        key = lambda x: (-x["net_sale"], x["platform"], x.get("item_code", x["brand"]))  # noqa: E731
        return (sorted((finish(a) for a in items.values()), key=key),
                sorted((finish(a) for a in brands.values()), key=key))

    def _orders(self, month):
        by_seq = {r.line.seq: r for r in self.allocation.products}
        targets = {i["doc"].doc_no: i["detail"] for i in self.allocation.issues if i["kind"] == "late_deductions"}
        unalloc = {u["doc"].doc_no: u["reason"] for u in self.allocation.unallocated}
        orders = {}
        for d in sorted(self.docs.values(), key=lambda d: (d.order_id, d.doc_date, d.doc_no)):
            if d.month != month:
                continue
            o = orders.setdefault(d.order_id, {
                "channel": self.market_channel, "order_id": d.order_id, "mp_order_id": d.mp_order_id,
                "platform": d.platform, "documents": []})
            # Any document of the order can give the number: a credit note of the invoice's day can come first and lack it.
            o["mp_order_id"] = o["mp_order_id"] or d.mp_order_id
            note = None
            if d.doc_no in targets:
                note = "deductions shared over " + ", ".join(targets[d.doc_no])
            elif d.doc_no in unalloc:
                note = "deductions unallocated: " + unalloc[d.doc_no]
            o["documents"].append({
                "doc_no": d.doc_no,
                "doc_type": d.doc_type,
                "date": d.doc_date.isoformat(),
                # [item_code, description, qty, gross, cost, discount_share, fee_share, late_fee_share]
                "products": [
                    [l.item_code, l.item_description, float(l.qty), money(l.subtotal), money(l.cost),
                     money(by_seq[l.seq].discount_share), money(by_seq[l.seq].fee_share),
                     money(by_seq[l.seq].late_fee_share)]
                    for l in d.of_kind("product")
                ],
                "discounts": [[l.item_description, money(l.subtotal)] for l in d.of_kind("discount")],
                "fees": [[l.item_description, money(l.subtotal)] for l in d.of_kind("fee")],
                "note": note,
            })
        return list(orders.values())

    def _issues(self, month):
        out = {"no_fee_orders": [], "unallocated": [], "giveaways": [], "mixed_sign": [], "late_deductions": []}
        today = self.as_of.date()
        pending_ids = {p.mp_order_id for p in (self.pending or []) if p.state == "pending"}
        # A no-fee order that also has a credit note was usually returned or cancelled (VM check
        # C9, 8 Dec 2026): flagged so Data checks can tell it from a real missing fee.
        credited = {(d.platform, d.mp_order_id) for d in self.docs.values() if d.doc_type == "CN" and d.mp_order_id}
        for p in self.settings.platform_names:
            rule = self.settings.final_rules[p]
            sel = [d for d in self.docs.values() if d.platform == p and d.month == month]
            for d, value in model.no_fee_invoices(sel):
                age = (today - d.doc_date).days
                if rule["rule"] == "date":
                    state = "information"
                elif age >= rule["accepted_exception_days"] and d.mp_order_id not in pending_ids:
                    state = "no fees after %d days: check with %s" % (rule["accepted_exception_days"], p)
                else:
                    state = "waiting for fees"
                out["no_fee_orders"].append({
                    "platform": p, "doc_no": d.doc_no, "order_id": d.order_id, "mp_order_id": d.mp_order_id,
                    "date": d.doc_date.isoformat(), "value": money(value), "age_days": age, "state": state,
                    "credit_note": (p, d.mp_order_id) in credited,
                })
        for i in self.allocation.issues:
            d = i["doc"]
            if d.month != month:
                continue
            entry = {"platform": d.platform, "doc_no": d.doc_no, "order_id": d.order_id, "date": d.doc_date.isoformat()}
            if i["kind"] == "giveaway":
                entry.update(item_code=i["line"].item_code, description=i["line"].item_description,
                             cost=money(i["line"].cost))
                out["giveaways"].append(entry)
            elif i["kind"] == "unallocated":
                u = next(u for u in self.allocation.unallocated if u["doc"] is d)
                entry.update(reason=i["detail"], discounts=money(u["discounts"]), fees=money(u["fees"]))
                out["unallocated"].append(entry)
            elif i["kind"] == "mixed_sign":
                out["mixed_sign"].append(entry)
            elif i["kind"] == "late_deductions":
                entry.update(shared_over=i["detail"])
                out["late_deductions"].append(entry)
        return out

    # -- per-item, per-day finance file and the documents behind it -----------------------
    def _item_days(self, finance, month_entries):
        """Write finance/sales_item_days.json.gz, checked against the lines to the cent, and the documents behind it."""
        channels = [v for v in self.settings.views if v.group == "channel"]
        names = [v.name for v in channels]
        group_names = [g["name"] for g in self.settings.customer_groups.get("groups", [])]
        items, rows, unallocated = outputs.item_day_rows(
            self.lines, self.kinds, self.channel, self.shares, self.allocation, self.market_channel, names,
            self.data_from, brands=self.brands, group_of=self.groups, group_names=group_names)
        self._check_item_days(rows, unallocated, names)
        statuses = {e["month"]: {p: {"state": st["state"], "reason": st["reason"]} for p, st in e["status"].items()}
                    for e in month_entries}
        channel_list = [{"name": v.name, "label": v.label} for v in channels]
        data = {
            **self._day_file_head(outputs.ITEM_DAYS_SCHEMA, outputs.ITEM_DAYS_VERSION, outputs.ITEM_DAYS_BASIS),
            "months": [{"month": m, "status": statuses.get(m, {})} for m in sorted({l.month for l in self.lines})],
            "channels": channel_list,
            # Appended (#246 L8-B): the groups a row's customer_group points at, and the channels
            # they split. Empty when the settings hold no customer groups.
            "customer_groups": list(self.settings.customer_groups.get("groups", [])),
            "customer_group_channels": list(self.settings.customer_groups.get("channels", [])),
            "item_fields": list(outputs.ITEM_FIELDS),
            "items": items,
            "row_fields": list(outputs.ROW_FIELDS),
            "rows": rows,
            "unallocated_fields": list(outputs.UNALLOCATED_FIELDS),
            "unallocated": unallocated,
        }
        self._write_gz(finance / outputs.ITEM_DAYS_NAME, data)
        self._order_lines(finance, names, group_names, channel_list, items, rows)
        return outputs.ITEM_DAYS_NAME, outputs.ORDER_LINES_NAME

    def _order_lines(self, finance, names, group_names, channel_list, items, rows):
        """Write finance/sales_order_lines.json.gz, once its documents add up to the per-item rows."""
        codes, documents, odd_numbers = outputs.order_documents(
            self.lines, self.kinds, self.channel, self.shares, self.allocation, self.market_channel, names,
            self.data_from, group_of=self.groups, group_names=group_names)
        off = outputs.order_lines_difference(codes, documents, items, rows, names.index(self.market_channel))
        if off:
            day, channel, code = off
            raise model.BuildError("order_lines_mismatch", f"{self.data_from + timedelta(days=day)} {names[channel]} {code}: "
                                                           "the documents do not add up to the item days")
        if odd_numbers:
            # Counts only: whatever was typed there is never repeated.
            self.warnings.append(f"{odd_numbers} Shopify document(s) have no Shopify order number (# and digits) in that "
                                 "field: left empty in the order lines file")
        self._write_gz(finance / outputs.ORDER_LINES_NAME, {
            **self._day_file_head(outputs.ORDER_LINES_SCHEMA, outputs.ORDER_LINES_VERSION, outputs.ORDER_LINES_BASIS),
            "channels": channel_list,
            "items": codes,
            "document_fields": list(outputs.DOCUMENT_FIELDS),
            "line_fields": list(outputs.LINE_FIELDS),
            "documents": documents,
        })

    def _day_file_head(self, schema, version, basis):
        return {
            "schema": schema,
            "version": version,
            # The run's as-of time, not the wall clock: the same input gives the same bytes, so the
            # extract skips an unchanged file.
            "built_at": self.as_of.isoformat(),
            "as_of_local": self.as_of.isoformat(),
            "data_from": self.data_from.isoformat(),
            "data_to": max(max(l.doc_date for l in self.lines), self.as_of.date()).isoformat(),
            "basis": basis,
        }

    @staticmethod
    def _write_gz(path, data):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        path.write_bytes(gzip.compress(body, compresslevel=9, mtime=0))

    def _check_item_days(self, rows, unallocated, names):
        """Rows + unallocated must equal every month and channel's lines: sales, discounts, fees and
        other charges exactly, and cost rounded per platform as the feed rounds it. A fee line is a
        marketplace fee only in the marketplace channel; elsewhere it is that channel's other charges."""
        want = defaultdict(lambda: {"sales": 0, "discounts": 0, "cost": 0, "fees": 0, "other_charges": 0})
        exact = defaultdict(lambda: {"sales": model.ZERO, "discounts": model.ZERO, "fees": model.ZERO,
                                     "other_charges": model.ZERO})
        cost = defaultdict(lambda: model.ZERO)
        market_docs = {(d.doc_type, d.doc_no): d.platform for d in self.docs.values()}
        for l in self.lines:
            channel, kind = self.channel[l.seq], self.kinds[l.seq]
            key = (l.month, names.index(channel))
            if kind == "fee":
                exact[key]["fees" if channel == self.market_channel else "other_charges"] += l.subtotal
                continue
            exact[key]["sales"] += l.subtotal
            if kind == "discount":
                exact[key]["discounts"] += l.subtotal
            cost[key + (market_docs.get(l.doc_key, ""),)] += l.cost
        for key, t in exact.items():
            want[key].update({k: outputs.to_cents(v) for k, v in t.items()})
        for (month, channel, _), value in cost.items():
            want[(month, channel)]["cost"] += outputs.to_cents(value)
        got = outputs.item_days_month_totals(rows, unallocated, self.data_from)
        for key in set(want) | set(got):
            if want[key] != got[key]:
                raise model.BuildError("item_days_mismatch", f"{key[0]} {names[key[1]]}: item days do not add up")

    # -- stores and sales files ------------------------------------------------------------
    def _complete_weeks(self):
        last_sunday = self.as_of.date() - timedelta(days=self.as_of.date().weekday() + 1)
        weeks = []
        end = last_sunday
        while end - timedelta(days=6) >= self.data_from:
            weeks.append((end - timedelta(days=6), end))
            end -= timedelta(days=7)
        return weeks  # newest first

    def _store_lines(self, view_name):
        return self.members.get(view_name, [])

    def _stores(self, sales_dir):
        s = self.settings
        views = [s.view(n) for n in s.weekly_report_views]
        weeks = self._complete_weeks()
        week_rows = []
        for start, end in weeks[:MAX_WEEKS_IN_FEED]:
            week_rows.append({
                "week_start": start.isoformat(), "week_end": end.isoformat(),
                "views": {v.name: self._store_json(outputs.store_week_figures(
                    self._store_lines(v.name), self.kinds, self.shares, start, end, s.top_n, self.brands))
                    for v in views},
            })
        months = sorted({l.month for v in views for l in self._store_lines(v.name)})
        month_rows = []
        for m in months:
            first, last = model.month_bounds(m)
            month_rows.append({"month": m, "views": {v.name: self._store_json(outputs.store_week_figures(
                self._store_lines(v.name), self.kinds, self.shares, first, last, s.top_n, self.brands))
                for v in views}})
        weekly_file = None
        if weeks and views:
            start, end = weeks[0]
            rows = []
            for v in views:
                lines = self._store_lines(v.name)
                this = outputs.store_week_figures(lines, self.kinds, self.shares, start, end, s.top_n, self.brands)
                prev_start, prev_end = start - timedelta(days=7), end - timedelta(days=7)
                prev = (outputs.store_week_figures(lines, self.kinds, self.shares, prev_start, prev_end, s.top_n,
                                                   self.brands)
                        if prev_start >= self.data_from else None)
                ly_start, ly_end = start - timedelta(days=364), end - timedelta(days=364)
                last_year = (outputs.store_week_figures(lines, self.kinds, self.shares, ly_start, ly_end, s.top_n,
                                                        self.brands)
                             if ly_start >= self.data_from else None)
                rows.append((v.label, this, prev, last_year))
            weekly_file = f"store_sales_week_ending_{end.isoformat()}.xlsx"
            outputs.store_week_workbook(sales_dir / weekly_file, end, rows)
        return {
            "views": [{"name": v.name, "label": v.label} for v in views],
            "weeks": week_rows,
            "months": month_rows,
            "weekly_file": weekly_file,
        }

    @staticmethod
    def _store_json(f):
        return {
            "sales": money(f["sales"]), "documents": f["documents"], "returns_documents": f["returns_documents"],
            "units": float(f["units"]), "average_basket": money(f["average_basket"]),
            "top_items": [dict(i, sales=money(i["sales"]), units=float(i["units"])) for i in f["top_items"]],
            "top_brands": [dict(b, sales=money(b["sales"]), units=float(b["units"])) for b in f["top_brands"]],
        }

    def _location_views(self):
        """Sales by channel for each overlay view (one stock location). Fees are marketplace fees: a
        fee-coded line on another channel (today Shopify shipping) is that channel's other charges, never
        its fees and never sales, the same as the per-item file (#520 PR 524 G2 L4)."""
        out = []
        for v in self.settings.views:
            if v.group != "overlay":
                continue
            months = defaultdict(lambda: defaultdict(lambda: {"sales": model.ZERO, "discounts": model.ZERO,
                                                              "fees": model.ZERO, "other_charges": model.ZERO,
                                                              "units": model.ZERO, "documents": set()}))
            for l in self.members.get(v.name, []):
                kind = self.kinds[l.seq]
                channel = self.channel[l.seq]
                b = months[l.month][channel]
                b["documents"].add(l.doc_no)
                if kind == "fee":
                    b["fees" if channel == self.market_channel else "other_charges"] += l.subtotal
                else:
                    b["sales"] += l.subtotal
                    if kind == "discount":
                        b["discounts"] += l.subtotal
                    else:
                        b["units"] += l.qty
            out.append({"name": v.name, "label": v.label, "months": [
                {"month": m, "by_channel": {c: {"sales": money(b["sales"]), "discounts": money(b["discounts"]),
                                                "fees": money(b["fees"]), "other_charges": money(b["other_charges"]),
                                                "units": float(b["units"]), "documents": len(b["documents"])}
                                            for c, b in sorted(months[m].items())}}
                for m in sorted(months)]})
        return out

    def _customer_groups(self):
        """Sales per customer group and month for the channels the groups split (wholesale, key
        accounts ...), from the private customer list. Every month and group, plus the unmatched count: the
        groups of a channel add up to that channel's lines exactly."""
        cg = self.settings.customer_groups
        if not cg:
            return {"groups": [], "channels": [], "default_group": None, "months": []}
        blank = lambda: {"sales": model.ZERO, "discounts": model.ZERO, "cost": model.ZERO,  # noqa: E731
                         "units": model.ZERO, "documents": set(), "customers": set()}
        months = defaultdict(lambda: {"groups": defaultdict(blank), "unmatched": blank()})
        for l in self.lines:
            group = self.groups[l.seq]
            if group is None or self.kinds[l.seq] == "fee":
                continue
            entry = months[l.month]
            targets = [entry["groups"][group]]
            if l.debtor_code not in cg["debtor_codes"]:
                targets.append(entry["unmatched"])
            for b in targets:
                b["sales"] += l.subtotal
                b["cost"] += l.cost
                b["documents"].add(l.doc_key)
                b["customers"].add(l.debtor_code)
                if self.kinds[l.seq] == "discount":
                    b["discounts"] += l.subtotal
                else:
                    b["units"] += l.qty

        def out(b):
            return {"sales": money(b["sales"]), "discounts": money(b["discounts"]), "cost": money(b["cost"]),
                    "units": float(b["units"]), "documents": len(b["documents"]), "customers": len(b["customers"])}
        return {
            "groups": list(cg["groups"]),
            "channels": list(cg["channels"]),
            "default_group": cg["default_group"],
            "months": [{"month": m,
                        "by_group": {g["name"]: out(months[m]["groups"][g["name"]]) for g in cg["groups"]},
                        "unmatched": out(months[m]["unmatched"])}
                       for m in sorted(months)],
        }

    def _till_days(self):
        """What to check about the tills (#292 row 137): days without a receipt, and receipts rung in another month than
        AutoCount's. None when no ring times were given. A day the shop was shut reads empty too."""
        if self.receipts is None:
            return None
        channel_of = {l.doc_no: self.channel[l.seq] for l in self.lines if l.doc_type == "POS"}
        rung_days, moved, without_time, other_month = defaultdict(set), 0, 0, []
        for number, (booked, rung) in sorted(self.receipts.items()):
            rung_days[channel_of[number]].add(rung or booked)
            if rung is None:
                without_time += 1
            elif (rung.year, rung.month) != (booked.year, booked.month):
                other_month.append({"doc_no": number, "channel": channel_of[number], "counted_on": booked.isoformat(),
                                    "rung_on": rung.isoformat()})
            elif rung != booked:
                moved += 1
        yesterday = self.as_of.date() - timedelta(days=1)
        empty = []
        for channel, days in sorted(rung_days.items()):
            span = (min(days) + timedelta(days=n) for n in range((yesterday - min(days)).days + 1))
            empty.append({"channel": channel, "days": [day.isoformat() for day in span if day not in days]})
            recent = [day for day in empty[-1]["days"] if day >= (yesterday - timedelta(days=6)).isoformat()]
            if recent:
                self.warnings.append(f"till {channel}: no receipt rung on {', '.join(recent)}. Fine when the shop was shut; "
                                     "else its receipts are not in AutoCount yet")
        recent = [r for r in other_month if r["counted_on"] >= (yesterday - timedelta(days=31)).isoformat()]
        if recent:
            # Counts only: the feed names the receipts.
            self.warnings.append(f"{len(recent)} till receipt(s) of the last month were rung in another month than "
                                 "AutoCount's: they count in AutoCount's month")
        if without_time:
            self.warnings.append(f"{without_time} till receipt(s) have no ring time: they count on AutoCount's day")
        return {
            "rule": "A till receipt counts on the day it was rung, and in AutoCount's month. One rung in another month, or "
                    "without a ring time, stays on AutoCount's day",
            "receipts": len(self.receipts), "moved": moved, "without_time": without_time,
            "days_without_receipts": empty, "rung_in_another_month": other_month,
        }

    def _delivered(self):
        """Units on delivery orders that are not invoiced yet (#292 row 139), per delivery month, in the channel and
        customer group their invoice will count in. None when not given."""
        if self.delivered is None:
            return None
        s, view_of, units = self.settings, model.channel_view_finder(self.settings), defaultdict(lambda: model.ZERO)
        for month, location, debtor, qty in self.delivered:
            invoice = model.Line(
                seq=-1, doc_type="IV", doc_no="", doc_date=model.month_bounds(month)[0], order_id="", mp_order_id="",
                debtor_code=debtor, company_name="", item_code="", item_description="", item_group="", qty=qty,
                subtotal=model.ZERO, book_cost=model.ZERO, location=location, outlet="", last_modified=None)
            view = view_of(invoice)
            if view is None:
                raise model.BuildError("view_unmatched", "a delivery order matches no channel view")
            units[(month, view.name, model.customer_group_of(invoice, view.name, s)[0])] += qty
        return {
            "rule": "Delivery order units not on an invoice yet: they left the stock and are in no sales figure",
            "units": float(sum(units.values(), model.ZERO)),
            "months": [{"month": month, "channel": channel, "customer_group": group, "units": float(qty)}
                       for (month, channel, group), qty in sorted(units.items(), key=lambda kv: tuple(map(str, kv[0])))],
        }

    def _placeholder_items(self):
        """Lines on a placeholder item (an order line the order sync could not match to a SKU,
        settings placeholder_item_codes): listed so Data checks can show them until mapped."""
        codes = self.settings.placeholder_item_codes
        return [{"month": l.month, "channel": self.channel[l.seq], "doc_type": l.doc_type, "doc_no": l.doc_no,
                 "date": l.doc_date.isoformat(), "item_code": l.item_code, "qty": float(l.qty),
                 "sales": money(l.subtotal), "cost": money(l.cost)}
                for l in sorted(self.lines, key=lambda l: (l.doc_date, l.doc_no, l.seq)) if l.item_code in codes]

    def _sales_csvs(self, sales_dir):
        s = self.settings
        priority = {loc: i for i, loc in enumerate(s.priority_locations)}
        written = []
        months = sorted({l.month for l in self.lines})
        market = next(v for v in s.views if v.allocate)
        for m in months:
            sel = [l for l in self.lines if l.month == m]
            sel.sort(key=lambda l: (priority.get(l.location, len(priority)), l.doc_date, l.doc_no, l.item_code))
            rows = [{
                "doc_date": l.doc_date.isoformat(), "doc_type": l.doc_type, "doc_no": l.doc_no,
                "order_id": l.order_id, "mp_order_id": l.mp_order_id, "channel": self.channel[l.seq],
                "platform": s.platforms.get(l.debtor_code, "") if self.channel[l.seq] == market.name else "",
                "location": l.location, "outlet": l.outlet, "item_code": l.item_code,
                "item_description": l.item_description, "kind": self.kinds[l.seq], "qty": l.qty,
                "subtotal": l.subtotal,
                # Fees are deductions, not sales: no net sale. Other lines: their share of the
                # document's discounts (a discount line gives its own amount away) and the net sale.
                "allocated_discount": "" if self.kinds[l.seq] == "fee" else self.shares[l.seq],
                "net_subtotal": "" if self.kinds[l.seq] == "fee" else l.subtotal + self.shares[l.seq],
            } for l in sel]
            name = f"sales_lines_{m}.csv"
            outputs.write_csv(sales_dir / name, outputs.SALES_LINE_FIELDS, rows, safe_csv_row)
            written.append(name)
            deductions = defaultdict(lambda: model.ZERO)
            info = {}
            for d in self.docs.values():
                if d.month != m:
                    continue
                for l in d.lines:
                    kind = d.kinds[l.seq]
                    if kind == "product":
                        continue
                    key = (d.doc_no, l.item_code)
                    deductions[key] += l.subtotal
                    info[key] = (d, l, kind)
            ded_rows = []
            for key in sorted(deductions, key=lambda k: (priority.get(info[k][1].location, len(priority)),
                                                         info[k][0].doc_date, k)):
                d, l, kind = info[key]
                ded_rows.append({
                    "doc_date": d.doc_date.isoformat(), "doc_type": d.doc_type, "doc_no": d.doc_no,
                    "order_id": d.order_id, "mp_order_id": d.mp_order_id, "channel": market.name,
                    "platform": d.platform, "location": l.location, "kind": kind, "item_code": l.item_code, "name": l.item_description,
                    "amount": deductions[key],
                })
            name = f"marketplace_deductions_{m}.csv"
            outputs.write_csv(sales_dir / name, outputs.DEDUCTION_FIELDS, ded_rows, safe_csv_row)
            written.append(name)
        if self.pending is not None:
            rows = [{"mp_order_id": p.mp_order_id, "order_date": p.order_date.isoformat(),
                     "days_pending": (self.as_of.date() - p.order_date).days,
                     "amount": p.amount if s.pending_orders.get("amount_basis") else ""}
                    for p in sorted(self.pending, key=lambda p: (p.order_date, p.mp_order_id)) if p.state == "pending"]
            outputs.write_csv(sales_dir / "marketplace_held_orders.csv",
                              ("mp_order_id", "order_date", "days_pending", "amount"), rows, safe_csv_row)
            written.append("marketplace_held_orders.csv")
        return written


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Build the sales margin workbooks, feed and sales files.")
    ap.add_argument("--settings", required=True)
    ap.add_argument("--lines", action="append", required=True, help="line file (CSV or CSV.GZ); oldest first")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--as-of", help="local date-time the data was read (default: now)")
    ap.add_argument("--data-from", help="first day the line files cover (default: 1st of the earliest month)")
    ap.add_argument("--pending-orders", help="Unicart+ order status export (only when it is stored)")
    ap.add_argument("--previous-feed", help="the last published feed, to keep Final months Final")
    ap.add_argument("--changed-since-final", help="JSON {month: {...}}: documents changed after a kept month was read")
    ap.add_argument("--cost-not-followed", help="JSON: per month, the cost that could not be followed to a receipt")
    ap.add_argument("--item-brands", help="JSON {item code: brand} of AutoCount's item list now (filled brands only)")
    ap.add_argument("--till-times", help="JSON {till receipt number: when it was rung}: its day in every day and week figure")
    ap.add_argument("--delivered", help="JSON list of delivery order units not invoiced yet, by month, location and customer")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        try:
            raw = json.loads(Path(args.settings).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise model.BuildError("settings", f"cannot read settings: {exc.__class__.__name__}")
        settings = model.load_settings(raw)
        try:
            as_of = datetime.fromisoformat(args.as_of) if args.as_of else datetime.now().replace(microsecond=0)
            data_from = date.fromisoformat(args.data_from) if args.data_from else None
        except ValueError:
            raise model.BuildError("arguments", "--as-of / --data-from are not ISO dates")
        if as_of.tzinfo is not None:
            raise model.BuildError("arguments", "--as-of is local time without a zone")
        build = SalesMarginBuild(settings, args.out_dir, as_of, data_from)
        build.read_lines(args.lines)
        if args.till_times:
            build.read_till_times(args.till_times)
        if args.delivered:
            build.read_delivered(args.delivered)
        if args.pending_orders:
            build.read_pending(args.pending_orders)
        if args.changed_since_final:
            build.read_changed_since_final(args.changed_since_final)
        if args.item_brands:
            build.read_item_brands(args.item_brands)
        if args.cost_not_followed:
            build.read_cost_not_followed(args.cost_not_followed)
        previous_feed = "not given"
        if args.previous_feed:
            # The first run has no published feed yet; say so instead of failing.
            previous_feed = "missing (first run)"
            if os.path.exists(args.previous_feed):
                build.read_previous_feed(args.previous_feed)
                previous_feed = "read"
        result = build.run()
        result["previous_feed"] = previous_feed
    except model.BuildError as exc:
        print(json.dumps({"status": "failed", "failure_class": exc.failure_class, "message": str(exc)}))
        return 2
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
