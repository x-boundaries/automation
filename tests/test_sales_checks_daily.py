"""Offline tests for the nightly check against Shopify (scripts/sales_checks_daily.py, #520 rows 98 and 168).

Every order number, item code and price here is made up. Each test runs the real command with the real Shopify client
behind it, in a temp folder. The one thing replaced is the request to Shopify, which a made-up shop answers.
"""

import contextlib
import csv
import gzip
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

import marketplace_weekly as weekly  # noqa: E402
import sales_checks_daily as checks  # noqa: E402
import sales_margin_outputs as outputs  # noqa: E402

if str(REPO / "tests") not in sys.path:
    sys.path.insert(0, str(REPO / "tests"))
import test_sales_margin_build as nightly  # noqa: E402 - the real nightly builder on its made-up lines

FIRST_DAY = date(2026, 8, 1)
STORE, SHOP = "gid://shopify/Shop/1000001", "fake-store.synthetic.invalid"
RIGHTS = ("read_orders", "read_all_orders")
CLIENT_ID, SECRET = "fake-client-id-for-tests", "fake-client-secret-for-tests"
TOKEN = "fake-access-token-for-tests"
ADJUSTMENT = "FAKE-ADJ"


def money(cents):
    return {"shopMoney": {"amount": f"{cents / 100:.2f}"}}


def sale(line, action, net, units=None, code=None, gst=True, discount=0):
    """One line of an order. `net` and `discount` are cents without GST."""
    with_gst = (lambda cents: round(cents * 1.09)) if gst else (lambda cents: cents)
    return {"actionType": action, "lineType": line, "quantity": units, "totalAmount": money(with_gst(net)),
            "totalTaxAmount": money(with_gst(net) - net), "totalDiscountAmountAfterTaxes": money(with_gst(discount)),
            **({"lineItem": {"sku": code}} if line == "PRODUCT" else {})}


def product(code, units, net, action="ORDER", **more):
    return sale("PRODUCT", action, net, units, code, **more)


class FakeShop:
    """Answers as Shopify does: pages of orders, and inside them pages of events and of lines."""

    def __init__(self):
        self.orders, self.rights, self.store, self.bodies = [], RIGHTS, STORE, []
        self.token_rights, self.spoil, self.hidden = None, None, set()
        self.since = "2026-07-31T16:00:00Z"  # midnight in Singapore before AutoCount's first day

    def order(self, name, day, *lines, edited=False, test=False, at="04:00:00", changed=""):
        """`changed` is a later change of the order that sold and refunded nothing, for example a new tag: Shopify's list of changed orders has it."""
        order = {"id": f"gid://shopify/Order/{len(self.orders) + 1}", "name": name, "edited": edited, "test": test, "changed": changed, "events": []}
        self.orders.append(order)
        self.event(name, day, *lines, at=at)
        return order

    def find(self, name):
        return next(order for order in self.orders if order["name"] == name)

    def event(self, name, day, *lines, at="04:00:00"):
        self.find(name)["events"].append({"happenedAt": f"{day}T{at}Z", "lines": list(lines)})

    @staticmethod
    def _page(items, first, after):
        start = int(after or 0)
        return items[start:start + first], {"hasNextPage": start + first < len(items), "endCursor": str(start + first)}

    def _shown(self, order, events, event_after, lines, line_after):
        page, info = self._page(order["events"], events, event_after)
        nodes = []
        for event in page:
            sales, sales_info = self._page(event["lines"], lines, line_after)
            nodes.append({"happenedAt": event["happenedAt"], "sales": {"pageInfo": sales_info, "nodes": sales}})
        return {**{key: order[key] for key in ("id", "name", "edited", "test")}, "agreements": {"pageInfo": info, "nodes": nodes}}

    def _data(self, query, variables):
        if "currentAppInstallation" in query:
            return {"shop": {"id": self.store, "myshopifyDomain": SHOP}, "currentAppInstallation": {"accessScopes": [{"handle": right} for right in self.rights]}}
        if query == checks.ONE_ORDER_QUERY:
            order = next(order for order in self.orders if order["id"] == variables["id"])
            return {"order": self._shown(order, 1, variables["event"], checks.LINES_IN_ONE_ORDER, variables["line"])}
        if query != checks.ORDERS_QUERY:
            raise AssertionError("a question the shop does not know")
        by_name = re.fullmatch(r"name:'(#\d+)'", variables["search"])
        if by_name:
            found = [order for order in self.orders if order["name"].startswith(by_name[1])]  # a search may find more than was asked for
        else:
            if variables["search"] != f"updated_at:>='{self.since}'":
                raise AssertionError("a question the shop does not know")
            found = [order for order in self.orders if order["name"] not in self.hidden and max(order["changed"], *(event["happenedAt"] for event in order["events"])) >= self.since]
        page, info = self._page(found, variables["first"], variables["after"])
        return {"orders": {"pageInfo": info, "nodes": [self._shown(order, checks.EVENTS_ON_A_PAGE, None, checks.LINES_ON_A_PAGE, None) for order in page]}}

    def __call__(self, url, body, headers, timeout):
        text = body.decode("utf-8")
        self.bodies.append(text)
        if url.endswith("/admin/oauth/access_token"):
            answer = {"access_token": TOKEN, "expires_in": 86399, "scope": ",".join(self.token_rights or self.rights)}
        else:
            request = json.loads(text)
            answer = {"data": self._data(request["query"], request["variables"])}
            if self.spoil:
                self.spoil(request, answer)
        return checks.direct.HttpResponse(200, {}, json.dumps(answer).encode("utf-8"))

    def per_day(self, last):
        """Shopify's own net sales per day in cents: products and refund adjustments, on the day in Singapore."""
        days = defaultdict(int)
        for order in self.orders:
            for event in order["events"] if not order["test"] else ():
                day = (datetime.strptime(event["happenedAt"], "%Y-%m-%dT%H:%M:%SZ") + timedelta(hours=8)).date()
                for line in event["lines"] if FIRST_DAY <= day <= last else ():
                    if line["lineType"] in ("PRODUCT", "ADJUSTMENT"):
                        amount, tax = (round(float(line[key]["shopMoney"]["amount"]) * 100) for key in ("totalAmount", "totalTaxAmount"))
                        days[day] += amount - tax
        return days


class FakeAutoCount:
    """AutoCount's nightly files, as scripts/sales_margin_build.py writes them."""

    def __init__(self, folder):
        self.finance, self.sales = folder / "finance", folder / "sales"
        self.finance.mkdir()
        self.sales.mkdir()
        self.documents, self.adjustments, self.status = [], [], "success"
        self.months_with_sales_only = False

    def document(self, kind, number, day, order, *lines, channel="shopify", no_item=0):
        """`lines` are (code, units, net cents, cost cents). `no_item` is money that no item of the document could take, one amount
        or several: the builder names each in the sales lines, and the order lines have the document without them."""
        self.documents.append({"kind": kind, "number": number, "day": day, "order": order, "channel": channel, "lines": [list(line) for line in lines], "no_item": no_item})

    @staticmethod
    def on_no_item(document):
        amounts = document["no_item"]
        return amounts if isinstance(amounts, tuple) else (amounts,) if amounts else ()

    def adjustment(self, order, day, net):
        """The plugin's own line on an invoice. The builder spreads its money over the invoice's items by their size."""
        self.adjustments.append([day, order, net])
        lines = next(d for d in self.documents if d["kind"] == "IV" and d["order"] == order)["lines"]
        self._spread(lines, net)

    @staticmethod
    def _spread(lines, net):
        whole, left = sum(line[2] for line in lines), net
        for line in lines[1:]:
            share = round(net * line[2] / whole)
            line[2] += share
            left -= share
        lines[0][2] += left

    def take_adjustment_off(self, order):
        """As the changed setting or finance would do it."""
        (row,) = [row for row in self.adjustments if row[1] == order]
        self.adjustments.remove(row)
        self._spread(next(d for d in self.documents if d["kind"] == "IV" and d["order"] == order)["lines"], -row[2])

    def write(self, as_of):
        channels = ["marketplace", "shopify", "mg_pos"]
        items = sorted({line[0] for d in self.documents for line in d["lines"]})
        read_on = date.fromisoformat(as_of[:10])
        table = {
            "schema": outputs.ORDER_LINES_SCHEMA, "version": outputs.ORDER_LINES_VERSION, "as_of_local": as_of, "data_from": str(FIRST_DAY), "data_to": str(read_on),
            "channels": [{"name": name} for name in channels], "items": items, "document_fields": list(outputs.DOCUMENT_FIELDS), "line_fields": list(outputs.LINE_FIELDS),
            "documents": [[(date.fromisoformat(d["day"]) - FIRST_DAY).days, channels.index(d["channel"]), d["kind"], d["number"], d["order"], None,
                           [[items.index(code), units, net, 0, net, cost] for code, units, net, cost in d["lines"]]] for d in self.documents]}
        (self.finance / outputs.ORDER_LINES_NAME).write_bytes(gzip.compress(json.dumps(table).encode("utf-8")))
        names, month = {}, FIRST_DAY
        sold_in = {d["day"][:7] for d in self.documents}
        while month <= read_on:
            if self.months_with_sales_only and f"{month:%Y-%m}" not in sold_in:  # as the real builder
                month = (month + timedelta(days=31)).replace(day=1)
                continue
            path = self.sales / f"sales_lines_{month:%Y-%m}.csv"
            with open(path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, outputs.SALES_LINE_FIELDS)
                writer.writeheader()
                for day, order, net in self.adjustments:
                    if day[:7] == f"{month:%Y-%m}":
                        writer.writerow({"doc_date": day, "doc_type": "IV", "mp_order_id": order, "channel": "shopify", "item_code": ADJUSTMENT, "kind": "discount",
                                         "subtotal": net / 100, "allocated_discount": -net / 100, "net_subtotal": 0})
                for d in self.documents:
                    for cents in self.on_no_item(d) if d["day"][:7] == f"{month:%Y-%m}" else ():
                        writer.writerow({"doc_date": d["day"], "doc_type": d["kind"], "doc_no": d["number"], "mp_order_id": d["order"], "channel": d["channel"],
                                         "item_code": "NO-ITEM-CODE", "kind": "discount", "subtotal": cents / 100, "allocated_discount": 0, "net_subtotal": cents / 100})
                    writer.writerows({"doc_date": d["day"], "doc_type": d["kind"], "doc_no": d["number"], "mp_order_id": d["order"], "channel": d["channel"], "item_code": code,
                                      "kind": "product", "net_subtotal": net / 100} for code, _, net, _ in d["lines"] if d["day"][:7] == f"{month:%Y-%m}")
            names[path.name] = self._sha(path)
            month = (month + timedelta(days=31)).replace(day=1)
        (self.finance / "latest_manifest.json").write_text(json.dumps({"status": self.status, "as_of_local": as_of, "outputs": {
            "finance": {outputs.ORDER_LINES_NAME: self._sha(self.finance / outputs.ORDER_LINES_NAME)}, "sales": names}}), encoding="utf-8")

    @staticmethod
    def _sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()


