"""Offline tests for the per-item, per-day finance file `finance/sales_item_days.json.gz` (#246 S3b-1).

Fake data only: tests/fixtures/sales_margin_lines.fake.fixture and config/sales_margin.example.json.
Expected figures were worked out by hand from the fixture (money in integer cents). The tie-out
tests compare the file with the feed the same run wrote, which is built by separate code.
"""

import csv
import gzip
import json
import shutil
import sys
import tempfile
import unittest
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from test_sales_margin_build import LINES, BuildRun, TempDirCase  # noqa: E402

NAME = "sales_item_days.json.gz"
CHANNELS = ["marketplace", "shopify", "mg_pos", "jbm_pos", "other"]


def load(run):
    raw = (run.out / "finance" / NAME).read_bytes()
    return raw, json.loads(gzip.decompress(raw).decode("utf-8"))


def rows_as_dicts(data):
    fields = data["row_fields"]
    items = [dict(zip(data["item_fields"], i)) for i in data["items"]]
    start = date.fromisoformat(data["data_from"])
    out = []
    for raw in data["rows"]:
        r = dict(zip(fields, raw))
        r["date"] = (start + timedelta(days=r["day"])).isoformat()
        r["channel_name"] = data["channels"][r["channel"]]["name"]
        r["code"] = items[r["item"]]["code"]
        out.append(r)
    return out


def find(rows, day, channel, code):
    hits = [r for r in rows if (r["date"], r["channel_name"], r["code"]) == (day, channel, code)]
    if len(hits) != 1:
        raise AssertionError(f"{len(hits)} rows for {day} {channel} {code}")
    return hits[0]


def pick(r, *keys):
    return tuple(r[k] for k in keys)


def cents(value):
    return round(value * 100)


