"""Offline tests for the nightly buying-analysis builders (#292 slice S2).

Pure functions only: in-memory fake rows, no SQL Server, AutoCount, Drive or n8n. Every item,
location, debtor code, brand and category here is synthetic. The exporter-level tests (nightly
gating, verified-set publishing, failure isolation) live in test_autocount_stock_balance_hourly.py.
"""

import copy
import hashlib
import json
import random
import re
import sys
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import autocount_stock_analysis as an  # noqa: E402

FAKE_DEBTOR = "FAKE-DEBTOR-ONLINE"
FAKE_DEBTOR_MKT = "FAKE-DEBTOR-MKT"
LAST_DAY = date(2026, 10, 31)
GOLIVE = date(2026, 7, 31)
OS_ONLY = {"LOC-A": {"OS": "outlet"}}


def cfg(**overrides):
    raw = {
        "enabled": True,
        "golive_day": "2026-07-31",
        "stock_take_day": "2026-10-10",
        "channel_by_location": {
            "LOC-A": {"OS": "outlet"},
            "LOC-E": {"IV": "marketplace", "CN": "marketplace"},
        },
        "channel_by_debtor": {FAKE_DEBTOR: "shopify"},
        "pools": {"retail": ["LOC-A", "LOC-E"], "outlets": ["LOC-A"], "wholesale": ["LOC-W"]},
        "placement": {
            "min_hold": 2,
            "pairs": [
                {"id": "online_out_shop_has", "label": "Online out, shop has it",
                 "zero_locations": ["LOC-E"], "holder_locations": ["LOC-A"]},
                {"id": "held_at_wholesale", "label": "Held at wholesale",
                 "zero_locations": ["LOC-A", "LOC-E"], "holder_locations": ["LOC-W"]},
            ],
        },
        "highlights": {"pool": "retail", "drift_min_units": 10, "drift_pts": 5},
        "attributes": {
            "kids_categories": ["FAKE-KIDS"],
            "size_class_by_category": {"FAKE-FOOTWEAR": "footwear", "FAKE-KIDS": "kids", "FAKE-PANTS": "waist"},
        },
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(raw.get(key), dict) and key in an.NESTED_CLOSED:
            raw[key] = dict(raw[key], **value)
        else:
            raw[key] = value
    return an.validate_analysis(raw)


def arow(item, loc, day, doc_type, qty, qty_in=None, debtor_channel=None, has_debtor=0, rows=1):
    qty = Decimal(str(qty))
    return {
        "ItemCode": item,
        "Location": loc,
        "DocDay": day,
        "DocType": doc_type,
        "DebtorChannel": debtor_channel,
        "HasDebtor": has_debtor,
        "Qty": qty,
        "QtyIn": Decimal(str(qty_in)) if qty_in is not None else max(qty, Decimal(0)),
        "LedgerRows": rows,
    }


def mv(entries):
    """{day: {(item, uom, loc): qty}} from (item, loc, day, qty) tuples."""
    out = {}
    for item, loc, day, qty in entries:
        key = (item, "PCS", loc)
        day_moves = out.setdefault(day, {})
        day_moves[key] = day_moves.get(key, Decimal(0)) + Decimal(str(qty))
    return out


def item(code, brand="FAKE-BRAND", category="FAKE-JACKET", size="M", gender="M", colour="FAKE-BLUE",
         style_code="FAKE-STY", style_name="Fake style", stock="T", group="XB"):
    return {
        "ItemCode": code,
        "ItemGroup": group,
        "ItemDescription": "Fake item",
        "ItemType": brand,
        "ItemBrand": brand,
        "StockControl": stock,
        "IsActive": "T",
        "ItemCategory": category,
        "ItemClass": style_code,
        "Desc2": style_name,
        "StockSize": size,
        "StockGender": gender,
        "StockColour": colour,
    }


def never_non_stock(code):
    return False


def sales_of(rows, config=None, day0=date(2026, 7, 1), last_day=LAST_DAY):
    return an.build_sales(rows, config or cfg(), never_non_stock, day0, last_day)


# ---------------------------------------------------------------------------------------------
# AC1: SELECT-only analysis read; the debtor code never leaves SQL Server
# ---------------------------------------------------------------------------------------------


class SalesQueryContractTests(unittest.TestCase):
    FORBIDDEN = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|ALTER|CREATE|DROP|EXEC|EXECUTE|TRUNCATE|GRANT|INTO)\b", re.I)

    def variants(self):
        yield cfg()
        yield cfg(channel_by_debtor={})
        yield cfg(channel_by_debtor={FAKE_DEBTOR: "shopify", FAKE_DEBTOR_MKT: "marketplace"})
        yield cfg(doc_types={"sales": ["OS"], "returns": [], "receipts": ["GR"]}, channel_by_debtor={},
                  channel_by_location=OS_ONLY)
        yield cfg(doc_types={"sales": ["IV"], "returns": ["CN"], "receipts": []},
                  channel_by_location={"LOC-E": {"IV": "marketplace", "CN": "marketplace"}})

    def test_select_only_and_no_forbidden_columns(self):
        for config in self.variants():
            q = an.sales_query(config)
            self.assertTrue(q.lstrip().upper().startswith("SELECT"), q)
            self.assertIsNone(self.FORBIDDEN.search(q), q)
            lowered = q.lower()
            for word in ("cost", "price", "amount", "docno", "description", "nolock", "snapshot", "creditor"):
                self.assertNotIn(word, lowered, word)
            self.assertNotIn(";", q, "one statement")

    def test_parameter_markers_match_parameters(self):
        for config in self.variants():
            q = an.sales_query(config)
            params = an.sales_params(config, date(2026, 7, 3), LAST_DAY)
            self.assertEqual(q.count("?"), len(params))
            self.assertEqual(params[-2:], [date(2026, 7, 3), date(2026, 11, 1)], "DocDate < next local midnight")

    def test_debtor_code_is_only_a_parameter_never_selected_or_in_the_text(self):
        config = cfg(channel_by_debtor={"X'; DROP TABLE dbo.Item; --": "shopify", FAKE_DEBTOR: "shopify"})
        q = an.sales_query(config)
        self.assertNotIn(FAKE_DEBTOR, q)
        self.assertNotIn("DROP", q)
        params = an.sales_params(config, date(2026, 7, 3), LAST_DAY)
        self.assertIn(FAKE_DEBTOR, params)
        outer = q.split("FROM (", 1)[0]
        self.assertNotIn("DebtorCode", outer, "the outer select list carries the channel id, never the code")
        inner_select = q.split("FROM (", 1)[1].split("FROM dbo.StockDTL", 1)[0]
        aliases = re.findall(r"\bAS ([A-Z]\w+)", inner_select)
        self.assertEqual(aliases, ["DocDay", "DebtorChannel", "HasDebtor"])
        self.assertNotRegex(inner_select, r"DebtorCode\s*,\s*$")

    def test_only_fixed_header_tables_are_joined(self):
        q = an.sales_query(cfg())
        self.assertEqual(sorted(re.findall(r"dbo\.\[(\w+)\]", q)), ["CN", "DO", "IV"])
        self.assertIn("FROM dbo.StockDTL AS d", q)
        self.assertNotIn("dbo.[", an.sales_query(cfg(doc_types={"sales": ["OS"], "returns": [], "receipts": []},
                                                    channel_by_debtor={}, channel_by_location=OS_ONLY)))

    def test_group_by_never_repeats_a_marker(self):
        q = an.sales_query(cfg())
        self.assertNotIn("?", q.split("GROUP BY", 1)[1])


# ---------------------------------------------------------------------------------------------
# AC2: channel rules from settings, returns and the DO rule
# ---------------------------------------------------------------------------------------------


class ChannelRuleTests(unittest.TestCase):
    def test_each_rule(self):
        c = cfg()
        cases = [
            # (doc_type, location, debtor_channel, has_debtor) -> channel
            (("OS", "LOC-A", None, 0), "outlet"),
            (("IV", "LOC-E", None, 1), "marketplace"),
            (("CN", "LOC-E", None, 1), "marketplace"),
            (("IV", "LOC-A", "shopify", 1), "shopify"),
            (("IV", "LOC-E", "shopify", 1), "shopify"),  # the debtor rule comes first
            (("CN", "LOC-HQ", "shopify", 1), "shopify"),
            (("IV", "LOC-W", None, 1), "wholesale"),
            (("DO", "LOC-HQ", None, 1), "wholesale"),
            (("IV", "LOC-A", None, 1), "wholesale"),  # LOC-A maps only OS
            (("OS", "LOC-E", None, 0), "other"),  # no OS rule at LOC-E
            (("IV", "LOC-W", None, 0), "other"),  # blank debtor
        ]
        for args, expected in cases:
            self.assertEqual(an.resolve_channel(*args, c), expected, args)

    def test_null_default_channel_sends_unmatched_debtors_to_other(self):
        c = cfg(debtor_default_channel=None)
        self.assertEqual(an.resolve_channel("IV", "LOC-W", None, 1, c), "other")

    def test_sold_returned_and_returns(self):
        day = date(2026, 9, 1)
        rows = [
            arow("FAKE-1", "LOC-A", day, "OS", -5, qty_in=0, rows=5),
            # A positive POS row is a return.
            arow("FAKE-1", "LOC-A", day, "OS", 1, qty_in=1),
            arow("FAKE-1", "LOC-E", day, "IV", -3, has_debtor=1),
            arow("FAKE-1", "LOC-E", day, "CN", 1, has_debtor=1),
            arow("FAKE-2", "LOC-A", day, "IV", -2, debtor_channel="shopify", has_debtor=1),
        ]
        sales, received, reconcile, counts = sales_of(rows)
        self.assertEqual(sales[("FAKE-1", "LOC-A", day, "outlet")], [Decimal(4), Decimal(1)])
        self.assertEqual(sales[("FAKE-1", "LOC-E", day, "marketplace")], [Decimal(2), Decimal(1)])
        self.assertEqual(sales[("FAKE-2", "LOC-A", day, "shopify")], [Decimal(2), Decimal(0)])
        self.assertEqual(counts["sold_units_by_channel"],
                         {"outlet": 4, "marketplace": 2, "shopify": 2, "wholesale": 0, "other": 0})
        self.assertEqual(counts["returned_units_by_channel"]["outlet"], 1)
        self.assertEqual(received, {})
        self.assertEqual(reconcile[("OS", "LOC-A", "2026-09")], [Decimal(4), Decimal(1)])
        self.assertEqual(reconcile[("CN", "LOC-E", "2026-09")], [Decimal(-1), Decimal(1)])

    def test_do_counts_once(self):
        # A DO that is later invoiced carries the stock row; the IV posts none (VM r1 step 2), so
        # only the DO row is in the ledger read and the units count once.
        rows = [arow("FAKE-1", "LOC-W", date(2026, 9, 2), "DO", -3, has_debtor=1)]
        sales, _received, _reconcile, counts = sales_of(rows)
        self.assertEqual(list(sales.values()), [[Decimal(3), Decimal(0)]])
        self.assertEqual(counts["sold_units_by_channel"]["wholesale"], 3)

    def test_unknown_goes_to_other_and_is_counted(self):
        rows = [arow("FAKE-1", "LOC-E", date(2026, 9, 3), "OS", -2), arow("FAKE-1", "LOC-X", date(2026, 9, 3), "IV", -1)]
        sales, _received, _reconcile, counts = sales_of(rows)
        self.assertEqual(counts["other_groups"], 2)
        self.assertEqual(counts["sold_units_by_channel"]["other"], 3)
        self.assertEqual({k[3] for k in sales}, {"other"})

    def test_receipts_internal_types_non_stock_and_window(self):
        rows = [
            arow("FAKE-1", "LOC-A", date(2026, 8, 10), "GR", 10, rows=2),
            arow("FAKE-1", "LOC-A", date(2026, 8, 11), "ST", -4),  # not configured: never a sale
            arow("FAKE-FEE", "LOC-E", date(2026, 8, 12), "IV", -1),
            arow("FAKE-1", "LOC-A", date(2026, 11, 1), "OS", -1),  # after last_day
        ]
        sales, received, _reconcile, counts = an.build_sales(
            rows, cfg(), lambda code: code == "FAKE-FEE", date(2026, 7, 1), LAST_DAY)
        self.assertEqual(sales, {})
        self.assertEqual(received, {("FAKE-1", "LOC-A", "2026-08"): Decimal(10)})
        self.assertEqual((counts["unclassified_doc_type_groups"], counts["non_stock_rows_excluded"],
                          counts["out_of_window_groups"], counts["receipt_units"]), (1, 1, 1, 10))

    def test_rules_come_from_settings(self):
        c = cfg(channel_by_location={"LOC-Z": {"OS": "marketplace"}}, channel_by_debtor={})
        self.assertEqual(an.resolve_channel("OS", "LOC-Z", None, 0, c), "marketplace")
        self.assertEqual(an.resolve_channel("OS", "LOC-A", None, 0, c), "other")


class SettingsTests(unittest.TestCase):
    def test_defaults_are_off_and_valid(self):
        c = an.validate_analysis(None)
        self.assertFalse(c["enabled"])
        self.assertEqual(c["highlights"]["sold_out_days"], 28)
        self.assertEqual(c["placement"]["min_hold"], 2)

    def test_nested_blocks_merge_with_defaults(self):
        c = cfg(highlights={"top_n": 5})
        self.assertEqual((c["highlights"]["top_n"], c["highlights"]["slow_days"]), (5, 60))

    def test_bad_values_fail_without_echoing_codes(self):
        bad = [
            ({"channel_by_debtor": {FAKE_DEBTOR: "retail"}}, "channel_by_debtor"),
            ({"channel_by_location": {"LOC-A": {"GR": "outlet"}}}, "channel_by_location"),
            ({"doc_types": {"sales": ["OS"], "returns": ["OS"], "receipts": []}}, "listed twice"),
            ({"pools": {}}, "analysis.pools is required"),
            ({"highlights": {"pool": "nope"}}, "highlights.pool"),
            ({"placement": {"pairs": [{"id": "p", "label": "x", "zero_locations": ["LOC-A"], "holder_locations": ["LOC-A"]}]}},
             "both sides"),
            ({"stock_take_day": "2026-07-01"}, "stock_take_day"),
            ({"attributes": {"gender_map": {"M": "X"}}}, "gender_map"),
            ({"unknown": 1}, "unknown"),
            ({"highlights": {"unknown": 1}}, "unknown"),
        ]
        for overrides, fragment in bad:
            with self.assertRaises(an.AnalysisSettingsError) as caught:
                cfg(**overrides)
            self.assertIn(fragment, str(caught.exception))
            self.assertNotIn(FAKE_DEBTOR, str(caught.exception))
            self.assertNotIn("LOC-A", str(caught.exception))


# ---------------------------------------------------------------------------------------------
# AC5: table-driven size and gender normalisation
# ---------------------------------------------------------------------------------------------