class ChecksCase(unittest.TestCase):
    """One normal order stands in both, so that no test has an empty shop. The job runs in the morning of 27 December."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.shop, self.books = FakeShop(), FakeAutoCount(self.dir)
        self.list_file = self.dir / "finance" / checks.LIST_FILE
        self.settings = {
            "schema": checks.SETTINGS_SCHEMA,
            "shopify": {"store_gid": STORE, "shop_domain": SHOP, "api_version": "2026-10", "client_id_name": "XB_FAKE_CLIENT_ID", "client_secret_name": "XB_FAKE_CLIENT_SECRET"},
            "autocount_finance_folder": str(self.dir / "finance"), "autocount_sales_folder": str(self.dir / "sales"),
            "list_file": str(self.list_file), "work_folder": str(self.dir / "work"), "adjustment_item_code": ADJUSTMENT, "max_autocount_age_hours": 30}
        self.keys = {"XB_FAKE_CLIENT_ID": CLIENT_ID, "XB_FAKE_CLIENT_SECRET": SECRET}
        self.sold("#9001", "2026-12-01", ("SKU-A", 1, 10000, 4000))
        waits = mock.patch.object(checks.direct.time, "sleep")
        waits.start()
        self.addCleanup(waits.stop)

    # --- what happened in the shop
    def sold(self, name, day, *lines, **more):
        """An order that both sides have alike. `lines` are (code, units, net cents, cost cents)."""
        self.shop.order(name, day, *(product(code, units, net) for code, units, net, _ in lines), sale("SHIPPING", "ORDER", 500), **more)
        self.books.document("IV", f"IV-{name[1:]}", day, name, *lines)

    def refunded_twice(self, name="#9101", day="2026-11-10", back="2026-11-14"):
        """Two items, one comes back: the plugin takes it off the invoice and writes a credit note as well."""
        self.sold(name, day, ("SKU-A", 1, 10000, 4000), ("SKU-B", 1, 5000, 2000))
        self.shop.event(name, back, product("SKU-B", -1, -5000, "RETURN"))
        self.books.adjustment(name, day, -5000)
        self.books.document("CN", f"CN-{name[1:]}", back, name, ("SKU-B", -1, -5000, -2000))

    # --- the job
    def job(self, *arguments, expect=None, day="2026-12-27", write=True):
        if write:
            self.books.write(f"{day}T02:40:11")
        path, said = self.dir / "settings.json", io.StringIO()
        path.write_text(json.dumps(self.settings), encoding="utf-8")
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = checks.main([*(arguments or ("run",)), "--config", str(path)], now=lambda: datetime.fromisoformat(f"{day}T05:45:00"),
                               read_key=self.keys.__getitem__, transport=self.shop)
        self.said = said.getvalue()
        if expect:
            self.assertIn(f"({expect})", self.said)
            self.assertEqual(code, checks.CODES[expect][0])
        return code

    def list(self):
        return json.loads(self.list_file.read_text(encoding="utf-8"))

    def status(self):
        return json.loads((self.dir / "work" / "last_run_status.json").read_text(encoding="utf-8"))

    def checked(self, day="2026-12-27"):
        """Run it, hold AutoCount + list against the shop for every single day, and return the orders on the list by number."""
        self.job(expect="done", day=day)
        found, last = self.list(), date.fromisoformat(day) - timedelta(days=1)
        self.assertEqual(found["checked_to"], str(last))
        self.assertLess(self.furthest_day_off(found, last), 10)
        return {entry["order"] or entry["document"]: entry for entry in found["orders"]}

    def furthest_day_off(self, found, last):
        days = defaultdict(int)
        for d in self.books.documents:
            day = date.fromisoformat(d["day"])
            if d["channel"] == "shopify" and day <= last:
                days[day] += sum(line[2] for line in d["lines"]) + sum(self.books.on_no_item(d))
        for entry in found["orders"]:
            for line in entry["lines"]:
                days[FIRST_DAY + timedelta(days=line[0])] += line[3]
        shop = self.shop.per_day(last)
        return max(abs(days[day] - shop[day]) for day in {*days, *shop})

    @staticmethod
    def lines(entry):
        """(day, code, units, net cents, cost cents)"""
        return [(str(FIRST_DAY + timedelta(days=day)), *rest) for day, *rest in entry["lines"]]


class ReasonsTest(ChecksCase):
    def test_orders_that_agree_are_not_listed(self):
        self.assertEqual(self.checked(), {})
        self.assertEqual(self.list()["counts"]["orders_compared"], 1)

    def test_a_refund_taken_off_twice_is_given_back_once(self):
        self.refunded_twice()
        entry = self.checked()["#9101"]
        self.assertEqual((entry["why"], entry["to_put_right"], entry["autocount"], entry["shopify"]), (["refund_twice"], True, [1, 5000], [1, 10000]))
        self.assertEqual(self.lines(entry), [("2026-11-10", "SKU-A", 0, 3333, 0), ("2026-11-10", "SKU-B", 0, 1667, 0)])

    def test_an_exchange_shows_the_new_item_with_its_units_sale_and_newest_cost(self):
        self.sold("#9002", "2026-09-01", ("SKU-NEW", 2, 24000, 9000))
        self.sold("#9003", "2026-10-01", ("SKU-NEW", 1, 12000, 5100))
        self.sold("#9102", "2026-12-10", ("SKU-A", 1, 10000, 4000))
        self.shop.find("#9102")["edited"] = True
        self.shop.event("#9102", "2026-12-12", product("SKU-A", -1, -10000, "RETURN"), product("SKU-NEW", 1, 12000))
        self.books.document("CN", "CN-9102", "2026-12-12", "#9102", ("SKU-A", -1, -10000, -4000))
        entry = self.checked()["#9102"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["replacement_not_invoiced"], True))
        self.assertEqual(self.lines(entry), [("2026-12-12", "SKU-NEW", 1, 12000, 5100)])

    def test_an_exchange_at_the_same_price_is_listed_too(self):
        self.sold("#9102", "2026-12-10", ("SKU-A", 1, 10000, 4000))
        order = self.shop.find("#9102")
        order["edited"] = True
        order["events"][0]["lines"] = [product("SKU-OTHER", 1, 10000)]
        entry = self.checked()["#9102"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["replacement_not_invoiced"], True))
        self.assertEqual(self.lines(entry), [("2026-12-10", "SKU-A", -1, -10000, -4000), ("2026-12-10", "SKU-OTHER", 1, 10000, None)])
        self.assertEqual(self.list()["counts"]["lines_without_cost"], 1)

    def test_a_credit_note_at_list_price(self):
        self.shop.order("#9103", "2026-11-10", product("SKU-A", 1, 8000, discount=2000), product("SKU-B", 1, 5000))
        self.shop.event("#9103", "2026-11-14", product("SKU-A", -1, -8000, "RETURN", discount=-2000))
        self.books.document("IV", "IV-9103", "2026-11-10", "#9103", ("SKU-A", 1, 8000, 4000), ("SKU-B", 1, 5000, 2000))
        self.books.document("CN", "CN-9103", "2026-11-14", "#9103", ("SKU-A", -1, -10000, -4000))
        entry = self.checked()["#9103"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["credit_note_at_list_price"], True))
        self.assertEqual(self.lines(entry), [("2026-11-14", "SKU-A", 0, 2000, 0)])

    def test_an_order_without_gst(self):
        self.shop.order("#9104", "2026-11-10", product("SKU-A", 1, 10900, gst=False))
        self.books.document("IV", "IV-9104", "2026-11-10", "#9104", ("SKU-A", 1, 10000, 4000))
        entry = self.checked()["#9104"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["no_gst"], True))
        self.assertEqual(self.lines(entry), [("2026-11-10", "SKU-A", 0, 900, 0)])

    def test_a_gift_card_is_no_sale(self):
        self.shop.order("#9105", "2026-11-10", sale("GIFT_CARD", "ORDER", 5000, 1, gst=False))
        self.books.document("IV", "IV-9105", "2026-11-10", "#9105", ("SKU-CARD", 1, 5000, 0))
        entry = self.checked()["#9105"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["gift_card"], True))
        self.assertEqual(self.lines(entry), [("2026-11-10", "SKU-CARD", -1, -5000, 0)])

    def test_a_july_order_refunded_in_august_never_reached_autocount(self):
        """Its goods were sold before the first day, and the money that is not on an item goes to its largest item."""
        self.shop.order("#8990", "2026-07-20", product("SKU-A", 1, 10000), product("SKU-B", 1, 5000))
        self.shop.event("#8990", "2026-08-03", product("SKU-B", -1, -5000, "RETURN"), sale("ADJUSTMENT", "RETURN", 200, gst=False))
        self.shop.order("#8991", "2026-07-20", product("SKU-A", 1, 10000))
        self.shop.event("#8991", "2026-08-03", sale("ADJUSTMENT", "RETURN", -300, gst=False))
        found = self.checked()
        self.assertEqual((found["#8990"]["why"], found["#8990"]["to_put_right"]), (["never_in_autocount"], True))
        self.assertEqual(self.lines(found["#8990"]), [("2026-08-03", "SKU-B", -1, -4800, None)])
        self.assertEqual(self.lines(found["#8991"]), [("2026-08-03", "SKU-A", 0, -300, 0)])

    def test_a_credit_note_a_day_later_adds_up_to_zero(self):
        self.sold("#9106", "2026-11-10", ("SKU-A", 1, 10000, 4000))
        self.shop.event("#9106", "2026-11-14", product("SKU-A", -1, -10000, "RETURN"))
        self.books.document("CN", "CN-9106", "2026-11-15", "#9106", ("SKU-A", -1, -10000, -4000))
        entry = self.checked()["#9106"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["credit_note_on_another_day"], False))
        self.assertEqual(self.lines(entry), [("2026-11-14", "SKU-A", -1, -10000, -4000), ("2026-11-15", "SKU-A", 1, 10000, 4000)])

    def test_the_cost_is_the_one_of_the_order_itself_when_it_has_one(self):
        self.sold("#9106", "2026-11-10", ("SKU-A", 1, 10000, 3700))  # a later order had it for 4000
        self.shop.event("#9106", "2026-11-14", product("SKU-A", -1, -10000, "RETURN"))
        self.assertEqual(self.lines(self.checked()["#9106"]), [("2026-11-14", "SKU-A", -1, -10000, -3700)])

    def test_an_adjustment_that_was_taken_back_is_no_reason(self):
        self.refunded_twice()
        self.books.adjustment("#9101", "2026-11-14", 5000)
        self.books.documents[-1]["lines"][0][2] -= 1000
        self.assertEqual(self.checked()["#9101"]["why"], ["not_explained"])

    def test_an_order_cancelled_before_it_was_invoiced_adds_up_to_zero(self):
        self.shop.order("#9107", "2026-11-10", product("SKU-A", 1, 10000))
        self.shop.event("#9107", "2026-11-11", product("SKU-A", -1, -10000, "RETURN"))
        entry = self.checked()["#9107"]
        self.assertEqual((entry["why"], entry["to_put_right"], entry["shopify"]), (["never_in_autocount"], False, [0, 0]))
        self.assertEqual([line[2:4] for line in self.lines(entry)], [(1, 10000), (-1, -10000)])

    def test_an_order_is_no_fault_until_it_is_two_days_old(self):
        self.shop.order("#9108", "2026-12-26", product("SKU-A", 1, 10000))
        entry = self.checked("2026-12-27")["#9108"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["not_in_autocount_yet"], False))
        entry = self.checked("2026-12-28")["#9108"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["never_in_autocount"], True))

    def test_a_refund_of_yesterday_is_no_fault_yet_either(self):
        self.sold("#9109", "2026-11-10", ("SKU-A", 1, 10000, 4000))
        self.shop.event("#9109", "2026-12-26", product("SKU-A", -1, -10000, "RETURN"))
        self.assertEqual(self.checked("2026-12-27")["#9109"]["why"], ["not_in_autocount_yet"])
        self.assertEqual(self.status()["new_not_explained"], 0)
        self.assertEqual(self.checked("2026-12-28")["#9109"]["why"], ["not_explained"])
        self.assertEqual(self.status()["new_not_explained"], 1)

    def test_a_difference_that_is_not_explained_is_new_for_a_week(self):
        self.sold("#9110", "2026-12-10", ("SKU-A", 1, 10000, 4000))
        self.books.documents[-1]["lines"][0][2] = 9000
        for day, new in (("2026-12-17", 1), ("2026-12-18", 0)):
            self.assertEqual(self.checked(day)["#9110"]["why"], ["not_explained"])
            self.assertEqual((self.status()["not_explained"], self.status()["new_not_explained"]), (1, new), day)

    def test_a_refund_of_this_week_is_new_although_the_sale_is_old(self):
        self.refunded_twice(day="2026-08-10", back="2026-12-19")
        for day, new in (("2026-12-26", 1), ("2026-12-27", 0)):
            self.checked(day)
            self.assertEqual((self.status()["to_put_right"], self.status()["new_to_put_right"]), (1, new), day)

    def new(self):
        status = self.status()
        return status["new_to_put_right"], status["new_not_explained"]

    def test_an_old_order_that_comes_on_the_list_tonight_is_new_for_a_week(self):
        """Row 212: an invoice of months ago is changed, and another is taken out of AutoCount."""
        self.sold("#9110", "2026-09-10", ("SKU-A", 1, 10000, 4000))
        self.sold("#9111", "2026-09-11", ("SKU-A", 1, 10000, 4000))
        self.assertEqual(self.checked("2026-12-10"), {})
        next(d for d in self.books.documents if d["order"] == "#9110")["lines"][0][2] = 9000
        self.books.documents = [d for d in self.books.documents if d["order"] != "#9111"]
        for day, new in (("2026-12-11", (2, 1)), ("2026-12-12", (2, 1)), ("2026-12-18", (2, 1)), ("2026-12-19", (0, 0))):
            found = self.checked(day)
            self.assertEqual((self.new(), self.status()["to_put_right"]), (new, 2), day)
            self.assertEqual({name: (entry["why"], entry["since"]) for name, entry in found.items()},
                             {"#9110": (["not_explained"], "2026-12-11"), "#9111": (["never_in_autocount"], "2026-12-11")}, day)

    def test_an_order_that_stood_on_the_list_and_goes_wrong_tonight_is_new(self):
        """First it adds up and nobody has to do anything; then its credit note is changed; then the check loses the reason."""
        self.refunded_twice(day="2026-09-10", back="2026-09-14")
        self.books.document("IV", "DN-9101", "2026-09-20", "#9101", no_item=5000)
        entry = self.checked("2026-12-10")["#9101"]
        self.assertEqual((entry["to_put_right"], entry["since"], self.new()), (False, "2026-09-20", (0, 0)))
        self.books.documents[-1]["no_item"] = 2000
        entry = self.checked("2026-12-11")["#9101"]
        self.assertEqual((entry["to_put_right"], entry["since"], self.new()), (True, "2026-12-11", (1, 0)))
        self.assertEqual((self.checked("2026-12-19")["#9101"]["since"], self.new()), ("2026-12-11", (0, 0)))
        self.books.take_adjustment_off("#9101")
        entry = self.checked("2026-12-20")["#9101"]
        self.assertEqual((entry["why"], entry["since"], self.new()), (["not_explained"], "2026-12-20", (1, 1)))

    def test_an_order_that_is_put_right_in_part_is_not_new_again(self):
        self.refunded_twice(day="2026-09-10", back="2026-09-14")
        self.books.document("IV", "DN-9101", "2026-09-20", "#9101", no_item=2000)
        self.checked("2026-12-10")
        self.books.documents[-1]["no_item"] = 4000
        entry = self.checked("2026-12-11")["#9101"]
        self.assertEqual((entry["to_put_right"], entry["since"], self.new()), (True, "2026-09-20", (0, 0)))

    def test_a_refund_of_this_week_on_an_order_that_stands_on_the_list_is_new(self):
        self.refunded_twice(day="2026-09-10", back="2026-09-14")
        self.checked("2026-12-10")
        self.assertEqual(self.new(), (0, 0))
        self.shop.event("#9101", "2026-12-12", product("SKU-A", -1, -10000, "RETURN"))
        self.books.document("CN", "CN-9101B", "2026-12-12", "#9101", ("SKU-A", -1, -10000, -4000))
        for day, new in (("2026-12-19", (1, 0)), ("2026-12-20", (0, 0))):
            self.assertEqual((self.checked(day)["#9101"]["since"], self.new()), ("2026-09-14", new), day)

    def test_new_is_what_the_last_good_list_did_not_have(self):
        """A night without a list in between, and an order that was put right and goes wrong again."""
        self.sold("#9110", "2026-09-10", ("SKU-A", 1, 10000, 4000))
        line = self.books.documents[-1]["lines"][0]
        self.checked("2026-12-10")
        line[2], self.shop.rights = 9000, ("read_orders",)
        self.job(expect="shopify_rights_differ", day="2026-12-11")
        self.shop.rights = RIGHTS
        self.assertEqual((self.checked("2026-12-12")["#9110"]["since"], self.new()), ("2026-12-12", (1, 1)))
        line[2] = 10000
        self.assertEqual(self.checked("2026-12-13"), {})
        line[2] = 9000
        self.assertEqual((self.checked("2026-12-22")["#9110"]["since"], self.new()), ("2026-12-22", (1, 1)))

    def test_the_first_list_calls_no_old_order_new(self):
        """It has nothing to compare with, so the last day of the order itself counts, also for a document without an order number."""
        self.refunded_twice(day="2026-09-10", back="2026-09-14")
        self.books.document("IV", "IV-HAND", "2026-12-24", "", ("SKU-A", 1, 12345, 4000))
        self.assertEqual({name: entry["since"] for name, entry in self.checked().items()}, {"#9101": "2026-09-14", "IV-HAND": "2026-12-24"})
        self.assertEqual(self.new(), (1, 0))

    def test_nine_cents_are_rounding_and_ten_are_not(self):
        for name, off in (("#9111", 9), ("#9112", 10)):
            self.sold(name, "2026-12-10", ("SKU-A", 1, 10000, 4000))
            self.books.documents[-1]["lines"][0][2] -= off
        self.job(expect="done")
        self.assertEqual([entry["order"] for entry in self.list()["orders"]], ["#9112"])
        self.assertEqual(self.list()["months"]["2026-12"]["rounding_left"], 9)

    def test_two_reasons_on_one_order(self):
        self.refunded_twice()
        self.shop.find("#9101")["edited"] = True
        self.shop.event("#9101", "2026-11-14", product("SKU-NEW", 1, 6000))
        entry = self.checked()["#9101"]
        self.assertEqual(entry["why"], ["refund_twice", "replacement_not_invoiced"])
        self.assertEqual(self.list()["counts"]["by_reason"], {"refund_twice": 1, "replacement_not_invoiced": 1})

    def test_an_order_put_right_by_a_later_document_is_not_counted(self):
        self.refunded_twice()
        self.books.document("IV", "DN-9101", "2026-12-20", "#9101", ("SKU-A", 0, 5000, 0))
        entry = self.checked()["#9101"]
        self.assertEqual((entry["why"], entry["to_put_right"], entry["autocount"][1]), (["refund_twice"], False, 10000))
        self.assertEqual(sum(line[3] for line in self.lines(entry)), 0)
        self.assertEqual(self.status()["to_put_right"], 0)

    def test_a_correction_on_a_document_without_an_item_is_counted_once(self):
        """The Hub has this money from AutoCount, as "on no product". The list says so with an item code of null."""
        self.refunded_twice()
        self.books.document("IV", "DN-9101", "2026-12-20", "#9101", no_item=5000)
        entry = self.checked()["#9101"]
        self.assertEqual(entry["to_put_right"], False)
        self.assertEqual(self.lines(entry)[-1], ("2026-12-20", None, 0, -5000, 0))
        self.assertEqual(sum(line[3] for line in self.lines(entry)), 0)
        self.assertEqual((entry["autocount"], entry["autocount_documents"], entry["shopify"]), ([1, 5000], 3, [1, 10000]))
        first = date.fromisoformat(self.list()["data_from"])
        sold = [(str(first + timedelta(days=day)), *rest) for day, *rest in entry["autocount_lines"]]
        self.assertEqual((sum(line[2] for line in sold), sum(line[3] for line in sold)), (1, 5000), "without the money on no item, as in the orders file")
        self.assertEqual({line[0] for line in sold}, {"2026-11-10", "2026-11-14"})

    def test_a_refund_on_a_credit_note_without_an_item_is_counted_once(self):
        self.sold("#9101", "2026-11-10", ("SKU-A", 1, 10000, 4000), ("SKU-B", 1, 5000, 2000))
        self.shop.event("#9101", "2026-11-14", product("SKU-B", -1, -5000, "RETURN"))
        self.books.document("CN", "CN-9101", "2026-11-14", "#9101", no_item=-5000)
        entry = self.checked()["#9101"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["money_on_no_item"], True), "the day adds up, but the item never came back in AutoCount")
        self.assertEqual(self.lines(entry), [("2026-11-14", None, 0, 5000, 0), ("2026-11-14", "SKU-B", -1, -5000, -2000)])
        self.assertEqual(self.list()["counts"]["not_explained"], 0)

    def test_half_a_correction_on_a_document_without_an_item(self):
        self.refunded_twice()
        self.books.document("IV", "DN-9101", "2026-12-20", "#9101", no_item=2000)
        entry = self.checked()["#9101"]
        self.assertEqual((entry["to_put_right"], sum(line[3] for line in self.lines(entry))), (True, 3000))

    def test_money_on_no_item_beside_an_item_that_was_given_away(self):
        """The builder shares a discount by the items' prices, so a free item takes none of it."""
        self.shop.order("#9119", "2026-12-10", product("SKU-A", 1, 0), sale("ADJUSTMENT", "RETURN", -700))
        self.books.document("IV", "IV-9119", "2026-12-10", "#9119", ("SKU-A", 1, 0, 4000), no_item=-700)
        entry = self.checked()["#9119"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["money_on_no_item"], False))
        self.assertEqual(self.lines(entry), [("2026-12-10", None, 0, 700, 0), ("2026-12-10", "SKU-A", 0, -700, 0)])

    def test_money_on_no_item_that_adds_up_on_another_day(self):
        self.sold("#9101", "2026-11-10", ("SKU-A", 1, 10000, 4000))
        self.shop.event("#9101", "2026-11-14", sale("ADJUSTMENT", "RETURN", -700))
        self.books.document("CN", "CN-9101", "2026-11-16", "#9101", no_item=-700)
        entry = self.checked()["#9101"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["money_on_no_item"], False))
        self.assertEqual(self.lines(entry), [("2026-11-14", "SKU-A", 0, -700, 0), ("2026-11-16", None, 0, 700, 0)])

    def test_money_on_no_item_that_cancels_out_on_its_day_is_no_difference(self):
        """An order stands on the list only with a line to add; without one it would also get the reason of an order too new to judge."""
        self.sold("#9101", "2026-11-10", ("SKU-A", 1, 10000, 4000))
        self.books.document("CN", "CN-9101", "2026-11-14", "#9101", no_item=-700)
        self.books.document("IV", "DN-9101", "2026-11-14", "#9101", no_item=700)
        self.assertNotIn("#9101", self.checked())

    def cancels_out(self, *documents):
        """#9101 is on the list for its refund. It also has money on no item that cancels out on one day."""
        self.refunded_twice()
        for kind, number, cents in documents:
            self.books.document(kind, number, "2026-11-20", "#9101", no_item=cents)
        return self.lines(self.checked()["#9101"])

    def test_money_on_no_item_that_cancels_out_keeps_its_line_on_a_listed_order(self):
        """Row 216: the line tells the Hub that a change of this money cannot be seen in the orders file."""
        lines = self.cancels_out(("CN", "CN-9101B", -5000), ("IV", "DN-9101", 5000))
        self.assertEqual(lines[-1], ("2026-11-20", None, 0, 0, 0))
        self.assertEqual((sum(line[3] for line in lines), self.list()["counts"]["by_reason"]), (5000, {"refund_twice": 1}))

    def test_money_on_no_item_that_cancels_out_on_one_document_keeps_its_line_too(self):
        self.assertEqual(self.cancels_out(("IV", "DN-9101", (5000, -5000)))[-1], ("2026-11-20", None, 0, 0, 0))
        self.books.document("IV", "IV-HAND", "2026-11-21", "", ("SKU-A", 1, 10000, 4000), no_item=(700, -700))
        self.books.document("IV", "IV-NOTHING", "2026-11-21", "", no_item=(700, -700))
        found = self.checked()
        self.assertEqual(self.lines(found["IV-HAND"]), [("2026-11-21", None, 0, 0, 0), ("2026-11-21", "SKU-A", -1, -10000, -4000)])
        self.assertNotIn("IV-NOTHING", found, "it sells nothing")

    def test_a_refund_of_yesterday_is_no_fault_yet_beside_old_money_that_cancels_out(self):
        self.sold("#9109", "2026-11-10", ("SKU-A", 1, 10000, 4000))
        self.books.document("CN", "CN-9109", "2026-11-20", "#9109", no_item=-5000)
        self.books.document("IV", "DN-9109", "2026-11-20", "#9109", no_item=5000)
        self.shop.event("#9109", "2026-12-26", product("SKU-A", -1, -10000, "RETURN"))
        entry = self.checked()["#9109"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["not_in_autocount_yet"], False))
        self.assertIn(("2026-11-20", None, 0, 0, 0), self.lines(entry))

    def test_a_document_without_an_order_number_that_sells_nothing_is_no_difference(self):
        self.books.document("IV", "IV-EMPTY", "2026-12-12", "")
        self.books.document("IV", "IV-GIFT-NOTE", "2026-12-12", "", ("SKU-A", 0, 0, 0))
        found = self.checked()
        self.assertEqual([number for number in ("IV-EMPTY", "IV-GIFT-NOTE") if number in found], [])

    def test_money_on_no_item_that_does_not_add_up_is_still_not_explained(self):
        self.sold("#9101", "2026-11-10", ("SKU-A", 1, 10000, 4000))
        self.shop.event("#9101", "2026-11-14", sale("ADJUSTMENT", "RETURN", -700))
        self.books.document("CN", "CN-9101", "2026-11-14", "#9101", no_item=-900)
        self.assertEqual(self.checked()["#9101"]["why"], ["not_explained"])

    def test_money_on_no_item_without_an_order_number_is_left_out(self):
        self.books.document("CN", "CN-HAND", "2026-12-12", "", no_item=-2500)
        self.assertEqual(self.lines(self.checked()["CN-HAND"]), [("2026-12-12", None, 0, 2500, 0)])

    def test_a_line_without_a_code_never_takes_the_place_of_money_on_no_item(self):
        self.shop.order("#9120", "2026-07-20", sale("SHIPPING", "ORDER", 500))
        self.shop.event("#9120", "2026-08-03", sale("ADJUSTMENT", "RETURN", -300, gst=False))
        self.books.document("CN", "CN-9120", "2026-08-03", "#9120", no_item=-100)
        self.assertEqual(self.lines(self.checked()["#9120"]), [("2026-08-03", "", 0, -300, 0), ("2026-08-03", None, 0, 100, 0)])

    def test_a_document_without_an_order_number_is_left_out(self):
        """An invoice by hand for an order that Shopify has: without its number it would count twice."""
        self.shop.order("#9113", "2026-12-10", product("SKU-A", 1, 10000))
        self.books.document("IV", "IV-HAND", "2026-12-12", "", ("SKU-A", 1, 10000, 4000))
        found = self.checked()
        self.assertEqual((found["IV-HAND"]["order"], found["IV-HAND"]["why"], found["IV-HAND"]["to_put_right"]), ("", ["no_order_number"], True))
        self.assertEqual(self.lines(found["IV-HAND"]), [("2026-12-12", "SKU-A", -1, -10000, -4000)])
        self.assertEqual(found["#9113"]["document"], "")
        self.assertEqual(found["#9113"]["why"], ["never_in_autocount"])

    def test_a_number_that_shopify_does_not_know(self):
        self.books.document("IV", "IV-ODD", "2026-12-10", "#7777", ("SKU-A", 1, 10000, 4000))
        entry = self.checked()["#7777"]
        self.assertEqual((entry["why"], entry["to_put_right"]), (["not_in_shopify"], True))

    def test_an_order_that_the_list_of_orders_left_out_is_asked_for_by_its_number(self):
        self.sold("#9114", "2026-12-10", ("SKU-A", 1, 10000, 4000))
        self.shop.order("#91140", "2026-12-10", product("SKU-A", 1, 10000), edited=True)
        self.shop.hidden |= {"#9114", "#91140"}
        self.job(expect="done")
        self.assertEqual((self.list()["orders"], self.list()["counts"]["orders_compared"]), ([], 2))

    def test_a_line_without_a_code_takes_the_only_item_with_the_same_units(self):
        self.sold("#9115", "2026-12-10", ("SKU-A", 1, 10000, 4000), ("SKU-B", 2, 5000, 2000))
        self.shop.find("#9115")["events"][0]["lines"][1]["lineItem"]["sku"] = None
        self.assertEqual(self.checked(), {})
        self.books.documents[-1]["lines"][0][2] = 9000
        self.assertEqual(self.lines(self.checked()["#9115"]), [("2026-12-10", "SKU-A", 0, 1000, 0)])

    def test_test_orders_and_other_channels_stay_out(self):
        self.shop.order("#9116", "2026-12-10", product("SKU-A", 1, 10000), test=True)
        self.books.document("CS", "CS-1", "2026-12-10", "", ("SKU-A", 1, 10000, 4000), channel="mg_pos")
        self.assertEqual(self.checked(), {})

    def test_the_day_is_the_day_in_singapore_and_today_waits(self):
        self.shop.order("#9117", "2026-11-30", product("SKU-A", 1, 10000), at="16:30:00")  # half past midnight on 1 December
        self.books.document("IV", "IV-9117", "2026-12-01", "#9117", ("SKU-A", 1, 10000, 4000))
        self.shop.order("#9118", "2026-12-26", product("SKU-A", 1, 10000), at="17:00:00")
        self.books.document("CN", "CN-9001", "2026-12-27", "#9001", ("SKU-A", -1, -10000, -4000))
        self.books.document("IV", "IV-TODAY", "2026-12-27", "", ("SKU-A", 1, 10000, 4000))
        self.assertEqual(self.checked(), {})


