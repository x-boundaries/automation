"""Offline tests of the daily list of items that need auto-sync (#546 rows 3, 82, 84, 85, 86, 94 to 96, 98, 99, 103
and 105 to 107).

No SQL Server, AutoCount, n8n or network: a fake source answers the job's own query texts with rows shaped like
the real tables, and a fake transport records the email POST. Every code, name and number is made up.
"""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import autocount_auto_sync_list as job  # noqa: E402
import autocount_stock_balance_hourly as stock  # noqa: E402

EXAMPLE = ROOT / "config" / "autocount_auto_sync_list.example.json"
INSTALLER = ROOT / "scripts" / "install_autocount_auto_sync_list_task.ps1"
RUNBOOK = ROOT / "docs" / "autocount2-automation" / "auto_sync_list_runbook.md"
STATUS_FIXTURE = ROOT / "tests" / "fixtures" / "auto_sync_list_status.fake.fixture"
EVENT_FIXTURE = ROOT / "tests" / "fixtures" / "auto_sync_list_event.fake.fixture"
SGT = timezone(timedelta(hours=8))
DAY_1 = datetime(2026, 12, 7, 6, 55, 11, tzinfo=SGT)
ENV = {
    "AUTOCOUNT_EXPECTED_SQL_LOGIN": "EXAMPLE\\reader",
    "AUTOCOUNT_EXPECTED_SQL_USER": "reader",
    "AUTOCOUNT_EXPECTED_SQL_DATABASE": "AED_EXAMPLE_BOOK",
    "XB_TEST_ALERT_SECRET": "FAKE-SECRET-0001",
}
IDENTITY = {"login": "EXAMPLE\\reader", "user": "reader", "database": "AED_EXAMPLE_BOOK", "is_sysadmin": 0, "is_db_owner": 0}

# A changed query text must be reviewed, and this table updated with it.
PINNED_QUERY_SHA256 = {
    "auto_sync": "3d5f1a61663f20c19bb6abdddeb593f6bb6f14fb07d0f6aa6a473bc71eabcabf",
    "balances": "a61359d4a7bfd9951b0103278d4305bcbb48ce18dbab32d5c55e53343b3c95d2",
    "cards": "15f4cc21d72e89947e96ef76d5ffd0eab9d8445fa0bd00a386dbce50ff7e6868",
    "identity": "5429df38941a267a8ece8d3c8e3a6b4b9543974ee4e11d13d0386b1d17ba36f6",
    "items": "290f0ecf99a2b56f4933f3c48d70f678206b3a5d38dc24513e0f91c8b25fcc1c",
    "links": "99f3ce0ec093c24823d40bd76d03fb7a6c1ab9207018531b14bc25964355035d",
    "links_written": "a6877af47f5866926df23abe5a2beed4db11f4d3b02023f8f1ff94379be00490",
    "multi_uom": "6009384a934acd182a0bf39218113836ba326c50eeecd1dfcabacd84df9e73ca",
    "online_places": "f72f0a44d9b2fbd04a19108a529a54ebaea29be615b35126627efc5dbaea321c",
    "order_lines": "d332c5efe8f835244320fa1f46a2723e6631a5535f9f86afbe0698e64ef2008a",
    "sql_time": "55ea2791766679fd010ed952b66c92c99af438d8d8b1f972a256b83a251217bd",
    "supplier_stock": "d9e17ab4f279a88f9be9902f2b9e2780bb7945f14ab949c4773d58ceff7eff11",
}


class FakeBook:
    """AutoCount as the job sees it. ``now`` moves with the test's day; the rest changes only by hand."""

    def __init__(self):
        self.items, self.links, self.auto_sync, self.balances = {}, [], [], []
        self.cards, self.supplier = [], []  # one row per unit of an item; supplier goods as AutoCount keeps them
        self.links_written = datetime(2026, 12, 7, 5, 0)
        self.multi_uom, self.identity, self.opened, self.fail, self.queries = 0, dict(IDENTITY), 0, [], []
        self.now = None
        self.online, self.kits, self.written_refused = {"HQ": "T", "SHOP": "T"}, [], False  # place: supplier goods too
        self.warehouse_ids = {"HQ": 71, "SHOP": 72}  # place: SiteGiant's id of it
        self.set_up = {}  # product: the places that SiteGiant has it at; one that is not here is at every place. None: not said
        self.orders = []  # order lines beside the healthy one that came in an hour ago
        self.healthy_order = True
        self.refresh = None  # what the plugin writes between the reads of its list and of its write time
        self.item("OK-1", stock={"HQ": 9}, auto_sync=True)  # a healthy item is always there

    def item(self, code, stock=None, link=True, auto_sync=False, name=None, size="M", colour="BLUE", active="T", control="T",
             card=("T",), created=datetime(2026, 11, 1, 10, 0), style=None):
        self.items[code] = {"ItemCode": code, "Description": name or "Fake " + code, "StockColour": colour, "StockSize": size,
                            "IsActive": active, "StockControl": control, "CreatedTimeStamp": created,
                            "ItemBrand": "FAKE", "ItemClass": style or "ST-" + code, "Desc2": "Fake Style", "StockGender": ""}
        self.card(code, *card)
        if link:
            self.links.append(code)
        if auto_sync:
            self.auto_sync.append({"ItemCode": code, "IsActive": "T"})
        self.stock(code, stock or {})

    def card(self, code, *units):
        """The field Auto Sync on the item card, one value for each unit of the item."""
        self.cards = [row for row in self.cards if row["ItemCode"] != code] + [{"ItemCode": code, "AutoSync": value} for value in units]

    def goods(self, code, place, balance):
        """Supplier goods: below 0 is what stands with us."""
        self.supplier.append({"ItemCode": code, "Location": place, "BalQty": Decimal(balance)})

    def stock(self, code, places):
        self.balances = [row for row in self.balances if row["ItemCode"] != code] + [
            {"ItemCode": code, "UOM": "PCS", "BaseUOM": "PCS", "Location": place.lower() + " ", "BalQty": Decimal(pieces),
             "LocationDescription": place + " store"} for place, pieces in places.items()]

    def tick(self, code):
        self.auto_sync.append({"ItemCode": code, "IsActive": "T"})

    def order(self, sku, linked, day=1, channel="Shopee", hour=5, cancelled=False):
        """An order line of that day: the shop's own SKU, and the product that SiteGiant linked it to."""
        self.orders.append({"Channel": channel, "OrderedAt": DAY_1.replace(tzinfo=None, hour=hour, minute=0, second=0) + timedelta(days=day - 1),
                            "ShopSku": sku, "LinkedSku": linked, "Cancelled": int(cancelled)})

    def order_lines(self):
        now = self.now.replace(tzinfo=None)
        healthy = [{"Channel": "Shopify", "OrderedAt": now - timedelta(hours=1), "ShopSku": "OK-1", "LinkedSku": "OK-1", "Cancelled": 0}]
        first = now - timedelta(days=job.ORDER_DAYS)
        return [dict(row) for row in self.orders if first <= row["OrderedAt"] <= now] + healthy * self.healthy_order

    # The source and its session are one object here.
    def open_session(self):
        self.opened += 1
        if self.fail:
            raise self.fail.pop(0)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read_identity(self):
        return dict(self.identity)

    def read_sql_time(self):
        return self.now

    def read_balances(self):
        return [dict(row) for row in self.balances]

    def read_multi_uom_item_count(self):
        return self.multi_uom

    def _fetch_dicts(self, sql, params=None):
        self.queries.append(sql)
        if sql == job.LINK_WRITTEN_QUERY and self.written_refused:
            raise stock.SourceReadError("SQL read failed")
        rows = self._rows(sql)
        if self.refresh and sql in (job.LINK_WRITTEN_QUERY, job.LINK_QUERY):
            refresh, self.refresh = self.refresh, None
            refresh()
        return rows

    def warehouses(self, code):
        places = self.set_up.get(code, tuple(self.warehouse_ids))
        return places if places is None else ",".join(str(self.warehouse_ids[place]) for place in places)

    def _rows(self, sql):
        return {
            job.ITEM_QUERY: lambda: [dict(row) for row in self.items.values()],
            job.LINK_QUERY: lambda: [{"iSKU": code, "IsKit": "T" if code in self.kits else "F", "ItemName": "Shop " + code,
                                      "Warehouses": self.warehouses(code)} for code in self.links],
            job.ONLINE_PLACE_QUERY: lambda: [{"Location": place, "SupplierGoods": goods, "LocationDescription": place + " store",
                                              "WarehouseId": self.warehouse_ids.get(place)}
                                             for place, goods in self.online.items()],
            job.CARD_QUERY: lambda: [dict(row) for row in self.cards],
            job.SUPPLIER_STOCK_QUERY: lambda: [dict(row) for row in self.supplier],
            job.ORDER_LINE_QUERY: self.order_lines,
            job.AUTO_SYNC_QUERY: lambda: [dict(row) for row in self.auto_sync],
            job.LINK_WRITTEN_QUERY: lambda: [{"LastWritten": self.links_written}],
        }[sql]()


class JobCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="auto-sync-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.archive, self.delivery = self.tmp / "local", self.tmp / "drive"
        self.delivery.mkdir()
        self.book, self.posts, self.answer = FakeBook(), [], 200
        self.raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.raw["output"] = {"archive_root": str(self.archive), "delivery_root": str(self.delivery)}
        self.raw["alert"].update(webhook_enabled=True, webhook_url="https://alerts.example.com/webhook/fake-path",
                                 secret_env_var="XB_TEST_ALERT_SECRET")

    def post(self, url, headers, body, timeout):
        self.posts.append({"url": url, "headers": headers, "event": json.loads(body.decode("ascii"))})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def run_day(self, day=1, fresh=True, **kw):
        """One run on day 1, 2, ... ``fresh``: the plugin's list was written that morning."""
        now = DAY_1 + timedelta(days=day - 1)
        self.book.now = now
        if fresh:
            self.book.links_written = now.replace(tzinfo=None) - timedelta(hours=1)
        env = kw.pop("environ", ENV)
        return job.run(job.validate_settings(self.raw), source=self.book, environ=env, clock=lambda: now, sleep=lambda s: None,
                       transport=self.post, **kw)

    def emails(self, *days, **kw):
        """The events sent on these days, one entry per day (None: no email)."""
        sent = []
        for day in days:
            before = len(self.posts)
            self.run_day(day, **kw)
            sent.append(self.posts[-1]["event"] if len(self.posts) > before else None)
        return sent

    def file(self, name=job.LIST_NAME):
        return json.loads((self.delivery / name).read_text(encoding="utf-8"))

    def state(self):
        return json.loads((self.archive / job.STATE_NAME).read_text(encoding="utf-8"))

    def codes(self, *parts):
        return [row["code"] for row in self.file()["items"] if row["part"] in parts]