class SizeNormalisationTests(unittest.TestCase):
    def setUp(self):
        self.attrs = cfg()["attributes"]

    def size(self, raw, category="FAKE-JACKET"):
        return an.normalise_size(raw, category, self.attrs)

    def test_letters_and_aliases(self):
        for raw, expected in (("M", "M"), (" xl ", "XL"), ("2XL", "XXL"), ("3xl", "XXXL"), ("XXS", "XXS")):
            out = self.size(raw)
            self.assertEqual((out["size"], out["size_class"]), (expected, "letter"), raw)
        orders = [self.size(s)["size_order"] for s in ("XS", "S", "M", "L", "XL", "XXL")]
        self.assertEqual(orders, sorted(orders))
        self.assertEqual(self.size(" xl ")["size_raw"], "xl")

    def test_one_size(self):
        for raw in ("O.S", "OS", "F", "FREE", "o/s", "One Size"):
            out = self.size(raw)
            self.assertEqual((out["size"], out["size_class"]), ("OS", "one_size"), raw)

    def test_default_and_blank_are_not_sized(self):
        for raw in ("DEFAULT", "default", "", None, "   "):
            out = self.size(raw)
            self.assertEqual((out["size"], out["size_class"], out["size_order"]), (None, None, None), raw)

    def test_waist_length(self):
        out = self.size("XL-S", "FAKE-PANTS")
        self.assertEqual((out["size"], out["length"], out["size_class"]), ("XL", "S", "waist"))
        self.assertEqual(out["size_order"], self.size("XL")["size_order"])
        numeric = self.size("32-30", "FAKE-PANTS")
        self.assertEqual((numeric["size"], numeric["length"]), ("32", "30"))

    def test_pair_outside_a_waist_category_is_a_range(self):
        out = self.size("S-M", "FAKE-GLOVES")
        self.assertEqual((out["size"], out["length"], out["size_class"]), ("S-M", None, "range"))

    def test_numeric_takes_its_class_from_the_category(self):
        self.assertEqual(self.size("26.5", "FAKE-FOOTWEAR")["size_class"], "footwear")
        self.assertEqual(self.size("26.50", "FAKE-FOOTWEAR")["size"], "26.5")
        self.assertEqual(self.size("140", "FAKE-KIDS")["size_class"], "kids")
        self.assertEqual(self.size("42", "FAKE-OTHER")["size_class"], "numeric")
        self.assertLess(self.size("26", "FAKE-FOOTWEAR")["size_order"], self.size("26.5", "FAKE-FOOTWEAR")["size_order"])

    def test_unrecognised_is_kept_and_classed_other(self):
        out = self.size("FAKE SIZE")
        self.assertEqual((out["size"], out["size_class"], out["size_order"]), ("FAKE SIZE", "other", an.ORDER_OTHER))

    def test_map_is_extendable_from_settings(self):
        attrs = cfg(attributes={"size_map": {"MEDIUM": "M"}})["attributes"]
        self.assertEqual(an.normalise_size("medium", "", attrs)["size"], "M")

    def test_gender(self):
        for raw, expected in (("M", "M"), ("MEN", "M"), ("F", "W"), ("women", "W"), ("BOTH", "U"), ("", ""), ("FAKE", "")):
            self.assertEqual(an.normalise_gender(raw, "FAKE-JACKET", self.attrs), expected, raw)
        self.assertEqual(an.normalise_gender("M", "FAKE-KIDS", self.attrs), "K", "kids categories are K")

    def test_item_attributes_and_coverage(self):
        items = {
            "FAKE-1": item("FAKE-1", size="L", colour="DEFAULT"),
            "FAKE-2": item("FAKE-2", size="DEFAULT"),
            "FAKE-3": item("FAKE-3", brand="FAKE-OTHER", size="FAKE SIZE", gender="FAKE"),
        }
        attrs = {code: an.item_attributes(row, self.attrs) for code, row in items.items()}
        self.assertEqual(attrs["FAKE-1"]["colour"], "", "DEFAULT colour is blank")
        self.assertEqual(attrs["FAKE-1"]["style_code"], "FAKE-STY")
        self.assertEqual(attrs["FAKE-1"]["style_name"], "Fake style")
        sales = {("FAKE-1", "LOC-A", date(2026, 9, 1), "outlet"): [Decimal(3), Decimal(0)],
                 ("FAKE-2", "LOC-A", date(2026, 9, 1), "outlet"): [Decimal(1), Decimal(0)]}
        coverage = an.size_coverage(attrs, items, sales)
        self.assertEqual(coverage["FAKE-BRAND"],
                         {"items": 2, "items_sized": 1, "items_size_other": 0, "sold_units": 4, "sold_units_sized": 3})
        counts = an.attribute_counts(attrs, {c: r["StockGender"] for c, r in items.items()})
        self.assertEqual(counts["unrecognised_size_values"], [["FAKE SIZE", 1]])
        self.assertEqual(counts["items_unknown_gender_value"], 1)

    def test_coverage_never_counts_class_other_as_sized(self):
        items = {
            "FAKE-1": item("FAKE-1", size="M"),
            "FAKE-2": item("FAKE-2", size="FAKE SIZE"),
            "FAKE-3": item("FAKE-3", size="ZZ9"),
        }
        attrs = {code: an.item_attributes(row, self.attrs) for code, row in items.items()}
        self.assertEqual([attrs[c]["size_class"] for c in sorted(attrs)], ["letter", "other", "other"])
        sales = {(c, "LOC-A", date(2026, 9, 1), "outlet"): [Decimal(2), Decimal(0)] for c in items}
        coverage = an.size_coverage(attrs, items, sales)["FAKE-BRAND"]
        self.assertEqual(coverage, {"items": 3, "items_sized": 1, "items_size_other": 2, "sold_units": 6, "sold_units_sized": 2})
        counts = an.attribute_counts(attrs, {c: r["StockGender"] for c, r in items.items()})
        self.assertEqual((counts["items_sized"], counts["unrecognised_size_items"]), (1, 2))
        self.assertFalse(an.is_sized(attrs["FAKE-2"]))

    # G2 L4 size-map gaps, on fake values of the same shapes.

    def test_kids_prefix_and_cm_heights(self):
        out = self.size("j8")
        self.assertEqual((out["size"], out["size_class"]), ("J8", "kids"))
        self.assertLess(self.size("J6")["size_order"], self.size("J10")["size_order"])
        self.assertEqual((self.size("140CM", "FAKE-KIDS")["size"], self.size("140CM", "FAKE-KIDS")["size_class"]), ("140CM", "kids"))
        self.assertEqual(self.size("140 cm", "FAKE-OTHER")["size_class"], "numeric")
        self.assertEqual(self.size("140", "FAKE-KIDS")["size_class"], "kids")

    def test_volumes(self):
        for raw, expected in (("20L", "20L"), ("0.5L", "0.5L"), ("21OZ", "21OZ"), ("500 ml", "500ML")):
            out = self.size(raw, "FAKE-BOTTLE")
            self.assertEqual((out["size"], out["size_class"]), (expected, "volume"), raw)
        self.assertLess(self.size("0.5L")["size_order"], self.size("20L")["size_order"])

    def test_packs_are_not_sized_and_keep_their_colour(self):
        for raw in ("PKG", "box", "PEG", "Pack"):
            self.assertIsNone(self.size(raw)["size"], raw)
        row = item("FAKE-1", size="PKG", colour="FAKE-RED")
        attrs = an.item_attributes(row, self.attrs)
        self.assertEqual((attrs["size"], attrs["colour"]), (None, "FAKE-RED"))

    def test_us_shoe_sizes_and_cm_split_in_footwear(self):
        out = self.size("US9.5", "FAKE-FOOTWEAR")
        self.assertEqual((out["size"], out["size_class"]), ("US9.5", "footwear_us"))
        self.assertEqual(self.size("US 8")["size"], "US8")
        self.assertEqual(self.size("7", "FAKE-FOOTWEAR")["size_class"], "footwear_us")
        self.assertEqual(self.size("23", "FAKE-FOOTWEAR")["size_class"], "footwear")
        off = cfg(attributes={"footwear_cm_min": 0, "size_class_by_category": {"FAKE-FOOTWEAR": "footwear"}})["attributes"]
        self.assertEqual(an.normalise_size("7", "FAKE-FOOTWEAR", off)["size_class"], "footwear")

    def test_combined_letter_sizes(self):
        for raw in ("S/M", "m/l"):
            self.assertEqual(self.size(raw)["size_class"], "letter", raw)
        orders = [self.size(s)["size_order"] for s in ("S", "S/M", "M", "M/L", "L")]
        self.assertEqual(orders, sorted(orders))
        self.assertEqual(len(set(orders)), 5)

    def test_length_code_after_a_dash(self):
        out = self.size("32-R", "FAKE-PANTS")
        self.assertEqual((out["size"], out["length"], out["size_class"]), ("32", "R", "waist"))
        out = self.size("M-R", "FAKE-JACKET")
        self.assertEqual((out["size"], out["length"], out["size_class"]), ("M", "R", "letter"))
        self.assertEqual(self.size("M-ZZ", "FAKE-JACKET")["size_class"], "other")

    def test_size_map_target_is_parsed_as_a_pair(self):
        attrs = cfg(attributes={"size_map": {"XL/S": "XL-S"},
                                "size_class_by_category": {"FAKE-PANTS": "waist"}})["attributes"]
        out = an.normalise_size("XL/S", "FAKE-PANTS", attrs)
        self.assertEqual((out["size"], out["length"], out["size_class"], out["size_raw"]), ("XL", "S", "waist", "XL/S"))

    def test_new_size_settings_are_checked(self):
        for bad in ({"size_prefix_class": {"J1": "kids"}}, {"size_prefix_class": {"J": "other"}},
                    {"size_unit_class": {"L": "fake"}}, {"footwear_cm_min": 101}, {"length_codes": "R"},
                    {"size_blank_values": [""]}):
            with self.assertRaises(an.AnalysisSettingsError, msg=str(bad)):
                cfg(attributes=bad)


# ---------------------------------------------------------------------------------------------
# Stock state and placement (AC4 is the VM proof; these pin the rules on fake rows)
# ---------------------------------------------------------------------------------------------


class StockStateTests(unittest.TestCase):
    def test_intervals_first_stock_negative_and_open(self):
        moves = mv([
            ("FAKE-1", "LOC-A", date(2026, 7, 20), -1),  # negative before first stock: ignored
            ("FAKE-1", "LOC-A", date(2026, 7, 31), 3),   # close 2 -> first stock
            ("FAKE-1", "LOC-A", date(2026, 8, 5), -2),   # close 0 -> zero from 5 Aug
            ("FAKE-1", "LOC-A", date(2026, 8, 9), 1),    # close 1 -> back on 9 Aug
            ("FAKE-1", "LOC-A", date(2026, 10, 20), -2),  # close -1 -> zero, still open
            ("FAKE-1", "LOC-A", date(2026, 11, 5), 9),   # future-dated: never read
        ])
        state = an.walk_groups(moves, LAST_DAY, {"outlets": ["LOC-A"]}, snapshot_day=GOLIVE)
        st = state[("FAKE-1", "outlets")]
        self.assertEqual(st["first_stock_day"], date(2026, 7, 31))
        self.assertEqual(st["intervals"], [[date(2026, 8, 5), date(2026, 8, 8)], [date(2026, 10, 20), LAST_DAY]])
        self.assertEqual((st["qty_now"], st["at_snapshot"]), (Decimal(-1), Decimal(2)))

    def test_pool_sums_locations_and_ignores_others(self):
        moves = mv([
            ("FAKE-1", "LOC-A", date(2026, 8, 1), 1),
            ("FAKE-1", "LOC-E", date(2026, 8, 1), 1),
            ("FAKE-1", "LOC-A", date(2026, 8, 3), -1),  # pool still 1
            ("FAKE-1", "LOC-GIT", date(2026, 8, 3), 50),  # in no pool
            ("FAKE-1", "LOC-E", date(2026, 8, 6), -1),  # pool 0
        ])
        state = an.walk_groups(moves, LAST_DAY, {"retail": ["LOC-A", "LOC-E"]})
        self.assertEqual(state[("FAKE-1", "retail")]["intervals"], [[date(2026, 8, 6), LAST_DAY]])
        self.assertNotIn(("FAKE-1", "LOC-GIT"), state)

    def test_net_zero_day_does_not_open_an_interval(self):
        moves = mv([("FAKE-1", "LOC-A", date(2026, 8, 1), 2), ("FAKE-1", "LOC-A", date(2026, 8, 2), 0)])
        state = an.walk_groups(moves, LAST_DAY, {"outlets": ["LOC-A"]})
        self.assertEqual(state[("FAKE-1", "outlets")]["intervals"], [])

    def test_payload_offsets_and_received(self):
        moves = mv([("FAKE-1", "LOC-A", date(2026, 7, 31), 2), ("FAKE-1", "LOC-A", date(2026, 8, 2), -2)])
        state = an.walk_groups(moves, LAST_DAY, {"outlets": ["LOC-A"]}, snapshot_day=GOLIVE)
        received = an.received_by_pool({("FAKE-1", "LOC-A", "2026-08"): Decimal(4), ("FAKE-2", "LOC-W", "2026-08"): Decimal(1)},
                                       {"outlets": ["LOC-A"]})
        header = {"built_from_close_day": LAST_DAY.isoformat()}
        payload = an.stock_state_payload(state, received, {"outlets": ["LOC-A"]}, header, date(2026, 7, 31), LAST_DAY)
        self.assertEqual(payload["items"], ["FAKE-1"])
        self.assertEqual(payload["rows"], [[0, 0, 0, [[2, 92]], 0, 2, {"2026-08": 4}, 0]])
        self.assertEqual((payload["fields"][-1], payload["groups"]), ("group", [""]), "no item master: group blank")
        self.assertEqual(payload["counts"], {"rows": 1, "items": 1, "zero_now": 1})


class PlacementTests(unittest.TestCase):
    def test_open_now_counts_and_demand(self):
        moves = mv([
            ("FAKE-1", "LOC-A", date(2026, 7, 31), 5),
            ("FAKE-1", "LOC-E", date(2026, 8, 1), 1),
            ("FAKE-1", "LOC-E", date(2026, 8, 5), -1),  # LOC-E zero from 5 Aug while LOC-A holds 5
            # Never at LOC-W: the wholesale pair has no holder stock.
        ])
        sales = {("FAKE-1", "LOC-E", date(2026, 8, 5), "marketplace"): [Decimal(1), Decimal(0)],
                 ("FAKE-1", "LOC-E", date(2026, 7, 1), "marketplace"): [Decimal(9), Decimal(0)]}
        rows, first_day = an.build_placement(moves, cfg(), sales, LAST_DAY, date(2026, 7, 31))
        self.assertEqual(first_day, LAST_DAY - timedelta(days=89))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["item"], row["pair"], row["zero_location"]), ("FAKE-1", "online_out_shop_has", "LOC-E"))
        self.assertEqual((row["zero_days_90"], row["zero_days_30"], row["open_now"]), (88, 30, True))
        self.assertEqual((row["holder_qty_now"], row["zero_qty_now"], row["sold_at_zero_loc_90"]), (5, 0, 1))

    def test_holder_below_min_hold_and_never_stocked_zero_location(self):
        moves = mv([
            ("FAKE-1", "LOC-A", date(2026, 8, 1), 1),  # holder 1 < min_hold 2
            ("FAKE-1", "LOC-E", date(2026, 8, 1), 1),
            ("FAKE-1", "LOC-E", date(2026, 8, 2), -1),
            ("FAKE-2", "LOC-A", date(2026, 8, 1), 9),  # LOC-E never held FAKE-2: not a placement issue
        ])
        rows, _ = an.build_placement(moves, cfg(), {}, LAST_DAY, date(2026, 8, 1))
        self.assertEqual(rows, [])

    def test_closed_issue_is_listed_but_not_open(self):
        moves = mv([
            ("FAKE-1", "LOC-W", date(2026, 8, 1), 4),
            ("FAKE-1", "LOC-A", date(2026, 8, 1), 1),
            ("FAKE-1", "LOC-A", date(2026, 10, 1), -1),
            ("FAKE-1", "LOC-A", date(2026, 10, 4), 1),
        ])
        rows, _ = an.build_placement(moves, cfg(), {}, LAST_DAY, date(2026, 8, 1))
        self.assertEqual([(r["pair"], r["zero_location"], r["zero_days_90"], r["zero_days_30"], r["open_now"]) for r in rows],
                         [("held_at_wholesale", "LOC-A", 3, 2, False)], "2 and 3 Oct fall in the last 30 days")


# ---------------------------------------------------------------------------------------------
# AC9: highlights rules, each line with its rule id and inputs
# ---------------------------------------------------------------------------------------------