class NothingTwiceTest(ChecksCase):
    """Part 3e of the plan: whatever finance or the plugin changes, AutoCount + the new list is Shopify's figure."""

    ORDERS = [f"#92{n:02}" for n in range(6)]

    def setUp(self):
        super().setUp()
        for n, name in enumerate(self.ORDERS):
            self.refunded_twice(name, f"2026-1{1 + n % 2}-{3 + n:02}", f"2026-1{1 + n % 2}-{10 + n:02}")

    def twice(self, found):
        return sorted(name for name, entry in found.items() if "refund_twice" in entry["why"])

    def test_today(self):
        self.assertEqual(self.twice(self.checked()), self.ORDERS)

    def test_the_setting_was_changed_or_finance_took_every_adjustment_off(self):
        for name in self.ORDERS:
            self.books.take_adjustment_off(name)
        self.assertEqual(self.checked(), {})

    def test_finance_is_half_way(self):
        for name in self.ORDERS[::2]:
            self.books.take_adjustment_off(name)
        self.assertEqual(sorted(self.checked()), self.ORDERS[1::2])

    def test_finance_removed_the_credit_notes_instead(self):
        self.books.documents = [d for d in self.books.documents if d["kind"] != "CN"]
        found = self.checked()
        self.assertEqual((sorted(found), self.twice(found)), (self.ORDERS, []))  # the day and the units that came back are still wrong

    def test_finance_added_a_new_document_for_each(self):
        for name in self.ORDERS:
            self.books.document("IV", f"DN-{name[1:]}", "2026-12-26", name, ("SKU-A", 0, 5000, 0))
        found = self.checked()
        self.assertEqual((sorted(found), {entry["to_put_right"] for entry in found.values()}), (self.ORDERS, {False}))

    def test_the_plugin_refused_an_invoice(self):
        self.books.documents = [d for d in self.books.documents if d["order"] != self.ORDERS[0]]
        self.books.adjustments = [row for row in self.books.adjustments if row[1] != self.ORDERS[0]]
        self.assertEqual(self.checked()[self.ORDERS[0]]["why"], ["never_in_autocount"])

    def test_each_order_carries_autocounts_own_total(self):
        """So that a list of the night before can be held against newer files, order by order."""
        before = self.checked()
        self.books.take_adjustment_off(self.ORDERS[0])
        for name, entry in before.items():
            now = sum(line[2] for d in self.books.documents if d["order"] == name for line in d["lines"])
            self.assertEqual(entry["autocount"][1] == now, name != self.ORDERS[0], name)

    def test_a_correction_without_an_item_shows_in_the_number_of_documents(self):
        """Its money is not in the nightly order lines, but the document is. Without this last night's list would add it once more."""
        before = self.checked()[self.ORDERS[0]]
        self.books.document("IV", "DN-1", "2026-12-26", self.ORDERS[0], no_item=2000)
        now = self.checked()[self.ORDERS[0]]
        self.assertEqual((before["autocount_documents"], now["autocount_documents"], now["autocount"]), (2, 3, before["autocount"]))
        self.books.document("IV", "DN-2", "2026-12-27", self.ORDERS[0], no_item=1000)  # today is not checked yet
        self.assertEqual(self.checked()[self.ORDERS[0]]["autocount_documents"], 3)


