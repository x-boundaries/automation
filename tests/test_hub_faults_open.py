"""What a page must say in plain sight (#292 row 254): a file that could not be loaded, a figure that cannot be trusted, money that is in
no total, a list cut short. The page puts the text that explains into the box "How this is worked out" (hub_notes.js, tuck); these lines
report, so they stay open, each a line of its own.

One test for each fault: the real modules draw it from made-up files, and headless Chrome tidies it as the page does. The old book in the
charts of sales has its test in test_hub_sales_charts.py; the words of tuck() itself are tested in test_hub_notes.py. No network."""

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from tests import (test_hub_brands as brands, test_hub_buying as speed, test_hub_buying_units as buying, test_hub_exports as exports,  # noqa: E402
                   test_hub_figures as figures, test_hub_payments as payments, test_hub_shopify as shopify, test_hub_stores as stores)
from tests.test_hub_notes import on_a_page  # noqa: E402

OCT, SEP, SHOP, LAZ = "2026-10", "2026-09", figures.SHOP, figures.LAZ
BOX = '<details class="how-t how-box"><summary>How this is worked out</summary><p>Its own words.</p></details>'
WEEKLY = "The weekly file with SiteGiant's figures was not found. Shopee and Lazada use AutoCount's "


def drawn():
    """{name: the HTML of a view with that fault}."""
    out = {}
    fx = brands.MadeUp()
    key = brands.WhatThePageSays()
    key.setUp()
    item = lambda ym, tab="items", channel="marketplace", **sel: {"fn": "html", "month": ym, "channel": channel, "sel": dict(sel, tab=tab)}  # noqa: E731
    top = lambda ym, channels=("marketplace",), **sel: {"fn": "topHtml", "from": ym + "-01", "to": brands.SPAN[ym], "channels": list(channels), "sel": sel}  # noqa: E731
    out["items"], out["brands"], out["top"], out["items of all"], out["top of all"], out["items, nothing wrong"], out["top, no item list"] = fx.run(
        item(OCT), item(OCT, "brands"), top(OCT), item(OCT, channel="all"), top(OCT, ()), item("2026-08"), top(OCT, note="The item list could not be read. Reference: MADE-UP."))
    out["no list of goods"] = key.both(net=key.key(stock_receives_read_on=None, stock_receives_warning=""))[0]
    out["old list of goods"] = key.both(net=key.key(stock_receives_warning="The list of goods received back is 9 days older than AutoCount's files"))[1]

    ask = lambda files, net, months=(OCT,), **more: files.get({"fn": "line", "months": list(months), **more}, net=net)[0] + BOX  # noqa: E731
    files = figures.Files()
    out["line, nothing wrong"] = ask(files, files.net, channels=["esales"])
    absent, refused = copy.deepcopy(files.net), copy.deepcopy(files.net)
    absent.pop("sitegiant")
    refused["sitegiant"]["months"][0]["totals"]["payout"] += 1
    out["weekly file missing"], out["weekly file refused"], out["weekly file without items"] = (ask(files, net) for net in ("missing", refused, absent))
    own = figures.WhenTheWeeklyFileCannotBeUsed      # the nightly files as the builder makes them
    own.setUpClass()
    out["report"] = figures.run(own.days, own.feed, "missing", {"fn": "page", "month": OCT}, real=True)[0] + BOX
    lacks = figures.Files().from_own_files()
    lacks.invoice(LAZ, "LACKED", "IV-LACKED", "2026-08-22", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, -2.5, 0]])
    out["order not in the platform's file"] = ask(lacks, lacks.net, ("2026-08",))

    night = shopify.Nights()
    night.setUp()
    night.night()
    line = {"fn": "line", "month": "2026-11", "channels": ["shopify"]}
    out["Shopify check missing"], out["Shopify check not loaded"] = (night.hub(line, listed=how)[0] + BOX for how in ("missing", "failed"))
    out["Shopify, nothing wrong"] = night.hub(line)[0] + BOX

    stock = buying.Buying()
    for n in range(101):
        stock.sold("shopify", "MANY-%03d" % n, 1, 1000)
    got = stock.run(net="missing")
    out["Buying"], out["Buying, sizes"] = got["speedPage"], got["sizesPage"]
    clear = speed.BuyingViews
    clear.setUpClass()
    out["Buying, dates"] = clear.run_({"fn": "speed", "s": {"period": "d|2026-01-01|" + clear.held["to"]}})[0]

    pay = payments.Reports()
    html = lambda month=OCT, **more: dict({"fn": "html", "month": month}, **more)  # noqa: E731
    out["payments, margin off"] = pay.ask(html(), other=.01)[0]
    gone = copy.deepcopy(pay.net)
    gone["payment_reports"]["months"] = [m for m in gone["payment_reports"]["months"] if m["month"] != SEP]
    gone["payment_reports"]["months_missing"] = [{"month": SEP, "platform": p} for p in (SHOP, LAZ)]
    out["payments, a month missing"] = pay.ask(html(), net=gone)[0]
    free = payments.Reports()
    free.orders, free.lost = [(SHOP, "EXAMPLE1", "2026-10-05", [["WARMER", 1, 0, 0, 1090, 0, 0, 0, 0, 0, 0, 0, 0, None]])], (LAZ, "", "2026-01-01", 0)
    for m in free.feed["months"]:
        m["orders"] = []
    free.net = free.file(free.orders)
    free.net["payment_reports"] = free.reports()
    out["payments, no cost"] = free.ask(html(platform=SHOP))[0]

    steps = exports.Block()
    out["steps, no export"] = steps.ask(html(SEP))[0]
    key = steps.net["finance_exports"]
    key["months"] = [m for m in key["months"] if (m["month"], m["platform"]) != (SEP, LAZ)]
    key["months_missing"] = [{"month": SEP, "platform": LAZ, "why": "an older version of the tool read this month last"}]
    out["steps, a month missing"] = steps.ask(html())[0]
    return out