class HighlightsTests(unittest.TestCase):
    def build(self, entries, rows, items, config=None, placement_rows=()):
        config = config or cfg()
        moves = mv(entries)
        sales, received, _rec, _counts = sales_of(rows, config)
        state = an.walk_groups(moves, LAST_DAY, config["pools"], snapshot_day=GOLIVE)
        rec_pool = an.received_by_pool(received, config["pools"])
        attrs = {code: an.item_attributes(row, config["attributes"]) for code, row in items.items()}
        return an.build_highlights(config, attrs, items, state, rec_pool, sales, list(placement_rows), LAST_DAY)

    def by_rule(self, lines):
        out = {}
        for line in lines:
            out.setdefault(line["rule"], []).append(line)
        return out

    def test_sold_out_early_by_days_and_by_sell_through(self):
        items = {c: item(c) for c in ("FAKE-1", "FAKE-2", "FAKE-3")}
        entries = [
            ("FAKE-1", "LOC-A", date(2026, 8, 1), 10), ("FAKE-1", "LOC-A", date(2026, 8, 10), -10),
            ("FAKE-2", "LOC-A", GOLIVE, 10), ("FAKE-2", "LOC-A", date(2026, 9, 30), -2),
            ("FAKE-3", "LOC-A", GOLIVE, 5), ("FAKE-3", "LOC-A", date(2026, 9, 30), -4),
        ]
        rows = [
            arow("FAKE-1", "LOC-A", date(2026, 8, 1), "GR", 10),
            arow("FAKE-1", "LOC-A", date(2026, 8, 10), "OS", -10),
            arow("FAKE-2", "LOC-A", date(2026, 9, 30), "OS", -2),
            arow("FAKE-3", "LOC-A", date(2026, 9, 30), "OS", -4),
        ]
        lines, counts = self.build(entries, rows, items)
        early = {l["item"]: l for l in self.by_rule(lines)["sold_out_early"]}
        self.assertEqual(sorted(early), ["FAKE-1", "FAKE-3"])
        self.assertEqual(early["FAKE-1"]["inputs"]["days_to_zero"], 9)
        self.assertEqual(early["FAKE-1"]["inputs"]["stocked"], 10)
        self.assertEqual(early["FAKE-3"]["inputs"]["sell_through_pct"], 80.0)
        self.assertIsNone(early["FAKE-3"]["inputs"]["days_to_zero"])
        self.assertEqual(early["FAKE-1"]["brand"], "FAKE-BRAND")
        self.assertEqual(counts["sold_out_early"], {"lines_before_cap": 2, "brands_truncated": 0,
                                                    "lines_by_section": {"main": 2, "other": 0}})

    def test_slow_seller(self):
        items = {c: item(c) for c in ("FAKE-1", "FAKE-2", "FAKE-3")}
        entries = [
            ("FAKE-1", "LOC-A", GOLIVE, 6),                                        # no sale ever
            ("FAKE-2", "LOC-A", GOLIVE, 6), ("FAKE-2", "LOC-A", date(2026, 10, 20), -1),  # recent sale
            ("FAKE-3", "LOC-A", date(2026, 10, 1), 6),                             # stocked too recently
        ]
        rows = [arow("FAKE-2", "LOC-A", date(2026, 10, 20), "OS", -1)]
        lines, _ = self.build(entries, rows, items)
        slow = self.by_rule(lines)["slow_seller"]
        self.assertEqual([(l["item"], l["inputs"]["qty_now"], l["inputs"]["last_sale_day"]) for l in slow], [("FAKE-1", 6, None)])

    def test_size_drift(self):
        items = {"FAKE-S": item("FAKE-S", size="S"), "FAKE-M": item("FAKE-M", size="M"), "FAKE-L": item("FAKE-L", size="L"),
                 "FAKE-N": item("FAKE-N", size="DEFAULT")}
        entries = [(c, "LOC-A", GOLIVE, 10) for c in items]
        sold = {"FAKE-S": 2, "FAKE-M": 3, "FAKE-L": 5, "FAKE-N": 50}
        rows = [arow(c, "LOC-A", date(2026, 10, 15), "OS", -q) for c, q in sold.items()]
        # A sale before the stock-take day is outside the drift window.
        rows.append(arow("FAKE-S", "LOC-A", date(2026, 9, 1), "OS", -40))
        lines, _ = self.build(entries, rows, items)
        drift = self.by_rule(lines)["size_drift"]
        got = {l["inputs"]["size"]: l["inputs"] for l in drift}
        self.assertEqual(sorted(got), ["L", "S"], "M differs by 3.3 pts, under drift_pts 5; unsized items are left out")
        self.assertEqual((got["L"]["sold_share_pct"], got["L"]["stocked_share_pct"], got["L"]["diff_pts"]), (50.0, 33.3, 16.7))
        self.assertEqual((got["S"]["n_sold"], got["S"]["window_from"]), (10, "2026-10-10"))
        self.assertTrue(all(l["item"] is None for l in drift))

    def test_size_drift_needs_minimum_units(self):
        items = {"FAKE-S": item("FAKE-S", size="S"), "FAKE-L": item("FAKE-L", size="L")}
        entries = [(c, "LOC-A", GOLIVE, 10) for c in items]
        rows = [arow("FAKE-L", "LOC-A", date(2026, 10, 15), "OS", -9)]
        lines, _ = self.build(entries, rows, items)
        self.assertNotIn("size_drift", self.by_rule(lines))

    def test_open_placement_and_cap(self):
        items = {"FAKE-%d" % n: item("FAKE-%d" % n) for n in range(4)}
        placement = [
            {"item": "FAKE-%d" % n, "pair": "online_out_shop_has", "zero_location": "LOC-E", "zero_qty_now": Decimal(0),
             "holder_qty_now": Decimal(5), "zero_days_30": n, "zero_days_90": n, "open_now": n != 0,
             "sold_at_zero_loc_90": Decimal(1)}
            for n in range(4)
        ]
        config = cfg(highlights={"top_n": 2})
        lines, counts = self.build([], [], items, config, placement)
        rows = self.by_rule(lines)["open_placement"]
        self.assertEqual([l["item"] for l in rows], ["FAKE-3", "FAKE-2"], "open only, most zero days first, capped")
        self.assertEqual(rows[0]["inputs"]["pair"], "online_out_shop_has")
        self.assertEqual(counts["open_placement"], {"lines_before_cap": 3, "brands_truncated": 1, "open_below_min_sold": 0,
                                                    "lines_by_section": {"main": 2, "other": 0}})

    def placement_row(self, code, zero_days, sold):
        return {"item": code, "pair": "online_out_shop_has", "zero_location": "LOC-E", "zero_qty_now": Decimal(0),
                "holder_qty_now": Decimal(5), "zero_days_30": zero_days, "zero_days_90": zero_days, "open_now": True,
                "sold_at_zero_loc_90": Decimal(sold)}

    def test_no_demand_row_cannot_crowd_out_a_demand_row_under_the_cap(self):
        """G2 L5: the no-demand row has far more zero days, yet the demand row wins the one slot."""
        items = {"FAKE-NODEMAND": item("FAKE-NODEMAND"), "FAKE-DEMAND": item("FAKE-DEMAND")}
        placement = [self.placement_row("FAKE-NODEMAND", 30, 0), self.placement_row("FAKE-DEMAND", 2, 1)]
        for min_sold in (0, 1):
            config = cfg(highlights={"top_n": 1, "placement_min_sold": min_sold})
            lines, counts = self.build([], [], items, config, placement)
            rows = self.by_rule(lines)["open_placement"]
            self.assertEqual([l["item"] for l in rows], ["FAKE-DEMAND"], "min_sold %d" % min_sold)
            self.assertEqual(rows[0]["inputs"]["sold_at_zero_loc_90"], 1)
            self.assertEqual(counts["open_placement"]["open_below_min_sold"], min_sold)

    def test_default_filters_no_demand_rows_and_zero_lists_them_last(self):
        self.assertEqual(an.DEFAULT_ANALYSIS["highlights"]["placement_min_sold"], 1)
        items = {c: item(c) for c in ("FAKE-1", "FAKE-2", "FAKE-3")}
        placement = [self.placement_row("FAKE-1", 30, 0), self.placement_row("FAKE-2", 5, 3),
                     self.placement_row("FAKE-3", 9, 1)]
        lines, counts = self.build([], [], items, cfg(), placement)
        self.assertEqual([l["item"] for l in self.by_rule(lines)["open_placement"]], ["FAKE-3", "FAKE-2"],
                         "demand rows only, most zero days first")
        self.assertEqual(counts["open_placement"]["open_below_min_sold"], 1)
        lines, _ = self.build([], [], items, cfg(highlights={"placement_min_sold": 0}), placement)
        self.assertEqual([l["item"] for l in self.by_rule(lines)["open_placement"]], ["FAKE-3", "FAKE-2", "FAKE-1"])

    def test_zero_min_sold_lists_every_open_row_including_net_returns(self):
        """G2 P-L2: placement_min_sold 0 lists every open row, even one whose net sold is negative."""
        items = {c: item(c) for c in ("FAKE-RET", "FAKE-NONE", "FAKE-SOLD")}
        placement = [self.placement_row("FAKE-RET", 40, -2), self.placement_row("FAKE-NONE", 30, 0),
                     self.placement_row("FAKE-SOLD", 1, 2)]
        lines, counts = self.build([], [], items, cfg(highlights={"placement_min_sold": 0}), placement)
        got = [l["item"] for l in self.by_rule(lines)["open_placement"]]
        self.assertEqual(got, ["FAKE-SOLD", "FAKE-RET", "FAKE-NONE"], "every open row; demand first, then most zero days")
        self.assertEqual(counts["open_placement"]["open_below_min_sold"], 0)
        lines, counts = self.build([], [], items, cfg(highlights={"placement_min_sold": 1}), placement)
        self.assertEqual([l["item"] for l in self.by_rule(lines)["open_placement"]], ["FAKE-SOLD"])
        self.assertEqual(counts["open_placement"]["open_below_min_sold"], 2)

    def test_size_drift_net_returns_count_as_zero_for_shares_only(self):
        """G2 P-L6: a size whose returns exceed its sales keeps its real net but never a negative share."""
        items = {"FAKE-S": item("FAKE-S", size="S"), "FAKE-M": item("FAKE-M", size="M"),
                 "FAKE-L": item("FAKE-L", size="L"), "FAKE-XL": item("FAKE-XL", size="XL")}
        entries = [(c, "LOC-A", GOLIVE, 10) for c in items]
        rows = [arow("FAKE-S", "LOC-A", date(2026, 10, 15), "OS", -4),
                arow("FAKE-M", "LOC-A", date(2026, 10, 15), "OS", -6),
                arow("FAKE-L", "LOC-A", date(2026, 10, 15), "OS", -10),
                arow("FAKE-XL", "LOC-A", date(2026, 10, 15), "OS", 3)]   # a return only: net -3
        lines, _ = self.build(entries, rows, items)
        drift = {l["inputs"]["size"]: l["inputs"] for l in self.by_rule(lines)["size_drift"]}
        xl = drift["XL"]
        self.assertEqual((xl["sold"], xl["sold_for_share"], xl["sold_share_pct"]), (-3, 0, 0.0))
        self.assertEqual(xl["flags"], ["net returns in window"])
        self.assertEqual((xl["n_sold"], xl["n_share_units"]), (17, 20))
        self.assertEqual(drift["L"]["sold_share_pct"], 50.0, "shares of the 20 non-negative units")
        self.assertEqual(drift["L"]["flags"], [])
        for inputs in drift.values():
            self.assertGreaterEqual(inputs["sold_share_pct"], 0)
        self.assertLessEqual(sum(i["sold_share_pct"] for i in drift.values()), 100.0)

    def test_groups_get_their_own_sections_and_caps(self):
        """Main (XB) and consignment (CSGN) lines never share a cap; size drift never mixes them."""
        items = {"FAKE-XB-%d" % n: item("FAKE-XB-%d" % n) for n in range(3)}
        items.update({"FAKE-CS-%d" % n: item("FAKE-CS-%d" % n, group="CSGN") for n in range(3)})
        items["FAKE-NOGRP"] = item("FAKE-NOGRP", group="")
        placement = [self.placement_row(c, 30 if "CS" in c else n, 1) for n, c in enumerate(sorted(items))]
        lines, counts = self.build([], [], items, cfg(highlights={"top_n": 2}), placement)
        rows = self.by_rule(lines)["open_placement"]
        main = [l["item"] for l in rows if l["section"] == "main"]
        other = [(l["group"], l["item"]) for l in rows if l["section"] == "other"]
        self.assertEqual(len(main), 2, "CSGN rows with more zero days never take a main slot")
        self.assertTrue(all(c.startswith("FAKE-XB") for c in main))
        self.assertEqual([g for g, _ in other], ["", "CSGN", "CSGN"], "each other group capped on its own")
        self.assertEqual(rows[0]["section"], "main", "main section first")
        self.assertEqual(counts["open_placement"]["lines_by_section"], {"main": 2, "other": 3})
        lines, _ = self.build([], [], items, cfg(highlights={"top_n": 2, "main_groups": ["XB", "CSGN"]}), placement)
        self.assertEqual(sum(1 for l in self.by_rule(lines)["open_placement"] if l["group"] == "CSGN"), 2)

    def test_size_drift_is_computed_per_group_section(self):
        items = {"FAKE-S": item("FAKE-S", size="S"), "FAKE-L": item("FAKE-L", size="L"),
                 "FAKE-CS-S": item("FAKE-CS-S", size="S", group="CSGN"), "FAKE-CS-L": item("FAKE-CS-L", size="L", group="CSGN")}
        entries = [(c, "LOC-A", GOLIVE, 10) for c in items]
        rows = [arow("FAKE-S", "LOC-A", date(2026, 10, 15), "OS", -5), arow("FAKE-L", "LOC-A", date(2026, 10, 15), "OS", -5),
                arow("FAKE-CS-S", "LOC-A", date(2026, 10, 15), "OS", -40)]
        lines, _ = self.build(entries, rows, items)
        drift = self.by_rule(lines).get("size_drift", [])
        self.assertTrue(drift)
        self.assertEqual({l["group"] for l in drift}, {"CSGN"}, "XB alone is 50/50 against 50/50 stocked: no drift")

    def test_main_groups_and_exclusions_are_checked(self):
        self.assertEqual(an.DEFAULT_ANALYSIS["highlights"]["main_groups"], ["XB"])
        self.assertEqual(an.DEFAULT_ANALYSIS["exclude_item_codes"], ["Default Item"])
        self.assertEqual(cfg(highlights={"main_groups": []})["highlights"]["main_groups"], [])
        for bad in ("XB", [""], ["XB", "XB"], [1]):
            with self.assertRaises(an.AnalysisSettingsError):
                cfg(highlights={"main_groups": bad})
        for bad in ("Default Item", [""], ["A", "a"], [None]):
            with self.assertRaises(an.AnalysisSettingsError):
                cfg(exclude_item_codes=bad)

    def test_placement_min_sold_is_checked(self):
        for bad in (-1, 1.5, True, 1000001):
            with self.assertRaises(an.AnalysisSettingsError):
                cfg(highlights={"placement_min_sold": bad})

    def test_every_line_carries_rule_and_inputs(self):
        items = {"FAKE-1": item("FAKE-1")}
        lines, _ = self.build([("FAKE-1", "LOC-A", GOLIVE, 6)], [], items)
        self.assertTrue(lines)
        for line in lines:
            self.assertEqual(set(line), {"rule", "section", "group", "brand", "item", "inputs"})
            self.assertEqual((line["section"], line["group"]), ("main", "XB"))
            self.assertIn(line["rule"], an.HIGHLIGHT_RULES)
            self.assertIsInstance(line["inputs"], dict)