class ReadingTest(ChecksCase):
    """Never a half list: the job reads on, or stops and last night's file stays."""

    def stops(self, code, **more):
        self.job(expect=code, **more)

    def last_night(self):
        self.refunded_twice()
        self.job(expect="done", day="2026-12-26")
        return self.list_file.read_bytes()

    def assert_stays(self, code, change=None):
        before = self.last_night()
        (change or (lambda: None))()
        self.job(expect=code)
        self.assertEqual(self.list_file.read_bytes(), before)
        status = self.status()
        self.assertEqual((status["code"], status["exit"], status["list_of"], status["to_put_right"]), (code, 1, "2026-12-26", 1))

    def test_many_orders_events_and_lines_are_read_to_the_end(self):
        for n in range(checks.ORDERS_ON_A_PAGE * 2 + 1):
            self.sold(f"#93{n:02}", "2026-12-10", ("SKU-A", 1, 10000, 4000))
        many = [(f"SKU-{n}", 1, 1000 + n, 400) for n in range(checks.LINES_IN_ONE_ORDER + 5)]
        self.sold("#9400", "2026-12-10", *many)
        for n in range(checks.EVENTS_ON_A_PAGE + 2):
            self.shop.event("#9400", f"2026-12-{11 + n}", product(f"SKU-{n}", -1, -1000 - n, "RETURN"))
            self.books.document("CN", f"CN-94-{n}", f"2026-12-{11 + n}", "#9400", (f"SKU-{n}", -1, -1000 - n, -400))
        self.assertEqual(self.checked(), {})

    def test_it_waits_as_long_as_shopify_asks_and_reads_on(self):
        """Every page costs more than Shopify has left, so all pages together take minutes."""
        for n in range(checks.ORDERS_ON_A_PAGE * 13):
            self.sold(f"#97{n:02}", "2026-12-10", ("SKU-A", 1, 10000, 4000))
        self.shop.spoil = lambda request, answer: answer.update(extensions={"cost": {"requestedQueryCost": 770, "actualQueryCost": 770, "throttleStatus": {
            "maximumAvailable": 2000, "currentlyAvailable": 0, "restoreRate": 100}}})
        self.assertEqual(self.checked(), {})
        waited = sum(call.args[0] for call in checks.direct.time.sleep.call_args_list)
        self.assertGreater(waited, checks.direct.RETRY_MAX_TOTAL_WAIT_SECONDS)

    def test_an_order_with_many_lines_and_one_event_is_read_to_the_end(self):
        self.sold("#9401", "2026-12-10", *((f"SKU-{n}", 1, 1000 + n, 400) for n in range(checks.LINES_ON_A_PAGE + 1)))
        self.assertEqual(self.checked(), {})

    def test_an_order_whose_lines_never_end_stops_the_job(self):
        self.sold("#9401", "2026-12-10", *((f"SKU-{n}", 1, 1000 + n, 400) for n in range(checks.LINES_ON_A_PAGE + 1)))

        def same_page_again(request, answer):
            if "order" in answer["data"]:
                self.assertLess(len(self.shop.bodies), 20)
                answer["data"]["order"]["agreements"]["nodes"][0]["sales"]["pageInfo"] = {"hasNextPage": True, "endCursor": "1"}
        self.shop.spoil = same_page_again
        self.stops("shopify_cut_short")

    def test_two_orders_with_one_number_stop_the_job(self):
        self.shop.order("#9402", "2026-12-10", product("SKU-A", 1, 10000))["name"] = "#9001"
        self.stops("shopify_cut_short")

    def test_a_line_type_the_job_does_not_know(self):
        self.assert_stays("shopify_unknown_line", lambda: self.shop.event("#9001", "2026-12-20", sale("DUTY", "ORDER", 100)))
        self.assertIn("DUTY", self.said)

    def test_an_action_the_job_does_not_know(self):
        self.assert_stays("shopify_unknown_line", lambda: self.shop.event("#9001", "2026-12-20", product("SKU-A", 1, 100, "UNKNOWN")))

    CHANGED = "2026-09-11T03:00:00Z"  # somebody changed an old order, and nothing was sold or refunded on it

    def left_out(self):
        return self.list()["counts"]["left_out_before_first_day"]

    def test_a_tip_counts_as_nothing(self):
        """On an old order, on the first day that is compared, and when it is paid back."""
        self.shop.order("#8001", "2021-12-03", product("SKU-A", 1, 10000), sale("TIP", "ORDER", 205, gst=False), changed=self.CHANGED)
        self.sold("#9403", str(FIRST_DAY), ("SKU-A", 1, 10000, 4000))
        self.shop.event("#9403", str(FIRST_DAY), sale("TIP", "ORDER", 300, gst=False))
        self.shop.event("#9403", "2026-12-20", sale("TIP", "RETURN", -300, gst=False))
        self.assertEqual(self.checked(), {})
        self.assertEqual(self.list()["months"]["2026-08"], {"autocount": 10000, "shopify": 10000, "rounding_left": 0, "reasons": {}})
        self.assertEqual(self.left_out(), {})
        self.assertNotIn("Left out", self.said)

    def test_an_unknown_line_from_before_autocounts_first_day_is_left_out_and_said(self):
        """A refund of today on such an order still counts. An order with more lines than a page has is read twice and its line counted once."""
        self.shop.order("#8001", "2021-12-03", product("SKU-A", 1, 10000), sale("DUTY", "ORDER", 700), changed=self.CHANGED)
        self.shop.order("#8002", "2021-12-04", *(product(f"SKU-{n}", 1, 1000) for n in range(checks.LINES_ON_A_PAGE)), sale("DUTY", "ORDER", 800),
                        sale("NEW_KIND_2", "UNKNOWN", 900), changed=self.CHANGED)
        self.shop.event("#8002", "2026-12-20", product("SKU-1", -1, -1000, "RETURN"))
        self.shop.order("#8003", "2021-12-05", sale("DUTY", "ORDER", 600), changed=self.CHANGED)
        self.assertEqual(self.lines(self.checked()["#8002"]), [("2026-12-20", "SKU-1", -1, -1000, None)])
        self.assertEqual(self.left_out(), {"DUTY": 3, "NEW_KIND_2": 1})
        said = "Left out from before 2026-08-01, of a type this job does not know: DUTY 3, NEW_KIND_2 1."
        self.assertIn(said, self.said)
        self.job("trial", "--to", str(self.dir / "trial"), expect="tried")
        self.assertIn(said, self.said)
        self.assertNotRegex(self.said, "#|800[123]|[6-9]\\.00")

    def test_an_unknown_line_of_an_order_that_never_counts_is_not_said(self):
        """A test order, and one that the question for another order's number brought along."""
        self.shop.order("#8001", "2021-12-03", sale("DUTY", "ORDER", 700), test=True, changed=self.CHANGED)
        self.sold("#9002", "2026-12-10", ("SKU-A", 1, 10000, 4000))
        self.shop.order("#90022", "2021-12-03", sale("DUTY", "ORDER", 700))
        self.shop.hidden = {"#9002"}
        self.assertEqual(self.checked(), {})
        self.assertEqual(self.left_out(), {})

    def test_an_unknown_line_on_the_first_day_compared_or_later_stops_the_job(self):
        """The first day starts at midnight in Singapore. The day that is not over yet is compared tomorrow."""
        order = self.shop.order("#8001", "2026-07-31", sale("DUTY", "ORDER", 700), at="15:59:59", changed=self.CHANGED)
        self.last_night()
        self.assertEqual(self.left_out(), {"DUTY": 1})
        before = self.list_file.read_bytes()
        for moment in ("2026-07-31T16:00:00Z", "2026-08-01T15:59:59Z", "2026-12-26T18:00:00Z"):
            order["events"][0]["happenedAt"] = moment
            self.stops("shopify_unknown_line")
            self.assertIn("DUTY", self.said)
            self.assertEqual(self.list_file.read_bytes(), before, moment)

    def test_before_the_first_day_only_a_named_type_is_left_out(self):
        """An answer without a type is broken, and an unknown action on a known line can change on which item a refund stands."""
        for line in (sale(None, "ORDER", 700), sale("", "ORDER", 700), sale("a buyer", "ORDER", 700), product("SKU-A", 1, 100, "UNKNOWN"), sale("TIP", "UNKNOWN", 100)):
            self.shop.orders = self.shop.orders[:1]
            self.shop.order("#8001", "2021-12-03", line, changed=self.CHANGED)
            self.stops("shopify_unknown_line")
            self.assertNotIn("buyer", self.said)

    def test_a_cut_or_broken_answer(self):
        def no_cursor(request, answer):
            if "orders" in answer["data"]:
                answer["data"]["orders"]["pageInfo"] = {"hasNextPage": True, "endCursor": None}

        def same_page_again(request, answer):
            if "orders" in answer["data"]:
                answer["data"]["orders"]["pageInfo"] = {"hasNextPage": True, "endCursor": "1"}

        def no_page(request, answer):
            if "orders" in answer["data"]:
                answer["data"]["orders"] = None

        def no_amount(request, answer):
            for order in answer["data"].get("orders", {}).get("nodes", []):
                order["agreements"]["nodes"][0]["sales"]["nodes"][0]["totalAmount"] = None

        def no_orders(request, answer):
            if "orders" in answer["data"]:
                answer["data"]["orders"] = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}

        def partial(request, answer):
            if "orders" in answer["data"]:
                answer["errors"] = [{"message": "made up"}]

        before = self.last_night()
        for spoil in (no_cursor, same_page_again, no_page, no_amount, no_orders, partial):
            with self.subTest(spoil.__name__):
                self.shop.spoil = spoil
                self.job(expect="shopify_cut_short")
                self.assertEqual(self.list_file.read_bytes(), before)

    def test_many_orders_missing_from_shopifys_answer_stop_the_job(self):
        def most_are_gone():
            for n in range(checks.MOST_ASKED_BY_NAME + 1):
                self.books.document("IV", f"IV-95{n:02}", "2026-12-10", f"#95{n:02}", ("SKU-A", 1, 10000, 4000))
        self.assert_stays("shopify_cut_short", most_are_gone)

    def test_shopify_does_not_answer(self):
        def spoil(request, answer):
            raise checks.direct.ShopifyDirectError("shopify_transport_failed", retryable=True)
        self.assert_stays("shopify_not_reached", lambda: setattr(self.shop, "spoil", spoil))

    def test_shopify_keeps_the_orders_from_a_key_that_is_right(self):
        """The app's access to protected customer data is missing: the secret is good, so nobody should change it."""
        def refused(request, answer):
            if "orders" in answer["data"]:
                answer["data"]["orders"] = None
                answer["errors"] = [{"message": "made up", "extensions": {"code": "ACCESS_DENIED"}}]
        self.assert_stays("shopify_orders_refused", lambda: setattr(self.shop, "spoil", refused))

    def test_a_month_that_does_not_add_up(self):
        """Many small differences in one direction are no rounding."""
        def nine_cents_each():
            for n in range(12):
                self.sold(f"#96{n:02}", "2026-12-10", ("SKU-A", 1, 10000, 4000))
                self.books.documents[-1]["lines"][0][2] -= 9
        self.assert_stays("does_not_add_up", nine_cents_each)
        self.assertIn("2026-12", self.said)

    def test_a_list_that_lost_a_line_is_not_used(self):
        real = checks.Difference.as_written

        def without_its_last_line(entry, first_day):
            written = real(entry, first_day)
            return {**written, "lines": written["lines"][:-1]}
        before = self.last_night()
        with mock.patch.object(checks.Difference, "as_written", without_its_last_line):
            self.job(expect="does_not_add_up")
        self.assertEqual(self.list_file.read_bytes(), before)

    def test_autocounts_files(self):
        before = self.last_night()
        orders = self.books.finance / outputs.ORDER_LINES_NAME

        def failed():
            self.books.status = "failed"
            self.books.write("2026-12-27T02:40:11")

        def another_file():
            self.books.status = "success"
            self.books.write("2026-12-27T02:40:11")
            orders.write_bytes(gzip.compress(b"{}"))

        def another_table():
            manifest = self.books.finance / "latest_manifest.json"
            raw = json.loads(manifest.read_text(encoding="utf-8"))
            raw["outputs"]["finance"][orders.name] = hashlib.sha256(orders.read_bytes()).hexdigest()
            manifest.write_text(json.dumps(raw), encoding="utf-8")

        for change, code in ((failed, "autocount_failed"), (another_file, "autocount_incomplete"), (another_table, "autocount_unreadable"),
                             (lambda: self.books.write("2026-12-25T02:40:11"), "autocount_old"), (orders.unlink, "autocount_old")):
            change()
            self.job(expect=code, write=False)
        self.books.write("2026-12-27T02:40:11")
        orders.unlink()
        self.job(expect="autocount_missing", write=False)
        self.assertEqual(self.list_file.read_bytes(), before)

    def sold_every_month(self):
        """The builder writes a month's sales lines only when the month has a sale."""
        self.books.months_with_sales_only = True
        for month in range(8, 12):
            self.sold(f"#97{month:02}", f"2026-{month:02}-15", ("SKU-A", 1, 10000, 4000))

    def test_the_first_days_of_a_month_without_a_sale_yet(self):
        self.sold_every_month()
        self.refunded_twice()
        for day in ("2027-01-01", "2027-01-02"):
            self.assertEqual(sorted(self.checked(day)), ["#9101"])
            self.assertNotIn("2027-01", self.list()["months"])

    def test_any_other_month_that_is_missing_stops_the_job(self):
        self.sold_every_month()
        self.books.write("2027-01-02T02:40:11")
        manifest = self.books.finance / "latest_manifest.json"
        whole = json.loads(manifest.read_text(encoding="utf-8"))
        del whole["outputs"]["sales"]["sales_lines_2026-12.csv"]
        manifest.write_text(json.dumps(whole), encoding="utf-8")
        self.job(expect="autocount_missing", day="2027-01-02", write=False)
        self.assertIn("2026-12", self.said)
        self.books.document("CS", "CS-1", "2027-01-01", "", ("SKU-A", 1, 10000, 4000), channel="mg_pos")  # the month has a sale, so its file must be there
        self.books.write("2027-01-02T02:40:11")
        whole = json.loads(manifest.read_text(encoding="utf-8"))
        del whole["outputs"]["sales"]["sales_lines_2027-01.csv"]
        manifest.write_text(json.dumps(whole), encoding="utf-8")
        self.job(expect="autocount_missing", day="2027-01-02", write=False)
        self.assertIn("2027-01", self.said)

    def test_money_of_a_document_that_the_order_lines_do_not_have(self):
        def another_night():
            self.books.document("CN", "CN-1", "2026-12-20", "#9001", no_item=-1000)
            self.books.write("2026-12-27T02:40:11")
            path, manifest = self.books.finance / outputs.ORDER_LINES_NAME, self.books.finance / "latest_manifest.json"
            table, whole = json.loads(gzip.decompress(path.read_bytes())), json.loads(manifest.read_text(encoding="utf-8"))
            table["documents"].pop()
            path.write_bytes(gzip.compress(json.dumps(table).encode("utf-8")))
            whole["outputs"]["finance"][path.name] = self.books._sha(path)
            manifest.write_text(json.dumps(whole), encoding="utf-8")
        before = self.last_night()
        another_night()
        self.job(expect="autocount_unreadable", write=False)
        self.assertEqual(self.list_file.read_bytes(), before)

    def test_files_older_than_the_last_list_are_not_used(self):
        self.job(expect="done", day="2026-12-27")
        self.books.write("2026-12-26T02:40:11")
        self.job(expect="autocount_old", day="2026-12-27", write=False)