class ListTests(JobCase):
    """What is on the list, and what is not."""

    def test_linked_with_stock_and_not_on_auto_sync_is_listed_with_pieces_and_places(self):
        self.book.item("JKT-1", stock={"SHOP": 2, "HQ": 5, "OLD": 0, "BAD": -3})
        self.assertEqual(self.run_day()["exit"], 0)
        row = self.file()["items"][0]
        self.assertEqual(row, {
            "code": "JKT-1", "part": "in_stock", "todo": "tick_auto_sync", "name": "Fake JKT-1", "size": "M", "colour": "BLUE",
            "pieces": 7, "consigned": 0, "first_seen": "2026-12-07", "linked": True,
            "places": [{"location": "HQ", "name": "HQ store", "pieces": 5, "consigned": 0},
                       {"location": "SHOP", "name": "SHOP store", "pieces": 2, "consigned": 0}]})
        self.assertEqual(self.file()["counts"], {"in_stock": 1, "no_stock": 0, "no_item": 0, "switched_off": 0, "pieces": 7, "linked": 2,
                                                 "on_auto_sync": 1, "without_product": 0, "switched_off_still_listed": 0, "missing_place": 0,
                                                 "places_unknown": 0, "wrong_link": 0, "link_to_same_item": 0})
        self.assertTrue(self.file()["complete"])

    def test_no_stock_and_negative_stock_go_to_the_second_part(self):
        self.book.item("ZERO-1")
        self.book.item("NEG-1", stock={"HQ": -2})
        self.run_day()
        self.assertEqual((self.codes("in_stock"), self.codes("no_stock")), ([], ["NEG-1", "ZERO-1"]))

    def test_a_link_without_an_item_goes_to_the_third_part_with_import(self):
        self.book.links.append("GHOST-1")
        self.run_day()
        self.assertEqual(self.file()["without_item"],
                         [{"code": "GHOST-1", "part": "no_item", "todo": "import_item", "name": "Shop GHOST-1", "kit": False,
                           "item_without_space": None, "first_seen": "2026-12-07"}])

    def test_a_kit_without_an_item_is_marked(self):
        self.run_day(1)
        self.book.links.append("SET-1")
        self.book.kits.append("SET-1")
        self.assertEqual(self.emails(2)[0]["no_item"], [{"code": "SET-1", "name": "Shop SET-1", "kit": True}])
        self.assertTrue(self.file()["without_item"][0]["kit"])

    def test_only_stock_at_the_places_of_the_shops_counts(self):
        """Stock at a wholesale, defective or in-transit place never reaches the shops: no alarm, and not in the pieces."""
        self.book.item("WHOLE-1", stock={"WHOLESALE": 9, "TRANSIT": 2})
        self.book.item("BOTH-1", stock={"WHOLESALE": 9, "SHOP": 1})
        event = self.emails(1)[0]
        self.assertEqual([(row["code"], row["pieces"], row["where"]) for row in event["in_stock"]], [("BOTH-1", 1, "SHOP 1")])
        self.assertEqual(self.codes("no_stock"), ["WHOLE-1"])

    def test_not_listed_on_auto_sync_not_linked_inactive_or_not_a_stock_item(self):
        self.book.item("ON-1", stock={"HQ": 1}, auto_sync=True)
        self.book.item("NOLINK-1", stock={"HQ": 1}, link=False)
        self.book.item("DEAD-1", stock={"HQ": 1}, active="F")
        self.book.item("KIT-1", stock={"HQ": 1}, control="F")
        self.run_day()
        self.assertEqual((self.file()["items"], self.file()["without_item"]), ([], []))

    def test_an_auto_sync_row_that_is_switched_off_does_not_count(self):
        self.book.item("OFF-1", stock={"HQ": 1})
        self.book.auto_sync.append({"ItemCode": "OFF-1", "IsActive": "F"})
        self.run_day()
        self.assertEqual(self.codes("in_stock"), ["OFF-1"])

    def test_a_space_in_front_of_a_code_makes_another_item(self):
        """AutoCount keeps "A" and " A" apart. The other one must not hide the one that needs somebody."""
        self.book.item(" DEAD-1", stock={"HQ": 1})
        self.book.item("DEAD-1", active="F")
        self.book.item("TICK-1", stock={"HQ": 1})
        self.book.item(" TICK-1", stock={"HQ": 1}, auto_sync=True)
        self.book.links.append(" GHOST-1")
        self.assertEqual(sorted(row["code"] for row in self.emails(1)[0]["in_stock"]), [" DEAD-1", "TICK-1"])
        self.assertEqual(self.emails(2), [None])
        self.assertEqual({row["code"]: row["first_seen"] for row in self.file()["items"]}, {" DEAD-1": "2026-12-07", "TICK-1": "2026-12-07"})
        self.assertEqual([(row["code"], row["first_seen"]) for row in self.file()["without_item"]], [(" GHOST-1", "2026-12-07")])

    def test_capitals_and_spaces_at_the_end_of_a_code_do_not_matter(self):
        self.book.item("Mix-1", stock={"HQ": 1}, link=False)
        self.book.links.append("MIX-1 ")
        self.book.item("Mix-2", stock={"HQ": 1})
        self.book.auto_sync.append({"ItemCode": "mix-2 ", "IsActive": "T"})
        self.run_day()
        self.assertEqual(self.codes("in_stock"), ["Mix-1"])
        self.assertEqual(self.file()["without_item"], [])

    def test_the_most_pieces_come_first(self):
        for code, pieces in (("A-1", 1), ("B-1", 30), ("C-1", 4)):
            self.book.item(code, stock={"HQ": pieces})
        self.run_day()
        self.assertEqual(self.codes("in_stock"), ["B-1", "C-1", "A-1"])


class StayingTests(JobCase):
    """Products drop out of the plugin's list for hours. That solves nothing, and their return is no news."""

    def test_an_item_leaves_when_it_is_ticked(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1)
        self.book.tick("JKT-1")
        self.assertEqual(self.emails(2), [None])
        self.assertEqual(self.file()["items"], [])

    def test_selling_the_last_piece_does_not_take_it_off_the_list_and_is_no_news(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1)
        self.book.stock("JKT-1", {"HQ": 0})
        self.assertEqual(self.emails(2), [None])
        self.assertEqual(self.codes("no_stock"), ["JKT-1"])

    def test_an_open_item_that_drops_out_of_the_list_stays_open_and_comes_back_as_no_news(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1)
        self.book.links.remove("JKT-1")
        self.assertEqual(self.emails(2, 3), [None, None])
        self.assertEqual([(row["code"], row["linked"], row["first_seen"]) for row in self.file()["items"]], [("JKT-1", False, "2026-12-07")])
        self.assertEqual(self.file()["counts"]["in_stock"], 1)
        self.book.links.append("JKT-1")
        self.assertEqual(self.emails(4), [None])
        self.assertEqual([(row["linked"], row["first_seen"]) for row in self.file()["items"]], [(True, "2026-12-07")])

    def test_a_dropped_out_item_is_still_told_again_after_a_week_and_marked(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1)
        self.book.links.remove("JKT-1")
        event = self.emails(8)[0]
        self.assertEqual([(row["code"], row["linked"]) for row in event["in_stock"]], [("JKT-1", False)])

    def test_a_dropped_out_item_is_solved_by_the_tick_by_inactive_or_without_stock_for_the_shops(self):
        for code in ("TICK-1", "DEAD-1", "SOLD-1", "MOVED-1", "STAY-1"):
            self.book.item(code, stock={"HQ": 1})
        self.run_day(1)
        self.book.links = ["OK-1"]
        self.book.tick("TICK-1")
        self.book.items["DEAD-1"]["IsActive"] = "F"
        self.book.stock("SOLD-1", {})
        self.book.stock("MOVED-1", {"WHOLESALE": 1})
        self.assertEqual(self.emails(2), [None])
        self.assertEqual([row["code"] for row in self.file()["items"]], ["STAY-1"])

    def test_what_was_solved_only_by_dropping_out_is_no_news_when_it_is_back(self):
        self.book.item("ZERO-1")
        self.book.item("SOLD-1", stock={"HQ": 1})
        self.book.links.append("GHOST-1")
        self.run_day(1)
        self.book.links = ["OK-1"]
        self.book.stock("SOLD-1", {})
        self.assertEqual(self.emails(2, 3), [None, None])
        self.assertEqual((self.file()["items"], self.file()["without_item"]), ([], []))
        self.book.links += ["ZERO-1", "SOLD-1", "GHOST-1"]
        self.assertEqual(self.emails(4), [None])
        rows = self.file()["items"] + self.file()["without_item"]
        self.assertEqual({row["code"]: row["first_seen"] for row in rows}, dict.fromkeys(("ZERO-1", "SOLD-1", "GHOST-1"), "2026-12-07"))

    def test_stock_that_arrives_while_a_known_item_is_out_of_the_list_is_told(self):
        """Row 82: an item leaves only when it is really on auto-sync."""
        self.book.item("ZERO-1")
        self.book.links.append("GHOST-1")
        self.run_day(1)
        self.book.links = ["OK-1"]
        self.assertEqual(self.emails(2), [None])
        self.assertEqual(self.file()["items"], [])
        self.book.stock("ZERO-1", {"HQ": 5})
        self.book.item("GHOST-1", stock={"HQ": 2}, link=False)  # imported in the meantime
        event = self.emails(3)[0]
        self.assertEqual([(row["code"], row["pieces"], row["linked"]) for row in event["in_stock"]], [("ZERO-1", 5, False), ("GHOST-1", 2, False)])
        self.assertEqual({row["code"]: row["first_seen"] for row in self.file()["items"]}, dict.fromkeys(("ZERO-1", "GHOST-1"), "2026-12-07"))

    def test_an_item_that_sold_out_while_out_of_the_list_is_open_again_with_new_stock(self):
        """It was told on day 1, so it is in the file at once and in the email after a week, like any open item."""
        self.book.item("SOLD-1", stock={"HQ": 1})
        self.run_day(1)
        self.book.links = ["OK-1"]
        self.book.stock("SOLD-1", {})
        self.run_day(2)
        self.assertEqual(self.codes("in_stock"), [])
        self.book.stock("SOLD-1", {"HQ": 3})
        self.assertEqual(self.emails(3), [None])
        self.assertEqual(self.codes("in_stock"), ["SOLD-1"])
        self.assertEqual([row["code"] for row in self.emails(8)[0]["in_stock"]], ["SOLD-1"])

    def test_what_was_really_solved_while_it_was_out_of_the_list_is_new_when_it_needs_somebody_again(self):
        for code in ("TICK-1", "DEAD-1"):
            self.book.item(code)
        self.run_day(1)
        self.book.links = ["OK-1"]
        self.book.tick("TICK-1")
        self.book.items["DEAD-1"]["IsActive"] = "F"
        self.run_day(2)
        self.book.links += ["TICK-1", "DEAD-1"]
        self.book.auto_sync.pop()
        self.book.items["DEAD-1"]["IsActive"] = "T"
        self.assertEqual([row["code"] for row in self.emails(3)[0]["no_stock"]], ["DEAD-1", "TICK-1"])

    def test_an_item_that_was_ticked_and_is_switched_off_again_is_new(self):
        self.book.item("ZERO-1")
        self.run_day(1)
        self.book.tick("ZERO-1")
        self.run_day(2)
        self.book.auto_sync.pop()
        self.assertEqual([row["code"] for row in self.emails(3)[0]["no_stock"]], ["ZERO-1"])