class ItemDaysFixtureTest(TempDirCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="sales_item_days_")
        cls.run_ = BuildRun(cls._tmp)
        cls.raw, cls.data = load(cls.run_)
        cls.rows = rows_as_dicts(cls.data)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_t1_file_is_written_to_finance_only(self):
        self.assertEqual(self.run_.proc.returncode, 0, self.run_.proc.stdout + self.run_.proc.stderr)
        self.assertTrue((self.run_.out / "finance" / NAME).is_file())
        self.assertFalse(any(p.name == NAME for p in (self.run_.out / "sales").rglob("*")))
        for path in (self.run_.out / "sales").glob("*.csv"):
            self.assertNotIn("cost", path.read_text(encoding="utf-8").splitlines()[0], path.name)

    def test_header_channels_items_and_month_status(self):
        d = self.data
        self.assertEqual((d["schema"], d["version"]), ("xb.ac2.sales_item_days", 1))
        self.assertEqual((d["data_from"], d["data_to"], d["as_of_local"]), ("2026-10-01", "2026-12-01", "2026-12-01T09:00:00"))
        self.assertEqual(d["built_at"], d["as_of_local"], "no wall-clock time: same input, same bytes")
        self.assertIn("Ex-GST", d["basis"])
        self.assertEqual([c["name"] for c in d["channels"]], CHANNELS)
        self.assertEqual(d["channels"][2]["label"], "MG store (till)")
        self.assertEqual(d["item_fields"], ["code", "description", "category", "brand", "group"])
        self.assertEqual(d["row_fields"], ["day", "channel", "item", "units", "gross", "discount", "net_sale", "cost",
                                           "fees", "giveaway_units", "returned_units", "returned_sales",
                                           "customer_group"])
        self.assertEqual(d["unallocated_fields"], ["month", "channel", "discounts", "fees", "customer_group",
                                                  "other_charges"])
        self.assertEqual([g["name"] for g in d["customer_groups"]], ["wholesale", "key_account", "other"])
        self.assertEqual(d["customer_group_channels"], ["other"])
        self.assertEqual(d["items"], [
            ["ZP001", "ZZ_000001_Test Jacket", "JACKETS", "ZZ", "FAKE-STOCK"],
            ["ZP002", "ZZ_000002_Test Socks", "SOCKS", "ZZ", "FAKE-STOCK"],
            ["ZP003", "YY_000003_Test Shorts", "SHORTS", "YY", "FAKE-STOCK"],
            ["ZP004", "ZZ_000004_Test Cap", "HEADWEAR", "ZZ", "FAKE-STOCK"],
        ])
        feed_status = {m["month"]: {p: (s["state"], s["reason"]) for p, s in m["status"].items()}
                       for m in self.run_.feed["months"]}
        got = {m["month"]: {p: (s["state"], s["reason"]) for p, s in m["status"].items()} for m in d["months"]}
        self.assertEqual(got, feed_status)
        self.assertEqual([m["month"] for m in d["months"]], ["2026-10", "2026-11"])

    def test_three_item_order_row_values_in_cents(self):
        keys = ("day", "units", "gross", "discount", "net_sale", "cost", "fees", "returned_units", "returned_sales")
        # IV-2610-0001: -50.00 vouchers and -20.01 fees shared 100/20/80 (see the allocation tests).
        self.assertEqual(pick(find(self.rows, "2026-10-01", "marketplace", "ZP001"), *keys),
                         (0, 1, 10000, -2500, 7500, 4000, -1001, 0, 0))
        self.assertEqual(pick(find(self.rows, "2026-10-01", "marketplace", "ZP002"), *keys),
                         (0, 2, 2000, -500, 1500, 500, -200, 0, 0))
        self.assertEqual(pick(find(self.rows, "2026-10-01", "marketplace", "ZP003"), *keys),
                         (0, 1, 8000, -2000, 6000, 3050, -800, 0, 0))

    def test_t2_marketplace_months_tie_to_the_feed_to_the_cent(self):
        # Every month x marketplace platform of the feed, summed over the platforms (the file has one
        # marketplace channel): rows + unallocated = sales, discounts, cost and fees.
        got = defaultdict(lambda: defaultdict(int))
        for r in self.rows:
            if r["channel_name"] == "marketplace":
                g = got[r["date"][:7]]
                for k in ("net_sale", "discount", "cost", "fees"):
                    g[k] += r[k]
        for month, channel, discounts, fees, *_ in self.data["unallocated"]:
            if self.data["channels"][channel]["name"] == "marketplace":
                got[month]["net_sale"] += discounts
                got[month]["discount"] += discounts
                got[month]["fees"] += fees
        for m in self.run_.feed["months"]:
            want = {k: sum(cents(p[f]) for p in m["platforms"].values())
                    for k, f in (("net_sale", "sales"), ("discount", "discounts"), ("cost", "cost"), ("fees", "fees"))}
            self.assertEqual(dict(got[m["month"]]), want, m["month"])
        self.assertIn(["2026-10", 0, 0, -150, None, 0], self.data["unallocated"], "IV-2610-0106 fee on no invoice")

    def test_t2_store_views_tie_to_the_feed_store_months(self):
        for m in self.run_.feed["stores"]["months"]:
            for view, figures in m["views"].items():
                index = CHANNELS.index(view)
                total = sum(r["net_sale"] for r in self.rows if r["channel"] == index and r["date"][:7] == m["month"])
                total += sum(u[2] for u in self.data["unallocated"] if u[0] == m["month"] and u[1] == index)
                self.assertEqual(total, cents(figures["sales"]), (m["month"], view))

    def test_late_fee_only_document_lands_on_its_own_day(self):
        # IV-2610-0105 (25 Oct, fee only) is shared over IV-2610-0104 (5 Oct): the fee sits on the
        # day it was charged, so every month ties to the feed even when the late fee is next month.
        late = find(self.rows, "2026-10-25", "marketplace", "ZP001")
        self.assertEqual(pick(late, "units", "gross", "net_sale", "cost", "fees"), (0, 0, 0, 0, -300))
        sale = find(self.rows, "2026-10-05", "marketplace", "ZP001")
        self.assertEqual(pick(sale, "units", "gross", "cost", "fees"), (1, 10000, 4000, -800))

    def test_t3_fee_and_discount_lines_are_never_rows(self):
        codes = {i[0] for i in self.data["items"]}
        self.assertFalse(codes & {"ZF001", "ZF002", "ZF003", "ZF004", "ZF005", "ZV001", "ZV002"})
        # The fees sit inside the product rows instead: all marketplace fees of the fixture
        # (October -40.31, November -10.00).
        self.assertEqual(sum(r["fees"] for r in self.rows) + sum(u[3] for u in self.data["unallocated"]), -5031)

    def test_t4_t9_credit_note_and_till_return(self):
        keys = ("units", "gross", "discount", "net_sale", "cost", "fees", "returned_units", "returned_sales",
                "giveaway_units")
        # A return is never a giveaway: giveaway_units counts zero-SubTotal lines only.
        # CN-2610-0101 (20 Oct): the 120.00 jacket back, with its voucher and fees reversed.
        self.assertEqual(pick(find(self.rows, "2026-10-20", "marketplace", "ZP001"), *keys),
                         (-1, -12000, 1200, -10800, -4800, 1200, 1, 10800, 0))
        # POS-0003 (25 Nov): a till return of socks.
        self.assertEqual(pick(find(self.rows, "2026-11-25", "mg_pos", "ZP002"), *keys),
                         (-1, -900, 0, -900, -250, 0, 1, 900, 0))
        # IV-2610-0002 and CN-2610-0001 on 2 Oct: sold and returned the same day -> net 0, one return.
        self.assertEqual(pick(find(self.rows, "2026-10-02", "marketplace", "ZP001"), *keys),
                         (0, 0, 0, 0, 0, 0, 1, 5000, 0))

    def test_giveaway_units_and_other_channels(self):
        cap = find(self.rows, "2026-10-10", "marketplace", "ZP004")
        self.assertEqual(pick(cap, "units", "gross", "cost", "giveaway_units"), (1, 0, 300, 1))
        self.assertEqual(pick(find(self.rows, "2026-11-26", "shopify", "ZP001"), "units", "net_sale", "cost", "fees"),
                         (1, 9500, 4000, 0))
        self.assertEqual(pick(find(self.rows, "2026-11-24", "other", "ZP003"), "units", "net_sale"), (1, 7000))
        self.assertEqual(pick(find(self.rows, "2026-11-10", "other", "ZP001"), "units", "net_sale"), (1, 6000))

    def test_t5_one_row_per_day_channel_item(self):
        keys = [(r["day"], r["channel"], r["item"]) for r in self.rows]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(keys, sorted(keys))
        # The MG till sold jackets on two days: two rows.
        self.assertEqual(sorted(r["date"] for r in self.rows if (r["channel_name"], r["code"]) == ("mg_pos", "ZP001")),
                         ["2026-11-18", "2026-11-23"])

    def test_t7_no_document_order_or_customer_field(self):
        text = gzip.decompress(self.raw).decode("utf-8")
        keys = set()

        def walk(node):
            if isinstance(node, dict):
                keys.update(node)
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(self.data)
        names = keys | set(self.data["row_fields"]) | set(self.data["item_fields"]) | set(self.data["unallocated_fields"])
        for banned in ("doc_no", "doc_type", "order_id", "mp_order_id", "debtor_code", "company_name", "customer",
                       "location", "outlet"):
            self.assertNotIn(banned, names)
        with open(LINES, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                for col in ("doc_no", "mp_order_id", "debtor_code", "company_name"):
                    # A platform name (Shopee, Lazada) is not customer data: the month status names it.
                    if row[col] and row[col] not in ("Shopee", "Lazada"):
                        self.assertNotIn(row[col], text, col)
                if row["order_id"]:
                    self.assertNotIn(f'"{row["order_id"]}"', text)

    def test_t8_same_input_gives_the_same_bytes(self):
        other = BuildRun(Path(self.tmp) / "again")
        self.assertEqual(other.proc.returncode, 0, other.proc.stdout)
        self.assertEqual((other.out / "finance" / NAME).read_bytes(), self.raw)
        self.assertEqual(self.raw[4:8], b"\x00\x00\x00\x00", "gzip header time is fixed")


class ItemDaysVariantTest(TempDirCase):
    def built(self, rows, header=None):
        fields, base = self.fixture_rows()
        run = self.ok(lines=[self.write_lines("lines.csv", header or fields, rows)])
        return run, rows_as_dicts(load(run)[1]), load(run)[1]

    def test_t5_same_item_twice_on_one_day_is_one_row(self):
        header, rows = self.fixture_rows()
        till = next(r for r in rows if r["doc_no"] == "POS-0001" and r["item_code"] == "ZP001")
        rows.append(dict(till, doc_no="POS-0005", subtotal="85.00"))
        _, item_rows, _ = self.built(rows)
        self.assertEqual(pick(find(item_rows, "2026-11-23", "mg_pos", "ZP001"), "units", "gross", "cost"),
                         (2, 17500, 8000))

    def test_t3_adjustment_lines_are_shared_not_rows(self):
        header, rows = self.fixture_rows()
        shopify = next(r for r in rows if r["doc_no"] == "IV-2611-0301")
        wholesale = next(r for r in rows if r["doc_no"] == "IV-2611-0401")
        rows += [
            dict(shopify, item_code="ZA003", item_description="Adjustment", item_group="FAKE-FEE-GROUP", qty="1",
                 subtotal="-12.00", cost="0", item_category="", item_brand=""),
            dict(wholesale, item_code="NO-ITEM-CODE", item_description="Line without an item code", item_group="",
                 qty="0", subtotal="-24.00", cost="0", item_category="", item_brand=""),
            # A wholesale credit with discounts only: nothing to share over -> unallocated.
            dict(wholesale, doc_no="IV-2611-0402", item_code="NO-ITEM-CODE", item_description="Credit", item_group="",
                 qty="0", subtotal="-5.00", cost="0", item_category="", item_brand=""),
        ]
        run, item_rows, data = self.built(rows)
        self.assertFalse({"ZA003", "NO-ITEM-CODE"} & {i[0] for i in data["items"]})
        self.assertEqual(pick(find(item_rows, "2026-11-26", "shopify", "ZP001"), "gross", "discount", "net_sale"),
                         (9500, -1200, 8300))
        self.assertEqual(pick(find(item_rows, "2026-11-10", "other", "ZP001"), "gross", "discount", "net_sale"),
                         (6000, -2400, 3600))
        # The wholesale customer is in the example's private list: group 0 (wholesale).
        self.assertIn(["2026-11", CHANNELS.index("other"), -500, 0, 0, 0], data["unallocated"])

    def test_late_fee_in_the_next_month_ties_both_months(self):
        header, rows = self.fixture_rows()
        fee = next(r for r in rows if r["doc_no"] == "IV-2610-0103" and r["item_code"] == "ZF001")
        rows.append(dict(fee, doc_no="IV-2611-0102", doc_date="2026-11-05", subtotal="-2.00",
                         last_modified="2026-11-05T10:00:00"))
        run, item_rows, data = self.built(rows)
        self.assertEqual(pick(find(item_rows, "2026-11-05", "marketplace", "ZP003"), "units", "fees"), (0, -200))
        for m in run.feed["months"]:
            fees = sum(r["fees"] for r in item_rows if r["channel_name"] == "marketplace" and r["date"][:7] == m["month"])
            fees += sum(u[3] for u in data["unallocated"] if u[0] == m["month"] and u[1] == 0)
            self.assertEqual(fees, sum(cents(p["fees"]) for p in m["platforms"].values()), m["month"])

    def test_goods_from_overseas_carry_their_added_cost(self):
        """#520 row 66: the file, its tie-out with the feed and its basis text."""
        header, rows = self.fixture_rows()
        for r in rows:
            r["cost_added"] = "3.10" if (r["doc_no"], r["item_code"]) == ("IV-2610-0001", "ZP001") else "0"
        before = self.ok()
        plain = load(before)[1]
        shutil.rmtree(before.out)
        run = self.ok(lines=[self.write_lines("added.csv", header + ["cost_added"], rows)])
        data = load(run)[1]
        self.assertIn("goods from overseas suppliers at the supplier's full price", data["basis"])
        old, new = (find(rows_as_dicts(d), "2026-10-01", "marketplace", "ZP001") for d in (plain, data))
        self.assertEqual(new["cost"] - old["cost"], 310)
        self.assertEqual({k: v for k, v in new.items() if k != "cost"}, {k: v for k, v in old.items() if k != "cost"})
        october = sum(r["cost"] for r in rows_as_dicts(data) if r["channel_name"] == "marketplace" and r["date"][:7] == "2026-10")
        self.assertEqual(october, cents(run.month("2026-10")["whole"]["cost"]))

    def test_part_cent_costs_round_so_the_month_still_ties(self):
        # Shopee October: 40.0025 + 5.0025 + 30.50 + ... = 75.505 -> 75.51 (rounding each row would give
        # 75.50). Lazada October: 8.0051 + ... = 89.5051 -> 89.51. Rounded per platform, as the feed
        # does: 165.02; rounding the marketplace as one total would give 165.01.
        header, rows = self.fixture_rows()
        part = {("IV-2610-0001", "ZP001"): "40.0025", ("IV-2610-0001", "ZP002"): "5.0025",
                ("IV-2610-0102", "ZP002"): "8.0051"}
        for r in rows:
            r["cost"] = part.get((r["doc_no"], r["item_code"]), r["cost"])
        run, item_rows, _ = self.built(rows)
        oct_cost = sum(r["cost"] for r in item_rows if r["channel_name"] == "marketplace" and r["date"][:7] == "2026-10")
        platforms = run.month("2026-10")["platforms"]
        self.assertEqual((cents(platforms["Shopee"]["cost"]), cents(platforms["Lazada"]["cost"])), (7551, 8951))
        self.assertEqual(oct_cost, 16502)

    def test_description_and_group_come_from_the_newest_line(self):
        header, rows = self.fixture_rows()
        newest = next(r for r in rows if r["doc_no"] == "POS-0002" and r["item_code"] == "ZP003")  # 29 Nov
        newest.update(item_description="YY_000003_Test Shorts Renamed", item_group="FAKE-STOCK-CSGN")
        _, _, data = self.built(rows)
        self.assertEqual(next(i for i in data["items"] if i[0] == "ZP003"),
                         ["ZP003", "YY_000003_Test Shorts Renamed", "SHORTS", "YY", "FAKE-STOCK-CSGN"])

    def test_data_from_after_the_first_line_stops(self):
        run = self.build("--data-from", "2026-10-02")
        self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "arguments"), run.proc.stdout)
        self.assertFalse((run.out / "finance" / NAME).exists())

    def test_t6_older_line_files_without_category_and_brand(self):
        header, rows = self.fixture_rows()
        header = [h for h in header if h not in ("item_category", "item_brand")]
        for r in rows:
            r.pop("item_category")
            r.pop("item_brand")
        _, _, data = self.built(rows, header)
        # No ItemBrand column: every item is in the one missing group.
        self.assertEqual({(i[2], i[3]) for i in data["items"]},
                         {("", "Brand missing in AutoCount")})

    def test_newest_category_wins_and_blank_does_not_hide_it(self):
        header, rows = self.fixture_rows()
        for r in rows:
            if r["item_code"] == "ZP002" and r["doc_date"] >= "2026-11-01":
                r["item_category"] = "" if r["doc_no"] == "POS-0003" else "SOCKS-NEW"
        _, _, data = self.built(rows)
        self.assertEqual(next(i for i in data["items"] if i[0] == "ZP002")[2], "SOCKS-NEW")