class KeyTest(ChecksCase):
    ASKED = "XbSalesChecks"  # in the text of every question about orders

    def assert_refused(self, code):
        self.job(expect=code)
        self.assertFalse(any(self.ASKED in body for body in self.shop.bodies), "an order was read")
        self.assertFalse(self.list_file.exists())

    def test_a_key_with_another_right_or_one_missing_reads_nothing(self):
        for rights in ((*RIGHTS, "write_orders"), (*RIGHTS, "read_customers"), ("read_orders",), ("read_all_orders",), ("write_orders",)):
            with self.subTest(rights):
                self.shop.rights, self.shop.token_rights = rights, None
                self.assert_refused("shopify_rights_differ")
                self.shop.token_rights = RIGHTS  # the sign-in says two rights, the app has others
                self.assert_refused("shopify_rights_differ")

    def test_another_store_reads_nothing(self):
        self.shop.store = "gid://shopify/Shop/1000002"
        self.assert_refused("shopify_wrong_store")

    def test_the_question_names_no_buyer(self):
        """A closed list, so that any new field has to be added here on purpose. `name` is the order number."""
        words = set()
        for query in (checks.ORDERS_QUERY, checks.ONE_ORDER_QUERY):
            words |= set(re.findall(r"\$?\b[A-Za-z]+\b", query))
        self.assertEqual({word for word in words if not word.startswith("$")} - {"query", "String", "Int", "ID", "on", "fragment"}, {
            "XbSalesChecksOrders", "XbSalesChecksOneOrder", "SaleLine", "Sale", "ProductSale", "orders", "order", "first", "after", "sortKey", "id", "name",
            "edited", "test", "agreements", "happenedAt", "sales", "pageInfo", "hasNextPage", "endCursor", "nodes", "actionType", "lineType", "quantity",
            "totalAmount", "totalTaxAmount", "totalDiscountAmountAfterTaxes", "shopMoney", "amount", "lineItem", "sku"})
        self.refunded_twice()
        self.job(expect="done")
        for body in self.shop.bodies:
            self.assertNotRegex(body, r"(?i)customer|email|phone|address|firstName|lastName|billing|note|mutation")

    def test_only_its_own_questions_are_allowed(self):
        client = checks.ShopifyOrders(self._settings(), lambda name: CLIENT_ID, self.shop)
        with self.assertRaises(checks.direct.ShopifyDirectError):
            client.execute("query { customers(first: 1) { nodes { id } } }", {})
        self.assertEqual(self.shop.bodies, [])

    def _settings(self):
        path = self.dir / "settings.json"
        path.write_text(json.dumps(self.settings), encoding="utf-8")
        return checks.Settings.load(path)

    def test_a_key_that_is_not_there(self):
        self.settings["shopify"]["client_secret_name"] = "XB_FAKE_MISSING"
        with mock.patch.object(checks.health, "read_credential_bytes", side_effect=checks.health.CredentialUnavailable):
            real = checks.read_key
            with self.assertRaises(weekly.JobError) as caught:
                real("XB_FAKE_MISSING")
        self.assertEqual((caught.exception.code, caught.exception.where), ("key_missing", "XB_FAKE_MISSING"))

    def test_a_key_that_was_saved_badly(self):
        for name in tuple(self.keys):
            for bad in ("", SECRET + "\n", "short", "with a space in it"):
                with self.subTest(name=name, bad=bad), mock.patch.dict(self.keys, {name: bad}):
                    for command in (("run",), ("trial", "--to", str(self.dir / "trial"))):
                        self.job(*command, expect="shopify_key_refused")
                        self.assertNotIn(SECRET, self.said)
        self.assertEqual(self.shop.bodies, [])

    def test_the_key_is_read_where_toolkit_env_keeps_it(self):
        with mock.patch.object(checks.health, "read_credential_bytes", return_value=SECRET.encode("utf-8")) as read:
            self.assertEqual(checks.read_key("XB_FAKE_CLIENT_SECRET"), SECRET)
        read.assert_called_once_with("ai-agent-toolkit/env/XB_FAKE_CLIENT_SECRET")


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to run the Hub's own code")
class WholeWay(ChecksCase):
    """The real nightly builder makes AutoCount's files and the real command the list. Also used by test_hub_shopify.py.

    One order of 150.00: one item for 50.00 comes back, and the plugin takes it off twice."""

    ADJUSTMENT = {"item_code": "ZA003", "item_description": "Adjustment", "item_group": "FAKE-FEE-GROUP", "item_category": "", "item_brand": "", "qty": "1", "cost": "0"}

    def setUp(self):
        super().setUp()
        with open(nightly.LINES, newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            self.head, rows = reader.fieldnames, list(reader)
        self.jacket = {**next(row for row in rows if row["doc_no"] == "IV-2611-0301"), "mp_order_id": "#1001", "order_id": "7001", "doc_no": "IV-A", "doc_date": "2026-11-10",
                       "subtotal": "100.00", "cost": "40.00"}
        self.others = [row for row in rows if row["doc_no"] != "IV-2611-0301"]
        socks = {**self.jacket, "item_code": "ZP002", "item_description": "Test Socks", "item_category": "SOCKS", "subtotal": "50.00", "cost": "20.00", "qty": "1"}
        self.taken_off = {**self.jacket, **self.ADJUSTMENT, "subtotal": "-50.00"}
        self.credit_note = {**socks, "doc_type": "CN", "doc_no": "CN-A", "doc_date": "2026-11-14", "qty": "-1", "subtotal": "-50.00", "cost": "-20.00"}
        self.sale = [self.jacket, socks]
        self.shop.orders.clear()
        self.shop.order("#1001", "2026-11-10", product(self.jacket["item_code"], 1, 10000), product("ZP002", 1, 5000))
        self.shop.event("#1001", "2026-11-14", product("ZP002", -1, -5000, "RETURN"))

    def build(self, *lines, as_of="2026-12-01T02:40:11"):
        """AutoCount's nightly files with these sales lines beside the fixture's; the list job then reads them. -> their folder."""
        path = self.dir / "lines.csv"
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, self.head)
            writer.writeheader()
            writer.writerows([*self.others, *lines])
        run = nightly.BuildRun(str(self.dir), lines=(path,), as_of=as_of)
        self.assertEqual(run.proc.returncode, 0, run.proc.stdout + run.proc.stderr)
        finance, sales = run.out / "finance", run.out / "sales"
        table = json.loads(gzip.decompress((finance / outputs.ORDER_LINES_NAME).read_bytes()))
        (finance / "latest_manifest.json").write_text(json.dumps({"status": "success", "as_of_local": table["as_of_local"], "outputs": {
            place.name: {file.name: FakeAutoCount._sha(file) for file in place.iterdir() if file.is_file()} for place in (finance, sales)}}), encoding="utf-8")
        self.list_file = finance / checks.LIST_FILE
        self.settings.update(autocount_finance_folder=str(finance), autocount_sales_folder=str(sales), list_file=str(self.list_file), adjustment_item_code="ZA003")
        self.shop.since = f"{date.fromisoformat(table['data_from']) - timedelta(days=1)}T16:00:00Z"
        return finance