# ---------------------------------------------------------------------------------------------
# The whole build: shapes, privacy, coverage
# ---------------------------------------------------------------------------------------------


class BuildAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.items = {
            "FAKE-1": item("FAKE-1", size="M"),
            "FAKE-2": item("FAKE-2", size="L", brand="FAKE-OTHER"),
            "FAKE-FEE": item("FAKE-FEE", stock="F", size="DEFAULT"),
        }
        self.moves = mv([
            ("FAKE-1", "LOC-A", GOLIVE, 4), ("FAKE-1", "LOC-A", date(2026, 9, 1), -4),
            ("FAKE-2", "LOC-E", GOLIVE, 3), ("FAKE-2", "LOC-E", date(2026, 9, 2), -1),
        ])
        self.rows = [
            arow("FAKE-1", "LOC-A", date(2026, 9, 1), "OS", -4, rows=4),
            arow("FAKE-2", "LOC-E", date(2026, 9, 2), "IV", -1, debtor_channel="shopify", has_debtor=1),
            arow("FAKE-FEE", "LOC-E", date(2026, 9, 2), "IV", -1, has_debtor=1),
        ]
        self.header = {"job": "fake_job", "run_id": "0" * 32, "as_of_local": "2026-11-01T00:00:06+08:00",
                       "timezone": "Asia/Singapore", "built_from_close_day": LAST_DAY.isoformat()}

    def build(self, config=None):
        return an.build_analysis(config or cfg(), self.rows, self.moves, self.items, lambda c: c == "FAKE-FEE",
                                 GOLIVE, LAST_DAY, self.header)

    def test_files_and_manifest_parts(self):
        payloads, parts = self.build()
        self.assertEqual(sorted(payloads), sorted(name for name, _ in an.DATA_FILES))
        for name, schema in an.DATA_FILES:
            self.assertEqual((payloads[name]["schema"], payloads[name]["schema_version"]), (schema, 1))
            self.assertEqual(payloads[name]["built_from_close_day"], "2026-10-31")
            self.assertIn("counts", payloads[name])
        sales = payloads[an.SALES_NAME]
        self.assertEqual(sales["day0"], "2026-07-31")
        self.assertEqual(sales["items"], ["FAKE-1", "FAKE-2"])
        self.assertEqual(sales["columns"]["day"], [32, 33])
        self.assertEqual([sales["channels"][c] for c in sales["columns"]["channel"]], ["outlet", "shopify"])
        self.assertEqual(sales["columns"]["sold"], [4, 1])
        self.assertEqual(sales["counts"]["non_stock_rows_excluded"], 1)
        self.assertEqual(parts["sold_units_by_channel"]["shopify"], 1)
        self.assertEqual(parts["other"], {"groups": 0, "sold_units": 0})
        self.assertEqual(set(parts["size_coverage"]), {"FAKE-BRAND", "FAKE-OTHER"}, "non-stock items are left out")
        self.assertEqual(parts["windows_hint"]["stock_take_day"], "2026-10-10")
        self.assertEqual(len(parts["settings_digest"]), 64)
        manifest = an.manifest_payload(dict(self.header, built_at="x"), [{"name": "f"}], parts)
        self.assertEqual((manifest["schema"], manifest["schema_version"]), (an.MANIFEST_SCHEMA, 1))

    def test_excluded_items_leave_every_file_and_are_counted(self):
        self.items["Default Item"] = item("Default Item", size="DEFAULT", brand="", group="")
        self.items["Default Item"]["ItemDescription"] = ""
        self.moves.setdefault(date(2026, 9, 3), {})[("Default Item", "PCS", "LOC-A")] = Decimal(-7)
        self.rows.append(arow("Default Item", "LOC-A", date(2026, 9, 3), "OS", -7, rows=3))
        self.rows.append(arow("DEFAULT ITEM", "LOC-A", date(2026, 9, 4), "OS", -1))   # case does not matter
        payloads, parts = self.build()
        text = json.dumps(payloads, default=str).upper()
        self.assertNotIn("DEFAULT ITEM", text)
        self.assertEqual(payloads[an.SALES_NAME]["counts"]["excluded_item_rows"], 4)
        self.assertEqual(parts["excluded_items"], {"codes_configured": 1, "items_in_master": 1,
                                                   "analysis_rows_excluded": 4, "ledger_movements_excluded": 1})
        self.assertNotIn("Default Item", json.dumps(parts["excluded_items"]), "counts only, never codes")
        self.assertNotIn("", parts["size_coverage"], "the placeholder's blank brand never appears")
        # With the list emptied, the item is analysed like any other.
        payloads, parts = self.build(cfg(exclude_item_codes=[]))
        self.assertIn("Default Item", payloads[an.SALES_NAME]["items"])
        self.assertEqual(parts["excluded_items"]["analysis_rows_excluded"], 0)

    def test_every_row_carries_its_group_and_the_manifest_totals_groups(self):
        self.items["FAKE-CS"] = item("FAKE-CS", size="S", group="CSGN")
        self.moves.setdefault(date(2026, 9, 5), {})[("FAKE-CS", "PCS", "LOC-A")] = Decimal(-2)   # no stock take: negative
        self.rows.append(arow("FAKE-CS", "LOC-A", date(2026, 9, 5), "OS", -3))
        self.rows.append(arow("FAKE-CS", "LOC-A", date(2026, 9, 6), "OS", 1))
        payloads, parts = self.build()
        sales = payloads[an.SALES_NAME]
        self.assertEqual(sales["fields"][-1], "group")
        self.assertEqual(len(sales["columns"]["group"]), len(sales["columns"]["item"]))
        got = {sales["items"][i]: sales["groups"][g] for i, g in zip(sales["columns"]["item"], sales["columns"]["group"])}
        self.assertEqual(got, {"FAKE-1": "XB", "FAKE-2": "XB", "FAKE-CS": "CSGN"})
        state = payloads[an.STATE_NAME]
        gpos = state["fields"].index("group")
        self.assertEqual({state["items"][r[0]]: state["groups"][r[gpos]] for r in state["rows"]},
                         {"FAKE-1": "XB", "FAKE-2": "XB"})
        self.assertEqual(payloads[an.PLACEMENT_NAME]["fields"][-1], "group")
        self.assertEqual(parts["main_groups"], ["XB"])
        groups = parts["groups"]
        self.assertEqual(sorted(groups), ["CSGN", "XB"])
        self.assertEqual((groups["CSGN"]["main"], groups["CSGN"]["sold_units"], groups["CSGN"]["returned_units"]), (False, 2, 1))
        self.assertEqual((groups["XB"]["main"], groups["XB"]["items"], groups["XB"]["sold_units"]), (True, 2, 5))
        self.assertEqual(groups["XB"]["qty_now_by_pool"]["retail"], 2)
        highlights = payloads[an.HIGHLIGHTS_NAME]
        self.assertEqual(highlights["main_groups"], ["XB"])
        self.assertEqual(set(highlights["sections"]), {"main", "other"})

    def test_no_debtor_code_cost_or_document_data_in_any_output(self):
        payloads, parts = self.build(cfg(channel_by_debtor={FAKE_DEBTOR: "shopify", FAKE_DEBTOR_MKT: "marketplace"}))
        text = json.dumps([payloads, parts], default=str)
        for word in (FAKE_DEBTOR, FAKE_DEBTOR_MKT, "DEBTOR"):
            self.assertNotIn(word, text)
        lowered = text.lower()
        for word in ("cost", "price", "amount", "docno", "doc_no", "creditor", "customer", "member", "phone", "email"):
            self.assertNotIn(word, lowered, word)

    def test_digest_changes_with_settings_but_holds_no_values(self):
        _p1, a = self.build(cfg(channel_by_debtor={FAKE_DEBTOR: "shopify"}))
        _p2, b = self.build(cfg(channel_by_debtor={FAKE_DEBTOR_MKT: "shopify"}))
        self.assertNotEqual(a["settings_digest"], b["settings_digest"])

    def test_window_cap(self):
        config = cfg(sales_window_days=30)
        self.assertEqual(an.window_from(GOLIVE, LAST_DAY, config), date(2026, 10, 2))
        self.assertEqual(an.window_from(None, LAST_DAY, config), LAST_DAY)


# ---------------------------------------------------------------------------------------------
# #292 S4: purchasing and vendors (fake vendors "Vendor A/B", fake items; no real data)
# ---------------------------------------------------------------------------------------------

FAKE_CREDITOR = "FAKE-CRED-001"


def po_row(item, vendor, day, ordered, transferred, lines=1, open_qty=None, open_lines=None, over_lines=None):
    ordered, transferred = Decimal(str(ordered)), Decimal(str(transferred))
    gap = ordered - transferred
    return {
        "ItemCode": item, "VendorName": vendor, "PoDay": day, "Ordered": ordered, "Transferred": transferred,
        "OpenQty": max(gap, Decimal(0)) if open_qty is None else Decimal(str(open_qty)),
        "OpenLines": (lines if gap > 0 else 0) if open_lines is None else open_lines,
        "OverLines": (lines if gap < 0 else 0) if over_lines is None else over_lines,
        "PoLines": lines,
    }


def gr_row(item, vendor, day, received, linked=True, lead=None, lines=1, from_order=None):
    """from_order: carried over from an order by key; as linked (by number) unless given."""
    return {"ItemCode": item, "VendorName": vendor, "GrDay": day, "Linked": 1 if linked else 0,
            "FromOrder": 1 if (linked if from_order is None else from_order) else 0,
            "LeadDays": lead if linked else None, "Received": Decimal(str(received)), "GrLines": lines}


def buying_item(code, item_type="FAKE-TYPE", brand="", size="M"):
    """An item master row whose Item Brand and Item Type differ, as in AutoCount."""
    return dict(item(code, brand=brand, size=size), ItemType=item_type)


class BrandInBuyingFilesTests(unittest.TestCase):
    """#292 row 60: a brand is the Item Brand; a blank one says so, never the item type."""

    def test_same_words_as_the_sales_files(self):
        text = (ROOT / "scripts" / "sales_margin_model.py").read_text(encoding="utf-8")
        self.assertIn('\nBRAND_MISSING = "%s"\n' % an.BRAND_MISSING, text)

    def test_highlights_size_gaps_and_size_coverage(self):
        items = {"FAKE-S": buying_item("FAKE-S", size="S"), "FAKE-M": buying_item("FAKE-M", size="M"),
                 "FAKE-L": buying_item("FAKE-L", size="L"),
                 "FAKE-B": buying_item("FAKE-B", brand="FAKE-BRAND", size="M")}
        moves = mv([("FAKE-S", "LOC-A", GOLIVE, 12), ("FAKE-M", "LOC-A", GOLIVE, 12), ("FAKE-L", "LOC-A", GOLIVE, 12),
                    ("FAKE-M", "LOC-A", date(2026, 10, 20), -12), ("FAKE-B", "LOC-A", GOLIVE, 6)])
        rows = [arow("FAKE-M", "LOC-A", date(2026, 10, 20), "OS", -12)]
        header = {"job": "fake_job", "run_id": "0" * 32, "built_from_close_day": LAST_DAY.isoformat()}
        payloads, parts = an.build_analysis(cfg(), rows, moves, items, never_non_stock, GOLIVE, LAST_DAY, header)
        self.assertEqual(set(parts["size_coverage"]), {"Brand missing in AutoCount", "FAKE-BRAND"})
        lines = {(l["rule"], l["brand"]) for l in payloads[an.HIGHLIGHTS_NAME]["lines"]}
        self.assertEqual(lines, {("sold_out_early", "Brand missing in AutoCount"),
                                 ("slow_seller", "Brand missing in AutoCount"), ("slow_seller", "FAKE-BRAND"),
                                 ("size_drift", "Brand missing in AutoCount")})
        self.assertNotIn("FAKE-TYPE", json.dumps([payloads, parts], default=str))


class BelowZeroByPlaceTests(unittest.TestCase):
    """#292 row 138: a pool adds its places up, so units below zero at one place can hide behind another."""

    def build(self, entries, **settings):
        items = {c: item(c) for c in ("FAKE-1", "FAKE-2", "FAKE-3", "Default Item")}
        header = {"job": "fake_job", "run_id": "0" * 32, "built_from_close_day": LAST_DAY.isoformat()}
        payloads, _parts = an.build_analysis(cfg(**settings), [], mv(entries), items, never_non_stock, GOLIVE, LAST_DAY,
                                             header)
        return payloads[an.STATE_NAME]

    def test_each_place_counts_by_itself(self):
        state = self.build([
            ("FAKE-1", "LOC-A", GOLIVE, 5), ("FAKE-1", "LOC-E", date(2026, 9, 1), -2),   # the pool is at 3
            ("FAKE-2", "LOC-W", date(2026, 9, 1), -4),                                    # never held: no row
            ("FAKE-3", "LOC-A", GOLIVE, 1), ("FAKE-3", "LOC-A", date(2026, 11, 2), -9),   # after the close
            ("FAKE-1", "LOC-GIT", date(2026, 9, 1), -7),                                  # a place in no pool
            ("Default Item", "LOC-A", date(2026, 9, 1), -8),
        ])
        below = state["below_zero"]
        self.assertEqual(below["fields"], ["item", "location", "units"])
        self.assertEqual(below["rows"], [["FAKE-1", "LOC-E", 2], ["FAKE-2", "LOC-W", 4]])
        self.assertEqual(below["by_location"], {"LOC-E": {"items": 1, "units": 2}, "LOC-W": {"items": 1, "units": 4}})

    def test_the_rest_of_the_file_keeps_its_shape(self):
        state = self.build([("FAKE-1", "LOC-A", GOLIVE, 5)])
        self.assertEqual(state["fields"], ["item", "pool", "first_stock_day", "zero_intervals", "qty_now",
                                           "opening_at_golive", "received", "group"])
        self.assertEqual((state["schema_version"], state["below_zero"]["rows"]), (1, []))