class OtherChargesTest(TempDirCase):
    """#520 S3b, Q1 (owner, 18 Dec 2026): a fee-coded line off the marketplace (Shopify shipping) is reported
    apart as other charges per month and channel: never sales, never a fee, and never on another channel's
    items. Fees stay marketplace fees, shared only over marketplace items."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="sales_item_days_other_")
        with open(LINES, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            cls.header, rows = reader.fieldnames, list(reader)
        shopify = next(r for r in rows if r["doc_no"] == "IV-2611-0301")
        rows.append(dict(shopify, item_code="ZF004", item_description="Shipping", item_group="FAKE-FEE-GROUP",
                         qty="1", subtotal="9.17", cost="0", item_category="", item_brand=""))
        cls.lines = Path(cls._tmp) / "lines.csv"
        with cls.lines.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=cls.header)
            writer.writeheader()
            writer.writerows(rows)
        cls.run_ = BuildRun(cls._tmp, lines=(cls.lines,))
        cls.raw, cls.data = load(cls.run_)
        cls.rows = rows_as_dicts(cls.data)
        cls.unalloc = [dict(zip(cls.data["unallocated_fields"], u)) for u in cls.data["unallocated"]]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_t5_shopify_shipping_is_other_charges_not_fees(self):
        self.assertEqual(self.run_.proc.returncode, 0, self.run_.proc.stdout + self.run_.proc.stderr)
        self.assertEqual(self.data["unallocated_fields"][-1], "other_charges")
        got = [(u["month"], CHANNELS[u["channel"]], u["discounts"], u["fees"], u["other_charges"])
               for u in self.unalloc if u["other_charges"] or CHANNELS[u["channel"]] == "shopify"]
        self.assertEqual(got, [("2026-11", "shopify", 0, 0, 917)])
        self.assertTrue(all(r["fees"] == 0 for r in self.rows if r["channel_name"] != "marketplace"))
        self.assertTrue(all(u["fees"] == 0 for u in self.unalloc if CHANNELS[u["channel"]] != "marketplace"))
        # The shipping line is not a sale: the Shopify month is the product only.
        shop = [r for r in self.rows if r["channel_name"] == "shopify"]
        self.assertEqual((sum(r["net_sale"] for r in shop), sum(r["fees"] for r in shop)), (9500, 0))
        # Marketplace fees still tie to the feed to the cent: rows + unallocated.
        for m in self.run_.feed["months"]:
            fees = sum(r["fees"] for r in self.rows if r["channel_name"] == "marketplace" and r["date"][:7] == m["month"])
            fees += sum(u["fees"] for u in self.unalloc if u["month"] == m["month"] and u["channel"] == 0)
            self.assertEqual(fees, sum(cents(p["fees"]) for p in m["platforms"].values()), m["month"])

    def test_t5_basis_says_so(self):
        self.assertIn("other charges", self.data["basis"].lower())

    def run_tampered(self, tamper):
        """The builder in-process, with the item-days rows changed before its tie-out check."""
        import contextlib
        import io
        import sales_margin_build as builder
        real = builder.outputs.item_day_rows

        def changed(*args, **kw):
            items, rows, unallocated = real(*args, **kw)
            fields = list(builder.outputs.UNALLOCATED_FIELDS)
            return items, rows, [tamper(dict(zip(fields, u)), fields) for u in unallocated]
        builder.outputs.item_day_rows = changed
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = builder.main(["--settings", str(ROOT / "config" / "sales_margin.example.json"),
                                     "--lines", str(self.lines), "--out-dir", str(Path(self.tmp) / "out"),
                                     "--as-of", "2026-12-01T09:00:00"])
        finally:
            builder.outputs.item_day_rows = real
        return code, json.loads(out.getvalue())

    def test_t6_tie_out_checks_other_charges_per_month_and_channel(self):
        def keep(u, fields):
            return [u[f] for f in fields]

        def as_fees(u, fields):  # the shape before S3b: shipping inside fees
            u["fees"], u["other_charges"] = u["fees"] + u["other_charges"], 0
            return [u[f] for f in fields]

        def one_cent(u, fields):
            if u["other_charges"]:
                u["other_charges"] += 1
            return [u[f] for f in fields]
        self.assertEqual(self.run_tampered(keep)[0], 0)
        for tamper in (as_fees, one_cent):
            code, result = self.run_tampered(tamper)
            self.assertEqual((code, result["failure_class"]), (2, "item_days_mismatch"), tamper.__name__)
            self.assertIn("2026-11 shopify", result["message"])


if __name__ == "__main__":
    unittest.main()