class ItemCardTests(JobCase):
    """Row 84: Auto Sync off on the item card, and a row on the plugin's own list, are two separate facts."""

    def counts(self):
        counts = self.file()["counts"]
        return {key: counts[key] for key in ("in_stock", "no_stock", "switched_off", "switched_off_still_listed")}

    def test_the_four_cases(self):
        for name, card, ticked in (("ON-OUT", "T", False), ("NONE-OUT", None, False), ("BLANK-OUT", "", False), ("ON-IN", "T", True),
                                   ("OFF-OUT", "F", False), ("OFF-IN", "F", True)):
            self.book.item(name, stock={"HQ": 1}, card=(card,), auto_sync=ticked)
        event = self.emails(1)[0]
        self.assertEqual([row["code"] for row in event["in_stock"]], ["BLANK-OUT", "NONE-OUT", "ON-OUT"])
        self.assertEqual(event["switched_off"], [{"code": "OFF-OUT", "name": "Fake OFF-OUT, BLUE, M", "pieces": 1, "consigned": 0,
                                                  "where": "HQ 1", "linked": True}])
        self.assertEqual(self.counts(), {"in_stock": 3, "no_stock": 0, "switched_off": 1, "switched_off_still_listed": 1})
        self.assertNotIn("OFF-IN", json.dumps([event, self.file()]))

    def test_switched_off_still_listed_counts_live_stock_items_that_sitegiant_has(self):
        """Row 107: each limit by itself."""
        self.book.item("OFF-1", card=("F",), auto_sync=True)
        for code, limit in (("DEAD-1", {"active": "F"}), ("KIT-1", {"control": "F"}), ("NOLINK-1", {"link": False})):
            self.book.item(code, card=("F",), auto_sync=True, **limit)
        self.run_day()
        self.assertEqual(self.counts()["switched_off_still_listed"], 1)
        for change in (lambda: self.book.items["DEAD-1"].update(IsActive="T"), lambda: self.book.items["KIT-1"].update(StockControl="T"),
                       lambda: self.book.links.append("NOLINK-1")):
            before = self.counts()["switched_off_still_listed"]
            change()
            self.run_day()
            self.assertEqual(self.counts()["switched_off_still_listed"], before + 1)

    def test_the_file_keeps_it_apart_from_the_items_to_tick(self):
        """A later job must not take an item that is missing from ``items`` for one that is on auto-sync."""
        self.book.item("OFF-1", stock={"HQ": 1}, card=("F",))
        self.run_day()
        self.assertEqual(self.file()["items"], [])
        self.assertEqual([(row["code"], row["part"], row["todo"], row["first_seen"]) for row in self.file()["switched_off"]],
                         [("OFF-1", "switched_off", "check_item_card", "2026-12-07")])

    def test_an_item_with_one_unit_on_is_still_asked_for(self):
        self.book.item("TWO-1", stock={"HQ": 1}, card=("F", "T"))
        self.book.item("TWO-2", stock={"HQ": 1}, card=("F", "F"))
        event = self.emails(1)[0]
        self.assertEqual(([row["code"] for row in event["in_stock"]], [row["code"] for row in event["switched_off"]]), (["TWO-1"], ["TWO-2"]))

    def test_it_is_named_once(self):
        self.book.item("OFF-1", stock={"HQ": 1}, card=("F",))
        self.assertEqual([event is not None for event in self.emails(1, 2, 8, 15)], [True, False, False, False])

    def test_without_stock_it_is_only_counted_until_stock_comes(self):
        self.book.item("OFF-1", stock={"WHOLESALE": 4}, card=("F",))
        self.assertEqual(self.emails(1, 2), [None, None])
        self.assertEqual(self.counts(), {"in_stock": 0, "no_stock": 0, "switched_off": 1, "switched_off_still_listed": 0})
        self.book.stock("OFF-1", {"HQ": 2})
        self.assertEqual([row["code"] for row in self.emails(3)[0]["switched_off"]], ["OFF-1"])
        self.assertEqual(self.emails(4), [None])

    def test_a_lost_email_names_it_again(self):
        self.book.item("OFF-1", stock={"HQ": 1}, card=("F",))
        self.answer = 502
        self.run_day(1)
        self.answer = 200
        self.assertEqual([row["code"] for row in self.emails(2)[0]["switched_off"]], ["OFF-1"])
        self.assertEqual(self.emails(3), [None])

    def test_switched_on_again_without_a_row_it_is_asked_for_at_once(self):
        """Also when it was asked for a few days before it was switched off: that case is closed."""
        self.book.item("OFF-1", stock={"HQ": 1}, card=("F",))
        self.book.item("WAS-1", stock={"HQ": 1})
        self.run_day(1)
        self.book.card("WAS-1", "F")
        self.assertEqual([row["code"] for row in self.emails(2)[0]["switched_off"]], ["WAS-1"])
        for code in ("OFF-1", "WAS-1"):
            self.book.card(code, "T")
        event = self.emails(3)[0]
        self.assertEqual(([row["code"] for row in event["in_stock"]], event["switched_off"]), (["OFF-1", "WAS-1"], []))
        self.assertEqual({row["code"]: row["first_seen"] for row in self.file()["items"]}, dict.fromkeys(("OFF-1", "WAS-1"), "2026-12-09"))

    def test_more_than_a_table_holds_waits_for_the_next_email(self):
        for n in range(15):
            self.book.item("OFF-%02d" % n, stock={"HQ": 100 - n}, card=("F",))
        first, second, third = self.emails(1, 2, 3)
        self.assertEqual((len(first["switched_off"]), first["switched_off_waiting"]), (10, 5))
        self.assertEqual([row["code"] for row in second["switched_off"]], ["OFF-%02d" % n for n in range(10, 15)])
        self.assertIsNone(third)

    def test_one_that_drops_out_of_the_plugins_list_and_comes_back_is_no_news(self):
        self.book.item("OFF-1", stock={"HQ": 1}, card=("F",))
        self.run_day(1)
        self.book.links.remove("OFF-1")
        self.book.stock("OFF-1", {})
        self.assertEqual(self.emails(2), [None])
        self.assertEqual(self.file()["switched_off"], [])
        self.book.links.append("OFF-1")
        self.book.stock("OFF-1", {"HQ": 1})
        self.assertEqual(self.emails(3), [None])
        self.assertEqual([row["first_seen"] for row in self.file()["switched_off"]], ["2026-12-07"])