class PurchasingQueryContractTests(unittest.TestCase):
    FORBIDDEN = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|ALTER|CREATE|DROP|EXEC|EXECUTE|TRUNCATE|GRANT|INTO)\b", re.I)
    MONEY = ("cost", "price", "amount", "subtotal", "total", "tax", "discount", "margin", "currency", "rate",
             "description", "remark", "phone", "address", "attention", "nolock", "snapshot")

    def queries(self):
        return an.purchasing_queries()

    def test_select_only_one_statement_and_no_money_or_free_text(self):
        for name, q in self.queries().items():
            self.assertTrue(q.lstrip().upper().startswith("SELECT"), name)
            self.assertIsNone(self.FORBIDDEN.search(q), name)
            self.assertNotIn(";", q, name)
            lowered = q.lower()
            for word in self.MONEY:
                self.assertNotIn(word, lowered.replace("transferedqty", "").replace("transferred", ""), (name, word))

    def test_one_marker_for_the_window_end_and_none_in_group_by(self):
        for name, q in self.queries().items():
            self.assertEqual(q.count("?"), 1, name)
            self.assertNotIn("?", q.split("GROUP BY")[-1], name)
        self.assertEqual(an.purchasing_params(LAST_DAY), [date(2026, 11, 1)], "DocDate < next local midnight")

    def test_document_numbers_and_creditor_codes_never_come_back(self):
        for name, q in self.queries().items():
            outer = q.split("FROM (", 1)[0]
            self.assertNotRegex(outer, r"(?i)docno|creditor", "the outer select carries names and units only")
            inner = q.split("FROM (", 1)[1]
            inner_select = inner.split("FROM dbo.", 1)[0]
            self.assertNotRegex(inner_select, r"(?i)docno|creditorcode", name)
            self.assertEqual(sorted(set(re.findall(r"[\w.]*DocNo\b", q))),
                             [] if name == "po_lines" else ["g.FromDocNo", "p.DocNo", "po.DocNo"], name)
            self.assertEqual(sorted(set(re.findall(r"[\w.]*CreditorCode\b", q))),
                             ["CreditorCode", "h.CreditorCode", "n.CreditorCode", "vn.CreditorCode"], name)
            aliases = re.findall(r"\bAS (\w+)\b", outer)
            self.assertNotIn("CreditorCode", aliases)

    def test_only_purchase_tables_are_read(self):
        for name, q in self.queries().items():
            tables = set(re.findall(r"dbo\.(\w+)", q))
            self.assertLessEqual(tables, {"PO", "PODTL", "GR", "GRDTL"} | ({"DocTransfer"} if name == "gr_lines" else set()),
                                 name)
            self.assertIn("COALESCE(h.Cancelled, N'F') <> N'T'", q, "cancelled documents are left out")
        self.assertIn("g.FromDocType = N'PO' AND po.DocNo = g.FromDocNo", an.GR_LINES_QUERY)

    def test_vendor_label_is_the_creditor_name_and_nothing_else(self):
        # G2 A-M1: the exact vendor expression is pinned, so the label can never become the creditor
        # code (or a document number) while every token check still passes.
        self.assertEqual(an._VENDOR_NAMES_SQL.count("SELECT n.CreditorCode, MAX(n.CreditorName) AS VendorName\n"), 1)
        for name, q in self.queries().items():
            self.assertEqual(re.findall(r"\S+\s+AS VendorName\b", q), ["MAX(n.CreditorName) AS VendorName"], name)
            self.assertNotRegex(q, r"\(\s*\w*\.?CreditorCode\s*\)|CreditorCode\s+AS\b", name)
            self.assertNotRegex(q, r"\(\s*\w*\.?\w*DocNo\s*\)|DocNo\s+AS\b|AS\s+\w*DocNo\b", name)
            inner = q.split("FROM (", 1)[1].split("FROM dbo.", 1)[0]
            self.assertIn(" vn.VendorName,", inner, "the label comes from the name table only")

    def test_vendor_name_sql_is_pinned_whole(self):
        # G2 R-M1: the whole name table is pinned, so no UNION branch can be changed or added (for example
        # COALESCE(CreditorName, CreditorCode), or a branch that feeds codes into MAX) without a failure.
        self.assertEqual(an._VENDOR_NAMES_SQL, (
            "    LEFT JOIN (\n"
            "        SELECT n.CreditorCode, MAX(n.CreditorName) AS VendorName\n"
            "        FROM (\n"
            "            SELECT CreditorCode, CreditorName FROM dbo.PO\n"
            "            UNION ALL\n"
            "            SELECT CreditorCode, CreditorName FROM dbo.GR\n"
            "        ) AS n\n"
            "        GROUP BY n.CreditorCode\n"
            "    ) AS vn ON vn.CreditorCode = h.CreditorCode\n"
        ))
        for name, q in self.queries().items():
            self.assertEqual(q.count(an._VENDOR_NAMES_SQL), 1, name)
            self.assertEqual(q.count("UNION"), 1, name)


# The two purchasing SELECTs executed on an in-memory SQLite database built from fake raw PO, PODTL,
# GR and GRDTL tables (G2 A-M1 and L2). The translation is mechanical and strict: if the SQL Server
# text changes shape, the translation fails loudly rather than testing something else.
# Adversarial on purpose (G2 R-M1): every fake creditor code sorts ABOVE every fake name, so a code that
# reaches MAX(...) wins and shows up as a label; one creditor is on a GR only; a PO header and two GR
# headers have no name. PurchasingSqlFixtureTests keeps these properties from being edited away.
FAKE_CODE_PREFIX = "ZZ-CR-"
FAKE_PO = [  # DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled
    (1, "FAKE-PO-001", "2026-09-01", "ZZ-CR-A", "Vendor A", "F"),
    (2, "FAKE-PO-002", "2026-09-02", "ZZ-CR-A", "Vendor A", "F"),
    (3, "FAKE-PO-003", "2026-08-31", "ZZ-CR-B", "Vendor B", "F"),
    (4, "FAKE-PO-004", "2026-10-01", "ZZ-CR-A", "Vendor A", "T"),   # cancelled header
    (5, "FAKE-PO-001", "2026-09-10", "ZZ-CR-B", "Vendor B", "F"),   # duplicate PO number, later date
    (6, "FAKE-PO-006", "2026-11-01", "ZZ-CR-A", "Vendor A", "F"),   # on the window end: out
    (7, "FAKE-PO-007", "2026-10-15", "ZZ-CR-B", "Vendor B", "T"),   # cancelled; a GR is copied from it
    (8, "FAKE-PO-008", "2026-10-20", "ZZ-CR-C", None, None),        # no name, NULL Cancelled: kept
]
FAKE_PODTL = [  # DocKey, ItemCode, Qty, TransferedQty
    (1, "FAKE-X1", 10, 4), (1, "FAKE-X2", 5, 7), (1, "FAKE-X2", 4, 0), (1, None, 1, 0),
    (2, "FAKE-X1", 3, 0), (3, "FAKE-C1", 8, 2), (4, "FAKE-X1", 100, 0), (5, "FAKE-O1", 6, 6),
    (6, "FAKE-X1", 9, 0), (7, "FAKE-X3", 2, 0), (8, "FAKE-X3", 3, None),
]
FAKE_GR = [  # DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled
    (1, "FAKE-GR-001", "2026-10-01", "ZZ-CR-A", "Vendor A", "F"),
    (2, "FAKE-GR-002", "2026-10-05", "ZZ-CR-B", "Vendor B Ltd", "F"),  # retyped name: one label per creditor
    (3, "FAKE-GR-003", "2026-10-20", "ZZ-CR-B", "Vendor B", "F"),
    (4, "FAKE-GR-004", "2026-10-10", "ZZ-CR-A", "Vendor A", "T"),      # cancelled GR
    (5, "FAKE-GR-005", "2026-10-25", "ZZ-CR-D", "Vendor D", "F"),      # creditor on a GR only
    (6, "FAKE-GR-006", "2026-10-26", "ZZ-CR-A", None, "F"),            # no name on a named creditor's GR
    (7, "FAKE-GR-007", "2026-10-27", "ZZ-CR-E", None, "F"),            # GR-only creditor with no name at all
]
FAKE_GRDTL = [  # DocKey, ItemCode, Qty, FromDocType, FromDocNo; DtlKey is the row's place in this list, from 1
    (1, "FAKE-X1", 4, "PO", "FAKE-PO-001"),   # duplicate PO number: one link, earliest PO date
    (2, "FAKE-C1", 2, "PO", "FAKE-PO-003"),
    (3, "FAKE-C1", 3, None, None),            # not copied from a PO
    (3, "FAKE-X3", 2, "PO", "FAKE-PO-007"),   # copied from a cancelled PO: not linked
    (3, "FAKE-X3", 1, "SO", "FAKE-PO-001"),   # another document type with a PO-like number
    (4, "FAKE-X1", 50, "PO", "FAKE-PO-001"),  # cancelled GR: out
    (5, "FAKE-X1", 2, None, None),            # GR-only creditor: its name
    (6, "FAKE-X2", 1, "PO", "FAKE-PO-001"),   # nameless GR of a named creditor: the creditor's name
    (7, "FAKE-O1", 4, None, None),            # creditor with no name anywhere: NULL
    (6, "FAKE-X1", 1, "PO", "FAKE-PO-OLD"),   # the order was renumbered later: linked by key only
]
FAKE_DOCTRANSFER = [  # FromDocType, ToDocType, ToDocKey, ToDocDtlKey
    ("PO", "GR", 1, 1), ("PO", "GR", 2, 2), ("PO", "GR", 3, 4), ("PO", "GR", 4, 6), ("PO", "GR", 6, 8),
    ("PO", "GR", 6, 10),
    ("SO", "GR", 3, 5),                       # another document type
    ("PO", "PI", 3, 3),                       # the same keys on another kind of document
]


def sqlite_text(sql):
    """T-SQL -> SQLite for the two purchasing reads only. Fails when an expected construct is missing."""
    lead = "DATEDIFF(day, po.PoDay, CAST(h.DocDate AS date))"
    if "DATEDIFF" in sql and lead not in sql:
        raise AssertionError("the lead-day expression changed shape")
    s = sql.replace(lead, "CAST(julianday(date(h.DocDate)) - julianday(po.PoDay) AS INTEGER)")
    s = s.replace("COUNT_BIG(*)", "COUNT(*)").replace("N'", "'")
    s = re.sub(r"CAST\((\w+)\.DocDate AS date\)", r"date(\1.DocDate)", s)
    for left in ("DATEDIFF", "COUNT_BIG", "N'", "AS date)"):
        if left in s:
            raise AssertionError("untranslated T-SQL: %s" % left)
    return s


def run_purchasing_sql(queries=None):
    import sqlite3
    con = sqlite3.connect(":memory:")
    try:
        con.execute("ATTACH ':memory:' AS dbo")
        con.execute("CREATE TABLE dbo.PO (DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled)")
        con.execute("CREATE TABLE dbo.PODTL (DocKey, ItemCode, Qty, TransferedQty)")
        con.execute("CREATE TABLE dbo.GR (DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled)")
        con.execute("CREATE TABLE dbo.GRDTL (DtlKey, DocKey, ItemCode, Qty, FromDocType, FromDocNo)")
        con.execute("CREATE TABLE dbo.DocTransfer (FromDocType, ToDocType, ToDocKey, ToDocDtlKey)")
        con.executemany("INSERT INTO dbo.PO VALUES (?, ?, ?, ?, ?, ?)", FAKE_PO)
        con.executemany("INSERT INTO dbo.PODTL VALUES (?, ?, ?, ?)", FAKE_PODTL)
        con.executemany("INSERT INTO dbo.GR VALUES (?, ?, ?, ?, ?, ?)", FAKE_GR)
        con.executemany("INSERT INTO dbo.GRDTL VALUES (?, ?, ?, ?, ?, ?)",
                        [(n,) + r for n, r in enumerate(FAKE_GRDTL, start=1)])
        con.executemany("INSERT INTO dbo.DocTransfer VALUES (?, ?, ?, ?)", FAKE_DOCTRANSFER)
        params = [p.isoformat() for p in an.purchasing_params(LAST_DAY)]
        out = {}
        for name, sql in (queries or an.purchasing_queries()).items():
            cur = con.execute(sqlite_text(sql), params)
            cols = [d[0] for d in cur.description]
            out[name] = [dict(zip(cols, r)) for r in cur.fetchall()]
        return out
    finally:
        con.close()


def as_read_rows(rows):
    """SQLite values -> the types the SQL Server driver gives the exporter (date and Decimal)."""
    out = []
    for r in rows:
        d = dict(r)
        for k in ("PoDay", "GrDay"):
            if k in d:
                d[k] = date.fromisoformat(d[k])
        for k in ("Ordered", "Transferred", "OpenQty", "Received"):
            if k in d:
                d[k] = Decimal(str(d[k]))
        out.append(d)
    return out


class PurchasingSqlFixtureTests(unittest.TestCase):
    """G2 R-M1: the execution fixture stays adversarial, so a creditor code fed into MAX(...) shows up."""

    def headers(self):
        return [("PO",) + r for r in FAKE_PO] + [("GR",) + r for r in FAKE_GR]

    def test_every_code_sorts_above_every_name(self):
        codes = {r[4] for r in self.headers()}
        names = {r[5] for r in self.headers() if r[5] is not None}
        self.assertTrue(all(c.startswith(FAKE_CODE_PREFIX) for c in codes), codes)
        for code in codes:
            for name in names:
                self.assertGreater(code, name, "binary order (SQLite)")
                self.assertGreater(code.casefold(), name.casefold(), "case-insensitive order (SQL Server)")

    def test_a_gr_only_creditor_and_nameless_po_and_gr_headers(self):
        po_codes = {r[3] for r in FAKE_PO}
        gr_only = {r[3] for r in FAKE_GR if r[5] != "T"} - po_codes
        self.assertTrue(any(r[3] in gr_only and r[4] for r in FAKE_GR), "a named creditor on a GR only")
        self.assertTrue(any(r[4] is None for r in FAKE_PO), "a PO header with no name")
        named = {r[3] for r in FAKE_PO + FAKE_GR if r[4]}
        self.assertTrue(any(r[4] is None and r[3] in named and r[5] != "T" for r in FAKE_GR),
                        "a live GR header with no name, for a creditor named elsewhere")
        self.assertTrue(any(r[4] is None and r[3] not in named for r in FAKE_GR), "a GR-only creditor with no name")


class PurchasingSqlExecutionTests(unittest.TestCase):
    PO_COLS = ("ItemCode", "VendorName", "PoDay", "Ordered", "Transferred", "OpenQty", "OpenLines", "OverLines",
               "PoLines")
    GR_COLS = ("ItemCode", "VendorName", "GrDay", "Linked", "LeadDays", "FromOrder", "Received",
               "GrLines")

    @classmethod
    def setUpClass(cls):
        cls.rows = run_purchasing_sql()

    def test_outer_columns_are_names_days_flags_and_units_only(self):
        self.assertEqual(tuple(self.rows["po_lines"][0]), self.PO_COLS)
        self.assertEqual(tuple(self.rows["gr_lines"][0]), self.GR_COLS)

    def test_vendor_labels_are_names_never_codes_or_document_numbers(self):
        labels = {r["VendorName"] for name in self.rows for r in self.rows[name]}
        self.assertEqual(labels, {"Vendor A", "Vendor B Ltd", "Vendor D", None},
                         "one name per creditor; a GR-only creditor has its name; no name anywhere -> NULL")
        flat = json.dumps(self.rows, default=str)
        for secret in (FAKE_CODE_PREFIX, "FAKE-PO-", "FAKE-GR-"):
            self.assertNotIn(secret, flat, secret)

    def test_po_lines(self):
        got = sorted((tuple(r[c] for c in self.PO_COLS) for r in self.rows["po_lines"]), key=repr)
        self.assertEqual(got, sorted([
            ("FAKE-C1", "Vendor B Ltd", "2026-08-31", 8, 2, 6, 1, 0, 1),
            ("FAKE-O1", "Vendor B Ltd", "2026-09-10", 6, 6, 0, 0, 0, 1),
            ("FAKE-X1", "Vendor A", "2026-09-01", 10, 4, 6, 1, 0, 1),
            ("FAKE-X1", "Vendor A", "2026-09-02", 3, 0, 3, 1, 0, 1),
            # an over-received line (5 ordered, 7 received) beside an open one (4, 0): open is 4, never 4 - 2
            ("FAKE-X2", "Vendor A", "2026-09-01", 9, 7, 4, 1, 1, 2),
            ("FAKE-X3", None, "2026-10-20", 3, 0, 3, 1, 0, 1),   # NULL transferred is 0; NULL Cancelled kept
        ], key=repr), "cancelled headers, NULL items and the window end are out")

    def test_gr_lines_link_and_lead_days(self):
        got = sorted((tuple(r[c] for c in self.GR_COLS) for r in self.rows["gr_lines"]), key=repr)
        self.assertEqual(got, sorted([
            ("FAKE-X1", "Vendor A", "2026-10-01", 1, 30, 1, 4, 1),       # duplicate PO number: once, earliest date
            ("FAKE-C1", "Vendor B Ltd", "2026-10-05", 1, 35, 1, 2, 1),
            ("FAKE-C1", "Vendor B Ltd", "2026-10-20", 0, None, 0, 3, 1),  # not copied from a PO
            ("FAKE-X3", "Vendor B Ltd", "2026-10-20", 0, None, 1, 2, 1),  # copy of a cancelled PO
            ("FAKE-X3", "Vendor B Ltd", "2026-10-20", 0, None, 0, 1, 1),  # an SO copy
            ("FAKE-X1", "Vendor D", "2026-10-25", 0, None, 0, 2, 1),      # GR-only creditor: its name
            ("FAKE-X2", "Vendor A", "2026-10-26", 1, 55, 1, 1, 1),        # nameless GR header: the creditor's name
            ("FAKE-X1", "Vendor A", "2026-10-26", 0, None, 1, 1, 1),      # renumbered order: by key, not by number
            ("FAKE-O1", None, "2026-10-27", 0, None, 0, 4, 1),            # no name anywhere: NULL, never the code
        ], key=repr), "the cancelled GR is out")

    def test_builder_on_the_executed_rows_writes_names_and_units_only(self):
        items = {"FAKE-X1": item("FAKE-X1", size="S"), "FAKE-X2": item("FAKE-X2", size="M"),
                 "FAKE-X3": item("FAKE-X3", size="L"), "FAKE-C1": item("FAKE-C1", group="CSGN"),
                 "FAKE-O1": item("FAKE-O1", group="OTHER")}
        header = {"job": "fake_job", "run_id": "0" * 32, "built_from_close_day": LAST_DAY.isoformat()}
        payload, cov = an.build_purchasing(cfg(purchasing={"enabled": True}), as_read_rows(self.rows["po_lines"]),
                                           as_read_rows(self.rows["gr_lines"]), items, never_non_stock, LAST_DAY,
                                           header)
        self.assertEqual(payload["vendors"], [an.NO_VENDOR_NAME, "Vendor A", "Vendor B Ltd", "Vendor D"])
        self.assertEqual((cov["ordered_units"], cov["transferred_units"], cov["open_units"], cov["over_received_lines"]),
                         (39, 19, 19, 1), "AutoCount's 22 less the 3 C1 units that arrived without an order link")
        self.assertEqual(cov["arrived_unlinked_units"], 3)
        self.assertEqual((cov["gr_lines"], cov["received_units"], cov["gr_linked_lines"], cov["gr_linked_units"]),
                         (9, 20, 3, 7))
        self.assertEqual((cov["stale_lines"], cov["stale_units"]), (1, 3), "only the 61-day C1 line is stale")
        text = json.dumps([payload, cov], default=str)
        for secret in (FAKE_CODE_PREFIX, "FAKE-PO-", "FAKE-GR-"):
            self.assertNotIn(secret, text, secret)


