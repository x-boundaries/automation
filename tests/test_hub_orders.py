"""Offline tests for the Hub's order lookup over every month (dashboards/hub/hub_orders.js, #292 row 131) and for reading the
nightly file with the orders of the other channels (#520 slice 2). Made-up orders only."""

import copy
import gzip
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
DRIVER = r"""
const O = require(process.argv[1]); let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const j = JSON.parse(s); process.stdout.write(JSON.stringify({ span: O.span(j.feed), hits: j.asks.map((a) => O.find(j.feed, a).map((h) => [h.month, h.label, h.order.order_id])) }));
});
"""


def order(oid, mp, platform, *docs):
    return {"order_id": oid, "mp_order_id": mp, "platform": platform, "documents": [{"doc_no": d, "doc_type": "IV", "date": "2026-10-01", "products": [], "discounts": [], "fees": []} for d in docs]}


FEED = {"months": [
    {"month": "2026-10", "label": "Oct 2026", "orders": [order("5001", "FAKE-A1", "Shopee", "IV-2610-0001"), order("5002", "FAKE-B2", "Lazada", "IV-2610-0002")]},
    {"month": "2026-11", "label": "Nov 2026", "orders": [order("5001", "FAKE-A1", "Shopee", "CN-2611-0009"), order("6001", None, "Lazada", "IV-2611-0001"), order("7750020", "FAKE-C3", "Shopee", "IV-2611-0002")]},
    {"month": "2026-12", "label": "Dec 2026"},
]}


def ask(*asks):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards" / "hub" / "hub_orders.js")], input=json.dumps({"feed": FEED, "asks": asks}), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class FindOrder(unittest.TestCase):
    def test_an_order_is_found_whatever_month_it_is_in(self):
        self.assertEqual(ask("FAKE-B2")["hits"], [[["2026-10", "Oct 2026", "5002"]]])

    def test_an_order_with_documents_in_two_months_shows_both_newest_first(self):
        self.assertEqual(ask("fake-a1")["hits"], [[["2026-11", "Nov 2026", "5001"], ["2026-10", "Oct 2026", "5001"]]])

    def test_a_document_number_finds_the_month_it_is_in(self):
        self.assertEqual(ask(" iv-2610-0001 ")["hits"], [[["2026-10", "Oct 2026", "5001"]]])

    def test_the_order_typed_in_full_comes_before_newer_ones_that_only_hold_its_number(self):
        self.assertEqual(ask("5002")["hits"], [[["2026-10", "Oct 2026", "5002"], ["2026-11", "Nov 2026", "7750020"]]])

    def test_nothing_typed_and_nothing_found_show_no_order(self):
        self.assertEqual(ask("  ", "null", "9999")["hits"], [[], [], []])

    def test_the_page_can_name_the_months_searched(self):
        self.assertEqual(ask()["span"], "Oct 2026 to Dec 2026")


READER = r"""
const D = process.argv[1], O = require(D + '/hub_orders.js'), HM = require(D + '/hub_metrics.js'); let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const j = JSON.parse(s), model = HM.parseItemDays(j.days);
  process.stdout.write(JSON.stringify({ files: (j.files || []).map((f) => { try { return O.read(f, j.days, model); } catch (e) { return { code: e.code || 'crash', message: String(e.message) }; } }),
    listed: (j.manifests || []).map((m) => { try { return O.listed(m); } catch (e) { return { code: e.code }; } }) }));
});
"""


