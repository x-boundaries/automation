"""Offline tests for the per-item, per-day finance file `finance/sales_item_days.json.gz` (#246 S3b-1) and
for the documents behind it, `finance/sales_order_lines.json.gz` (#520).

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


ORDERS = "sales_order_lines.json.gz"
TYPED = "Zzcustomer Typed Name"  # what somebody could type into a free field of a document


def order_file(run):
    raw = (run.out / "finance" / ORDERS).read_bytes()
    return raw, json.loads(gzip.decompress(raw).decode("utf-8"))


def documents_by_number(data):
    """{document number: its fields by name, `lines` as {item code: fields by name}}."""
    start, out = date.fromisoformat(data["data_from"]), {}
    for raw in data["documents"]:
        doc = dict(zip(data["document_fields"], raw))
        doc["date"] = (start + timedelta(days=doc["day"])).isoformat()
        doc["channel_name"] = data["channels"][doc["channel"]]["name"]
        lines = [dict(zip(data["line_fields"], line)) for line in doc["lines"]]
        doc["lines"] = {data["items"][line["item"]]: line for line in lines}
        if len(doc["lines"]) != len(lines) or doc["doc_no"] in out:
            raise AssertionError(f"{doc['doc_no']}: an item or a document is there twice")
        out[doc["doc_no"]] = doc
    return out


class OrderLinesTest(TempDirCase):
    """#520 slice 2: finance/sales_order_lines.json.gz, the documents behind the per-item file for every channel
    but the marketplace (its orders are in the feed and in SiteGiant's files)."""

    MONEY = ("units", "gross", "discount", "net_sale", "cost")

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="sales_order_lines_")
        with open(LINES, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            cls.header, cls.base = reader.fieldnames, list(reader)
        cls.lines = cls.write_rows(Path(cls._tmp) / "lines.csv", cls.extended(cls.base))
        cls.run_ = BuildRun(cls._tmp, lines=(cls.lines,))
        cls.raw, cls.data = order_file(cls.run_)
        cls.docs = documents_by_number(cls.data)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    @classmethod
    def write_rows(cls, path, rows):
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=cls.header)
            writer.writeheader()
            writer.writerows(rows)
        return path

    @staticmethod
    def extended(base):
        rows = [dict(r) for r in base]
        by_no = {r["doc_no"]: r for r in rows}
        shop, whole, till = by_no["IV-2611-0301"], by_no["IV-2611-0401"], by_no["POS-0004"]
        no_item = dict(item_code="NO-ITEM-CODE", item_description=TYPED, item_group="", qty="0", cost="0",
                       item_category="", item_brand="")
        shop.update(order_id="7001", mp_order_id="#1001")
        # Words typed into the order fields of a wholesale invoice, and over an item's own description.
        whole.update(order_id=TYPED, mp_order_id=TYPED, item_description=TYPED)
        socks = dict(item_code="ZP002", item_description="ZZ_000002_Test Socks", item_category="SOCKS")
        rows += [
            dict(shop, qty="2", subtotal="25.00", cost="5.00", **socks),
            dict(shop, item_code="ZV001", item_description="Voucher", item_group="FAKE-VOUCHER-GROUP", qty="1",
                 subtotal="-12.00", cost="0", item_category="", item_brand=""),
            dict(shop, item_code="ZF004", item_description="Shipping", item_group="FAKE-FEE-GROUP", qty="1",
                 subtotal="9.17", cost="0", item_category="", item_brand=""),
            # One of the two pairs of socks comes back, two days later.
            dict(shop, doc_type="CN", doc_no="CN-2611-0301", doc_date="2026-11-28", qty="-1", subtotal="-11.20",
                 cost="-2.50", **socks),
            # Words where the Shopify order number belongs.
            dict(shop, doc_no="IV-2611-0302", doc_date="2026-11-27", order_id="7002", mp_order_id=TYPED),
            # The same item on another invoice of the same day, from two stock places.
            dict(shop, doc_no="IV-2611-0303", order_id="7003", mp_order_id="#1003", subtotal="90.00", cost="41.00"),
            dict(shop, doc_no="IV-2611-0303", order_id="7003", mp_order_id="#1003", subtotal="85.00", cost="42.00",
                 location="FAKE-LOC-HQ"),
            dict(whole, **dict(no_item, subtotal="-24.00")),
            dict(whole, **dict(no_item, doc_no="IV-2611-0402", subtotal="-5.00")),
            dict(whole, doc_no="IV-2611-0403", debtor_code="FAKE-DEBTOR-KEY", company_name="Example Key Customer",
                 subtotal="55.00"),
            dict(till, doc_no="POS-0006", subtotal="80.00"),
        ]
        return rows

    def build_with(self, change):
        rows = self.extended(self.base)
        change(rows)
        run = BuildRun(self.tmp, lines=(self.write_rows(Path(self.tmp) / "changed.csv", rows),))
        self.assertEqual(run.proc.returncode, 0, run.proc.stdout + run.proc.stderr)
        return run

    def figures(self, doc_no, code):
        return pick(self.docs[doc_no]["lines"][code], *self.MONEY)

    def assert_adds_up(self, run):
        """The file against sales_item_days, both ways, per day, channel, item and customer group."""
        got, want = defaultdict(lambda: [0] * 5), {}
        for doc in documents_by_number(order_file(run)[1]).values():
            for code, line in doc["lines"].items():
                total = got[(doc["date"], doc["channel_name"], code, doc["customer_group"])]
                for i, field in enumerate(self.MONEY):
                    total[i] += line[field]
        for r in rows_as_dicts(load(run)[1]):
            if r["channel_name"] != "marketplace":
                want[(r["date"], r["channel_name"], r["code"], r["customer_group"])] = list(pick(r, *self.MONEY))
        self.assertTrue(want)
        self.assertEqual(dict(got), want)

    def test_it_is_a_finance_file_with_every_document_off_the_marketplace(self):
        self.assertFalse(any(p.name == ORDERS for p in (self.run_.out / "sales").rglob("*")))
        self.assertEqual(self.run_.result["order_lines"], ORDERS)
        items, d = load(self.run_)[1], self.data
        self.assertEqual((d["schema"], d["version"]), ("xb.ac2.sales_order_lines", 1))
        # Read together with the per-item file: the same night, the same day 0, the same channel numbers.
        for key in ("built_at", "as_of_local", "data_from", "data_to", "channels"):
            self.assertEqual(d[key], items[key], key)
        self.assertEqual(d["document_fields"], ["day", "channel", "doc_type", "doc_no", "shopify_order",
                                                "customer_group", "lines"])
        self.assertEqual(d["line_fields"], ["item", "units", "gross", "discount", "net_sale", "cost"])
        self.assertEqual(d["items"], ["ZP001", "ZP002", "ZP003"])
        self.assertEqual({n: (x["date"], x["channel_name"], x["doc_type"]) for n, x in self.docs.items()}, {
            "IV-2611-0401": ("2026-11-10", "other", "IV"), "IV-2611-0402": ("2026-11-10", "other", "IV"),
            "IV-2611-0403": ("2026-11-10", "other", "IV"), "POS-0004": ("2026-11-18", "mg_pos", "POS"),
            "POS-0006": ("2026-11-18", "mg_pos", "POS"), "POS-0001": ("2026-11-23", "mg_pos", "POS"),
            "IV-2611-0201": ("2026-11-24", "other", "IV"), "POS-0003": ("2026-11-25", "mg_pos", "POS"),
            "IV-2611-0301": ("2026-11-26", "shopify", "IV"), "IV-2611-0303": ("2026-11-26", "shopify", "IV"),
            "IV-2611-0302": ("2026-11-27", "shopify", "IV"), "CN-2611-0301": ("2026-11-28", "shopify", "CN"),
            "POS-0002": ("2026-11-29", "mg_pos", "POS")})
        keys = [raw[:4] for raw in d["documents"]]
        self.assertEqual(keys, sorted(keys))

    def test_an_order_with_a_voucher_and_shipping(self):
        # IV-2611-0301: 95.00 and 25.00, a voucher of 12.00 shared 9.50 / 2.50; shipping is no sale.
        doc = self.docs["IV-2611-0301"]
        self.assertEqual((doc["shopify_order"], doc["customer_group"], set(doc["lines"])),
                         ("#1001", None, {"ZP001", "ZP002"}))
        self.assertEqual(self.figures("IV-2611-0301", "ZP001"), (1, 9500, -950, 8550, 4000))
        self.assertEqual(self.figures("IV-2611-0301", "ZP002"), (2, 2500, -250, 2250, 500))

    def test_a_part_credit_keeps_its_own_day_and_names_the_order(self):
        doc = self.docs["CN-2611-0301"]
        self.assertEqual((doc["date"], doc["shopify_order"]), ("2026-11-28", "#1001"))
        self.assertEqual(self.figures("CN-2611-0301", "ZP002"), (-1, -1120, 0, -1120, -250))

    def test_till_receipts_of_one_day_stay_apart(self):
        self.assertEqual((self.figures("POS-0004", "ZP001"), self.figures("POS-0006", "ZP001")),
                         ((1, 9000, 0, 9000, 4000), (1, 8000, 0, 8000, 4000)))
        self.assertEqual(self.figures("POS-0003", "ZP002"), (-1, -900, 0, -900, -250))
        self.assertEqual((self.docs["POS-0004"]["shopify_order"], self.docs["POS-0004"]["customer_group"]), ("", None))

    def test_an_item_from_two_stock_places_is_one_line(self):
        self.assertEqual(self.figures("IV-2611-0303", "ZP001"), (2, 17500, 0, 17500, 8300))

    def test_wholesale_has_its_customer_group_and_a_document_without_an_item_is_there(self):
        names = [g["name"] for g in load(self.run_)[1]["customer_groups"]]
        self.assertEqual({n: names[self.docs[n]["customer_group"]] for n in ("IV-2611-0401", "IV-2611-0403", "IV-2611-0201")},
                         {"IV-2611-0401": "wholesale", "IV-2611-0403": "key_account", "IV-2611-0201": "other"})
        self.assertEqual(self.figures("IV-2611-0401", "ZP001"), (1, 6000, -2400, 3600, 4000))
        self.assertEqual(self.docs["IV-2611-0402"]["lines"], {})

    def test_it_adds_up_to_the_item_file(self):
        self.assert_adds_up(self.run_)

    def test_part_cents_of_cost_add_up_too(self):
        # Three jackets of one day at 40.005: together 120.015, so 120.02. Each one rounded gives 120.03.
        def part_cents(rows):
            rows.append(dict(next(r for r in rows if r["doc_no"] == "POS-0004"), doc_no="POS-0007"))
            for r in rows:
                if r["doc_date"] == "2026-11-18":
                    r["cost"] = "40.005"
        run = self.build_with(part_cents)
        self.assert_adds_up(run)
        docs = documents_by_number(order_file(run)[1])
        cost = [docs[n]["lines"]["ZP001"]["cost"] for n in ("POS-0004", "POS-0006", "POS-0007")]
        self.assertEqual(sum(cost), 12002)
        self.assertTrue(all(c in (4000, 4001) for c in cost), cost)

    def test_no_customer_no_typed_text_and_no_marketplace_order(self):
        self.assertNotIn(TYPED, gzip.decompress(self.raw).decode("utf-8"))
        # Everything but the two texts that are written by the builder or come from the settings.
        text = json.dumps({k: v for k, v in self.data.items() if k not in ("basis", "channels")})
        market = ("FAKE-DEBTOR-SHOPEE", "FAKE-DEBTOR-LAZADA")
        with self.lines.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                for col in ("debtor_code", "company_name", "item_description", "location", "outlet"):
                    if row[col]:
                        self.assertNotIn(row[col], text, col)
                if row["order_id"]:
                    self.assertNotIn(f'"{row["order_id"]}"', text)
                if row["debtor_code"] in market:
                    self.assertNotIn(row["doc_no"], text)
                    self.assertNotIn(row["mp_order_id"], text)
        # A customer group can be one customer: this file has its number, never its name.
        self.assertNotIn("customer_groups", self.data)
        self.assertNotIn("Key account", text)

    def test_words_in_the_order_number_field_are_left_out_and_counted(self):
        self.assertEqual(self.docs["IV-2611-0302"]["shopify_order"], "")
        said = [w for w in self.run_.result["warnings"] if "Shopify" in w]
        self.assertEqual(len(said), 1, self.run_.result["warnings"])
        self.assertTrue(said[0].startswith("1 Shopify document"), said)
        self.assertNotIn(TYPED, self.run_.proc.stdout)

        def blank(rows):  # nothing keyed is no mistake: no number and no warning
            for r in rows:
                if r["doc_no"] == "IV-2611-0302":
                    r["mp_order_id"] = ""
        run = self.build_with(blank)
        self.assertEqual([w for w in run.result["warnings"] if "Shopify" in w], [])
        self.assertEqual(documents_by_number(order_file(run)[1])["IV-2611-0302"]["shopify_order"], "")

    def test_the_same_lines_give_the_same_bytes(self):
        run = self.build_with(lambda rows: None)
        self.assertEqual(order_file(run)[0], self.raw)
        self.assertEqual(self.raw[4:8], b"\x00\x00\x00\x00", "gzip header time is fixed")

    def test_the_example_in_the_data_guide_is_this_file(self):
        # The page that opens these orders is built from the guide's text.
        guide = (ROOT / "docs" / "autocount2-automation" / "AC2_DATA_GUIDE.md").read_text(encoding="utf-8")
        example = json.loads(guide.split("### The orders behind an item", 1)[1].split("```json", 1)[1].split("```", 1)[0]
                             .replace("#<number>", "#1001"))
        self.assertEqual(list(example), list(self.data))
        for key in ("schema", "version", "data_from", "data_to", "document_fields", "line_fields"):
            self.assertEqual(example[key], self.data[key], key)
        docs = documents_by_number(example)
        self.assertEqual(set(docs), {"IV-2611-0401", "IV-2611-0301", "CN-2611-0301"})
        for number, doc in docs.items():
            for field in ("date", "channel_name", "doc_type", "shopify_order", "customer_group", "lines"):
                self.assertEqual(doc[field], self.docs[number][field], (number, field))

    def run_tampered(self, tamper):
        """The builder in-process, with the documents changed before their check: (exit code, summary)."""
        import contextlib
        import io
        import sales_margin_build as builder
        real = builder.outputs.order_documents

        def changed(*args, **kw):
            items, documents, odd = real(*args, **kw)
            tamper(documents)
            return items, documents, odd
        builder.outputs.order_documents = changed
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = builder.main(["--settings", str(ROOT / "config" / "sales_margin.example.json"),
                                     "--lines", str(self.lines), "--out-dir", str(Path(self.tmp) / "out"),
                                     "--as-of", "2026-12-01T09:00:00"])
        finally:
            builder.outputs.order_documents = real
        return code, json.loads(out.getvalue())

    def test_one_cent_or_one_unit_off_fails_the_run(self):
        at = {name: i for i, name in enumerate(self.data["line_fields"])}
        field_at = {name: i for i, name in enumerate(self.data["document_fields"])}

        def first(documents):
            return next(d for d in documents if d[field_at["lines"]])

        def one_more(field):
            def tamper(documents):
                first(documents)[field_at["lines"]][0][at[field]] += 1
            return tamper

        def moved(field, value):
            def tamper(documents):
                first(documents)[field_at[field]] = value
            return tamper

        def gone(documents):
            documents.remove(first(documents))

        def twice(documents):
            documents.append(first(documents))
        self.assertEqual(self.run_tampered(lambda documents: None)[0], 0)
        shutil.rmtree(Path(self.tmp) / "out")
        cases = [(f, one_more(f)) for f in self.MONEY] + [
            ("day", moved("day", 41)), ("channel", moved("channel", 1)), ("group", moved("customer_group", 1)),
            ("gone", gone), ("twice", twice)]
        for name, tamper in cases:
            code, result = self.run_tampered(tamper)
            self.assertEqual((code, result.get("failure_class")), (2, "order_lines_mismatch"), name)
            self.assertIn("2026-11-1", result["message"], name)
            self.assertFalse((Path(self.tmp) / "out" / "finance" / ORDERS).exists(), name)
            shutil.rmtree(Path(self.tmp) / "out")


if __name__ == "__main__":
    unittest.main()