class PurchasingSettingsTests(unittest.TestCase):
    def test_default_off_and_checked(self):
        config = cfg()
        self.assertEqual(config["purchasing"], {"enabled": False, "stale_days": 60})
        self.assertFalse(an.purchasing_enabled(config))
        self.assertTrue(an.purchasing_enabled(cfg(purchasing={"enabled": True})))
        self.assertFalse(an.purchasing_enabled(cfg(enabled=False, purchasing={"enabled": True})),
                         "purchasing needs analysis.enabled too")
        for bad in ({"enabled": "yes"}, {"stale_days": 0}, {"stale_days": 366}, {"stale_days": True}, {"other": 1}):
            with self.assertRaises(an.AnalysisSettingsError) as ctx:
                cfg(purchasing=bad)
            self.assertIn("analysis.purchasing", str(ctx.exception))

    def test_digest_is_unchanged_while_purchasing_is_off(self):
        config = cfg()
        # The settings as they were before both optional blocks existed (#292 S4, #246 L8-A).
        legacy = {k: v for k, v in config.items() if k not in ("purchasing", "adjustments", "consignment")}
        raw = json.dumps(legacy, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        self.assertEqual(an.settings_digest(config), hashlib.sha256(raw).hexdigest())
        self.assertNotEqual(an.settings_digest(cfg(purchasing={"enabled": True})), an.settings_digest(config))


class PurchasingBuildTests(unittest.TestCase):
    def setUp(self):
        self.items = {
            "FAKE-P1": item("FAKE-P1", brand="FAKE-BRAND-A", size="S"),
            "FAKE-P2": item("FAKE-P2", brand="FAKE-BRAND-A", size="M"),
            "FAKE-P3": item("FAKE-P3", brand="FAKE-BRAND-B", size="DEFAULT", group="CSGN"),
            "FAKE-FEE": item("FAKE-FEE", stock="F"),
            "Default Item": item("Default Item", brand="", size="DEFAULT", group=""),
        }
        self.header = {"job": "fake_job", "run_id": "0" * 32, "built_from_close_day": LAST_DAY.isoformat()}
        self.po = [
            po_row("FAKE-P1", "Vendor A", date(2026, 8, 20), 10, 4, lines=2, open_lines=1),  # stale (72 days)
            po_row("FAKE-P2", "Vendor A", date(2026, 10, 1), 6, 6),                           # fully received
            po_row("FAKE-P2", "Vendor A", date(2026, 10, 20), 5, 7),                          # over-received
            po_row("FAKE-P3", "Vendor B", date(2026, 9, 1), 3, 0),                             # open, 60 days: not stale
            po_row("FAKE-FEE", "Vendor B", date(2026, 9, 1), 1, 0, lines=3),
            po_row("Default Item", "Vendor B", date(2026, 9, 1), 1, 0, lines=2),
            po_row("FAKE-P1", "", date(2026, 10, 5), 2, 0),                                    # blank name
        ]
        self.gr = [
            gr_row("FAKE-P1", "Vendor A", date(2026, 9, 10), 4, lead=10, lines=1),
            gr_row("FAKE-P1", "Vendor A", date(2026, 9, 12), 0, lead=20, lines=1),
            gr_row("FAKE-P2", "Vendor A", date(2026, 10, 30), 6, lead=30, lines=2),
            gr_row("FAKE-P2", "Vendor A", date(2026, 10, 30), 7, lead=-2, lines=1),
            gr_row("FAKE-P2", "Vendor A", date(2026, 10, 31), 2, lead=0, lines=1),
            gr_row("FAKE-P3", "Vendor B", date(2026, 10, 2), 5, linked=False, lines=1),
            gr_row("FAKE-FEE", "Vendor B", date(2026, 10, 2), 9, linked=False, lines=4),
        ]

    def build(self, config=None):
        return an.build_purchasing(config or cfg(purchasing={"enabled": True}), self.po, self.gr, self.items,
                                   lambda c: c == "FAKE-FEE", LAST_DAY, self.header)

    def rows(self, payload, kind):
        fields = payload[kind + "_fields"]
        return [dict(zip(fields, r)) for r in payload[kind + "_rows"]]

    def test_po_rows_open_stale_and_over_received(self):
        payload, cov = self.build()
        self.assertEqual((payload["schema"], payload["schema_version"]), (an.PURCHASING_SCHEMA, 1))
        self.assertEqual(payload["built_from_close_day"], "2026-10-31")
        rows = self.rows(payload, "po")
        self.assertEqual(len(rows), 5, "non-stock and excluded items are left out")
        by_day = {(payload["items"][r["item"]], r["po_day"]): r for r in rows}
        stale = by_day[("FAKE-P1", "2026-08-20")]
        self.assertEqual((stale["ordered"], stale["transferred"], stale["open"], stale["age_days"], stale["stale"]),
                         (10, 4, 6, 72, True))
        self.assertEqual((stale["lines"], stale["open_lines"]), (2, 1))
        sixty = by_day[("FAKE-P3", "2026-09-01")]
        self.assertEqual((sixty["age_days"], sixty["stale"]), (60, False), "stale means more than stale_days")
        self.assertEqual((sixty["open"], sixty["arrived_unlinked"]), (0, 3), "5 arrived without an order link")
        over = by_day[("FAKE-P2", "2026-10-20")]
        self.assertEqual((over["open"], over["over_lines"], over["stale"]), (0, 1, False), "open is never below 0")
        self.assertEqual(payload["groups"][sixty["group"]], "CSGN")
        self.assertEqual(payload["groups"][stale["group"]], "XB")
        self.assertIn(an.NO_VENDOR_NAME, payload["vendors"])
        self.assertEqual((cov["stale_lines"], cov["stale_units"], cov["over_received_lines"]), (1, 6, 1))
        self.assertEqual((cov["ordered_units"], cov["transferred_units"], cov["open_units"]), (26, 17, 8))
        self.assertEqual((cov["non_stock_lines_excluded"], cov["excluded_item_lines"]), (7, 2))
        # Shorter stale_days flags the 60-day line too.
        _p, cov = self.build(cfg(purchasing={"enabled": True, "stale_days": 30}))
        self.assertEqual(cov["stale_lines"], 1, "its units have all arrived")
        self.gr = [r for r in self.gr if r["FromOrder"]]
        _p, cov = self.build(cfg(purchasing={"enabled": True, "stale_days": 30}))
        self.assertEqual(cov["stale_lines"], 2)

    def open_after(self, po, gr):
        self.po, self.gr = po, gr
        payload, cov = self.build()
        rows = {(payload["vendors"][r["vendor"]], r["po_day"]): (r["open"], r["arrived_unlinked"])
                for r in self.rows(payload, "po")}
        return rows, payload, cov

    def test_unlinked_receipts_come_off_the_oldest_open_order(self):
        # #292 row 138, the delivery tracker's rule. 7 units arrive in two receipts without an order link.
        rows, payload, cov = self.open_after([
            po_row("FAKE-P1", "Vendor A", date(2026, 9, 1), 5, 2),    # 3 open: taken first
            po_row("FAKE-P1", "Vendor A", date(2026, 9, 10), 6, 0),   # the next 2, then 2 more
            po_row("FAKE-P1", "Vendor A", date(2026, 10, 20), 9, 0),  # ordered after both receipts
            po_row("FAKE-P1", "Vendor B", date(2026, 9, 1), 4, 0),    # another vendor
        ], [
            gr_row("FAKE-P1", "Vendor A", date(2026, 10, 2), 2, linked=False),
            gr_row("FAKE-P1", "Vendor A", date(2026, 9, 20), 5, linked=False),
        ])
        self.assertEqual(rows, {("Vendor A", "2026-09-01"): (0, 3), ("Vendor A", "2026-09-10"): (2, 4),
                                ("Vendor A", "2026-10-20"): (9, 0), ("Vendor B", "2026-09-01"): (4, 0)})
        self.assertEqual((cov["open_units"], cov["arrived_unlinked_units"]), (15, 7))
        self.assertEqual(payload["reconcile_po"], [["2026-09", 3, 15, 2, 13, 3], ["2026-10", 1, 9, 0, 9, 1]],
                         "AutoCount's own open units, to check against its books")

    def test_what_never_comes_off_an_order(self):
        order = [po_row("FAKE-P1", "Vendor A", date(2026, 9, 1), 5, 2), po_row("FAKE-P1", "", date(2026, 9, 1), 5, 0)]
        for name, receipt in (
            ("carried over by key though the number does not match (a renumbered order)",
             gr_row("FAKE-P1", "Vendor A", date(2026, 9, 20), 2, linked=False, from_order=True)),
            ("before the order", gr_row("FAKE-P1", "Vendor A", date(2026, 8, 31), 2, linked=False)),
            ("another item", gr_row("FAKE-P2", "Vendor A", date(2026, 9, 20), 2, linked=False)),
            ("no vendor name", gr_row("FAKE-P1", None, date(2026, 9, 20), 2, linked=False)),
            ("a return", gr_row("FAKE-P1", "Vendor A", date(2026, 9, 20), -2, linked=False)),
        ):
            with self.subTest(name):
                rows, _payload, _cov = self.open_after(order, [receipt])
                self.assertEqual(rows, {("Vendor A", "2026-09-01"): (3, 0), (an.NO_VENDOR_NAME, "2026-09-01"): (5, 0)})

    def test_new_column_is_last_so_older_readers_keep_theirs(self):
        self.assertEqual(an.PO_FIELDS[-2:], ("group", "arrived_unlinked"))

    def test_gr_months_link_rate_and_unlinked(self):
        payload, cov = self.build()
        rows = self.rows(payload, "gr")
        unlinked = [r for r in rows if not r["linked"]]
        self.assertEqual([(payload["items"][r["item"]], r["month"], r["received"]) for r in unlinked],
                         [("FAKE-P3", "2026-10", 5)])
        self.assertEqual((cov["gr_lines"], cov["received_units"]), (7, 24))
        self.assertEqual((cov["gr_linked_lines"], cov["gr_linked_units"]), (6, 19))
        self.assertEqual((cov["gr_unlinked_lines"], cov["gr_unlinked_units"]), (1, 5))
        self.assertEqual((cov["gr_link_rate_lines_pct"], cov["gr_link_rate_units_pct"]), (85.7, 79.2))
        self.assertEqual(payload["reconcile_gr"], [["2026-09", 2, 4, 2, 4], ["2026-10", 5, 20, 4, 15]])
        self.assertEqual(payload["reconcile_po"][0], ["2026-08", 2, 10, 4, 6, 1])
        self.assertEqual(sum(r[1] for r in payload["reconcile_po"]), cov["po_lines"])

    def test_lead_days_spread_and_zero_or_less_apart(self):
        payload, cov = self.build()
        rows = self.rows(payload, "lead")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((payload["vendors"][row["vendor"]], row["brand"]), ("Vendor A", "FAKE-BRAND-A"))
        # Linked lines: 10, 20, 30, 30 (above 0) and -2, 0 (0 or less, apart).
        self.assertEqual((row["lines"], row["positive_lines"], row["le0_lines"]), (6, 4, 2))
        self.assertEqual((row["p25"], row["median"], row["p75"], row["max"]), (17.5, 25.0, 30.0, 30))
        self.assertEqual(row["hist"], [[-2, 1], [0, 1], [10, 1], [20, 1], [30, 2]])
        self.assertEqual((cov["lead_lines"], cov["lead_positive_lines"], cov["lead_le0_lines"]), (6, 4, 2))
        self.assertEqual(payload["lead_all"]["median"], 25.0)

    def test_quantile_rule(self):
        self.assertEqual(an.lead_quantile([1, 2, 3, 4], 0.25), 1.8)   # 1.75 rounded to 1 decimal
        self.assertEqual(an.lead_quantile([5], 0.75), 5)
        self.assertIsNone(an.lead_quantile([], 0.5))
        self.assertEqual(an.lead_stats({-1: 3})["median"], None)
        self.assertEqual(an.lead_stats({-1: 3})["le0_lines"], 3)

    def test_size_split_ordered_vs_received(self):
        payload, _cov = self.build()
        rows = self.rows(payload, "size")
        got = {(r["brand"], r["size"]): (r["ordered"], r["received"]) for r in rows}
        self.assertEqual(got, {("FAKE-BRAND-A", "S"): (12, 4), ("FAKE-BRAND-A", "M"): (11, 15)})
        self.assertEqual(payload["not_sized_units"], {"ordered": 3, "received": 5})
        self.assertEqual([r["size"] for r in rows], ["S", "M"], "letter order, not alphabetical")
        self.assertEqual(rows[0]["gender"], "M")

    def test_vendors_coverage_and_privacy(self):
        payload, cov = self.build()
        vendors = {r[0]: (r[1], r[2]) for r in payload["vendor_rows"]}
        self.assertEqual(vendors["Vendor A"], (["FAKE-BRAND-A"], 2))
        self.assertEqual(vendors["Vendor B"], (["FAKE-BRAND-B"], 1))
        self.assertEqual(payload["brands"][payload["item_brand"][payload["items"].index("FAKE-P3")]], "FAKE-BRAND-B")
        self.assertEqual(cov["stock_items"], 3)
        self.assertEqual((cov["items_with_po"], cov["items_with_po_pct"]), (3, 100.0))
        self.assertEqual((cov["items_with_gr"], cov["gr_items_with_po_pct"]), (3, 100.0))
        text = json.dumps([payload, cov], default=str)
        self.assertNotIn("FAKE-FEE", text)
        self.assertNotIn("Default Item", text)
        self.assertNotIn(FAKE_CREDITOR, text)
        lowered = text.lower()
        for word in ("price", "amount", "cost", "docno", "doc_no", "creditor_code", "debtor"):
            self.assertNotIn(word, lowered, word)

    def test_item_shares_count_master_stock_items_only(self):
        # A PO or GR code the item master does not know is listed but never pushes a share past 100%.
        self.po.append(po_row("FAKE-NOT-IN-MASTER", "Vendor B", date(2026, 10, 1), 3, 1))
        self.gr.append(gr_row("FAKE-NOT-IN-MASTER", "Vendor B", date(2026, 10, 3), 1, lead=2))
        payload, cov = self.build()
        self.assertIn("FAKE-NOT-IN-MASTER", payload["items"])
        self.assertEqual((cov["stock_items"], cov["items_with_po"], cov["items_with_po_pct"]), (3, 3, 100.0))
        self.assertEqual((cov["items_with_gr"], cov["codes_not_in_item_master"]), (3, 1))
        rows = self.rows(payload, "po")
        self.assertEqual(payload["groups"][[r for r in rows if payload["items"][r["item"]] == "FAKE-NOT-IN-MASTER"][0]["group"]], "")

    def test_stale_needs_open_units(self):
        # G2 L2 (M03): an old PO line with nothing left open is never stale, however old.
        self.po.append(po_row("FAKE-P2", "Vendor A", date(2026, 7, 1), 4, 4))
        payload, cov = self.build()
        row = [r for r in self.rows(payload, "po") if r["po_day"] == "2026-07-01"][0]
        self.assertEqual((row["open"], row["age_days"], row["stale"]), (0, 122, False))
        self.assertEqual((cov["stale_lines"], cov["stale_units"]), (1, 6), "unchanged by the fully received line")

    def test_lead_rows_carry_the_item_group(self):
        # G2 L2 (M11): each lead row is keyed by the item's group, so the page's group switch applies.
        self.gr.append(gr_row("FAKE-P3", "Vendor B", date(2026, 10, 3), 2, lead=32))
        payload, _cov = self.build()
        got = {(payload["groups"][r["group"]], payload["vendors"][r["vendor"]], r["brand"]): r["lines"]
               for r in self.rows(payload, "lead")}
        self.assertEqual(got, {("XB", "Vendor A", "FAKE-BRAND-A"): 6, ("CSGN", "Vendor B", "FAKE-BRAND-B"): 1})

    def test_brand_is_item_brand_only(self):
        # G2 V10-L1, owner rule brand = ItemBrand: an item with a blank ItemBrand has a blank purchasing
        # brand (the Buying page's brand too), never its ItemType. The other buying files say that it is missing.
        blank = item("FAKE-P1", brand="", size="S")
        blank["ItemType"] = "FAKE-TYPE"
        self.items["FAKE-P1"] = blank
        self.assertEqual((an.purchasing_brand_of(blank), an.brand_of(blank)), ("", an.BRAND_MISSING))
        payload, _cov = self.build()
        self.assertNotIn("FAKE-TYPE", json.dumps(payload))
        self.assertEqual(payload["brands"][payload["item_brand"][payload["items"].index("FAKE-P1")]], "")
        sizes = {(r["brand"], r["size"]): (r["ordered"], r["received"]) for r in self.rows(payload, "size")}
        self.assertEqual(sizes, {("", "S"): (12, 4), ("FAKE-BRAND-A", "M"): (11, 15)})
        leads = {r["brand"]: r["lines"] for r in self.rows(payload, "lead")}
        self.assertEqual(leads, {"": 2, "FAKE-BRAND-A": 4})
        vendors = {r[0]: r[1] for r in payload["vendor_rows"]}
        self.assertEqual(vendors["Vendor A"], ["", "FAKE-BRAND-A"])

    def test_empty_reads_give_an_empty_file(self):
        self.po, self.gr = [], []
        payload, cov = self.build()
        self.assertEqual((payload["po_rows"], payload["gr_rows"], payload["vendors"]), ([], [], []))
        self.assertEqual((cov["gr_link_rate_units_pct"], cov["lead_coverage_pct"]), (None, None))
        self.assertEqual(payload["lead_all"]["lines"], 0)


# ---------------------------------------------------------------------------------------------
# #246 L8-A: stock adjustments by kind; days in stock without manual movements (fake data only)
# ---------------------------------------------------------------------------------------------

ADJUST_ON = {"enabled": True}


def adj(item, loc, day, kind, qty, rows=1):
    qty = Decimal(str(qty))
    return {"ItemCode": item, "Location": loc, "DocDay": day, "AdjustKind": kind, "Qty": qty,
            "QtyIn": max(qty, Decimal(0)), "QtyOut": max(-qty, Decimal(0)), "LedgerRows": rows}


def state_rows(payload):
    """{(item, pool): {field: value}} from the stock-state payload, fields found by name."""
    pools = [p["id"] for p in payload["pools"]]
    out = {}
    for r in payload["rows"]:
        row = dict(zip(payload["fields"], r))
        out[(payload["items"][row["item"]], pools[row["pool"]])] = row
    return out


class AdjustQueryContractTests(unittest.TestCase):
    FORBIDDEN = SalesQueryContractTests.FORBIDDEN

    def variants(self):
        yield cfg(adjustments=ADJUST_ON)
        yield cfg(adjustments={"enabled": True, "stock_take_prefixes": [], "staff_purchase_markers": []})
        yield cfg(adjustments={"enabled": True, "stock_take_prefixes": ["FAKE A", "FAKE B"],
                               "staff_purchase_markers": ["FAKE C", "FAKE D"]})

    def test_select_only_one_statement_and_no_text_or_money_comes_back(self):
        for config in self.variants():
            q = an.adjustments_query(config)
            self.assertTrue(q.startswith("SELECT"), q)
            self.assertIsNone(self.FORBIDDEN.search(q), q)
            self.assertNotIn(";", q)
            outer = q.split("FROM (", 1)[0].lower()
            for word in ("description", "docno", "dockey", "cost", "price", "amount"):
                self.assertNotIn(word, outer, word)
            self.assertNotIn("?", q.split("GROUP BY", 1)[1])
            self.assertEqual(sorted(set(re.findall(r"dbo\.(\w+)", q))), ["ADJ", "StockDTL", "StockTake"])
            self.assertIn("d.DocType = N'SA'", q)

    def test_markers_match_parameters_and_the_window(self):
        for config in self.variants():
            q = an.adjustments_query(config)
            params = an.adjustments_params(config, LAST_DAY)
            self.assertEqual(q.count("?"), len(params))
            self.assertEqual(params[-2:], [date(2026, 8, 1), date(2026, 11, 1)],
                             "the day after golive_day to the next local midnight: the opening is never read")

    def test_patterns_are_parameters_never_query_text(self):
        evil = "X'; DROP TABLE dbo.Item; --"
        config = cfg(adjustments={"enabled": True, "stock_take_prefixes": [evil], "staff_purchase_markers": ["fake staff"]})
        q = an.adjustments_query(config)
        self.assertNotIn("DROP", q)
        self.assertNotIn("FAKE STAFF", q.upper())
        params = an.adjustments_params(config, LAST_DAY)
        self.assertEqual(params[:2], ["X'; DROP TABLE DBO.ITEM; --%", "%FAKE STAFF%"])

    def test_like_wildcards_in_settings_are_literal(self):
        self.assertEqual(an.like_literal(" take_100% [x]!"), "TAKE!_100!% ![X]!!")


# SQLite stand-ins for the three tables the adjustment read touches. Descriptions hold a fake name
# and fake sheet numbers: none of them may come back.
FAKE_ADJ = [
    (10, "FAKE OPENING IMPORT"),
    (11, "POSTED FROM STOCK TAKE SK-FAKE01"),
    (12, "posted from stock take SK-FAKE02"),        # no link: the description fallback, any case
    (13, "FAKE-SECRET-NAME STAFF PURCHASE"),
    (14, "SYNC TO CORRECT FAKE"),
    (15, None),                                       # no description: a correction
    (16, "STAFF PURCHASE POSTED FROM STOCK TAKE"),   # linked: the link wins over the text
]
FAKE_STOCKTAKE = [(1, 11), (2, None), (3, 16)]
FAKE_STOCKDTL = [  # ItemCode, Location, DocDate, DocType, DocKey, Qty
    ("FAKE-1", "LOC-A", "2026-07-31 00:00:00", "SA", 10, 5),    # the opening: never read
    ("FAKE-1", "LOC-A", "2026-08-10 00:00:00", "SA", 11, -2),
    ("FAKE-1", "LOC-A", "2026-08-10 00:00:00", "SA", 11, 1),    # same group: net -1, in 1, out 2
    ("FAKE-2", "LOC-A", "2026-08-11 00:00:00", "SA", 12, 3),
    ("FAKE-3", "LOC-A", "2026-08-12 00:00:00", "SA", 13, -1),
    ("FAKE-4", "LOC-A", "2026-08-13 00:00:00", "SA", 14, 2),
    ("FAKE-5", "LOC-A", "2026-08-14 00:00:00", "SA", 15, -1),
    ("FAKE-7", "LOC-A", "2026-08-16 00:00:00", "SA", 16, -4),
    ("FAKE-1", "LOC-A", "2026-08-15 00:00:00", "IV", 11, -1),   # another DocType with the same key
    ("FAKE-6", "LOC-A", "2026-10-31 18:00:00", "SA", 13, -1),   # last day, with a time
    ("FAKE-1", "LOC-A", "2026-11-01 00:00:00", "SA", 14, -1),   # after the window end
]


def run_adjust_sql(config):
    import sqlite3
    con = sqlite3.connect(":memory:")
    try:
        con.execute("ATTACH ':memory:' AS dbo")
        con.execute("CREATE TABLE dbo.StockDTL (ItemCode, Location, DocDate, DocType, DocKey, Qty)")
        con.execute("CREATE TABLE dbo.ADJ (DocKey, Description)")
        con.execute("CREATE TABLE dbo.StockTake (DocKey, ToAdjDocKey)")
        con.executemany("INSERT INTO dbo.StockDTL VALUES (?, ?, ?, ?, ?, ?)", FAKE_STOCKDTL)
        con.executemany("INSERT INTO dbo.ADJ VALUES (?, ?)", FAKE_ADJ)
        con.executemany("INSERT INTO dbo.StockTake VALUES (?, ?)", FAKE_STOCKTAKE)
        params = [p.isoformat() if isinstance(p, date) else p for p in an.adjustments_params(config, LAST_DAY)]
        cur = con.execute(sqlite_text(an.adjustments_query(config)), params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()


class AdjustSqlExecutionTests(unittest.TestCase):
    COLS = ("ItemCode", "Location", "DocDay", "AdjustKind", "Qty", "QtyIn", "QtyOut", "LedgerRows")

    def test_kinds_window_and_columns(self):
        rows = run_adjust_sql(cfg(adjustments=ADJUST_ON))
        self.assertEqual(tuple(rows[0]), self.COLS)
        got = sorted(tuple(r[c] for c in self.COLS) for r in rows)
        self.assertEqual(got, [
            ("FAKE-1", "LOC-A", "2026-08-10", "stock_take", -1, 1, 2, 2),       # linked by ToAdjDocKey
            ("FAKE-2", "LOC-A", "2026-08-11", "stock_take", 3, 3, 0, 1),        # description fallback
            ("FAKE-3", "LOC-A", "2026-08-12", "staff_purchase", -1, 0, 1, 1),
            ("FAKE-4", "LOC-A", "2026-08-13", "correction", 2, 2, 0, 1),
            ("FAKE-5", "LOC-A", "2026-08-14", "correction", -1, 0, 1, 1),
            ("FAKE-6", "LOC-A", "2026-10-31", "staff_purchase", -1, 0, 1, 1),
            ("FAKE-7", "LOC-A", "2026-08-16", "stock_take", -4, 0, 4, 1),       # the link wins
        ], "the opening, other DocTypes and rows after the window end are out")
        text = json.dumps(rows)
        for secret in ("SECRET", "SK-FAKE", "SYNC", "OPENING"):
            self.assertNotIn(secret, text, secret)

    def test_no_text_rules_leaves_the_link_only(self):
        rows = run_adjust_sql(cfg(adjustments={"enabled": True, "stock_take_prefixes": [], "staff_purchase_markers": []}))
        kinds = {r["ItemCode"]: r["AdjustKind"] for r in rows}
        self.assertEqual(kinds, {"FAKE-1": "stock_take", "FAKE-7": "stock_take", "FAKE-2": "correction",
                                 "FAKE-3": "correction", "FAKE-4": "correction", "FAKE-5": "correction",
                                 "FAKE-6": "correction"})

    def test_executed_rows_feed_the_builder(self):
        config = cfg(adjustments=ADJUST_ON)
        rows = [dict(r, DocDay=date.fromisoformat(r["DocDay"]), Qty=Decimal(r["Qty"]), QtyIn=Decimal(r["QtyIn"]),
                     QtyOut=Decimal(r["QtyOut"])) for r in run_adjust_sql(config)]
        _removed, moved, counts = an.build_adjustments(rows, config, never_non_stock, lambda c: False, LAST_DAY)
        self.assertEqual(counts["kinds"]["stock_take"], {"ledger_rows": 4, "units_in": 4, "units_out": 6, "removed": True})
        self.assertEqual(counts["kinds"]["staff_purchase"], {"ledger_rows": 2, "units_in": 0, "units_out": 2, "removed": False})
        self.assertEqual(counts["kinds"]["correction"], {"ledger_rows": 2, "units_in": 2, "units_out": 1, "removed": True})
        self.assertNotIn(("FAKE-3", "LOC-A", date(2026, 8, 12)), moved, "staff purchases are kept, not moved")


class AdjustSettingsTests(unittest.TestCase):
    def test_default_off_and_needs_the_analysis_on(self):
        config = cfg()
        self.assertEqual(config["adjustments"], {"enabled": False, "remove_kinds": ["stock_take", "correction"],
                                                 "remove_direction": "out_only",
                                                 "stock_take_prefixes": ["POSTED FROM STOCK TAKE"],
                                                 "staff_purchase_markers": ["STAFF PURCHASE"]})
        self.assertFalse(an.adjustments_enabled(config))
        self.assertTrue(an.adjustments_enabled(cfg(adjustments=ADJUST_ON)))
        self.assertFalse(an.adjustments_enabled(cfg(enabled=False, adjustments=ADJUST_ON)))

    def test_bad_values_name_the_path_only(self):
        for bad in ({"enabled": "yes"}, {"remove_kinds": ["damaged"]}, {"remove_kinds": ["stock_take", "stock_take"]},
                    {"remove_kinds": "stock_take"}, {"stock_take_prefixes": [""]}, {"stock_take_prefixes": "X"},
                    {"staff_purchase_markers": ["Fake", "FAKE "]}, {"other": 1}, {"remove_direction": "in_only"},
                    {"remove_direction": None}):
            with self.assertRaises(an.AnalysisSettingsError) as ctx:
                cfg(adjustments=bad)
            self.assertIn("analysis.adjustments", str(ctx.exception))
            self.assertNotIn("FAKE", str(ctx.exception).upper().replace("ANALYSIS", ""))

    def test_digest_ignores_an_inert_block_and_changes_when_on(self):
        self.assertEqual(an.settings_digest(cfg()), an.settings_digest(cfg(adjustments={"remove_kinds": []})))
        self.assertNotEqual(an.settings_digest(cfg(adjustments=ADJUST_ON)), an.settings_digest(cfg()))


class AdjustBuildTests(unittest.TestCase):
    """A stock take versus a correction versus a staff purchase versus the opening, at one outlet."""

    def setUp(self):
        d = date
        self.items = {code: item(code) for code in ("FAKE-ST", "FAKE-CO", "FAKE-SP", "FAKE-FOUND", "FAKE-OP")}
        self.moves = mv([
            ("FAKE-ST", "LOC-A", GOLIVE, 3), ("FAKE-ST", "LOC-A", d(2026, 8, 5), -1),      # sale
            ("FAKE-ST", "LOC-A", d(2026, 8, 10), -2),                                       # stock take: shrinkage
            ("FAKE-CO", "LOC-A", GOLIVE, 2), ("FAKE-CO", "LOC-A", d(2026, 8, 12), -2),     # correction out
            ("FAKE-CO", "LOC-A", d(2026, 8, 20), 2),                                        # correction back
            ("FAKE-SP", "LOC-A", GOLIVE, 1), ("FAKE-SP", "LOC-A", d(2026, 8, 15), -1),     # staff purchase
            ("FAKE-FOUND", "LOC-A", d(2026, 9, 1), 2),                                      # stock take finds 2
            ("FAKE-FOUND", "LOC-A", d(2026, 9, 5), -2),                                     # sale
            ("FAKE-OP", "LOC-A", GOLIVE, 4),                                                # the opening only
        ])
        self.adjust = [
            adj("FAKE-ST", "LOC-A", d(2026, 8, 10), "stock_take", -2),
            adj("FAKE-CO", "LOC-A", d(2026, 8, 12), "correction", -2),
            adj("FAKE-CO", "LOC-A", d(2026, 8, 20), "correction", 2),
            adj("FAKE-SP", "LOC-A", d(2026, 8, 15), "staff_purchase", -1),
            adj("FAKE-FOUND", "LOC-A", d(2026, 9, 1), "stock_take", 2),
            adj("FAKE-OP", "LOC-A", GOLIVE, "correction", 4),   # the read never returns it; if it did, it stays
        ]
        self.rows = [arow("FAKE-ST", "LOC-A", d(2026, 8, 5), "OS", -1), arow("FAKE-FOUND", "LOC-A", d(2026, 9, 5), "OS", -2)]
        self.header = {"job": "fake_job", "run_id": "0" * 32, "built_from_close_day": LAST_DAY.isoformat()}

    def build(self, config, adjust=None):
        return an.build_analysis(config, self.rows, self.moves, self.items, never_non_stock, GOLIVE, LAST_DAY,
                                 self.header, adjust_rows=self.adjust if adjust is None else adjust)

    def outlet(self, config):
        payloads, parts = self.build(config)
        rows = state_rows(payloads[an.STATE_NAME])
        return {code: rows[(code, "outlets")] for code in self.items}, payloads, parts

    def test_stock_take_correction_staff_purchase_and_opening(self):
        got, payloads, _parts = self.outlet(cfg(adjustments=ADJUST_ON))
        # Day offsets from day0 = 31 Jul: 5 Aug = 5, 10 Aug = 10, 1 Sep = 32, 31 Oct = 92.
        st, co, sp, found, op = (got[c] for c in ("FAKE-ST", "FAKE-CO", "FAKE-SP", "FAKE-FOUND", "FAKE-OP"))
        # A stock take that empties the shelf: a zero day before, none without it.
        self.assertEqual((st["zero_intervals"], st["zero_intervals_ex_adjust"]), ([[10, 92]], []))
        self.assertEqual((st["adjust_days"], st["adjust_units"]), (1, 2))
        # A correction out and back: the gap disappears; only the day and units out are taken out
        # (out_only), the correction back stays.
        self.assertEqual((co["zero_intervals"], co["zero_intervals_ex_adjust"]), ([[12, 19]], []))
        self.assertEqual((co["adjust_days"], co["adjust_units"]), (1, 2))
        # A staff purchase is goods leaving, like a sale: it stays.
        self.assertEqual((sp["zero_intervals"], sp["zero_intervals_ex_adjust"]), ([[15, 92]], [[15, 92]]))
        self.assertEqual((sp["adjust_days"], sp["adjust_units"]), (0, 0))
        # Stock found by a stock take stays (out_only): the real sale still empties the shelf.
        self.assertEqual((found["first_stock_day"], found["zero_intervals"], found["zero_intervals_ex_adjust"]),
                         (32, [[36, 92]], [[36, 92]]))
        self.assertEqual((found["adjust_days"], found["adjust_units"]), (0, 0))
        # The opening day is the start of history: it is never taken out.
        self.assertEqual((op["first_stock_day"], op["zero_intervals_ex_adjust"], op["adjust_days"]), (0, [], 0))
        state = payloads[an.STATE_NAME]
        # LOC-A sits in two pools (outlets, retail), so each item counts twice.
        self.assertEqual((state["counts"]["zero_now"], state["counts"]["zero_now_ex_adjust"]), (6, 4),
                         "zero now: ST, SP, FOUND; without adjustments: SP, FOUND")
        self.assertEqual(state["counts"]["rows_with_adjust"], 4, "ST, CO in both pools")
        self.assertIn("never below the real ones", state["adjust_rule"])

    def test_counts_by_kind_in_the_manifest(self):
        _got, _payloads, parts = self.outlet(cfg(adjustments=ADJUST_ON))
        a = parts["adjustments"]
        self.assertEqual((a["from_day"], a["remove_kinds"], a["remove_direction"], a["out_of_window_groups"]),
                         ("2026-08-01", ["stock_take", "correction"], "out_only", 1))
        self.assertEqual(a["kinds"], {
            "stock_take": {"ledger_rows": 2, "units_in": 2, "units_out": 2, "removed": True},
            "staff_purchase": {"ledger_rows": 1, "units_in": 0, "units_out": 1, "removed": False},
            "correction": {"ledger_rows": 2, "units_in": 2, "units_out": 2, "removed": True},
        })

    def test_remove_kinds_decides_what_leaves(self):
        got, _p, _parts = self.outlet(cfg(adjustments={"enabled": True, "remove_kinds": []}))
        for code, row in got.items():
            self.assertEqual(row["zero_intervals_ex_adjust"], row["zero_intervals"], code)
            self.assertEqual((row["adjust_days"], row["adjust_units"]), (0, 0), code)
        got, _p, _parts = self.outlet(cfg(adjustments={"enabled": True, "remove_kinds": ["staff_purchase"]}))
        self.assertEqual(got["FAKE-SP"]["zero_intervals_ex_adjust"], [])
        self.assertEqual(got["FAKE-ST"]["zero_intervals_ex_adjust"], [[10, 92]], "the stock take stays now")

    def test_existing_fields_are_unchanged_and_only_appended(self):
        off_payloads, off_parts = self.build(cfg())
        on_payloads, on_parts = self.build(cfg(adjustments=ADJUST_ON))
        for name in (an.SALES_NAME, an.PLACEMENT_NAME, an.HIGHLIGHTS_NAME):
            self.assertEqual(json.dumps(on_payloads[name], sort_keys=True, default=str),
                             json.dumps(off_payloads[name], sort_keys=True, default=str), name)
        off, on = off_payloads[an.STATE_NAME], on_payloads[an.STATE_NAME]
        width = len(off["fields"])
        self.assertEqual(on["fields"][:width], off["fields"])
        self.assertEqual([r[:width] for r in on["rows"]], off["rows"])
        self.assertEqual({k: v for k, v in on["counts"].items() if k in off["counts"]}, off["counts"])
        extra = {"fields", "rows", "counts", "schema_minor", "adjust_rule"}
        self.assertEqual({k: v for k, v in on.items() if k not in extra}, {k: v for k, v in off.items() if k not in extra})
        self.assertNotIn("schema_minor", off)
        self.assertEqual({k: v for k, v in on_parts.items() if k not in ("adjustments", "settings_digest")},
                         {k: v for k, v in off_parts.items() if k != "settings_digest"})
        self.assertNotIn("adjustments", off_parts)

    def test_off_ignores_the_read_and_on_needs_it(self):
        self.assertEqual(json.dumps(self.build(cfg(), adjust=[]), default=str),
                         json.dumps(an.build_analysis(cfg(), self.rows, self.moves, self.items, never_non_stock,
                                                      GOLIVE, LAST_DAY, self.header), default=str))
        with self.assertRaises(ValueError):
            an.build_analysis(cfg(adjustments=ADJUST_ON), self.rows, self.moves, self.items, never_non_stock,
                              GOLIVE, LAST_DAY, self.header)

    def test_unknown_kind_non_stock_and_excluded_items(self):
        with self.assertRaises(ValueError):
            self.build(cfg(adjustments=ADJUST_ON), adjust=[adj("FAKE-ST", "LOC-A", date(2026, 8, 10), "damaged", -2)])
        config = cfg(adjustments=ADJUST_ON)
        rows = [adj("FAKE-FEE", "LOC-A", date(2026, 8, 10), "correction", -2, rows=3),
                adj("Default Item", "LOC-A", date(2026, 8, 10), "correction", -1, rows=2)]
        removed, moved, counts = an.build_adjustments(rows, config, lambda c: c == "FAKE-FEE",
                                                      lambda c: c.upper() == "DEFAULT ITEM", LAST_DAY)
        self.assertEqual((removed, moved), ({}, {}))
        self.assertEqual((counts["non_stock_rows_excluded"], counts["excluded_item_rows"]), (3, 2))

    def test_no_description_or_document_data_in_any_output(self):
        payloads, parts = self.build(cfg(adjustments=ADJUST_ON))
        lowered = json.dumps([payloads, parts], default=str).lower()
        for word in ("description", "docno", "dockey", "cost", "price", "amount", "creditor", "customer", "staff purchase"):
            self.assertNotIn(word, lowered, word)

    def test_pool_sums_locations_on_the_same_day(self):
        moved = {("FAKE-1", "LOC-A", date(2026, 8, 3)): Decimal(2), ("FAKE-1", "LOC-E", date(2026, 8, 3)): Decimal(1),
                 ("FAKE-1", "LOC-W", date(2026, 8, 4)): Decimal(5), ("FAKE-1", "LOC-A", date(2026, 8, 9)): Decimal(0)}
        got = an.adjust_by_pool(moved, {"retail": ["LOC-A", "LOC-E"], "outlets": ["LOC-A"]})
        self.assertEqual(got, {("FAKE-1", "retail"): (1, Decimal(3)), ("FAKE-1", "outlets"): (1, Decimal(2))})

    def test_found_stock_only_item_never_reads_empty(self):
        self.items["FAKE-FOUNDONLY"] = item("FAKE-FOUNDONLY")
        self.moves = an.merged_moves(self.moves, mv([("FAKE-FOUNDONLY", "LOC-A", date(2026, 9, 1), 3)]))
        self.adjust.append(adj("FAKE-FOUNDONLY", "LOC-A", date(2026, 9, 1), "stock_take", 3))
        got, _p, _parts = self.outlet(cfg(adjustments=ADJUST_ON))
        row = got["FAKE-FOUNDONLY"]
        self.assertEqual((row["first_stock_day"], row["zero_intervals"], row["zero_intervals_ex_adjust"]), (32, [], []))
        self.assertEqual((row["adjust_days"], row["adjust_units"]), (0, 0))
        # The other rule stays available: with "both" found stock leaves and the row reads empty.
        got, _p, _parts = self.outlet(cfg(adjustments={"enabled": True, "remove_direction": "both"}))
        self.assertEqual(got["FAKE-FOUNDONLY"]["zero_intervals_ex_adjust"], [[32, 92]])
        self.assertEqual(got["FAKE-FOUND"]["zero_intervals_ex_adjust"], [[32, 92]])
        self.assertEqual((got["FAKE-CO"]["adjust_days"], got["FAKE-CO"]["adjust_units"]), (2, 4))

    def test_a_write_off_no_longer_reads_as_a_sell_out(self):
        # A count writes off 3 and finds 1 on the same day (net -2): the shelf reads empty until the
        # receipt on 20 Aug. Without the write-off it never does; the unit found stays.
        moves = mv([("FAKE-WO", "LOC-A", GOLIVE, 2), ("FAKE-WO", "LOC-A", date(2026, 8, 10), -2),
                    ("FAKE-WO", "LOC-A", date(2026, 8, 20), 5)])
        adjust = [{"ItemCode": "FAKE-WO", "Location": "LOC-A", "DocDay": date(2026, 8, 10), "AdjustKind": "stock_take",
                   "Qty": Decimal(-2), "QtyIn": Decimal(1), "QtyOut": Decimal(3), "LedgerRows": 2}]
        payloads, _parts = an.build_analysis(cfg(adjustments=ADJUST_ON), [], moves, {"FAKE-WO": item("FAKE-WO")},
                                             never_non_stock, GOLIVE, LAST_DAY, self.header, adjust_rows=adjust)
        row = state_rows(payloads[an.STATE_NAME])[("FAKE-WO", "outlets")]
        self.assertEqual((row["zero_intervals"], row["zero_intervals_ex_adjust"]), ([[10, 19]], []))
        self.assertEqual((row["adjust_days"], row["adjust_units"]), (1, 3))


def daily_closes(movements, pools, days):
    """{(item, pool): {day: close}}: the running pool close over every UOM, written for this test."""
    totals, out = {}, {}
    for day in days:
        for (code, _uom, loc), qty in movements.get(day, {}).items():
            for pool, locs in pools.items():
                if loc in locs:
                    totals[(code, pool)] = totals.get((code, pool), Decimal(0)) + qty
        for key, total in totals.items():
            out.setdefault(key, {})[day] = total
    return out


def interval_days(intervals):
    return {a + timedelta(days=n) for a, b in intervals for n in range((b - a).days + 1)}


class AdjustDirectionPropertyTests(unittest.TestCase):
    """out_only: on random fake ledgers the closes without adjustments are never below the real
    closes, so zero_intervals_ex_adjust can only drop zero days, never add one."""

    def test_closes_without_adjustments_are_never_below_the_real_closes(self):
        rng = random.Random(246)
        config = cfg(adjustments=ADJUST_ON)
        pools = config["pools"]
        days = [GOLIVE + timedelta(days=n) for n in range((LAST_DAY - GOLIVE).days + 1)]
        locs = ("LOC-A", "LOC-E", "LOC-W")
        checked_lower = 0
        for case in range(300):
            entries, adjust = [], []
            for n in range(rng.randint(1, 4)):
                code = "FAKE-%d" % n
                entries.append((code, rng.choice(locs), GOLIVE, rng.randint(0, 4)))   # the opening
                for _ in range(rng.randint(0, 12)):
                    day, loc = rng.choice(days[1:]), rng.choice(locs)
                    if rng.random() < 0.5:
                        entries.append((code, loc, day, rng.randint(-4, 4)))           # sale, return, receipt
                        continue
                    units_in, units_out = rng.randint(0, 3), rng.randint(0, 3)
                    entries.append((code, loc, day, units_in - units_out))
                    adjust.append({"ItemCode": code, "Location": loc, "DocDay": day,
                                   "AdjustKind": rng.choice(an.ADJUST_KINDS), "Qty": Decimal(units_in - units_out),
                                   "QtyIn": Decimal(units_in), "QtyOut": Decimal(units_out), "LedgerRows": 1})
            moves = mv(entries)
            removed, _moved, _counts = an.build_adjustments(adjust, config, never_non_stock, lambda c: False, LAST_DAY)
            ex_moves = an.merged_moves(moves, removed)
            real, ex = daily_closes(moves, pools, days), daily_closes(ex_moves, pools, days)
            for key in set(real) | set(ex):
                for day in days:
                    r, e = real.get(key, {}).get(day, 0), ex.get(key, {}).get(day, 0)
                    self.assertGreaterEqual(e, r, (case, key, day))
                    checked_lower += e > r
            state = an.walk_groups(moves, LAST_DAY, pools)
            first_days = {k: st["first_stock_day"] for k, st in state.items()}
            ex_state = an.walk_groups(ex_moves, LAST_DAY, pools, first_days=first_days)
            for key, st in ex_state.items():
                real_iv = state[key]["intervals"] if key in state else []
                self.assertLessEqual(interval_days(st["intervals"]), interval_days(real_iv), (case, key))
        self.assertGreater(checked_lower, 0, "the fake ledgers must exercise adjustments taken out")


if __name__ == "__main__":
    unittest.main()