class SupplierGoodsTests(JobCase):
    """Row 96: the plugin sends supplier goods to the shops too, at the places that it includes them for."""

    def pieces(self, part="items"):
        return {row["code"]: (row["part"], row["pieces"], row["consigned"]) for row in self.file()[part]}

    def test_only_supplier_goods_are_stock_for_the_shops_and_are_told_every_week(self):
        self.book.item("CON-1")
        self.book.goods("CON-1", "shop ", -2)
        self.book.goods("con-1", "SHOP", -1)
        sent = self.emails(1, 2, 7, 8)
        self.assertEqual([event is not None for event in sent], [True, False, False, True])
        self.assertEqual(sent[3]["in_stock"], [{"code": "CON-1", "name": "Fake CON-1, BLUE, M", "pieces": 3, "consigned": 3, "where": "SHOP 3", "linked": True}])
        self.assertEqual(self.file()["items"][0]["places"], [{"location": "SHOP", "name": "SHOP store", "pieces": 3, "consigned": 3}])

    def test_own_stock_and_supplier_goods_are_added_up_place_by_place(self):
        self.book.item("LESS-1", stock={"HQ": -1})
        self.book.goods("LESS-1", "HQ", -2)
        self.book.item("NONE-1", stock={"HQ": -2})
        self.book.goods("NONE-1", "HQ", -2)
        self.book.item("BOTH-1", stock={"HQ": 5, "SHOP": -4})
        self.book.goods("BOTH-1", "HQ", -3)
        self.book.goods("BOTH-1", "SHOP", -1)
        self.run_day()
        self.assertEqual(self.pieces(), {"LESS-1": ("in_stock", 1, 1), "BOTH-1": ("in_stock", 8, 3), "NONE-1": ("no_stock", 0, 0)})

    def test_not_at_a_place_that_leaves_them_out_nor_at_one_that_is_no_shop(self):
        self.book.online["SHOP"] = "F"
        for code, place in (("LEFT-1", "SHOP"), ("WHOLE-1", "WHOLESALE")):
            self.book.item(code)
            self.book.goods(code, place, -2)
        self.book.item("OWN-1", stock={"SHOP": 1})
        self.book.goods("OWN-1", "SHOP", -2)
        self.run_day()
        self.assertEqual(self.pieces(), {"OWN-1": ("in_stock", 1, 0), "LEFT-1": ("no_stock", 0, 0), "WHOLE-1": ("no_stock", 0, 0)})

    def test_a_balance_above_zero_is_not_with_us(self):
        self.book.item("AWAY-1")
        self.book.goods("AWAY-1", "HQ", 4)
        self.book.item("SOME-1")
        self.book.goods("SOME-1", "HQ", 4)
        self.book.goods("SOME-1", "HQ", -1)
        self.run_day()
        self.assertEqual(self.pieces(), {"SOME-1": ("in_stock", 1, 1), "AWAY-1": ("no_stock", 0, 0)})

    def test_no_supplier_goods_at_all_is_a_good_run(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.assertEqual((self.book.supplier, self.run_day()["code"], self.pieces()), ([], "ok", {"JKT-1": ("in_stock", 1, 0)}))


class SupplierGoodsChangeTests(JobCase):
    """Row 106: consignment stock that stops counting is told, as a place that is gone is."""

    EMPTY, BACK = {"change": "table_empty", "code": ""}, {"change": "table_back", "code": ""}

    def setUp(self):
        super().setUp()
        self.book.item("CON-1")
        self.book.goods("CON-1", "SHOP", -2)
        self.run_day(1)

    def goods(self, *days):
        return [event and event["goods"] for event in self.emails(*days)]

    def test_an_empty_table_is_told_until_an_email_was_sent_and_its_return_too(self):
        kept, self.book.supplier = self.book.supplier, []
        self.answer = 502
        self.run_day(2)
        self.answer = 200
        self.assertEqual(self.goods(3, 4), [[self.EMPTY], None])
        self.assertEqual(self.codes("no_stock"), ["CON-1"])
        self.book.supplier = kept
        self.assertEqual(self.goods(5, 6), [[self.BACK], None])

    def test_goods_that_all_went_back_to_the_supplier_are_the_same_as_an_empty_table(self):
        self.book.supplier[0]["BalQty"] = Decimal(0)
        self.assertEqual(self.goods(2), [[self.EMPTY]])

    def test_a_place_that_no_longer_includes_it_is_told_and_back_again(self):
        self.book.online["SHOP"] = "F"
        self.assertEqual(self.goods(2, 3), [[{"change": "place_out", "code": "SHOP"}], None])
        self.book.online["SHOP"] = "T"
        self.assertEqual(self.goods(4, 5), [[{"change": "place_in", "code": "SHOP"}], None])

    def test_a_change_that_is_undone_before_an_email_is_no_news(self):
        self.book.online["SHOP"] = "F"
        self.run_day(2, send=False)
        self.book.online["SHOP"] = "T"
        self.assertEqual(self.emails(3), [None])

    def test_a_place_that_is_gone_or_new_is_told_once_not_twice(self):
        self.book.online["THIRD"] = "F"
        del self.book.online["HQ"]
        self.book.item("OK-2", stock={"SHOP": 1}, auto_sync=True)
        event = self.emails(2)[0]
        self.assertEqual(([row["code"] for row in event["places_gone"]], [row["code"] for row in event["places_new"]], event["goods"]), (["HQ"], ["THIRD"], []))

    def test_more_changes_than_fit_are_counted(self):
        self.book.online.update({"P%d" % n: "T" for n in range(7)})
        self.run_day(2)
        self.book.online.update({"P%d" % n: "F" for n in range(7)})
        event = self.emails(3)[0]
        self.assertEqual(([row["code"] for row in event["goods"]], event["goods_more"]), (["P0", "P1", "P2", "P3", "P4"], 2))

    def test_a_memory_from_before_it_was_kept_tells_none(self):
        self.book.supplier = []
        (self.archive / job.STATE_NAME).write_bytes(json.dumps({k: v for k, v in self.state().items() if k != "supplier_goods"}).encode())
        self.assertEqual(self.emails(2), [None])
        self.assertEqual(self.state()["supplier_goods"], {"some": False, "places": {"HQ": True, "SHOP": True}})


class MissingPlaceTests(JobCase):
    """Row 86: SiteGiant refuses the stock of an item at a place where it does not have the item."""

    def named(self, *days):
        return [event and [(row["code"], row["pieces"], row["where"]) for row in event["missing_place"]] for event in self.emails(*days)]

    def item(self, code, stock, places, **kw):
        self.book.item(code, stock=stock, auto_sync=kw.pop("auto_sync", True), **kw)
        self.book.set_up[code] = places

    def test_it_is_named_once_with_the_place_and_the_pieces_there(self):
        self.item("JKT-1", {"HQ": 5, "SHOP": 2}, ("HQ",))
        self.assertEqual(self.named(1, 2, 8, 30), [[("JKT-1", 2, "SHOP 2")], None, None, None])
        row = self.file()["missing_place"][0]
        self.assertEqual((row["todo"], row["pieces"], row["first_seen"], row["places"]),
                         ("add_to_place", 2, "2026-12-07", [{"location": "SHOP", "name": "SHOP store", "pieces": 2, "consigned": 0}]))
        self.assertEqual((self.file()["counts"]["missing_place"], self.file()["items"]), (1, []))

    def test_only_what_the_plugin_sends_and_the_shops_would_sell(self):
        self.item("FINE-1", {"HQ": 5, "WHOLESALE": 3}, ("HQ",))
        self.item("TICK-1", {"SHOP": 2}, ("HQ",), auto_sync=False)
        self.item("OFF-1", {"SHOP": 2}, ("HQ",), card=("F",))
        self.item("DEAD-1", {"SHOP": 2}, ("HQ",), active="F")
        self.item("KIT-1", {"SHOP": 2}, ("HQ",), control="F")
        self.item("NONE-1", {"SHOP": 0}, ("HQ",))
        event = self.emails(1)[0]
        self.assertEqual((event["missing_place"], event["counts"]["missing_place"], self.codes("in_stock")), ([], 0, ["TICK-1"]))

    def test_consignment_stock_counts_where_the_place_includes_it(self):
        self.item("CON-1", {}, ("HQ",))
        self.book.goods("CON-1", "SHOP", -3)
        self.assertEqual(self.named(1), [[("CON-1", 3, "SHOP 3")]])

    def test_it_is_solved_when_sitegiant_has_it_there_and_is_news_when_it_is_taken_out_again(self):
        """A refusal that is long solved stands in the plugin's log for ever. The list of products says what is so now."""
        self.item("JKT-1", {"SHOP": 2}, ("HQ",))
        self.run_day(1)
        self.book.set_up["JKT-1"] = ("HQ", "SHOP")
        self.assertEqual(self.named(2), [None])
        self.assertEqual(self.file()["missing_place"], [])
        self.book.set_up["JKT-1"] = ("HQ",)
        self.assertEqual(self.named(3), [[("JKT-1", 2, "SHOP 2")]])

    def test_sold_out_and_back_in_stock_is_no_news(self):
        self.item("JKT-1", {"SHOP": 2}, ("HQ",))
        self.run_day(1)
        self.book.stock("JKT-1", {})
        self.assertEqual(self.named(2), [None])
        self.assertEqual(self.file()["missing_place"], [])
        self.book.stock("JKT-1", {"SHOP": 1})
        self.assertEqual(self.named(3), [None])
        self.assertEqual([row["first_seen"] for row in self.file()["missing_place"]], ["2026-12-07"])

    def test_one_more_place_is_news(self):
        self.book.online["THIRD"], self.book.warehouse_ids["THIRD"] = "T", 73
        self.item("JKT-1", {"SHOP": 2}, ("HQ",))
        self.run_day(1)
        self.book.stock("JKT-1", {"SHOP": 2, "THIRD": 4})
        self.assertEqual(self.named(2, 3), [[("JKT-1", 6, "THIRD 4, SHOP 2")], None])

    def test_a_lost_email_names_it_again(self):
        self.item("JKT-1", {"SHOP": 2}, ("HQ",))
        self.answer = 502
        self.run_day(1)
        self.answer = 200
        self.assertEqual(self.named(2, 3), [[("JKT-1", 2, "SHOP 2")], None])

    def test_the_tick_and_then_the_place_are_two_cases(self):
        """And a tick that is lost after that is asked for at once."""
        self.item("JKT-1", {"SHOP": 2}, ("HQ",), auto_sync=False)
        self.run_day(1)
        self.book.tick("JKT-1")
        self.assertEqual(self.named(2), [[("JKT-1", 2, "SHOP 2")]])
        self.book.auto_sync.pop()
        event = self.emails(3)[0]
        self.assertEqual(([row["code"] for row in event["in_stock"]], event["missing_place"]), (["JKT-1"], []))

    def test_a_product_that_dropped_out_of_the_list_is_cannot_tell_and_no_news_when_it_is_back(self):
        self.item("JKT-1", {"SHOP": 2}, ("HQ",))
        self.run_day(1)
        self.book.links.remove("JKT-1")
        self.assertEqual(self.named(2), [None])
        self.assertEqual(self.file()["counts"]["without_product"], 1)
        self.book.links.append("JKT-1")
        self.assertEqual(self.named(3), [None])
        self.assertEqual([row["code"] for row in self.file()["missing_place"]], ["JKT-1"])

    def test_more_than_fit_wait_for_the_next_email(self):
        for n in range(15):
            self.item("JKT-%02d" % n, {"SHOP": 100 - n}, ("HQ",))
        first, second, third = self.emails(1, 2, 3)
        self.assertEqual((len(first["missing_place"]), first["missing_place_waiting"], first["counts"]["missing_place"]), (12, 3, 15))
        self.assertEqual(([row["code"] for row in second["missing_place"]], third), (["JKT-12", "JKT-13", "JKT-14"], None))

    def test_warehouses_that_cannot_be_read_are_cannot_know_never_nothing_missing(self):
        """For example after the plugin keeps them under another name: no product has any."""
        for n in range(9):
            self.item("JKT-%02d" % n, {"HQ": 1}, None)
        self.book.set_up["OK-1"] = ("HQ", "SHOP")
        self.run_day(1)
        self.assertEqual((self.file()["counts"]["places_unknown"], self.file()["source"]["state"]), (9, "fresh"))
        self.book.set_up["OK-1"] = None
        event = self.emails(2)[0]
        self.assertEqual((event["source"]["reasons"], event["source"]["places_unknown"], event["missing_place"]), (["no_warehouses"], 10, []))
        self.assertFalse(self.file()["complete"])

    def test_a_place_without_a_warehouse_of_sitegiant_is_cannot_tell_not_missing_everywhere(self):
        for number in (None, 999):  # none, and one that no product at all is set up in
            with self.subTest(number):
                self.setUp()
                for n in range(10):
                    self.book.item("JKT-%02d" % n, stock={"SHOP": 1}, auto_sync=True)
                self.book.set_up = {code: ("HQ",) for code in self.book.links}
                self.book.warehouse_ids["SHOP"] = number
                event = self.emails(1)[0]
                self.assertEqual((event["source"]["reasons"], event["missing_place"]), (["no_warehouses"], []))

    def test_a_memory_from_before_the_places_were_told_still_loads(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1)
        old = self.state()
        old["open"] = [{key: value for key, value in row.items() if key != "told_places"} for row in old["open"]]
        (self.archive / job.STATE_NAME).write_bytes(json.dumps(old).encode())
        self.assertEqual((self.run_day(2)["code"], len(self.posts)), ("ok", 1))


class WrongLinkTests(JobCase):
    """Row 103: an order of one item that SiteGiant takes for another one is booked as the wrong item."""

    def setUp(self):
        super().setUp()
        for code, colour in (("BELL-BLUE", "BLUE"), ("BELL-GREEN", "GREEN")):
            self.book.item(code, auto_sync=True, name="Fake Bell", colour=colour, style="ST-BELL")

    def named(self, *days):
        return [event and [(row["channel"], row["code"], row["linked_code"]) for row in event["wrong_link"]] for event in self.emails(*days)]

    def test_it_is_named_once_with_both_items_and_the_day_of_the_order(self):
        self.book.order("BELL-BLUE", "BELL-GREEN", day=0)
        event = self.emails(1)[0]
        self.assertEqual(event["wrong_link"], [{"channel": "Shopee", "code": "BELL-BLUE", "name": "Fake Bell, BLUE, M", "linked_code": "BELL-GREEN",
                                                "linked_name": "Fake Bell, GREEN, M", "last_order": "2026-12-06"}])
        self.assertEqual(self.emails(2, 9, 20), [None, None, None])
        self.assertEqual(self.file()["wrong_link"], [{
            "channel": "Shopee", "code": "BELL-BLUE", "name": "Fake Bell", "size": "M", "colour": "BLUE", "todo": "check_link", "orders": 1,
            "linked": {"code": "BELL-GREEN", "name": "Fake Bell", "size": "M", "colour": "GREEN"}, "last_order_at": "2026-12-06T05:00"}])
        self.assertEqual(self.file()["counts"]["wrong_link"], 1)

    def test_a_newer_code_of_the_same_item_is_no_wrong_link(self):
        """INT-AUT546-17 and -18: vendors change codes, and nobody keeps a list. AutoCount's own fields say what is the same."""
        self.book.item("OLD-1", name="FK_ST-9_Fake Cap_BOTH_M_RED", colour="RED", style="ST-9")
        self.book.item("NEW-1", name="FK_ST-9_Fake cap_BOTH_M_RED", colour="red ", style="st-9")
        self.book.item("OTHER-1", name="FK_ST-9_Fake Cap_BOTH_L_RED", colour="RED", style="ST-9", size="L")
        self.book.order("NEW-1", "OLD-1")
        self.assertEqual(self.emails(1), [None])
        self.assertEqual((self.file()["counts"]["link_to_same_item"], self.file()["wrong_link"]), (1, []))
        self.book.order("OTHER-1", "OLD-1")
        self.assertEqual(self.named(2), [[("Shopee", "OTHER-1", "OLD-1")]])

    def test_items_that_autocount_says_too_little_about_are_named(self):
        for code in ("BARE-1", "BARE-2"):
            self.book.item(code, auto_sync=True)
            self.book.items[code].update(Description="", ItemBrand="", ItemClass="", Desc2="", StockColour="", StockSize="")
        self.book.order("BARE-1", "BARE-2")
        self.assertEqual(self.named(1), [[("Shopee", "BARE-1", "BARE-2")]])

    def test_the_newest_order_of_an_option_says_how_it_is_linked(self):
        self.book.order("BELL-BLUE", "BELL-GREEN", day=-3)
        self.book.order("BELL-BLUE", "BELL-GREEN", day=-2, channel="Lazada")
        self.book.order("BELL-BLUE", "BELL-BLUE", day=-1)
        self.assertEqual(self.named(1), [[("Lazada", "BELL-BLUE", "BELL-GREEN")]])

    def test_it_is_told_once_however_many_orders_come_in_that_way(self):
        for day in (1, 3, 12, 50):  # day 50: more than ORDER_DAYS after the one before
            self.book.order("BELL-BLUE", "BELL-GREEN", day=day)
        self.assertEqual([event is not None for event in self.emails(1, 3, 12, 45, 50)], [True, False, False, False, False])
        self.assertEqual(self.file()["wrong_link"][0]["orders"], 1)

    def test_one_that_was_corrected_and_is_wrong_again_is_news(self):
        self.book.order("BELL-BLUE", "BELL-GREEN", day=1)
        self.book.order("BELL-BLUE", "BELL-BLUE", day=3)
        self.book.order("BELL-BLUE", "BELL-GREEN", day=5)
        self.assertEqual([event is not None for event in self.emails(1, 3, 5, 6)], [True, False, True, False])

    def test_a_cancelled_order_says_nothing_about_a_link_but_shows_that_orders_are_read(self):
        self.book.healthy_order = 0
        self.book.order("BELL-BLUE", "BELL-GREEN", day=1, cancelled=True)
        self.assertEqual(self.emails(1), [None])
        self.assertEqual((self.file()["wrong_link"], self.file()["orders"]["complete"]), ([], True))
        # Nor does one hide a wrong link that an order before it shows.
        self.book.order("BELL-BLUE", "BELL-GREEN", day=2)
        self.book.order("BELL-BLUE", "BELL-BLUE", day=2, hour=6, cancelled=True)
        self.assertEqual(self.named(2), [[("Shopee", "BELL-BLUE", "BELL-GREEN")]])
        self.assertEqual(self.file()["wrong_link"][0]["orders"], 1)

    def test_a_lost_email_names_it_again(self):
        self.book.order("BELL-BLUE", "BELL-GREEN")
        self.answer = 502
        self.run_day(1)
        self.answer = 200
        self.assertEqual(self.named(2, 3), [[("Shopee", "BELL-BLUE", "BELL-GREEN")], None])

    def test_codes_without_an_item_are_no_wrong_link(self):
        for shop, linked in (("NOBODY-1", "BELL-GREEN"), ("BELL-BLUE", "NOBODY-1"), ("", "BELL-GREEN"), ("BELL-BLUE", None), ("bell-blue ", "BELL-BLUE")):
            self.book.order(shop, linked, channel="Shop %s" % shop)
        self.assertEqual(self.emails(1), [None])
        self.assertTrue(self.file()["orders"]["complete"])

    def test_more_than_fit_wait_for_the_next_email(self):
        for n in range(7):
            self.book.item("CAP-%d" % n, auto_sync=True)
            self.book.order("CAP-%d" % n, "BELL-GREEN", hour=n % 6)
        first, second, third = self.emails(1, 2, 3)
        self.assertEqual((len(first["wrong_link"]), first["wrong_link_waiting"], first["counts"]["wrong_link"]), (5, 2, 7))
        self.assertEqual((len(second["wrong_link"]), second["wrong_link_waiting"], third), (2, 0, None))

    def test_no_order_lines_is_cannot_know_and_makes_nothing_news_again(self):
        self.book.order("BELL-BLUE", "BELL-GREEN")
        self.run_day(1)
        kept, self.book.orders, self.book.healthy_order = self.book.orders, [], False
        event = self.emails(2)[0]
        self.assertEqual((event["orders_unread"], event["wrong_link"]), ([""], []))
        self.assertEqual(self.file()["orders"], {"complete": False, "unread": [""], "last_line_at": None})
        self.assertTrue(self.file()["complete"])  # that is about auto-sync
        self.assertEqual([event is not None for event in self.emails(3, 8, 9)], [False, False, True])
        self.book.orders, self.book.healthy_order = kept, True
        self.assertEqual(self.emails(10), [None])
        self.assertEqual(len(self.file()["wrong_link"]), 1)

    def test_order_lines_that_stopped_days_ago_are_cannot_know(self):
        self.book.healthy_order = False
        self.book.order("OK-1", "OK-1", day=1)
        self.assertEqual([event is not None for event in self.emails(1, 3, 4)], [False, False, True])
        self.assertEqual(self.file()["orders"]["last_line_at"], "2026-12-07T05:00")

    def test_one_shop_whose_lines_carry_no_code_is_named(self):
        """For example after that shop keeps its SKU under another name: the other shops must not hide it."""
        for hour in (1, 2):
            self.book.order(None, "OK-1", channel="Lazada", hour=hour)
        self.assertEqual(self.emails(1), [None])
        self.book.order("", "OK-1", channel="Lazada", hour=3)
        self.assertEqual(self.emails(1)[0]["orders_unread"], ["Lazada"])
        self.assertEqual(self.file()["orders"]["unread"], ["Lazada"])


class PlaceTests(JobCase):
    """Row 95: stock counts only at the plugin's places, so a place that is gone or new is told."""

    def changes(self, event):
        return event and (event["places_gone"], event["places_new"])

    def test_a_place_that_is_gone_or_new_is_named_until_the_email_was_sent(self):
        self.book.online["THIRD"] = "T"
        self.assertEqual(self.emails(1, 2), [None, None])
        del self.book.online["THIRD"]
        self.answer = 502
        self.run_day(3)
        self.answer = 200
        gone = [{"code": "THIRD", "name": "THIRD store"}]
        self.assertEqual([self.changes(event) for event in self.emails(4, 5)], [(gone, []), None])
        self.book.online["THIRD"] = "F"
        self.assertEqual([self.changes(event) for event in self.emails(6, 7)], [([], gone), None])

    def test_more_changes_than_fit_are_counted(self):
        self.run_day(1)
        self.book.online.update({"P%d" % n: "T" for n in range(7)})
        event = self.emails(2)[0]
        self.assertEqual(([row["code"] for row in event["places_new"]], event["places_more"]), (["P0", "P1", "P2", "P3", "P4"], 2))

    def test_a_run_without_an_email_does_not_count_as_told(self):
        self.run_day(1)
        del self.book.online["SHOP"]
        self.run_day(2, send=False)
        self.assertEqual(self.changes(self.emails(3)[0]), ([{"code": "SHOP", "name": "SHOP store"}], []))

    def test_a_place_that_was_away_and_is_back_before_an_email_is_no_news(self):
        self.run_day(1)
        kept = self.book.online.pop("SHOP")
        self.run_day(2, send=False)
        self.book.online["shop "] = kept
        self.assertEqual(self.emails(3), [None])

    def test_a_memory_from_before_the_places_were_kept_names_none(self):
        self.run_day(1)
        (self.archive / job.STATE_NAME).write_bytes(json.dumps({k: v for k, v in self.state().items() if k != "places"}).encode())
        self.assertEqual(self.emails(2), [None])
        self.assertEqual(self.state()["places"], {"HQ": "HQ store", "SHOP": "SHOP store"})


class SpaceInFrontTests(JobCase):
    """Row 99: to AutoCount a SiteGiant code with a space in front is another code. Importing it would be wrong."""

    def test_it_is_told_apart_and_never_to_be_imported(self):
        self.book.item("JKT-1", link=False, auto_sync=True)
        self.run_day(1)
        self.book.links += [" jkt-1", " GHOST-1", "GHOST-2"]
        event = self.emails(2)[0]
        self.assertEqual(event["space_code"], [{"code": " GHOST-1", "name": "Shop  GHOST-1", "kit": False, "item": None},
                                               {"code": " jkt-1", "name": "Shop  jkt-1", "kit": False, "item": "JKT-1"}])
        self.assertEqual(([row["code"] for row in event["no_item"]], event["counts"]["no_item"]), (["GHOST-2"], 3))
        self.assertEqual({row["code"]: (row["todo"], row["item_without_space"]) for row in self.file()["without_item"]},
                         {" jkt-1": ("correct_code", "JKT-1"), " GHOST-1": ("correct_code", None), "GHOST-2": ("import_item", None)})
        self.assertEqual(self.emails(3), [None])

    def test_more_than_a_table_holds_are_counted(self):
        self.run_day(1)
        self.book.links += [" GHOST-%02d" % n for n in range(30)]
        event = self.emails(2)[0]
        self.assertEqual((len(event["space_code"]), event["space_code_more"], event["no_item"], event["no_item_more"]), (4, 26, [], 0))


class MissingProductTests(JobCase):
    """Row 94: the plugin's list can keep its length and still lose products. Items on auto-sync show that."""

    def setUp(self):
        super().setUp()
        self.codes_on = ["ON-%02d" % n for n in range(30)]
        for code in self.codes_on:
            self.book.item(code, auto_sync=True)
        self.run_day(1)

    def swap(self, many):
        """So many products leave, and as many others come."""
        for code in self.codes_on[:many]:
            self.book.links.remove(code)
            self.book.links.append("GHOST-" + code)
        del self.codes_on[:many]

    def source(self):
        return {key: self.file()["source"][key] for key in ("state", "reasons", "fell", "rose")}

    def test_as_many_others_come_and_the_list_still_cannot_know(self):
        self.swap(15)
        event = self.emails(2)[0]
        self.assertEqual(event["source"], {"state": "unknown", "reasons": ["products_missing"], "written_at": "2026-12-08T05:55", "linked": 31,
                                           "fell": 0, "without_product": 15, "rose": 15, "places_unknown": 0})
        self.assertEqual((self.file()["complete"], self.file()["counts"]["without_product"]), (False, 15))
        self.assertEqual(self.emails(3), [None])

    def test_the_limit_is_the_one_for_a_fall(self):
        self.swap(9)
        self.run_day(2)
        self.assertEqual(self.source(), {"state": "fresh", "reasons": [], "fell": 0, "rose": 9})
        self.swap(1)
        self.run_day(3)
        self.assertEqual(self.source(), {"state": "unknown", "reasons": ["products_missing"], "fell": 0, "rose": 10})

    def test_a_slow_rise_is_no_alarm(self):
        for day in range(2, 22):
            self.swap(1)
            self.run_day(day)
            self.assertEqual((self.source()["state"], self.source()["rose"]), ("fresh", min(day - 1, 7)), day)

    def test_the_item_card_does_not_matter(self):
        for code in self.codes_on:
            self.book.card(code, "F")
        self.swap(15)
        self.run_day(2)
        self.assertEqual(self.source()["reasons"], ["products_missing"])

    def test_the_lowest_count_of_a_day_is_kept_and_a_week_makes_it_normal(self):
        self.swap(5)
        self.run_day(2)
        self.swap(12)
        for day, rose in ((2, 17), (2, 17), (9, 12)):  # on day 9 day 2 is the first that counts, and its lowest was 5
            self.run_day(day)
            self.assertEqual((self.source()["reasons"], self.source()["rose"]), (["products_missing"], rose), day)
        self.run_day(10)
        self.assertEqual((self.source()["reasons"], self.source()["rose"]), ([], 0))

    def test_a_lower_count_later_on_the_same_day_counts(self):
        kept = list(self.book.links)
        self.swap(12)
        self.run_day(9)  # the only day of the last week
        self.book.links, swapped = kept, self.book.links
        self.run_day(9)
        self.book.links = swapped
        self.run_day(10)
        self.assertEqual(self.source()["rose"], 12)

    def test_an_empty_list_is_said_once_not_twice(self):
        self.book.links = []
        self.run_day(2)
        self.assertEqual(self.source()["reasons"], ["list_empty"])

    def test_a_memory_from_before_this_count_still_loads(self):
        self.swap(15)
        old = {key: value for key, value in self.state().items() if key != "without_product_days"}
        old["open"] = [{key: value for key, value in row.items() if key != "off"} for row in old["open"]]
        (self.archive / job.STATE_NAME).write_bytes(json.dumps(old).encode())
        self.assertEqual((self.run_day(2)["code"], self.source()["reasons"]), ("ok", []))
        self.assertEqual(self.state()["without_product_days"], {"2026-12-08": 15})


class GapTests(JobCase):
    """Row 105: after a week or more without a run, the newest counts there are still say what is missing."""

    def setUp(self):
        super().setUp()
        for n in range(30):
            self.book.item("ON-%02d" % n, auto_sync=True)
        self.run_day(1)

    def source(self):
        return {key: self.file()["source"][key] for key in ("state", "reasons", "fell", "rose")}

    def test_products_that_left_in_a_gap_are_cannot_know_for_a_week_from_then(self):
        self.book.links = self.book.links[:-15] + ["GHOST-%02d" % n for n in range(15)]
        told = self.emails(10)[0]
        self.assertEqual((told["source"]["reasons"], self.file()["complete"]), (["products_missing"], False))
        for day in (10, 11, 17):  # also a second run that day, and the days after it
            self.run_day(day)
            self.assertEqual((self.source(), self.file()["complete"]), ({"state": "unknown", "reasons": ["products_missing"], "fell": 0, "rose": 15}, False), day)
        self.run_day(18)
        self.assertEqual((self.source()["reasons"], self.file()["complete"]), ([], True))

    def test_a_list_that_got_shorter_in_a_gap_is_cannot_know_too(self):
        self.book.links = self.book.links[:-15]
        for code in ["ON-%02d" % n for n in range(15, 30)]:
            self.book.item(code, link=False, active="F")
        for day in (40, 41):
            self.run_day(day)
            self.assertEqual((self.source()["state"], "list_fell" in self.source()["reasons"], self.source()["fell"]), ("unknown", True, 15), day)

    def test_a_gap_in_which_nothing_left_is_complete(self):
        self.assertEqual(self.emails(20), [None])
        self.assertTrue(self.file()["complete"])


class FallTests(JobCase):
    """The plugin's list is counted each day: an empty or clearly shorter one cannot say that nothing is missing."""

    def setUp(self):
        super().setUp()
        self.book.links += ["GHOST-%02d" % n for n in range(30)]
        self.run_day(1)

    def source(self):
        return {key: self.file()["source"][key] for key in ("state", "reasons", "fell")}

    def test_a_clear_fall_is_told_and_means_cannot_know(self):
        self.book.links = self.book.links[:-10]
        event = self.emails(2)[0]
        self.assertEqual(event["source"], {"state": "unknown", "reasons": ["list_fell"], "written_at": "2026-12-08T05:55", "linked": 21, "fell": 10,
                                           "without_product": 0, "rose": 0, "places_unknown": 0})
        self.assertFalse(self.file()["complete"])

    def test_a_small_fall_sends_no_email_but_is_named_in_one(self):
        self.book.links = self.book.links[:-9]
        self.assertEqual(self.emails(2), [None])
        self.assertEqual((self.source(), self.file()["complete"]), ({"state": "fresh", "reasons": [], "fell": 9}, True))
        self.book.item("JKT-1", stock={"HQ": 1})
        self.assertEqual(self.emails(3)[0]["source"]["fell"], 8)

    def test_a_slow_fall_adds_up_over_the_week(self):
        for day in (2, 3):
            self.book.links = self.book.links[:-6]
            self.run_day(day)
        self.assertEqual(self.source(), {"state": "unknown", "reasons": ["list_fell"], "fell": 12})

    def test_an_empty_list_is_cannot_know_and_solves_nothing(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(2)
        kept, self.book.links = self.book.links, []
        event = self.emails(3)[0]
        self.assertEqual((event["source"]["state"], event["source"]["reasons"], event["source"]["linked"]), ("unknown", ["list_empty"], 0))
        self.assertEqual((self.file()["complete"], self.codes("in_stock")), (False, ["JKT-1"]))
        self.book.links = kept
        self.assertEqual(self.emails(4), [None])
        self.assertEqual((self.source()["state"], self.file()["counts"]["no_item"]), ("fresh", 30))

    def test_an_empty_list_on_the_very_first_run_is_told_too(self):
        shutil.rmtree(self.archive)
        self.book.links = []
        self.assertEqual(self.emails(1)[0]["source"]["reasons"], ["list_empty"])

    def test_a_shorter_list_is_the_new_normal_after_a_week(self):
        self.book.links = self.book.links[:-20]
        sent = self.emails(2, 3, 8, 9)
        self.assertEqual([event is not None for event in sent], [True, False, False, False])
        self.assertEqual(self.source(), {"state": "fresh", "reasons": [], "fell": 0})

    def test_a_fall_is_measured_against_the_seven_days_before(self):
        self.book.links = self.book.links[:-20]
        self.run_day(8)
        self.assertEqual(self.source(), {"state": "unknown", "reasons": ["list_fell"], "fell": 20})
        self.run_day(9)
        self.assertEqual(self.source(), {"state": "fresh", "reasons": [], "fell": 0})

    def test_the_highest_count_of_a_day_is_kept(self):
        """The list grows and falls between runs of one day: every later run still knows what it fell from."""
        usual = self.book.links
        self.book.links = usual + ["GROWN-%02d" % n for n in range(15)]
        self.run_day(2)
        self.book.links = usual
        for day in (2, 2, 3):
            self.run_day(day)
            self.assertEqual(self.source(), {"state": "unknown", "reasons": ["list_fell"], "fell": 15}, day)

    def test_a_list_that_fell_came_back_and_falls_again_is_told_at_once(self):
        usual, short = self.book.links, self.book.links[:-15]
        for day, links, told in ((2, short, True), (3, short, False), (4, usual, False), (5, short, True)):
            self.book.links = links
            self.assertEqual(self.emails(day)[0] is not None, told, day)

    def test_the_highest_count_of_a_day_counts_when_it_came_after_the_first_run(self):
        usual = self.book.links
        self.run_day(9)  # day 1 is no longer among the seven days before
        self.book.links = usual + ["GROWN-%02d" % n for n in range(15)]
        self.run_day(9)
        self.book.links = usual
        self.run_day(10)
        self.assertEqual(self.source(), {"state": "unknown", "reasons": ["list_fell"], "fell": 15})

    def test_a_second_run_on_the_same_day_says_the_same(self):
        self.book.links = self.book.links[:-20]
        self.run_day(2)
        self.run_day(2)
        self.assertEqual(self.source()["reasons"], ["list_fell"])


class SourceAgeTests(JobCase):
    """Row 85: an old list of links can never say that nothing is missing."""

    def test_fresh(self):
        result = self.run_day()
        self.assertEqual((result["source"], result["email"], self.posts), ("fresh", "nothing_to_tell", []))
        self.assertEqual(self.file()["source"], {"state": "fresh", "reasons": [], "written_at": "2026-12-07T05:55",
                                                 "newest_item_at": "2026-11-01T10:00", "fell": 0, "rose": 0})

    def test_older_than_the_newest_item(self):
        self.book.item("NEW-1", link=False, created=datetime(2026, 12, 7, 6, 0))
        self.run_day()
        self.assertEqual(self.file()["source"]["reasons"], ["older_than_newest_item"])
        self.assertFalse(self.file()["complete"])
        self.assertEqual(self.posts[0]["event"]["source"]["state"], "old")

    def test_a_refresh_during_the_read_does_not_make_the_older_rows_look_new(self):
        self.book.links_written = datetime(2026, 12, 1)
        self.book.item("NEW-1", link=False, created=datetime(2026, 12, 5))

        def refresh():
            self.book.links_written = datetime(2026, 12, 7, 6, 55, 11)
            self.book.links.append("NEW-1")

        self.book.refresh = refresh
        self.run_day(fresh=False)
        self.assertIsNone(self.book.refresh)
        self.assertEqual((self.file()["complete"], self.file()["source"]["written_at"]), (False, "2026-12-01T00:00"))

    def test_a_list_that_was_refreshed_and_is_old_again_is_asked_for_again(self):
        self.book.links_written = datetime(2026, 12, 6, 12, 0)
        self.book.item("NEW-1", link=False, created=datetime(2026, 12, 6, 15, 0))
        self.assertEqual([event is not None for event in self.emails(1, 2, fresh=False)], [True, False])
        self.book.links_written = datetime(2026, 12, 8, 12, 0)
        self.book.item("NEW-2", link=False, created=datetime(2026, 12, 8, 15, 0))
        self.answer = 502
        self.run_day(3, fresh=False)
        self.answer = 200
        sent = self.emails(4, 5, fresh=False)  # the lost email of day 3 is tried again, then it counts as told
        self.assertEqual([event and event["source"]["reasons"] for event in sent], [["older_than_newest_item"], None])

    def test_written_again_but_still_too_old_is_asked_for_again(self):
        self.book.links_written = datetime(2026, 11, 10)
        self.assertEqual([event is not None for event in self.emails(1, 2, fresh=False)], [True, False])
        self.book.links_written = datetime(2026, 11, 12)
        sent = self.emails(3, 4, fresh=False)
        self.assertEqual([event and event["source"]["reasons"] for event in sent], [["older_than_limit"], None])

    def test_a_memory_from_before_the_write_time_was_kept_still_loads(self):
        self.book.links_written = datetime(2026, 12, 1)
        self.book.item("NEW-1", link=False, created=datetime(2026, 12, 5))
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1, fresh=False)
        old = {key: value for key, value in self.state().items() if key != "written_at"}
        (self.archive / job.STATE_NAME).write_bytes(json.dumps(old).encode())
        event = self.emails(2, fresh=False)[0]  # the refresh once more; the item that was told stays told
        self.assertEqual((event["source"]["state"], event["in_stock"], event["in_stock_told"]), ("old", [], 1))
        self.assertEqual(self.state()["written_at"], "2026-12-01T00:00")
        self.assertEqual(self.file()["items"][0]["first_seen"], "2026-12-07")

    def test_items_that_nobody_needs_to_link_do_not_make_it_old(self):
        self.book.item("KIT-1", link=False, control="F", created=datetime(2026, 12, 7, 6, 0))
        self.book.item("DEAD-1", link=False, active="F", created=datetime(2026, 12, 7, 6, 0))
        self.book.item("FUTURE-1", link=False, created=datetime(2027, 12, 7, 6, 0))
        self.run_day()
        self.assertEqual(self.file()["source"]["state"], "fresh")

    def test_older_than_the_set_days(self):
        self.book.links_written = datetime(2026, 11, 30, 6, 55, 11)
        self.run_day(1, fresh=False)
        self.assertEqual(self.file()["source"]["state"], "fresh")
        self.book.links_written -= timedelta(seconds=1)
        shutil.rmtree(self.archive)
        self.run_day(1, fresh=False)
        self.assertEqual(self.file()["source"]["reasons"], ["older_than_limit"])

    def test_unknown_when_sql_server_forgot_the_time_or_does_not_let_the_login_ask(self):
        """After a restart, too: a time that the job saw on an earlier day says nothing about today's list."""
        self.run_day(1)
        self.book.links_written = None
        event = self.emails(2, fresh=False)[0]
        self.assertEqual(event["source"], {"state": "unknown", "reasons": ["no_write_time"], "written_at": None, "linked": 1, "fell": 0,
                                           "without_product": 0, "rose": 0, "places_unknown": 0})
        self.assertFalse(self.file()["complete"])
        self.assertEqual(self.emails(3, 8, fresh=False), [None, None])
        self.assertIsNotNone(self.emails(9, fresh=False)[0])
        self.book.written_refused = True
        self.assertEqual((self.run_day(10)["code"], self.file()["source"]["reasons"]), ("ok", ["no_write_time"]))

    def test_a_second_reason_is_told_although_the_first_was_told(self):
        self.book.links_written = datetime(2026, 12, 1)
        self.book.item("NEW-1", link=False, created=datetime(2026, 12, 5))
        sent = self.emails(1, 2, 3, fresh=False)
        self.assertEqual([event and event["source"]["reasons"] for event in sent],
                         [["older_than_newest_item"], ["older_than_newest_item", "older_than_limit"], None])

    def test_the_refresh_is_asked_for_once_a_week_and_at_once_when_it_grows_old_again(self):
        self.book.links_written = datetime(2026, 11, 1)
        sent = self.emails(1, 2, 7, 8, fresh=False)
        self.assertEqual([event is not None for event in sent], [True, False, False, True])
        self.assertEqual(self.emails(9), [None])
        self.book.item("NEW-1", link=False, created=datetime(2026, 12, 16, 5, 0))
        self.assertIsNotNone(self.emails(10, fresh=False)[0])


class EmailTests(JobCase):
    def test_nothing_to_do_no_email(self):
        self.assertEqual(self.emails(1, 2, 30), [None, None, None])
        self.assertEqual(self.file(job.STATUS_NAME)["email"], "nothing_to_tell")

    def test_the_first_run_names_stock_and_only_counts_the_rest(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.book.item("ZERO-1")
        self.book.links.append("GHOST-1")
        event = self.emails(1)[0]
        self.assertEqual([row["code"] for row in event["in_stock"]], ["JKT-1"])
        self.assertEqual((event["no_stock"], event["no_item"]), ([], []))
        self.assertEqual(event["counts"], {"in_stock": 1, "no_stock": 1, "no_item": 1, "switched_off": 0, "missing_place": 0, "pieces": 1, "wrong_link": 0})

    def test_no_stock_and_no_item_alone_on_the_first_run_send_nothing(self):
        self.book.item("ZERO-1")
        self.book.links.append("GHOST-1")
        self.assertEqual(self.emails(1, 8, 15), [None, None, None])

    def test_what_is_new_later_is_named_once(self):
        self.book.item("ZERO-1")
        self.book.links.append("GHOST-1")
        self.run_day(1)
        self.book.item("ZERO-2")
        self.book.links.append("GHOST-2")
        event = self.emails(2)[0]
        self.assertEqual(([row["code"] for row in event["no_stock"]], event["no_item"]), (["ZERO-2"], [{"code": "GHOST-2", "name": "Shop GHOST-2", "kit": False}]))
        self.assertEqual(self.emails(3, 9, 16), [None, None, None])

    def test_the_same_open_item_is_told_again_only_after_a_week(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        sent = self.emails(1, 2, 7, 8, 9, 15)
        self.assertEqual([event is not None for event in sent], [True, False, False, True, False, True])

    def test_a_new_item_with_stock_is_named_and_the_told_ones_are_only_counted(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1)
        self.book.item("JKT-2", stock={"HQ": 2})
        event = self.emails(2)[0]
        self.assertEqual(([row["code"] for row in event["in_stock"]], event["in_stock_told"], event["counts"]["in_stock"]),
                         (["JKT-2"], 1, 2))

    def test_stock_that_comes_in_is_told_and_does_not_flap(self):
        self.book.item("ZERO-1")
        self.run_day(1)
        self.book.stock("ZERO-1", {"HQ": 3})
        self.assertEqual(self.emails(2)[0]["in_stock"][0]["code"], "ZERO-1")
        self.book.stock("ZERO-1", {})
        self.assertEqual(self.emails(3), [None])
        self.book.stock("ZERO-1", {"HQ": 1})
        self.assertEqual(self.emails(4), [None])
        self.assertIsNotNone(self.emails(9)[0])

    def test_an_imported_item_that_still_needs_the_tick_is_new(self):
        self.book.links.append("GHOST-1")
        self.run_day(1)
        self.book.item("GHOST-1", link=False)
        self.assertEqual([row["code"] for row in self.emails(2)[0]["no_stock"]], ["GHOST-1"])

    def test_a_failed_email_does_not_count_as_told(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        for answer in (502, OSError("refused"), None):
            self.answer = answer
            self.assertEqual(self.run_day(1)["email"], "send_failed")
        self.answer = 200
        self.assertIsNotNone(self.emails(2)[0])
        self.assertEqual(self.emails(3), [None])

    def test_no_send_and_switched_off_never_post_and_nothing_counts_as_told(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.assertEqual(self.run_day(1, send=False)["email"], "no_send")
        self.raw["alert"]["webhook_enabled"] = False
        self.assertEqual(self.run_day(1)["email"], "disabled")
        self.assertEqual(self.posts, [])
        self.raw["alert"]["webhook_enabled"] = True
        self.assertIsNotNone(self.emails(2)[0])

    def test_a_lost_secret_shows_even_on_a_quiet_day(self):
        self.assertEqual(self.run_day(environ={k: v for k, v in ENV.items() if k != "XB_TEST_ALERT_SECRET"})["email"], "secret_unavailable")

    def test_the_secret_and_the_address_go_into_the_request_only(self):
        """Not into a file, not into what the task prints, whether the email is sent, refused or lost."""
        self.book.item("JKT-1", stock={"HQ": 1})
        for day, answer in ((1, 502), (2, OSError("no FAKE-SECRET-0001")), (3, ValueError("https://alerts.example.com")), (4, 200)):
            self.answer = answer
            shown = io.StringIO()
            with contextlib.redirect_stdout(shown):
                job._print(self.run_day(day))
            files = [path for folder in (self.archive, self.delivery) for path in folder.rglob("*") if path.is_file()]
            self.assertIn(job.STATUS_NAME, [path.name for path in files])
            for text in (shown.getvalue(), *(path.read_text(encoding="utf-8") for path in files)):
                self.assertNotIn("FAKE-SECRET-0001", text)
                self.assertNotIn("alerts.example.com", text)
        self.assertEqual([post["headers"]["X-XB-Alert-Token"] for post in self.posts], ["FAKE-SECRET-0001"] * 4)

    def test_more_than_a_table_holds_waits_for_the_next_email(self):
        for n in range(30):
            self.book.item("JKT-%02d" % n, stock={"HQ": 100 - n})
        first, second, third = self.emails(1, 2, 3)
        self.assertEqual((len(first["in_stock"]), first["in_stock_waiting"], first["counts"]["in_stock"]), (20, 10, 30))
        self.assertEqual(([row["code"] for row in second["in_stock"]], second["in_stock_told"]), (["JKT-%02d" % n for n in range(20, 30)], 20))
        self.assertIsNone(third)

    def test_more_new_ones_without_stock_or_item_than_a_table_holds_are_counted(self):
        self.run_day(1)
        for n in range(30):
            self.book.item("ZERO-%02d" % n)
            self.book.links.append("GHOST-%02d" % n)
        event = self.emails(2)[0]
        self.assertEqual((len(event["no_stock"]), event["no_stock_more"], len(event["no_item"]), event["no_item_more"]), (20, 10, 20, 10))

    def test_the_event(self):
        """The shape that n8n checks. The workflow tests feed this same file to the workflow."""
        self.book.item("GONE-1", stock={"HQ": 1})
        self.book.online["THIRD"] = "T"
        self.answer = 502
        self.run_day(1)
        self.answer = 200
        self.book.links.remove("GONE-1")
        del self.book.online["THIRD"]
        self.book.item("JKT-1", stock={"HQ": 5, "SHOP": 1}, name="Fake Rain Jacket Blue", size="L")
        self.book.goods("JKT-1", "SHOP", -1)
        self.book.item("CON-1", name="Fake Tent", colour="", size="")
        self.book.goods("CON-1", "HQ", -2)
        self.book.item("OFF-1", stock={"HQ": 4}, card=("F",), name="Fake Gift Card", colour="", size="")
        self.book.item("ZERO-1", name="Fake Cap", colour="", size="")
        self.book.links += ["GHOST-1", " JKT-1"]
        self.book.item("NEW-1", link=False, created=datetime(2026, 12, 8, 6, 0))
        self.book.item("ADD-1", stock={"HQ": 1, "SHOP": 3}, auto_sync=True, name="Fake Gloves", colour="", size="")
        self.book.set_up["ADD-1"] = ("HQ",)
        self.book.item("ADD-2", auto_sync=True, name="Fake Gloves XL", colour="", size="")
        self.book.order("ADD-2", "ADD-1", day=2)
        event = self.emails(2, fresh=False)[0]
        self.assertRegex(event.pop("run_id"), r"\A[0-9a-f]{32}\Z")
        expected = json.loads(EVENT_FIXTURE.read_text(encoding="utf-8"))
        expected.pop("run_id")
        self.assertEqual(event, expected)
        self.assertEqual(self.posts[-1]["headers"]["X-XB-Alert-Token"], "FAKE-SECRET-0001")


class FailureTests(JobCase):
    """A failed run keeps the last good list and says so in the status."""

    def assert_failed(self, code, result):
        self.assertEqual((result["code"], result["exit"]), (code, 1), result)
        status = self.file(job.STATUS_NAME)
        self.assertEqual((status["code"], status["exit"], status["email"]), (code, 1, "run_failed"))
        return status

    def good_day(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.run_day(1)
        self.posts.clear()
        return (self.delivery / job.LIST_NAME).read_bytes(), self.state()

    def assert_kept(self, before):
        self.assertEqual(((self.delivery / job.LIST_NAME).read_bytes(), self.state(), self.posts), (*before, []))

    def test_a_failed_read_keeps_the_last_good_list_and_its_day(self):
        before = self.good_day()
        self.book.fail = [stock.SourceReadError("SQL read failed")]
        self.assertEqual(self.assert_failed("source_error", self.run_day(2))["list_of"], "2026-12-07")
        self.assert_kept(before)

    def test_an_empty_table_is_a_failed_read_not_a_clean_list(self):
        before = self.good_day()
        for name in ("online", "auto_sync", "items", "balances", "cards"):
            with self.subTest(empty=name):
                kept, empty = getattr(self.book, name), type(getattr(self.book, name))()
                setattr(self.book, name, empty)
                self.assert_failed("source_empty", self.run_day(2))
                setattr(self.book, name, kept)
        self.assert_kept(before)

    def test_no_stock_at_all_at_the_places_of_the_shops_is_a_failed_read(self):
        """For example after a place was renamed on one side only."""
        before = self.good_day()
        self.book.online = {"HQ-NEW": "T", "SHOP-NEW": "T"}
        self.assert_failed("source_empty", self.run_day(2))
        self.assert_kept(before)

    def test_a_lock_timeout_tries_again_then_fails(self):
        self.book.fail = [stock.SourceLockTimeout("x")] * 2
        self.assertEqual((self.run_day(1)["code"], self.book.opened), ("ok", 3))
        self.book.fail = [stock.SourceLockTimeout("x")] * 3
        self.assert_failed("lock_timeout", self.run_day(2))

    def test_the_wrong_login_or_sa_reads_nothing(self):
        for change in ({"login": "sa"}, {"database": "AED_OTHER"}, {"is_sysadmin": 1}):
            with self.subTest(change):
                self.book.identity, self.book.queries = dict(IDENTITY, **change), []
                self.assert_failed("identity_refused", self.run_day(1))
                self.assertEqual(self.book.queries, [])

    def test_stock_in_two_units_is_refused(self):
        self.book.multi_uom = 1
        self.assert_failed("uom_guard", self.run_day(1))

    def test_a_damaged_memory_is_a_failure_never_a_fresh_start(self):
        self.good_day()
        path = self.archive / job.STATE_NAME
        good = self.state()
        bad = [b"{", b"[]", json.dumps(dict(good, schema="x")).encode(), json.dumps(dict(good, open=[{"code": "JKT-1"}])).encode(),
               json.dumps(dict(good, open=[dict(good["open"][0], told={"in_stock": "soon"})])).encode(),
               json.dumps(dict(good, source_told={"other": "2026-12-07"})).encode(), json.dumps(dict(good, linked_days={"2026-12-07": "2"})).encode(),
               json.dumps(dict(good, written_at="yesterday")).encode(), json.dumps(dict(good, written_at=7)).encode(),
               json.dumps(dict(good, without_product_days={"2026-12-07": "2"})).encode(), json.dumps(dict(good, places=["HQ"])).encode(),
               json.dumps(dict(good, places={"HQ": 1})).encode(), json.dumps(dict(good, open=[dict(good["open"][0], off="no")])).encode(),
               json.dumps(dict(good, open=[dict(good["open"][0], told_places="SHOP")])).encode(),
               json.dumps(dict(good, supplier_goods={"some": "yes", "places": {}})).encode(), json.dumps(dict(good, supplier_goods={"some": True})).encode(),
               json.dumps(dict(good, links_told=["2026-12-07"])).encode(), json.dumps(dict(good, links_told={"x": ""})).encode(),
               json.dumps({k: v for k, v in good.items() if k != "away"}).encode()]
        for data in bad:
            with self.subTest(data[:40]):
                path.write_bytes(data)
                self.assert_failed("state_unreadable", self.run_day(2))
                self.assertEqual(path.read_bytes(), data)

    def test_a_drive_folder_that_is_gone_fails_but_the_email_still_goes(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        shutil.rmtree(self.delivery)
        self.delivery.write_text("not a folder", encoding="utf-8")
        result = self.run_day(1)
        self.assertEqual((result["code"], result["exit"], result["email"], result["list_of"]), ("delivery_failed", 1, "sent", None))

    def test_no_email_when_the_memory_cannot_be_written(self):
        self.good_day()
        self.book.item("JKT-2", stock={"HQ": 1})
        original, stock.replace_atomic = stock.replace_atomic, self.refuse
        self.addCleanup(setattr, stock, "replace_atomic", original)
        self.assert_failed("write_failed", self.run_day(2))
        self.assertEqual(self.posts, [])

    def test_supplier_goods_do_not_hide_an_empty_stock_table(self):
        before = self.good_day()
        self.book.balances = []
        self.book.goods("JKT-1", "HQ", -5)
        self.assert_failed("source_empty", self.run_day(2))
        self.assert_kept(before)

    @staticmethod
    def refuse(*args):
        raise PermissionError("no")

    def test_a_second_run_at_the_same_time_leaves_the_status_alone(self):
        self.good_day()
        before = (self.delivery / job.STATUS_NAME).read_bytes()
        lock = stock.acquire_lock(self.archive, "f" * 32, DAY_1 + timedelta(days=1), [])
        result = self.run_day(2)
        self.assertEqual((result["code"], result["exit"]), ("already_running", 1))
        self.assertEqual((self.delivery / job.STATUS_NAME).read_bytes(), before)
        self.assertTrue(lock.exists())

    def test_the_lock_is_given_back_after_a_failure_too(self):
        self.book.fail = [stock.SourceReadError("x")]
        self.run_day(1)
        self.assertEqual(self.run_day(1)["code"], "ok")

    def test_an_unexpected_error_is_a_code_without_item_data(self):
        self.book.items["BAD-1"] = {"ItemCode": "CANARY-1"}
        result = self.run_day(1)
        self.assert_failed("internal_error", result)
        self.assertNotIn("CANARY", json.dumps(result))

    def test_the_status_holds_codes_and_counts_only(self):
        self.book.item("CANARY-1", stock={"HQ": 3}, name="CANARY NAME")
        self.run_day(1)
        status = self.file(job.STATUS_NAME)
        self.assertEqual(status, json.loads(STATUS_FIXTURE.read_text(encoding="utf-8")))
        self.assertNotIn("CANARY", json.dumps(status))


class SettingsAndSqlTests(unittest.TestCase):
    def raw(self):
        return json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def test_the_example_is_valid_and_emails_nothing(self):
        settings = job.validate_settings(self.raw())
        self.assertFalse(settings["stock"]["alert"]["webhook_enabled"])
        self.assertFalse(settings["stock"]["identity"]["allow_privileged_identity"])
        self.assertEqual(settings["rule"], {"source_max_age_days": 7, "repeat_days": 7, "clear_fall": 10})

    def test_bad_settings_are_refused_by_name(self):
        def change(path, value):
            raw = self.raw()
            target = raw
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            return raw

        cases = [([], "JSON object"), (change(["ledger"], {}), "ledger"), (change(["rule"], []), "rule must"),
                 (change(["rule", "repeat_days"], 0), "rule.repeat_days"), (change(["rule", "source_max_age_days"], True), "rule.source_max_age_days"),
                 (change(["rule", "clear_fall"], 0), "rule.clear_fall"),
                 (change(["rule", "extra"], 1), "rule.extra"), (change(["schedule", "run_time"], "7:00"), "schedule.run_time"),
                 (change(["schedule", "run_minute"], 5), "schedule.run_minute"), (change(["schedule", "logon_type"], "Password"), "logon_type"),
                 (change(["output", "delivery_root"], None), "output.delivery_root"), (change(["output", "archive_root"], None), "archive_root"),
                 (change(["alert", "repeat_hours"], 24), "alert.repeat_hours"), (change(["alert", "webhook_enabled"], True), "webhook_url"),
                 (change(["source", "sync_registration_time_column"], "X"), "source.sync_registration_time_column"),
                 (change(["source", "surprise"], "X"), "surprise")]
        for raw, words in cases:
            with self.subTest(words), self.assertRaises(job.ConfigError) as caught:
                job.validate_settings(raw)
            self.assertIn(words, str(caught.exception))

    def test_queries_are_pinned(self):
        self.assertEqual(job.queries_sha256(), PINNED_QUERY_SHA256)

    def test_every_query_is_one_select_and_nothing_else(self):
        for name, text in job.QUERIES.items():
            with self.subTest(name):
                self.assertTrue(text.startswith("SELECT"))
                self.assertNotIn(";", text)
                self.assertIsNone(re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|EXEC(UTE)?|INTO|DROP|ALTER|CREATE|TRUNCATE|GRANT)\b", text, re.I))

    def test_the_products_value_is_read_for_its_name_and_its_warehouse_ids_only(self):
        """The same column holds a cost price, and each warehouse its own stock figures."""
        rest = job.LINK_QUERY
        for known in ("JSON_VALUE(s.Value, '$.item_name')", "OPENJSON(CASE WHEN ISJSON(s.Value) = 1 THEN s.Value END, '$.warehouses') "
                      "WITH (Id nvarchar(20) '$.warehouse_id')", "ISJSON(s.Value) = 1"):
            self.assertIn(known, rest)
            rest = rest.replace(known, "")
        self.assertNotIn("Value", rest)
        self.assertNotIn("$", rest)
        self.assertNotIn("*", rest)

    def test_the_orders_are_read_for_their_two_codes_only(self):
        """The same column holds the customer and the prices."""
        rest = job.ORDER_LINE_QUERY
        for known in ("OPENJSON(CASE WHEN ISJSON(o.Value) = 1 THEN o.Value END, '$.Products') "
                      "WITH (ShopSku nvarchar(300) '$.product_sku', LinkedSku nvarchar(300) '$.isku', LineCancelled nvarchar(10) '$.is_cancelled')",):
            self.assertIn(known, rest)
            rest = rest.replace(known, "")
        for word in ("Value", "$", "*"):
            self.assertNotIn(word, rest)
        self.assertEqual(rest[:rest.index(" FROM ")], "SELECT RTRIM(c.ChannelName) AS Channel, o.OrderTime AS OrderedAt, p.ShopSku, p.LinkedSku, "
                         "CASE WHEN o.OrderStatus = N'Cancelled' OR LOWER(p.LineCancelled) = N'true' THEN 1 ELSE 0 END AS Cancelled")
        # An order that cannot be read must still give a row: an inner join would hide it, and that reads as "no wrong link".
        self.assertIn("OUTER APPLY", rest)
        self.assertIn("DATEADD(day, -%d, GETDATE())" % job.ORDER_DAYS, rest)

    def test_the_check_command_reads_no_data_and_a_bad_file_fails(self):
        for path, code in ((EXAMPLE, 0), (ROOT / "config" / "no_such_file.json", 1)):
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / "autocount_auto_sync_list.py"), "check-settings", "--config", str(path)],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)


class CommandTests(JobCase):
    def test_run_and_no_send_from_the_command_line(self):
        self.book.item("JKT-1", stock={"HQ": 1})
        self.book.now = DAY_1
        config = self.tmp / "settings.local.json"
        config.write_text(json.dumps(self.raw), encoding="utf-8")
        hooks = {"source": self.book, "environ": ENV, "clock": lambda: DAY_1, "transport": self.post}
        with open(os.devnull, "w", encoding="utf-8") as quiet, unittest.mock.patch("sys.stdout", quiet):
            self.assertEqual((job.main(["run", "--config", str(config), "--no-send"], **hooks), len(self.posts)), (0, 0))
            self.assertEqual((job.main(["run", "--config", str(config)], **hooks), len(self.posts)), (0, 1))
            self.book.fail = [stock.SourceReadError("x")]
            self.assertEqual(job.main(["run", "--config", str(config)], **hooks), 1)


class InstallerAndDocsTests(unittest.TestCase):
    def test_installer_is_ascii_daily_and_stops_a_dry_run_before_registering(self):
        text = INSTALLER.read_bytes().decode("ascii")
        self.assertIn("New-ScheduledTaskTrigger -Daily -At $startAt", text)
        self.assertIn("run --config", text)
        self.assertIn("New-TimeSpan -Minutes 15", text)
        self.assertLess(text.index("if ($DryRun) {"), text.index("Register-ScheduledTask `"))

    @unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell"), "Windows PowerShell 5.1 runs only on Windows")
    def test_installer_dry_run_under_windows_powershell(self):
        tmp = Path(tempfile.mkdtemp(prefix="auto-sync-inst-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "stub").mkdir()
        (tmp / "stub" / "pyodbc.py").write_text("# test stub: the installer only imports pyodbc\n", encoding="utf-8")
        config = tmp / "settings.local.json"
        shutil.copyfile(EXAMPLE, config)
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in (str(tmp / "stub"), os.environ.get("PYTHONPATH")) if p))
        done = subprocess.run(
            [shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
             "-UserId", "EXAMPLE-PC\\example-user", "-ConfigPath", str(config), "-PythonExe", sys.executable,
             "-TaskName", "XB auto-sync installer test (never registered)", "-DryRun"],
            capture_output=True, text=True, timeout=180, env=env, cwd=str(tmp))
        out = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, out)
        self.assertIn("Runs daily at 06:55, IgnoreNew, 15 minute limit, RunLevel Limited, LogonType S4U (windows_integrated).", out)
        self.assertIn("Nothing was registered.", out)

    def test_the_runbook_documents_every_key_and_code(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for word in (*job.PARTS, *job.SOURCE_STATES, *job.SOURCE_REASONS, *job.EMAIL_CODES, *job.FAILURE_CLASSES,
                     job.LIST_NAME, job.LIST_SCHEMA, job.STATE_NAME, job.STATUS_NAME, job.TODO_TICK, job.TODO_IMPORT, job.TODO_CODE, job.TODO_CARD,
                     INSTALLER.name, "`switched_off_still_listed`", "`without_product`", "`consigned`", "`item_without_space`", "`rose`",
                     "autocount_auto_sync_list.py", "auto_sync_list_email.workflow.json", "`complete`", "`without_item`", "`first_seen`", "`linked`", "clear_fall",
                     "`places_unknown`", "`wrong_link`", "`link_to_same_item`", "`unread`", "`last_line_at`", job.TODO_PLACE, job.TODO_LINK,
                     "Never type a stock number into SiteGiant", "`orders.complete` must be `true`",
                     "Complete up to `written_at`", "`true`: complete up to `source.written_at`",
                     "-DryRun", "--no-send", "check-settings", "Undo"):
            self.assertIn(word, runbook)
        # What puts an item on the plugin's list, said alike in both guides (read on the server, 31 Dec 2026).
        for guide in (runbook, (RUNBOOK.parent / "item_poster_runbook.md").read_text(encoding="utf-8")):
            self.assertIn("A change of Auto Sync on the item card (off to on, or a new item saved with it on) puts the item on the plugin's list. "
                          "An import that brings it does not.", guide)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("auto_sync_list_runbook.md", readme)
        self.assertIn("auto_sync_list_runbook.md", (RUNBOOK.parent / "AC2_DATA_GUIDE.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