def read(days, *files, manifests=()):
    p = subprocess.run(["node", "-e", READER, str(ROOT / "dashboards" / "hub").replace("\\", "/")], input=json.dumps({"days": days, "files": files, "manifests": manifests}), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class ReadTheNightlyFile(unittest.TestCase):
    """The file as the sales builder itself writes it, over its fake sales lines."""

    @classmethod
    def setUpClass(cls):
        import csv
        from test_sales_margin_build import LINES, BuildRun
        from test_sales_margin_item_days import OrderLinesTest as Builder
        tmp = tempfile.mkdtemp(prefix="hub_orders_")
        cls.addClassCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with open(LINES, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            header, rows = reader.fieldnames, list(reader)
        with open(Path(tmp) / "lines.csv", "w", newline="", encoding="utf-8") as fh:
            out = csv.DictWriter(fh, fieldnames=header)
            out.writeheader()
            out.writerows(Builder.extended(rows))
        b = BuildRun(tmp, lines=(Path(tmp) / "lines.csv",))
        if b.proc.returncode:
            raise AssertionError(b.proc.stdout + b.proc.stderr)
        cls.days, cls.file = (json.loads(gzip.decompress((b.out / "finance" / n).read_bytes())) for n in ("sales_item_days.json.gz", "sales_order_lines.json.gz"))

    def test_every_document_is_read_with_its_own_channel_and_money(self):
        got = read(self.days, self.file)["files"][0]
        self.assertTrue(got.get("on"), got)
        docs = self.file["documents"]
        self.assertGreater(len(docs), 5)
        self.assertEqual(sorted(d["no"] for o in got["orders"] for d in o["docs"]), sorted(d[3] for d in docs))
        self.assertEqual(sum(len(d[6]) for d in docs), len(got["lines"]))
        self.assertEqual([sum(x[k] for x in got["lines"]) for k in ("gross", "discount", "net", "cost")], [sum(line[i] for d in docs for line in d[6]) for i in (2, 3, 4, 5)])
        names = [c["name"] for c in self.file["channels"]]
        self.assertEqual({x["channel"] for x in got["lines"]}, {names[d[1]] for d in docs if d[6]})
        for o in got["orders"]:
            self.assertTrue(o["label"] and o["part"], o)
            self.assertEqual([d["day"] for d in o["docs"]], sorted(d["day"] for d in o["docs"]))

    def test_an_invoice_and_its_credit_note_are_one_shopify_order(self):
        shop = {}
        for d in self.file["documents"]:
            if d[4]:
                shop.setdefault(d[4], set()).add(d[3])
        self.assertTrue(shop)
        got = {o["number"]: {d["no"] for d in o["docs"]} for o in read(self.days, self.file)["files"][0]["orders"] if o["number"].startswith("#")}
        self.assertEqual(got, shop)

    def test_a_file_that_does_not_fit_is_refused_and_no_number_of_it_is_said(self):
        def broken(change):
            f = copy.deepcopy(self.file)
            change(f, next(d for d in f["documents"] if d[6]))
            return f

        def cent(f, d):
            d[6][0][2] += 1
            d[6][0][4] += 1

        def cost(f, d):
            d[6][0][5] += 1

        def units(f, d):
            d[6][0][1] += 1

        def own_sum(f, d):
            d[6][0][4] += 1

        cases = {"a cent more sales": cent, "a cent more cost": cost, "a unit more": units, "a net sale that is not price less discount": own_sum,
                 "a document gone": lambda f, d: f["documents"].remove(d), "a document twice": lambda f, d: f["documents"].append([*d[:6], []]),
                 "another night": lambda f, d: f.update(as_of_local="2026-01-01T02:40:00"), "another first day": lambda f, d: f.update(data_from="2026-01-01"),
                 "another day": lambda f, d: d.__setitem__(0, d[0] + 1), "a day after the last": lambda f, d: f["documents"].append([99999, *d[1:3], "X-1", "", d[5], []]),
                 "a marketplace document": lambda f, d: d.__setitem__(1, [c["name"] for c in f["channels"]].index("marketplace")), "a channel that is not there": lambda f, d: d.__setitem__(1, 99),
                 "channels in another order": lambda f, d: f["channels"].reverse(), "typed text for a Shopify number": lambda f, d: d.__setitem__(4, "call me"), "an item that is not there": lambda f, d: d[6][0].__setitem__(0, 99999),
                 "half a cent": lambda f, d: d[6][0].__setitem__(5, .5), "no fields": lambda f, d: f.pop("line_fields"), "another file": lambda f, d: f.update(schema="zz")}
        got = read(self.days, *[broken(c) for c in cases.values()], {}, None, broken(lambda f, d: f.update(version=2)))["files"]
        for name, x in zip(cases, got):
            self.assertEqual(x.get("code"), "order_lines_unreadable", (name, x.get("message")))
        self.assertEqual([x["code"] for x in got[-3:]], ["order_lines_unreadable", "order_lines_unreadable", "order_lines_version"])
        said = " ".join(x["message"] for x in got)
        for d in self.file["documents"]:
            self.assertNotIn(d[3], said)
        self.assertNotIn("call me", said)

    def test_the_file_counts_only_when_the_nights_list_has_it(self):
        """A server set back to an older version leaves the last file in the folder; its list no longer names it."""
        sha = "ab" * 32
        self.assertEqual(read(self.days, manifests=[{"outputs": {"finance": {"sales_order_lines.json.gz": sha.upper()}}}, {"outputs": {"finance": {"sales_item_days.json.gz": sha}}}, {}, None, {"outputs": {"finance": {"sales_order_lines.json.gz": "zz"}}}])["listed"],
                         [sha, "", "", "", {"code": "order_lines_unreadable"}])


if __name__ == "__main__":
    unittest.main()