class InPlainSight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = on_a_page(drawn())

    def says(self, view, text, line=True):
        """The words stand open and not in a box; as a rule at the start of a line of their own."""
        v = self.page[view]
        got = [t for t in v["open"] if (t.startswith(text) if line else text in t)]
        self.assertEqual(len(got), 1, "%s: not in plain sight: %s\nopen: %s" % (view, text, json.dumps(v["open"])[:1500]))
        self.assertNotIn(text, " ".join(v["boxes"]), view + ": also behind a press")
        self.assertLessEqual(len(got[0]), 230, "a short line: " + got[0])

    # The figures of Home, Trend and the report.
    def test_the_weekly_file_is_missing(self):
        self.says("weekly file missing", WEEKLY + "vouchers and fees until it is there.")

    def test_the_weekly_file_does_not_add_up(self):
        self.says("weekly file refused", "SiteGiant's figures per item could not be used, because they do not add up.")

    def test_the_weekly_file_has_no_items(self):
        self.says("weekly file without items", "SiteGiant's figures per item are not in the weekly file yet.", line=False)

    def test_an_order_that_the_platforms_own_file_does_not_have(self):
        self.says("order not in the platform's file", "1 order uses AutoCount's vouchers and fees: Lazada's income report does not have it.")

    def test_the_report_says_it_under_its_end_figure(self):
        self.says("report", WEEKLY + "vouchers and fees until it is there.")

    def test_the_check_against_shopify_is_missing_or_not_loaded(self):
        self.says("Shopify check missing", "The nightly check against Shopify is not in the folder.")
        self.says("Shopify check not loaded", "The nightly check against Shopify could not be loaded.")

    def test_a_line_without_a_fault_goes_into_the_box(self):
        for view in ("line, nothing wrong", "Shopify, nothing wrong"):
            self.assertEqual(self.page[view]["open"], [], view)
            self.assertGreater(len(self.page[view]["box"][0]), 1, view + ": its words are in the box")

    # Items and brands, Top sellers.
    def test_an_item_without_a_cost_makes_the_margin_read_too_high(self):
        for view in ("items", "brands", "top", "items of all", "top of all"):
            self.says(view, "No cost in AutoCount for 1 item, S$10.00 of sales: WARMER.")

    def test_what_is_not_in_the_total(self):
        for view in ("items", "brands", "top"):
            self.says(view, "Not in the total: S$50.00 sold without an item in AutoCount and S$40.00 paid for 1 order without goods")
        for view in ("items of all", "top of all"):
            self.says(view, "Sold without an item in AutoCount: S$50.00. It is in no row and not in the total.")
            self.says(view, "S$40.00 was paid for 1 order without goods")

    def test_vouchers_and_fees_on_no_item(self):
        self.says("items of all", "Vouchers on no item, S$-5.00, are in the month's net sales but in no item.")
        self.says("top of all", "Vouchers and fees on no item, 2026-10: S$-5.00 and S$0.00.")

    def test_no_list_of_goods_received_back_or_one_too_old(self):
        self.says("no list of goods", "There is no list of goods received back, so returned goods count as lost")
        self.says("old list of goods", "The list of goods received back is 9 days older than AutoCount's files.")

    def test_the_item_list_or_the_stock_is_not_here(self):
        self.says("top, no item list", "The item list could not be read. Reference: MADE-UP.")
        self.says("top", "The item list is not here, so every size has a line of its own.")
        self.says("top", "Stock now: not available", line=False)

    def test_a_month_with_nothing_wrong_shows_no_such_line(self):
        self.assertEqual(self.page["items, nothing wrong"]["high"], [])

    # Buying.
    def test_buying_says_what_stands_in_for_a_missing_file(self):
        for view in ("Buying", "Buying, sizes"):
            self.says(view, WEEKLY + "units until it is there.")
            self.says(view, "The nightly check against Shopify is not in the folder.")

    def test_buying_says_that_a_list_is_cut_or_that_the_dates_are_not_the_picked_ones(self):
        self.says("Buying", "The first 100 of ")
        self.says("Buying, dates", "You picked 1 Jan 2026 to 30 Nov 2026. Sales and stock data start on 1 Aug 2026")

    # What the platforms paid, step by step.
    def test_the_margin_of_the_payment_reports(self):
        self.says("payments, no cost", "No cost in AutoCount for S$10.00 of these sales, so the margin reads too high.")
        self.says("payments, margin off", "The margin is not here: it does not agree with Home to the cent.")

    def test_a_month_that_is_not_here_yet(self):
        self.says("payments, a month missing", "Sep 2026 (Shopee and Lazada)", line=False)
        self.says("steps, a month missing", "Not here yet: Sep 2026 Lazada. Reason: an older version of the tool read this month last.")

    def test_a_month_without_an_order_export(self):
        self.says("steps, no export", "no order export", line=False)


class TheStores(unittest.TestCase):
    def test_the_words_of_the_stores_page_name_what_is_missing_apart(self):
        """The page keeps words.faults open (HF.kept) and puts words.rest where it explains."""
        fx = stores.Books()
        good, bad = fx.out()["words"], fx.out(None)["words"]
        self.assertTrue(any(t.startswith("The weekly file with SiteGiant's figures was not found.") for t in bad["faults"]), bad["faults"])
        self.assertIn("a return that was never booked there is still in it", bad["rest"])
        self.assertNotIn("not found", bad["rest"])
        self.assertFalse(any("weekly file" in t for t in good["faults"]))
        for w in (good, bad):
            self.assertEqual(sorted(w["note"].split()), sorted(" ".join(w["faults"] + [w["rest"]]).split()), "together they are the whole note")


if __name__ == "__main__":
    unittest.main()