class WholeWayTest(WholeWay):
    """The Hub's own code adds AutoCount up."""

    HUB = """const hub = require(process.argv[1]), model = hub.parseItemDays(JSON.parse(require("fs").readFileSync(0, "utf8")));
        console.log(JSON.stringify(hub.totals(model, model.dataFrom, model.dataTo, ["shopify"], {})));"""

    def night(self, *lines):
        """(what the Hub reads from AutoCount, what the list adds) in cents."""
        finance = self.build(*lines)
        self.job(expect="done", day="2026-12-01", write=False)
        added = subprocess.run([shutil.which("node"), "-e", self.HUB, str(REPO / "dashboards" / "hub" / "hub_metrics.js")],
                               input=gzip.decompress((finance / outputs.ITEM_DAYS_NAME).read_bytes()), capture_output=True, timeout=60)
        self.assertEqual(added.returncode, 0, added.stderr.decode("utf-8", "replace"))
        return json.loads(added.stdout)["sales"], sum(line[3] for order in self.list()["orders"] for line in order["lines"])

    def test_today(self):
        self.assertEqual(self.night(*self.sale, self.taken_off, self.credit_note), (5000, 5000))

    def test_finance_gives_it_back_on_a_document_with_only_the_adjustment_line(self):
        back = {**self.taken_off, "doc_no": "DN-A", "doc_date": "2026-11-24", "subtotal": "50.00"}
        self.assertEqual(self.night(*self.sale, self.taken_off, self.credit_note, back), (10000, 0))
        self.assertEqual(self.list()["counts"]["to_put_right"], 0)

    def test_the_refund_is_a_credit_note_without_an_item(self):
        note = {**self.taken_off, "doc_type": "CN", "doc_no": "CN-B", "doc_date": "2026-11-14", "item_code": "NO-ITEM-CODE", "item_group": "", "qty": "0"}
        self.assertEqual(self.night(*self.sale, note), (10000, 0))
        self.assertEqual([order["why"] for order in self.list()["orders"]], [["money_on_no_item"]], "it adds up, but the Hub has the refund on no day")


class ListFileTest(ChecksCase):
    def test_the_first_list_and_its_shape(self):
        self.refunded_twice()
        self.assertFalse(self.list_file.exists())
        self.job(expect="done")
        found = self.list()
        self.assertEqual(sorted(found), ["autocount_as_of", "basis", "checked_to", "counts", "data_from", "line_fields", "made_at", "months", "orders", "schema"])
        self.assertEqual((found["schema"], found["data_from"], found["autocount_as_of"]), ("xb.shopify_differences.v1", "2026-08-01", "2026-12-27T02:40:11"))
        self.assertEqual(found["line_fields"], ["day", "item_code", "units", "net_sale", "cost"])
        self.assertEqual(sorted(found["orders"][0]), ["autocount", "autocount_documents", "autocount_lines", "document", "lines", "order", "shopify", "since", "to_put_right", "why"])
        self.assertEqual(found["months"]["2026-11"], {"autocount": 5000, "reasons": {"refund_twice": 5000}, "rounding_left": 0, "shopify": 10000})

    def test_a_copy_that_was_cut_short_is_put_right_by_the_next_run(self):
        self.job(expect="done", day="2026-12-26")
        whole = self.list_file.read_bytes()
        self.list_file.write_bytes(whole[:50])
        self.shop.rights = ("read_orders",)
        self.job(expect="shopify_rights_differ")
        self.assertEqual(self.list_file.read_bytes(), whole)

    def test_a_copy_that_cannot_be_written_is_said(self):
        self.job(expect="done", day="2026-12-26")
        before = self.list_file.read_bytes()
        self.refunded_twice()
        for broken in ({"side_effect": OSError}, {"side_effect": lambda path, data: None}):
            with mock.patch.object(weekly, "_write_in_place", **broken):
                self.job(expect="list_not_copied")
        self.assertEqual(self.list_file.read_bytes(), before)
        self.assertEqual(self.status()["code"], "list_not_copied")
        self.job(expect="done")
        self.assertEqual(len(self.list()["orders"]), 1)

    def copy_breaks(self, times):
        """The copy stops half way, and what is written after that not at all, `times` in all."""
        real, left = weekly._write_in_place, [times]

        def broken(path, data):
            if not left[0]:
                return real(path, data)
            left[0] -= 1
            if left[0] == times - 1:
                with open(path, "r+b") as handle:
                    handle.write(data[:len(data) // 2])
            raise OSError
        return mock.patch.object(weekly, "_write_in_place", broken)

    def test_a_copy_that_stops_half_way_leaves_the_list_of_the_night_before(self):
        self.job(expect="done", day="2026-12-26")
        before = self.list_file.read_bytes()
        self.refunded_twice()
        for day in range(27, 32):
            with self.copy_breaks(1):
                self.job(expect="list_not_copied", day=f"2026-12-{day}")
            self.assertEqual(self.list_file.read_bytes(), before)
            self.assertEqual((self.status()["list_of"], self.status()["to_put_right"]), ("2026-12-26", 0))  # what the Hub has, so the health check sees its age
        self.job(expect="done", day="2027-01-01")
        self.assertEqual((self.status()["list_of"], self.status()["to_put_right"]), ("2027-01-01", 1))

    def test_when_the_list_before_cannot_be_put_back_either_the_hub_has_none(self):
        self.job(expect="done", day="2026-12-26")
        self.refunded_twice()
        with self.copy_breaks(2):
            self.job(expect="list_not_copied")
        with self.assertRaises(ValueError):  # the start of the new list and the end of the old one must not read as a list
            self.list()
        self.assertEqual((self.status()["list_of"], self.status()["orders"]), (None, 0))

    def test_a_first_copy_that_stops_half_way_leaves_no_half_list(self):
        self.refunded_twice()
        with self.copy_breaks(1):
            self.job(expect="list_not_copied")
        self.assertEqual((self.list_file.read_bytes(), self.status()["list_of"]), (b"", None))

    def test_a_list_of_the_hub_without_its_counts_is_no_list(self):
        self.list_file.write_text(json.dumps({"schema": checks.LIST_SCHEMA, "autocount_as_of": "2026-12-26T02:40:11", "orders": []}), encoding="utf-8")
        with mock.patch.object(weekly, "_write_in_place", side_effect=OSError):
            self.job(expect="list_not_copied")
        self.assertIsNone(self.status()["list_of"])

    def test_a_drive_that_is_not_there(self):
        """The folder is never made: it would be a folder on this PC that nobody reads."""
        self.settings["list_file"] = str(self.dir / "gone" / checks.LIST_FILE)
        self.job(expect="list_not_copied")
        self.assertFalse((self.dir / "gone").exists())

    def no_list(self):
        return self.status()["list_of"], self.status()["no_list_since"]

    def test_the_status_says_since_when_the_hub_has_no_list(self):
        """Row 215: from the day of the last list it had, through every night without one, until it has one again."""
        self.job(expect="done", day="2026-12-20")
        self.assertEqual(self.no_list(), ("2026-12-20", None))
        there, self.settings["list_file"] = self.settings["list_file"], str(self.dir / "gone" / checks.LIST_FILE)
        for day in range(21, 26):
            self.job(expect="list_not_copied", day=f"2026-12-{day}")
            self.assertEqual(self.no_list(), (None, "2026-12-20"), day)
        self.settings["list_file"] = there
        self.job(expect="done", day="2026-12-26")
        self.assertEqual(self.no_list(), ("2026-12-26", None))

    def test_a_hub_that_never_had_a_list_counts_from_the_first_run(self):
        self.shop.rights = ("read_orders",)
        for day in ("2026-12-20", "2026-12-21"):
            self.job(expect="shopify_rights_differ", day=day)
            self.assertEqual(self.no_list(), (None, "2026-12-20"))
        (self.dir / "work" / checks.STATUS_FILE).write_text("{", encoding="utf-8")  # nobody can say since when
        self.job(expect="shopify_rights_differ", day="2026-12-22")
        self.assertEqual(self.no_list(), (None, "2026-12-22"))

    def test_the_first_thing_that_went_wrong_is_named(self):
        self.job(expect="done", day="2026-12-26")
        self.list_file.unlink()
        self.shop.rights = ("read_orders",)
        with mock.patch.object(weekly, "_write_in_place", side_effect=OSError):
            self.job(expect="shopify_rights_differ")

    def test_a_damaged_copy_of_its_own_is_made_new(self):
        self.refunded_twice()
        self.job(expect="done", day="2026-12-26")
        own = self.dir / "work" / checks.LIST_FILE
        for damage in (b"", b"[]", b'{"schema": "xb.shopify_differences.v1"}', b'{"schema": "xb.shopify_differences.v1", "autocount_as_of": "2026-12-26T02:40:11"}',
                       self.list_file.read_bytes().replace(b'"since"', b'"other"')):
            own.write_bytes(damage)
            self.job(expect="done")
            self.assertEqual(own.read_bytes(), self.list_file.read_bytes())
            self.assertEqual(self.list()["schema"], checks.LIST_SCHEMA)

    def test_a_trial_touches_nothing_but_its_own_folder(self):
        self.refunded_twice()
        self.job("trial", "--to", str(self.dir / "trial"), expect="tried")
        self.assertEqual([p.name for p in (self.dir / "trial").iterdir()], [checks.LIST_FILE])
        self.assertFalse(self.list_file.exists() or (self.dir / "work" / "last_run_status.json").exists())
        self.assertIn("1 to put right", self.said)
        self.job("trial", "--to", str(self.dir / "finance"), expect="settings_invalid")
        self.assertFalse(self.list_file.exists())
        (self.dir / "clone" / ".git").mkdir(parents=True)
        self.job("trial", "--to", str(self.dir / "clone" / "trial"), expect="settings_invalid")
        self.assertFalse((self.dir / "clone" / "trial").exists())

    def test_two_runs_at_once(self):
        with weekly.RunLock(self.dir / "work"):
            self.job(expect="run_in_progress")
        self.assertFalse(self.list_file.exists())


class NothingPrivateTest(ChecksCase):
    def test_status_and_screen_have_no_order_and_no_amount(self):
        self.refunded_twice()
        self.books.document("IV", "IV-HAND", "2026-12-12", "", ("SKU-A", 1, 12345, 4000))
        seen = ""
        for expect, change in (("done", None), ("shopify_unknown_line", lambda: self.shop.event("#9001", "2026-12-20", sale("DUTY", "ORDER", 12345)))):
            if change:
                change()
            self.job(expect=expect)
            seen += self.said + json.dumps(self.status())
        for private in ("9101", "9001", "IV-HAND", "SKU", "123.45", "12345", "50.00", "5000", SECRET, CLIENT_ID, TOKEN, str(self.dir)):
            self.assertNotIn(private, seen)
        self.assertEqual(sorted(self.status()), sorted([
            "schema", "finished_at", "code", "exit", "list_of", "no_list_since", "orders", "to_put_right", "new_to_put_right", "not_explained", "new_not_explained", "lines_without_cost"]))

    def test_a_fault_in_the_program_says_nothing_private(self):
        with mock.patch.object(checks.Comparison, "__init__", side_effect=RuntimeError("#9001 of a buyer")):
            self.job(expect="internal_error")
        self.assertEqual((self.status()["code"], self.status()["exit"], self.status()["list_of"]), ("internal_error", 3, None))
        self.assertNotIn("9001", self.said)


class SettingsTest(ChecksCase):
    def test_wrong_settings_stop_every_command(self):
        good = json.dumps(self.settings)
        for key, value in (("schema", "x"), ("work_folder", "relative"), ("list_file", str(self.dir / "finance" / "other.json")), ("adjustment_item_code", ""),
                           ("max_autocount_age_hours", 0), ("max_autocount_age_hours", True), ("extra", 1), ("work_folder", str(REPO / "somewhere"))):
            self.settings = {**json.loads(good), key: value}
            self.job("check-settings", expect="settings_invalid")
            self.assertIn(key, self.said)
        for key, value in (("store_gid", "1000001"), ("shop_domain", "example.com"), ("api_version", "latest"), ("client_id_name", "REPLACE"), ("client_secret_name", "lower_case_name")):
            self.settings = json.loads(good)
            self.settings["shopify"][key] = value
            self.job("run", expect="settings_invalid")
            self.assertIn(f"shopify.{key}", self.said)
        self.assertEqual(self.shop.bodies, [])

    def test_good_settings_read_no_key_and_ask_nothing(self):
        self.job("check-settings", expect="settings_ok")
        self.assertEqual(self.shop.bodies, [])

    def test_the_example_has_every_key_and_cannot_run(self):
        example = json.loads((REPO / "config" / "sales_checks.example.json").read_text(encoding="utf-8"))
        self.assertEqual((set(example) - {"notes"}, set(example["shopify"])), (set(self.settings), set(self.settings["shopify"])))
        self.settings = example
        self.job("check-settings", expect="settings_invalid", write=False)


class RunbookTest(unittest.TestCase):
    def test_every_code_and_reason_is_explained(self):
        """A code on the screen or a reason in the list that the runbook does not name helps nobody."""
        text = (REPO / "docs" / "sales_checks.md").read_text(encoding="utf-8")
        reasons = (checks.TWICE, checks.NOT_INVOICED, checks.LIST_PRICE, checks.NO_GST, checks.GIFT_CARD, checks.ON_NO_ITEM, checks.OTHER_DAY, checks.NEVER, checks.NOT_YET,
                   checks.NO_NUMBER, checks.NOT_IN_SHOPIFY, checks.NOT_EXPLAINED)
        self.assertEqual([word for word in (*checks.CODES, *reasons) if f"`{word}`" not in text], [])


class InstallerTest(ChecksCase):
    """The installer with -DryRun only: it stops before Register-ScheduledTask. The user and the task name are made up."""

    INSTALLER = REPO / "scripts" / "install_sales_checks_task.ps1"

    def install(self):
        self.job("check-settings")  # writes the settings file
        done = subprocess.run([shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.INSTALLER),
                               "-PythonExe", sys.executable, "-UserId", "EXAMPLE-PC\\example-user", "-TaskName", "XB sales checks installer test (never registered)",
                               "-ConfigPath", str(self.dir / "settings.json"), "-DryRun"], capture_output=True, text=True, timeout=180, cwd=self.dir)
        return done.returncode, done.stdout + done.stderr

    @unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell is not installed")
    def test_dry_run(self):
        code, out = self.install()
        self.assertEqual(code, 0, out)
        for line in ("would register \\XB\\XB sales checks installer test (never registered) (disabled)", "every day at 05:45", "(settings_ok)",
                     "Pinned clone: NO", "Nothing was registered."):
            self.assertIn(line, out)
        self.settings["shopify"]["shop_domain"] = "example.com"
        code, out = self.install()
        self.assertNotEqual(code, 0, out)
        self.assertIn("Settings check failed", out)
        self.assertNotIn("Dry run:", out)

    def test_what_it_registers(self):
        """Read from the text: the tests never let it register anything."""
        text = self.INSTALLER.read_text(encoding="ascii")
        for part in ("-Daily -At $startAt", ".AddHours(5).AddMinutes(45)", "-StartWhenAvailable", "-MultipleInstances IgnoreNew", "(New-TimeSpan -Minutes 30)", "    -Disable\n",
                     "-LogonType Interactive", "-RunLevel Limited", '`" run --config `"$ConfigPath`"', "Assert-XbPinnedClone $pinProblem"):
            self.assertIn(part, text)
        self.assertLess(text.index("if ($DryRun)"), text.index("Register-ScheduledTask `\n"))
        self.assertEqual(text.count("Register-ScheduledTask `"), 1)


if __name__ == "__main__":
    unittest.main()
