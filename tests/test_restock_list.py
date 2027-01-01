"""Tests for scripts/restock_list.py (#292 rows 31, 73, 93, 94, 95): the hourly restock list and its Monday email.

Everything is made up: places, items, levels, quantities, order numbers. The stock and order files are written to a temp
folder in the exporter's own layout (field lists and schema names come from the exporter's modules). The n8n level
reader is a fake that answers as the real one does (tests/test_reorder_levels_read_workflow.py runs the real one and
hands its answer to this job). Nothing posts anywhere. The installer runs only with -DryRun.
"""

import contextlib
import copy
import gzip
import hashlib
import http.server
import io
import itertools
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for folder in (SCRIPTS, ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import autocount_purchase_orders as po  # noqa: E402  (the exporter's own field lists and manifest)
import autocount_stock_analysis as analysis  # noqa: E402
import autocount_stock_balance_hourly as hourly  # noqa: E402
import restock_list as rl  # noqa: E402
from test_xb_pinned_clone_ps import strip_comments  # noqa: E402

sw = rl.sw
EXAMPLE = ROOT / "config" / "restock_list.example.json"
INSTALLER = SCRIPTS / "install_restock_list_task.ps1"
RUNBOOK = ROOT / "docs" / "restock_list.md"
SENDER_RUNBOOK = ROOT / "docs" / "accounts_notice_email.md"

MONDAY = datetime(2026, 12, 28, 8, 15)
WATCHED = ("total", "shop", "market", "wholesale")  # the four level columns, in sheet order
HEADERS = {"total": "Reorder Level: Total", "shop": "Reorder Level: Example Shop",
           "market": "Reorder Level: Example Marketplaces", "wholesale": "Reorder Level: Example Wholesale"}
RAW_PLACES = [
    {"id": "main", "label": "Example main store", "code": "LOC-MAIN", "header": None, "in_total": True, "gives": True,
     "on_the_way": False},
    {"id": "shop", "label": "Example shop and website", "code": "LOC-SHOP", "header": HEADERS["shop"], "in_total": True,
     "gives": True, "on_the_way": False},
    {"id": "market", "label": "Example marketplaces", "code": "LOC-MKT", "header": HEADERS["market"], "in_total": True,
     "gives": True, "on_the_way": False},
    {"id": "wholesale", "label": "Example wholesale", "code": "LOC-WHS", "header": HEADERS["wholesale"], "in_total": False,
     "gives": False, "on_the_way": False},
    {"id": "way", "label": "On the way", "code": "LOC-WAY", "header": None, "in_total": True, "gives": False,
     "on_the_way": True},
]
PLACES = [rl.Place(**p) for p in RAW_PLACES]
ALL_CODES = [p["code"] for p in RAW_PLACES] + ["LOC-DEFECT"]


def documented(outcome):
    """The example event of docs/accounts_notice_email.md ("What the restock job sends") with this outcome."""
    section = SENDER_RUNBOOK.read_text(encoding="utf-8").split("#### What the restock job sends\n")[1].split("\n### ")[0]
    events = {e["outcome"]: e for e in map(json.loads, re.findall(r"```json\n(.*?)```", section, re.DOTALL))}
    return events[outcome]


class RuleTests(unittest.TestCase):
    """The rule alone: one size, no files."""

    def judge(self, units, levels, recent=True):
        return rl.judge(PLACES, units, levels, recent)

    def states(self, result):
        return {place: a["state"] for place, a in result["places"].items() if a["state"] != "not_watched"}

    def test_the_worked_examples(self):
        two = dict(shop=3, market=6)
        cases = [  # name, units, levels, on the way is recent, total low, to order, answers
            ("1", dict(main=4, shop=5, market=4), two, True, False, None,
             {"shop": "fine", "market": "move"}, {"market": {"main": 4, "shop": 1}}),
            ("2", dict(main=0, shop=5, market=4), two, True, False, ["market"], {"shop": "fine", "market": "order"}, {}),
            ("3", dict(main=0, shop=5, market=4), dict(two, total=8), True, False, ["market"],
             {"shop": "fine", "market": "order"}, {}),
            ("4", dict(main=4, shop=5, market=4), dict(two, total=20), True, True, "total",
             {"shop": "fine", "market": "move"}, {"market": {"main": 4, "shop": 1}}),
            ("5a", dict(main=5, shop=0, market=6), dict(total=10), True, False, None, {}, {}),
            ("5b", dict(main=5, shop=0, market=6), dict(total=10, shop=0), True, False, None, {"shop": "move"},
             {"shop": {"main": 5, "market": 6}}),
            ("6", dict(main=4, shop=1, market=4), two, True, False, ["market"], {"shop": "move", "market": "order"},
             {"shop": {"main": 4}}),
            ("7a", dict(main=0, shop=5, market=4, way=3), two, True, False, None,
             {"shop": "fine", "market": "on_the_way"}, {}),
            ("7b", dict(main=0, shop=5, market=4, way=3), two, False, False, ["market"],
             {"shop": "fine", "market": "order"}, {}),
            ("8", dict(main=0, shop=9, wholesale=2), dict(shop=3, wholesale=5), True, False, None,
             {"shop": "fine", "wholesale": "move"}, {"wholesale": {"shop": 5}}),
            ("9", dict(main=0, shop=0, wholesale=20), dict(shop=2), True, False, ["shop"], {"shop": "order"}, {}),
            ("10", dict(main=5, shop=-2), dict(shop=0), True, False, None, {"shop": "move"}, {"shop": {"main": 5}}),
        ]
        for name, units, levels, recent, total_low, to_order, answers, spares in cases:
            with self.subTest(example=name):
                r = self.judge(units, levels, recent)
                self.assertEqual((r["total_low"], r["to_order"], self.states(r)), (total_low, to_order, answers))
                self.assertEqual({p: a["can_spare"] for p, a in r["places"].items() if "can_spare" in a}, spares)
        self.assertEqual(self.judge(dict(shop=5, market=4), two)["places"]["market"]["can_move_now"], 1)
        self.assertEqual(self.judge(dict(main=4, shop=1, market=4), two)["places"]["market"]["can_move_now"], 1)

    def test_all_sixteen_mixes_of_filled_and_empty_watch_only_what_is_filled(self):
        units = dict(main=1, shop=1, market=1, wholesale=1)
        for filled in itertools.product((False, True), repeat=4):
            levels = {key: 5 for key, on in zip(WATCHED, filled) if on}
            with self.subTest(filled=filled):
                r = self.judge(units, levels)
                self.assertEqual(r["total_low"], "total" in levels)
                self.assertEqual(set(self.states(r)), set(levels) - {"total"})
                self.assertEqual({p for p, a in r["places"].items() if a["state"] == "not_watched"},
                                 {"shop", "market", "wholesale"} - set(levels))

    def test_one_above_at_and_one_below_the_level(self):
        for stock, low in ((6, False), (5, True), (4, True)):
            self.assertEqual(self.judge(dict(main=stock), dict(total=5))["total_low"], low, stock)
            self.assertEqual(self.judge(dict(shop=stock), dict(shop=5))["places"]["shop"]["state"] == "fine", not low, stock)

    def test_what_a_giver_can_spare_at_one_and_two_above_its_level(self):
        for have, spare in ((3, 0), (4, 0), (5, 1)):
            r = self.judge(dict(shop=have, market=0), dict(shop=3, market=0))
            market = r["places"]["market"]
            self.assertEqual(market["state"], "move" if spare else "order", have)
            self.assertEqual(market.get("can_spare", {}), {"shop": spare} if spare else {}, have)

    def test_two_low_places_and_stock_for_one(self):
        r = self.judge(dict(main=2, shop=1, market=0), dict(shop=2, market=1))
        self.assertEqual(self.states(r), {"shop": "move", "market": "order"})
        self.assertEqual(r["places"]["market"]["can_move_now"], 0, "the same units are never promised twice")

    def test_what_can_move_now_is_said_for_each_order_place_by_itself(self):
        r = self.judge(dict(main=4, shop=0, market=0), dict(shop=5, market=6))
        self.assertEqual(self.states(r), {"shop": "order", "market": "order"})
        self.assertEqual([r["places"][p]["can_move_now"] for p in ("shop", "market")], [4, 4], "one and the same 4 units")

    def test_the_total_counts_the_right_places_and_takes_off_a_minus(self):
        r = self.judge(dict(main=5, shop=-2, market=3, wholesale=50, way=4), dict(total=10), recent=False)
        self.assertEqual((r["stock"], r["total_low"]), (10, True))

    def test_the_promises_hold_in_many_random_mixes(self):
        rng = random.Random(292)
        for _ in range(20000):
            units = {p.id: rng.randint(-3, 12) for p in PLACES if rng.random() < 0.9}
            levels = {key: rng.randint(0, 9) for key in WATCHED if rng.random() < 0.6}
            recent = rng.random() < 0.7
            r = self.judge(units, levels, recent)
            have = {p.id: units.get(p.id, 0) for p in PLACES}
            low = {p for p in ("shop", "market", "wholesale") if p in levels and have[p] <= levels[p]}
            answers = self.states(r)
            context = (units, levels, recent, r)
            self.assertEqual({p for p, state in answers.items() if state != "fine"}, low, context)
            # Carry out every Move and On the way: nobody ends at or below the own level, and nothing is used twice.
            pool = max(0, have["way"]) if recent else 0
            stock = {g: have[g] for g in ("main", "shop", "market")}
            for need, place in sorted((levels[p] + 1 - have[p], WATCHED.index(p)) for p in low):
                place = WATCHED[place]
                if answers[place] == "order":
                    continue
                left = need - min(need, pool)
                pool -= need - left
                self.assertEqual(left > 0, answers[place] == "move", context)
                for giver in ("main", "shop", "market"):
                    offered = r["places"][place].get("can_spare", {}).get(giver, 0)
                    take = min(left, offered)
                    stock[giver] -= take
                    left -= take
                    if take:
                        self.assertNotIn(giver, low, context)
                        self.assertGreater(stock[giver], levels.get(giver, -1), context)
                self.assertEqual(left, 0, context)
            helpless = [p for p in ("shop", "market", "wholesale") if answers.get(p) == "order"]
            self.assertEqual(r["to_order"], "total" if r["total_low"] else (helpless or None), context)
            # One low place alone is an order only when moving everything that can be spared is not enough.
            if len(low) == 1:
                (place,) = low
                can = (max(0, have["way"]) if recent else 0) + sum(
                    max(0, have[g]) if g not in levels else max(0, have[g] - levels[g] - 1) for g in ("main", "shop", "market"))
                self.assertEqual(answers[place] == "order", can < levels[place] + 1 - have[place], context)


class CellTests(unittest.TestCase):
    def test_every_kind_of_cell(self):
        good = [(None, None), ("", None), ("   ", None), (0, 0), ("0", 0), (12, 12), (12.0, 12), ("12", 12), (" 12 ", 12),
                (99999, 99999), ("007", 7)]
        for value, level in good:
            self.assertEqual(rl.read_level(value), (level, None), repr(value))
        bad = {
            "not_whole_number": ["ten", "about 5", 2.5, "2.5", True, False, "1,000", "12 pcs", "5-6", "\u0665", [1]],
            "below_zero": [-1, "-1", -0.5],
            "too_large": [100000, "100000", 1e12],
            # A date typed into a number cell arrives as its day number; in a date cell as text.
            "looks_like_date": [46384, "46384", 46384.5, "2026-12-28", "28/12/2026", "28 Dec 2026", "5-Jan", "Jan 5"],
            "sheet_error": ["#REF!", "#N/A", "#DIV/0!"],
        }
        self.assertEqual(set(bad) | set(rl.ROW_REASONS) | {rl.COLUMN_EMPTIED}, set(rl.REASON_WORDS))
        for reason, values in bad.items():
            for value in values:
                self.assertEqual(rl.read_level(value), (None, reason), repr(value))

    def test_an_item_code_is_text_and_a_number_is_never_guessed_at(self):
        for value, code in ((" FAKE-1 ", "FAKE-1"), ("00123", "00123"), (123, "123"), (123.0, "123"), (None, ""), ("  ", ""),
                            (1.5, "1.5"), (True, "True")):
            self.assertEqual(rl.item_code(value), code, repr(value))


class RestockFolder(unittest.TestCase):
    """A temp Drive folder as the hourly export leaves it, and a level sheet behind a fake reader."""

    RUN_ID = "a" * 32

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.stock_dir, self.list_dir, self.record = root / "stock", root / "list", root / "record"
        for folder in (self.stock_dir, self.list_dir):
            folder.mkdir()
        self.items, self.stock, self.orders, self.rows = [], [], [], []
        self.posted, self.answers, self.requests = [], [], []
        self.reader_answer = None
        self.as_of = MONDAY.replace(minute=0)

    # -- the made-up shop -------------------------------------------------------------------------------
    def item(self, code, name="Example Trail Jacket", colour="Black", size="M", style=None, units=None, moved="2026-12-27",
             **over):
        fields = dict(code=code, description="%s %s %s" % (name, colour, size or ""), barcode="", group="XB",
                      brand="Example Brand", uom="PCS", active=True, reorder_level=None, min_qty=None, category="Tops",
                      size=size, size_raw=size or "DEFAULT", size_order={"S": 1, "M": 2, "L": 3}.get(size), size_class=None,
                      length=None, gender=None, colour=colour, style_code=style or "FA-" + name[-6:], style_name=name,
                      excluded=False)
        fields.update(over)
        self.items.append(fields)
        for place, qty in (units or {}).items():
            loc = next((p["code"] for p in RAW_PLACES if p["id"] == place), place)
            self.stock.append([code, loc, qty, moved])
        return code

    def level(self, code, total=None, shop=None, market=None, wholesale=None, row=None):
        self.rows.append([row or (self.rows[-1][0] + 1 if self.rows else 2), code, total, shop, market, wholesale])

    def order(self, code, ordered, received=0, state=po.OPEN):
        self.orders.append((code, ordered, received, state))

    def example(self):
        """The made-up week of docs/accounts_notice_email.md: 6 items, 9 sizes, 5 and 8 of them low."""
        jacket = dict(name="Example Trail Jacket", colour="Black")
        self.item("FAKE-J-S", size="S", units=dict(main=0), **jacket)
        self.item("FAKE-J-M", size="M", units=dict(main=3, shop=2), **jacket)
        self.item("FAKE-J-L", size="L", units=dict(main=6, shop=1, market=5), **jacket)
        self.item("FAKE-MUG", name="Example Camp Mug", colour="Green", size=None, units=dict(shop=0, wholesale=9))
        self.item("FAKE-S-M", name="Example Wool Socks", colour="Grey", size="M", units=dict(main=5))
        self.item("FAKE-S-L", name="Example Wool Socks", colour="Grey", size="L", units=dict(shop=4))
        self.item("FAKE-SHELL", name="Example Rain Shell", colour="Blue", size="M", units=dict(main=10, wholesale=2))
        self.item("FAKE-CAP", name="Example Sun Cap", colour="Red", size=None, units=dict(market=1, way=4))
        self.item("FAKE-BOTTLE", name="Example Bottle", colour="Clear", size=None, units=dict(shop=5, market=5))
        self.level("FAKE-J-S", total=9)
        self.level("FAKE-J-M", total=17)
        self.level("FAKE-J-L", shop=3, market=3)
        self.level("FAKE-MUG", total=4)
        self.level("FAKE-S-M", total=5)
        self.level("FAKE-S-L", shop=6)
        self.level("FAKE-SHELL", wholesale=5)
        self.level("FAKE-CAP", market=2)
        self.level("FAKE-BOTTLE", shop=1, market=1)
        self.level("FAKE-J-S", market="a few", row=12)
        self.order("FAKE-S-L", 30, 6)
        self.order("FAKE-J-S", 50, 50, state=po.RECEIVED)

    # -- the files --------------------------------------------------------------------------------------
    def index(self):
        fields = ["code", "description", "barcode", "group", "brand", "uom", "active", "reorder_level", "min_qty",
                  *analysis.ATTRIBUTE_FIELDS, "excluded"]
        places = sorted({*ALL_CODES, *(s[1] for s in self.stock)})
        position = {item["code"]: n for n, item in enumerate(self.items)}
        stock = [[position[code], places.index(loc), qty, moved] for code, loc, qty, moved in self.stock]
        return {"schema": hourly.ITEM_INDEX_SCHEMA, "schema_version": 1, "run_id": self.RUN_ID,
                "as_of_local": self.as_of.isoformat() + "+08:00", "locations": places, "item_fields": fields,
                "items": [[item[f] for f in fields] for item in self.items],
                "stock_fields": ["item", "location", "qty", "last_movement"], "stock": stock,
                "counts": {"items": len(self.items), "stock_keys": len(stock)}}

    def open_orders(self):
        heads = [["PO%d" % n, "PO-FAKE-%d" % n, 0, "2026-12-01", state] for n, (_, _, _, state) in enumerate(self.orders)]
        lines = [["PO%d" % n, code, ordered, received, 1] for n, (code, ordered, received, _) in enumerate(self.orders)]
        return {"schema": po.FILE_SCHEMA, "schema_version": po.SCHEMA_VERSION, "run_id": self.RUN_ID,
                "as_of_local": self.as_of.isoformat() + "+08:00", "orders_fields": list(po.ORDER_FIELDS), "orders": heads,
                "lines_fields": list(po.LINE_FIELDS), "lines": lines,
                "counts": {"orders": len(heads), "order_items": len(lines)}}

    def write(self, name, value):
        data = value if isinstance(value, bytes) else json.dumps(value).encode("utf-8")
        (self.stock_dir / name).write_bytes(data)
        return data

    def publish(self, index=None, orders=None, **latest):
        """One hour as the exporter ends it. `latest` changes the stock manifest."""
        index = index or self.index()
        data = self.write(hourly.ITEM_INDEX_NAME, gzip.compress(json.dumps(index).encode("utf-8")))
        manifest = {"schema_version": "2", "status": "success", "run_id": self.RUN_ID, "as_of_local": index["as_of_local"],
                    "item_index": {"status": "published", "name": hourly.ITEM_INDEX_NAME, "schema": hourly.ITEM_INDEX_SCHEMA,
                                   "schema_version": 1, "sha256": hashlib.sha256(data).hexdigest(), "counts": index["counts"]}}
        self.write("latest_manifest.json", dict(manifest, **latest))
        orders = orders or self.open_orders()
        data = self.write(po.FILE_NAME, gzip.compress(json.dumps(orders).encode("utf-8")))
        entry = {"name": po.FILE_NAME, "schema": po.FILE_SCHEMA, "schema_version": 1, "bytes": len(data),
                 "sha256": hashlib.sha256(data).hexdigest(), "counts": orders["counts"]}
        header = {"job": "fake", "run_id": orders["run_id"], "as_of_local": orders["as_of_local"], "timezone": "Asia/Singapore"}
        self.write(po.MANIFEST_NAME, po.manifest(header, orders["as_of_local"], "published", None, entry))

    # -- the job ----------------------------------------------------------------------------------------
    def raw_settings(self, **over):
        hook = {"webhook_url": "http://127.0.0.1:5678/webhook/reorder-levels-test-0001", "auth_header_name": "X-Fake-Auth",
                "secret_credential_target": "xb-fake-levels", "timeout_seconds": 60}
        send = {"enabled": True, "webhook_url": "http://127.0.0.1:5678/webhook/stock-issues-test-0001",
                "auth_header_name": "X-Fake-Auth", "secret_credential_target": "xb-fake-send", "timeout_seconds": 30}
        raw = {"schema": rl.SETTINGS_SCHEMA, "stock_folder": str(self.stock_dir), "list_folder": str(self.list_dir),
               "record_dir": str(self.record), "max_age_minutes": 70, "way_days": 14, "consignment_groups": ["CONSIGN"],
               "total": {"label": "Shops and online total", "header": HEADERS["total"]}, "places": copy.deepcopy(RAW_PLACES),
               "levels": dict(hook, **over.pop("levels", {})), "send": dict(send, **over.pop("send", {}))}
        return dict(raw, **over)

    def fetcher(self, url, headers, body, timeout):
        """The n8n reader: 200 and the filled rows, or what the test put in `reader_answer`."""
        request = json.loads(body)
        self.requests.append({"url": url, "headers": headers, "body": request, "timeout": timeout})
        if isinstance(self.reader_answer, Exception):
            raise self.reader_answer
        if self.reader_answer:
            return self.reader_answer
        return 200, json.dumps(self.reader_reply(request)).encode("utf-8")

    def reader_reply(self, request, **over):
        rows = [r for r in self.rows if any(v not in (None, "") for v in r[2:])]
        return dict({"ok": True, "schema": rl.ANSWER_SCHEMA, "run_id": request["run_id"],
                     "read_at": (self.now - timedelta(hours=8)).isoformat() + ".000Z",
                     "headers": [request["item_header"], *request["level_headers"]], "rows": rows}, **over)

    def poster(self, url, headers, body, timeout):
        self.posted.append({"url": url, "headers": headers, "event": json.loads(body), "timeout": timeout})
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return answer

    def job(self, now=MONDAY, **over):
        self.now = now
        return rl.RestockRun(rl.parse_settings(self.raw_settings(**over)), now, poster=self.poster, fetcher=self.fetcher,
                             cred_reader=lambda target: "FAKE-SECRET-" + target)

    def hour(self, now, *, by_hand=False, publish=True, **over):
        """One scheduled run at `now` with that hour's files: (exit code, summary)."""
        if publish:
            self.as_of = now.replace(minute=0, second=0)
            self.publish()
        return self.job(now, **over).run(by_hand=by_hand)

    def the_list(self):
        return json.loads((self.list_dir / rl.LIST_FILE).read_text(encoding="utf-8"))

    def state(self):
        return json.loads((self.record / rl.STATE_FILE).read_text(encoding="utf-8"))

    def built(self, now=MONDAY, **more):
        self.as_of = now.replace(minute=0)
        self.publish()
        payload = self.job(now).build({})
        return payload, rl.build_notice(payload, now.date(), **more)

    def size(self, payload, code):
        (found,) = [s for s in payload["sizes"] if s["code"] == code]
        return found

    @staticmethod
    def section(notice, heading):
        return next((s for s in notice["report"]["sections"] if s["heading"] == heading), None)

    def cells(self, notice, heading):
        section = self.section(notice, heading)
        return [r["cells"] for r in section["rows"]] if section else None


class HalfWrite:
    """`open` for the restock job: a write to the list file ends half-way with `fault`. The file is empty from the
    moment it is opened."""

    def __init__(self, target, fault):
        self.target, self.fault = target, fault

    def __call__(self, path, *mode, **more):
        self.stream = open(path, *mode, **more)
        return self if Path(path) == self.target else self.stream

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stream.close()

    def write(self, data):
        self.stream.write(data[:len(data) // 2])
        self.stream.flush()
        raise self.fault


class ListTests(RestockFolder):
    def test_the_list_of_the_example_week(self):
        self.example()
        payload, _ = self.built()
        self.assertEqual({k: payload[k] for k in ("schema", "stock_as_of", "built_at", "levels_read_at", "stale_after_minutes",
                                                  "total_label")},
                         {"schema": "xb.restock_list.v1", "stock_as_of": "2026-12-28T08:00:00+08:00",
                          "built_at": "2026-12-28T08:15:00+08:00", "levels_read_at": "2026-12-28T08:15:00+08:00",
                          "stale_after_minutes": 180, "total_label": "Shops and online total"})
        self.assertEqual(payload["places"][1], {"id": "shop", "label": "Example shop and website", "in_total": True,
                                                "watchable": True, "gives": True, "on_the_way": False})
        self.assertEqual({k: v for k, v in payload["counts"].items() if k != "places"}, {
            "sizes": 9, "items": 6, "low_sizes": 8, "low_items": 5, "to_order_sizes": 5, "to_order_items": 3,
            "nothing_on_order_sizes": 4, "nothing_on_order_items": 3, "to_move_sizes": 2, "to_move_items": 2, "problems": 1})
        self.assertEqual(payload["counts"]["places"], {
            "shop": {"watched": 3, "low": 2, "on_the_way": 0, "move": 1, "order": 1},
            "market": {"watched": 3, "low": 1, "on_the_way": 1, "move": 0, "order": 0},
            "wholesale": {"watched": 1, "low": 1, "on_the_way": 0, "move": 1, "order": 0}})
        self.assertEqual(self.size(payload, "FAKE-J-L"), {
            "code": "FAKE-J-L", "codes": ["FAKE-J-L"], "name": "Example Trail Jacket", "brand": "Example Brand", "style": "FA-Jacket",
            "colour": "Black", "size": "L", "size_order": 3, "levels": {"shop": 3, "market": 3},
            "units": {"main": 6, "shop": 1, "market": 5, "wholesale": 0, "way": 0},
            "total": {"stock": 12, "level": None, "low": False},
            "answer": {"shop": "move", "market": "fine", "wholesale": "not_watched"},
            "can_spare": {"shop": {"main": 6, "market": 1}}, "can_move_now": {}, "to_order": None, "on_order": 0,
            "count_needed": False})
        socks = self.size(payload, "FAKE-S-L")
        self.assertEqual((socks["to_order"], socks["on_order"], socks["can_move_now"]), (["shop"], 24, {"shop": 0}))
        self.assertEqual(payload["problems"], [{"row": 12, "place": "market", "code": "FAKE-J-S", "reason": "not_whole_number"}])

    def test_the_run_writes_that_list_where_the_page_reads_it(self):
        self.example()
        code, summary = self.hour(MONDAY.replace(hour=5))
        self.assertEqual((code, summary["outcome"], summary["email"]), (0, "listed", "not_due"))
        self.assertEqual(self.the_list()["counts"]["sizes"], 9)
        self.assertEqual([p.name for p in self.list_dir.iterdir()], [rl.LIST_FILE], "no temp file, no stray copy")
        self.assertEqual(self.posted, [])

    def test_the_list_is_written_into_the_same_file_and_read_back(self):
        """Google Drive keeps a stray copy of a file that a rename replaces, so the file is never renamed over."""
        target = self.list_dir / rl.LIST_FILE
        target.write_text("x" * 100000, encoding="utf-8")
        before = target.stat().st_ino
        self.example()
        self.assertEqual(self.hour(MONDAY.replace(hour=5))[0], 0)
        self.assertEqual(target.stat().st_ino, before)
        self.assertEqual(self.the_list()["schema"], rl.LIST_SCHEMA)
        # A file that does not read back as written is a failed run.
        real = Path.read_bytes
        broken = lambda path: b"half" if path.name == rl.LIST_FILE else real(path)  # noqa: E731
        with unittest.mock.patch.object(Path, "read_bytes", broken), unittest.mock.patch.object(rl, "_sleep", lambda s: None):
            code, summary = self.hour(MONDAY.replace(hour=6))
        self.assertEqual((code, summary["outcome"]), (1, "list_not_written"))

    def test_a_write_that_fails_or_is_stopped_puts_the_last_good_list_back(self):
        self.example()
        target = self.list_dir / rl.LIST_FILE
        self.assertEqual(self.hour(MONDAY.replace(hour=5))[0], 0)
        good = target.read_bytes()
        with unittest.mock.patch.object(rl, "_sleep", lambda s: None):
            with unittest.mock.patch.object(rl, "open", HalfWrite(target, OSError(28, "No space left")), create=True):
                code, summary = self.hour(MONDAY.replace(hour=6))
            self.assertEqual((code, summary["outcome"]), (1, "list_not_written"))
            self.assertEqual(target.read_bytes(), good)
            with unittest.mock.patch.object(rl, "open", HalfWrite(target, KeyboardInterrupt()), create=True):
                with self.assertRaises(KeyboardInterrupt):
                    self.hour(MONDAY.replace(hour=6))
            self.assertEqual(target.read_bytes(), good)
            # The next good hour writes as always.
            self.assertEqual(self.hour(MONDAY.replace(hour=7))[0], 0)
        self.assertEqual(self.the_list()["built_at"], "2026-12-28T07:15:00+08:00")

    def test_a_disk_that_also_refuses_the_putting_back_does_not_end_the_run(self):
        self.example()
        target = self.list_dir / rl.LIST_FILE
        self.assertEqual(self.hour(MONDAY.replace(hour=7))[0], 0)
        good, real, refused = target.read_bytes(), Path.write_bytes, []

        def write_bytes(path, data):
            if path == target:
                refused.append(data)
                raise OSError(28, "No space left")
            return real(path, data)

        with unittest.mock.patch.object(rl, "_sleep", lambda s: None), \
                unittest.mock.patch.object(rl, "open", HalfWrite(target, OSError(28, "No space left")), create=True), \
                unittest.mock.patch.object(Path, "write_bytes", write_bytes):
            code, summary = self.hour(MONDAY)
        self.assertEqual((code, summary["outcome"]), (1, "list_not_written"))
        self.assertEqual(summary["email"], "posted", "the rest of the run goes on")
        self.assertEqual(refused, [good] * 3)
        # What is left then: half a list, which nobody can read as one.
        with self.assertRaises(ValueError):
            self.the_list()

    def test_the_copy_of_the_last_good_list_is_taken_once(self):
        """After a first try whose putting back is refused the file holds half a list: that is never the copy."""
        self.example()
        target = self.list_dir / rl.LIST_FILE
        self.assertEqual(self.hour(MONDAY.replace(hour=5))[0], 0)
        good, real, refusals = target.read_bytes(), Path.write_bytes, [OSError(28, "No space left")]

        def write_bytes(path, data):
            if path == target and refusals:
                raise refusals.pop()
            return real(path, data)

        with unittest.mock.patch.object(rl, "_sleep", lambda s: None), \
                unittest.mock.patch.object(rl, "open", HalfWrite(target, OSError(28, "No space left")), create=True), \
                unittest.mock.patch.object(Path, "write_bytes", write_bytes):
            code, summary = self.hour(MONDAY.replace(hour=6))
        self.assertEqual((code, summary["outcome"], refusals), (1, "list_not_written", []))
        self.assertEqual(target.read_bytes(), good)

    def unreadable_list(self):
        """The last list is there and cannot be read; the folder can be written. Returns (its path, its content, the
        patch, what the file held at each wait)."""
        target = self.list_dir / rl.LIST_FILE
        old, real, seen = b"the last list, which no program can read", Path.read_bytes, []
        target.write_bytes(old)

        def read_bytes(path):
            data = real(path)
            if path == target and data == old:
                raise OSError(5, "Input/output error")
            return data

        def sleep(seconds):
            seen.append((seconds, real(target)))

        patch = contextlib.ExitStack()
        patch.enter_context(unittest.mock.patch.object(Path, "read_bytes", read_bytes))
        patch.enter_context(unittest.mock.patch.object(rl, "_sleep", sleep))
        return target, old, patch, seen

    def test_a_last_list_that_cannot_be_read_is_written_over_at_the_last_try(self):
        self.example()
        target, old, patch, seen = self.unreadable_list()
        with patch:
            code, summary = self.hour(MONDAY.replace(hour=5))
        self.assertEqual((code, summary["outcome"]), (0, "listed"))
        self.assertEqual(self.the_list()["counts"]["sizes"], 9)
        self.assertEqual(seen, [(1, old), (3, old)], "a moment's lock is waited out before the list is written without a copy")

    def test_a_last_list_that_cannot_be_read_and_a_disk_that_refuses(self):
        """The runbook: half a list can be left, and the run prints list_not_written."""
        self.example()
        target, old, patch, seen = self.unreadable_list()
        with patch, unittest.mock.patch.object(rl, "open", HalfWrite(target, OSError(28, "No space left")), create=True):
            code, summary = self.hour(MONDAY.replace(hour=5))
        self.assertEqual((code, summary["outcome"]), (1, "list_not_written"))
        self.assertEqual(seen[:2], [(1, old), (3, old)])
        self.assertTrue(target.read_bytes().startswith(b'{"schema":"xb.restock_list.v1"'), "the first half of the new list")
        with self.assertRaises(ValueError):
            self.the_list()
        runbook = (ROOT / "docs" / "restock_list.md").read_text(encoding="utf-8")
        self.assertTrue("`list_not_written`" in runbook, "the runbook names what the run prints")

    def test_a_list_that_a_stopped_run_left_half_written_is_replaced(self):
        self.example()
        (self.list_dir / rl.LIST_FILE).write_bytes(b'{"schema":"xb.rest')
        self.assertEqual(self.hour(MONDAY.replace(hour=5))[0], 0)
        self.assertEqual(self.the_list()["counts"]["sizes"], 9)

    def test_goods_on_the_way_help_a_place_for_fourteen_days_and_always_count_in_the_total(self):
        for days, answer in ((0, "on_the_way"), (14, "on_the_way"), (15, "order"), (None, "order")):
            with self.subTest(days=days):
                self.items, self.stock, self.rows = [], [], []
                moved = (MONDAY - timedelta(days=days)).date().isoformat() if days is not None else None
                self.item("FAKE-1", units=dict(shop=1, way=5), moved=moved)
                self.level("FAKE-1", total=6, shop=2)
                size = self.size(self.built()[0], "FAKE-1")
                self.assertEqual((size["answer"]["shop"], size["total"]), (answer, {"stock": 6, "level": 6, "low": True}))

    def test_units_elsewhere_never_count_and_a_place_that_never_held_the_item_has_none(self):
        self.item("FAKE-1", units={"shop": 2, "wholesale": 40, "LOC-DEFECT": 9})
        self.level("FAKE-1", total=2, shop=1, market=0)
        size = self.size(self.built()[0], "FAKE-1")
        self.assertEqual(size["total"], {"stock": 2, "level": 2, "low": True})
        self.assertEqual((size["units"]["market"], size["answer"]["market"], size["units"]["wholesale"]), (0, "order", 40))
        self.assertNotIn("LOC-DEFECT", json.dumps(size))

    def test_a_count_below_zero_asks_for_a_count(self):
        self.item("FAKE-1", units=dict(main=5, shop=-2))
        self.level("FAKE-1", shop=0)
        payload, notice = self.built()
        size = self.size(payload, "FAKE-1")
        self.assertEqual((size["count_needed"], size["total"]["stock"], size["answer"]["shop"]), (True, 3, "move"))
        self.assertEqual(self.section(notice, "Move stock")["rows"][0]["sub"],
                         "To Example shop and website, from Example main store 5: M -2 of 0 (count needed)")

    def test_a_minus_outside_the_total_is_not_said_beside_the_total(self):
        self.item("FAKE-1", units=dict(main=1, wholesale=-3))
        self.level("FAKE-1", total=5)
        payload, notice = self.built()
        self.assertTrue(self.size(payload, "FAKE-1")["count_needed"])
        self.assertEqual(self.section(notice, "Order, nothing on order yet")["rows"][0]["sub"], "Shops and online total: M 1 of 5")

    def test_only_open_orders_are_shown_and_they_are_never_added(self):
        self.item("FAKE-1", units=dict(main=1))
        self.level("FAKE-1", total=5)
        self.order("FAKE-1", 10, 4)
        self.order("FAKE-1", 7)
        self.order("FAKE-1", 3, 5)                       # more came than was ordered: nothing is still to come
        self.order("FAKE-1", 90, 0, state=po.RECEIVED)
        size = self.size(self.built()[0], "FAKE-1")
        self.assertEqual((size["on_order"], size["total"]["stock"], size["to_order"]), (13, 1, "total"))

    def problems(self):
        payload = self.built()[0]
        return [(p["row"], p["place"], p["reason"]) for p in payload["problems"]], payload

    def test_one_bad_cell_costs_only_that_level(self):
        self.item("FAKE-1", units=dict(main=1, shop=1, market=1, wholesale=1))
        self.level("FAKE-1", total=9, shop="soon", market=1, wholesale=1)
        problems, payload = self.problems()
        self.assertEqual(problems, [(2, "shop", "not_whole_number")])
        self.assertEqual(self.size(payload, "FAKE-1")["levels"], {"total": 9, "market": 1, "wholesale": 1})

    def test_codes_are_matched_by_their_text_only(self):
        self.item("00123")
        self.item("456")
        self.item("FAKE-OLD", active=False)
        self.item("FAKE-SKIP", excluded=True)
        self.item("FAKE-CONS", group="CONSIGN")
        for code in ("00123", 456, 123, "FAKE-NONE", "FAKE-OLD", "FAKE-SKIP", "FAKE-CONS", None, "fake-old"):
            self.level(code, total=1)
        problems, payload = self.problems()
        self.assertEqual([s["code"] for s in payload["sizes"]], ["00123", "456"])
        self.assertEqual(problems, [(4, None, "not_in_autocount"), (5, None, "not_in_autocount"), (6, None, "not_in_autocount"),
                                    (7, None, "not_in_autocount"), (8, None, "consignment"), (9, None, "no_item_code"),
                                    (10, None, "not_in_autocount")])

    def test_the_same_item_on_two_rows(self):
        self.item("FAKE-1")
        self.level("FAKE-1", total=5, shop=1, market=2)
        self.level("FAKE-1", total=5, shop=3, wholesale=4)
        problems, payload = self.problems()
        self.assertEqual(problems, [(3, "shop", "two_levels")])
        self.assertEqual(self.size(payload, "FAKE-1")["levels"], {"total": 5, "market": 2, "wholesale": 4})

    WHOLE = dict(gender="M", style="FA-1")      # an item with every part of its name

    def test_an_old_and_a_new_code_are_one_item(self):
        """#292 row 310: the old code is off and nearly gone, the goods come in under the new one. Either code may hold the level."""
        for typed in ("FAKE-OLD", "FAKE-NEW"):
            with self.subTest(typed):
                self.setUp()
                self.item("FAKE-OLD", units=dict(main=1, shop=-1), active=False, **self.WHOLE)
                self.item("FAKE-NEW", units=dict(main=4, market=2), **self.WHOLE)
                self.item("FAKE-L", size="L", units=dict(main=9), **self.WHOLE)
                self.order("FAKE-NEW", 7)
                self.order("FAKE-OLD", 5, 2)
                self.level(typed, total=6)
                problems, payload = self.problems()
                self.assertEqual((problems, len(payload["sizes"])), ([], 1))
                size = self.size(payload, "FAKE-NEW")
                self.assertEqual(size["codes"], ["FAKE-NEW", "FAKE-OLD"])
                self.assertEqual((size["units"]["main"], size["units"]["shop"], size["units"]["market"]), (5, -1, 2))
                self.assertEqual((size["total"], size["on_order"]), ({"stock": 6, "level": 6, "low": True}, 10))

    def test_two_codes_of_one_item_with_different_levels_are_named(self):
        self.item("FAKE-A", **self.WHOLE)
        self.item("FAKE-B", **self.WHOLE)
        self.level("FAKE-A", total=5, shop=2)
        self.level("FAKE-B", total=5, shop=3)
        problems, payload = self.problems()
        self.assertEqual(problems, [(3, "shop", "two_levels")])
        self.assertEqual(self.size(payload, "FAKE-A")["levels"], {"total": 5})

    def test_goods_on_the_way_under_the_new_code_count_for_the_item(self):
        """The old code has nothing on the way any more, so its old date says nothing."""
        self.item("FAKE-A", units=dict(way=0), moved="2026-12-27", **self.WHOLE)
        self.item("FAKE-B", units=dict(way=3), moved="2026-11-01", **self.WHOLE)
        self.item("FAKE-C", size="L", units=dict(way=0), moved="2026-11-01", **self.WHOLE)
        self.item("FAKE-D", size="L", units=dict(way=3), moved="2026-12-27", **self.WHOLE)
        self.level("FAKE-A", shop=1)
        self.level("FAKE-C", shop=1)
        payload = self.problems()[1]
        self.assertEqual([self.size(payload, c)["answer"]["shop"] for c in ("FAKE-A", "FAKE-C")], ["order", "on_the_way"])

    def test_consignment_and_codes_that_are_left_out_never_join(self):
        self.item("FAKE-A", units=dict(main=1), **self.WHOLE)
        self.item("FAKE-B", units=dict(main=2), group="CONSIGN", **self.WHOLE)
        self.item("FAKE-C", units=dict(main=4), excluded=True, **self.WHOLE)
        self.level("FAKE-A", total=5)
        size = self.size(self.problems()[1], "FAKE-A")
        self.assertEqual((size["codes"], size["total"]["stock"]), (["FAKE-A"], 1))

    def test_an_item_that_was_low_under_one_code_is_not_new_under_the_other(self):
        self.item("FAKE-A", **self.WHOLE)
        self.item("FAKE-B", **self.WHOLE)
        self.level("FAKE-B", total=5)
        payload = self.problems()[1]
        self.assertEqual(rl.low_keys(payload), ["FAKE-A|total", "FAKE-B|total"])
        for last, new in ((["FAKE-B|total"], False), (["FAKE-A|total"], False), (["FAKE-C|total"], True)):
            self.assertEqual([r.new for r in rl.email_rows(payload, rl.ORDER_NEW, last)], [new], last)

    def test_the_list_and_the_hub_call_the_same_codes_one_item(self):
        """The rule stands in Python and in JavaScript. One made-up item list through the real files of both."""
        name = dict(description="Example Jacket", brand="AA", style_code="J1", style_name="Jacket", gender="M", size="M", size_raw="M", colour="Red", length=None)
        other = dict(description="Example Coat", brand="BB", style_code="J2", style_name="Coat", gender="W", size="L", size_raw="32/30", colour="Blue", length="30")
        cases = [{}] + [{k: v} for k, v in other.items()] + [{k: v} for k in name for v in (None, "", " ", "DEFAULT", "default", "-", "./", " %s " % name[k])]
        for n, over in enumerate(cases):      # twice each, so that only a name with a gap stays by itself
            for m in "AB":
                self.item("FAKE-%s-%02d" % (m, n), **{**name, **over, "style": {**name, **over}["style_code"]})
        index = self.index()
        script = "const T = require(process.argv[1]), x = JSON.parse(require('fs').readFileSync(0, 'utf8')), p = T.products(T.parseStockIndex(x, null)); process.stdout.write(JSON.stringify(x.items.map((r) => p.of(r[0]).codes)))"
        ran = subprocess.run(["node", "-e", script, str(ROOT / "dashboards" / "sales_margin_desk" / "top_sellers.js")], input=json.dumps(index), capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr[-800:])
        items = {i["code"]: dict(i) for i in self.items}
        joined = rl.one_item({"consignment_groups": []}, rl.Stock(None, None, items, [], {}, {}), {})
        here = [joined.codes.get(joined.lead.get(c, c), [c]) for c in items]
        self.assertEqual(here, json.loads(ran.stdout))
        alone = sum(len(x) == 1 for x in here)
        self.assertTrue(0 < alone < len(here), "both answers are in the list")

    def test_an_item_with_only_bad_levels_is_not_on_the_list(self):
        self.item("FAKE-1")
        self.item("FAKE-2")
        self.level("FAKE-1", total="x")
        self.level("FAKE-2", total=1)
        self.assertEqual([s["code"] for s in self.problems()[1]["sizes"]], ["FAKE-2"])

    def test_a_size_with_part_units_is_named_and_the_others_stay_on_the_list(self):
        for code in ("FAKE-STOCK", "FAKE-ORDER", "FAKE-ELSEWHERE", "FAKE-CLOSED"):
            self.item(code, units=dict(main=1))
            self.level(code, total=3)
        self.stock[0][2] = 2.5
        self.order("FAKE-ORDER", 4.5)
        self.stock.append(["FAKE-ELSEWHERE", "LOC-DEFECT", 0.5, None])      # a place that counts nowhere
        self.order("FAKE-CLOSED", 4.5, state=po.RECEIVED)
        self.item("FAKE-UNWATCHED", units=dict(main=0.5))
        problems, payload = self.problems()
        self.assertEqual(problems, [(2, None, "part_units"), (3, None, "part_units")])
        self.assertEqual([s["code"] for s in payload["sizes"]], ["FAKE-CLOSED", "FAKE-ELSEWHERE"])
        self.assertIn(["Row 2: AutoCount shows part of a unit for this item, in stock or on order"],
                      self.cells(rl.build_notice(payload, MONDAY.date()), "Please fix in the stock master sheet"))

    def test_part_units_in_wholesale_take_the_size_off_the_list_too(self):
        """Wholesale is not in the total and never gives, but the list shows its units."""
        for code, wholesale in (("FAKE-HALF", 2.5), ("FAKE-WHOLE", 2)):
            self.item(code, units=dict(main=1, wholesale=wholesale))
            self.level(code, total=3)
        problems, payload = self.problems()
        self.assertEqual(problems, [(2, None, "part_units")])
        self.assertEqual([s["code"] for s in payload["sizes"]], ["FAKE-WHOLE"])

    def test_the_place_settings_decide_not_their_names(self):
        """A place added later is one more line in the settings and one more column in the sheet."""
        extra = {"id": "kiosk", "label": "Example kiosk", "code": "LOC-KIOSK", "header": "Reorder Level: Example Kiosk",
                 "in_total": True, "gives": True, "on_the_way": False}
        self.item("FAKE-1", units={"main": 9, "LOC-KIOSK": 0})
        self.rows = [[2, "FAKE-1", None, None, None, None, 1]]
        self.publish()
        payload = self.job(places=RAW_PLACES + [extra]).build({})
        self.assertEqual(self.size(payload, "FAKE-1")["answer"]["kiosk"], "move")


class HoldTests(RestockFolder):
    """Every fault holds the list: the last good one stays as it was, and nothing is guessed."""

    def setUp(self):
        super().setUp()
        self.example()
        self.assertEqual(self.hour(MONDAY.replace(hour=5))[0], 0)
        self.before = (self.list_dir / rl.LIST_FILE).read_bytes()
        self.at = MONDAY.replace(hour=6)
        self.as_of = self.at.replace(minute=0)
        self.publish()

    def assertHeld(self, code, part, reason=None, **over):
        exit_code, summary = self.job(self.at, **over).run()
        self.assertEqual((exit_code, summary["outcome"], summary["hold_code"], summary["held_part"], summary.get("reason")),
                         (1, "held", code, part, reason))
        self.assertEqual((self.list_dir / rl.LIST_FILE).read_bytes(), self.before)

    def test_missing_files(self):
        for name, part in ((hourly.ITEM_INDEX_NAME, "stock"), ("latest_manifest.json", "stock"), (po.FILE_NAME, "orders"),
                           (po.MANIFEST_NAME, "orders")):
            with self.subTest(name=name):
                self.publish()
                (self.stock_dir / name).unlink()
                self.assertHeld("files_missing", part)

    def test_an_hour_the_exporter_could_not_finish(self):
        self.publish(status="failed")
        self.assertHeld("files_missing", "stock")
        self.publish(item_index={"status": "failed", "failure_class": "item_index_publish_failed"})
        self.assertHeld("files_missing", "stock")
        self.publish()
        self.write(po.MANIFEST_NAME, po.manifest({"job": "fake", "run_id": self.RUN_ID}, "x", "failed", po.FAILURE_READ))
        self.assertHeld("files_missing", "orders")

    def test_stock_seventy_minutes_old_is_read_and_seventy_one_is_not(self):
        self.as_of = self.at - timedelta(minutes=71)
        self.publish()
        self.assertHeld("stale_data", "stock")
        self.as_of = self.at + timedelta(minutes=10)  # a wrong clock is not fresh stock
        self.publish()
        self.assertHeld("stale_data", "stock")
        self.as_of = self.at - timedelta(minutes=70)
        self.publish()
        self.assertEqual(self.job(self.at).run()[0], 0)

    def test_a_wrong_hash_or_two_different_runs(self):
        self.write(hourly.ITEM_INDEX_NAME, gzip.compress(b"{}"))
        self.assertHeld("tie_out", "stock")
        self.publish()
        self.write(po.FILE_NAME, gzip.compress(b"{}"))
        self.assertHeld("tie_out", "orders")
        self.publish(orders=dict(self.open_orders(), run_id="b" * 32))
        self.assertHeld("tie_out", "orders")
        self.publish(index=dict(self.index(), run_id="b" * 32))
        self.assertHeld("tie_out", "stock")
        self.publish(index=dict(self.index(), counts={"items": 1, "stock_keys": 1}))
        self.assertHeld("tie_out", "stock")
        self.publish(orders=dict(self.open_orders(), counts={"orders": 0, "order_items": 9}))
        self.assertHeld("tie_out", "orders")

    def test_a_file_in_another_shape_is_never_guessed_at(self):
        good = self.index()
        changes = [
            dict(schema="xb.other"), dict(schema_version=2), dict(item_fields=good["item_fields"][:-1]), dict(items=[["x"]]),
            dict(stock_fields=["item", "location", "last_movement", "qty"]),
            dict(stock=[[0, 0, True, None]]), dict(stock=[[0, 99, 1, None]]), dict(stock=[[-1, 0, 1, None]]),
            dict(stock=[[0, 0, 1, "yesterday"]]), dict(stock=[[0, 0, 1, None]] * 2), dict(items=good["items"][:1] * 2),
            dict(locations=None),
        ]
        for change in changes:
            with self.subTest(change=str(change)[:80]):
                index = dict(good, **change)
                index["counts"] = {"items": len(index["items"]), "stock_keys": len(index["stock"])}
                self.publish(index=index)
                self.assertHeld("unreadable", "stock")
        self.publish()
        self.write("latest_manifest.json", b"not json")
        self.assertHeld("unreadable", "stock")
        for change in (dict(schema="xb.other"), dict(lines=[["PO0", "X", "3", 0, 1]]), dict(lines=[["PO9", "X", 3, 0, 1]]),
                       dict(lines_fields=["order"]), dict(orders=[["PO0"]])):
            with self.subTest(change=str(change)):
                orders = dict(self.open_orders(), **change)
                orders["counts"] = {"orders": len(orders["orders"]), "order_items": len(orders["lines"])}
                self.publish(orders=orders)
                self.assertHeld("unreadable", "orders")

    def test_a_place_code_the_stock_file_does_not_know_is_a_typing_mistake_not_an_empty_place(self):
        places = copy.deepcopy(RAW_PLACES)
        places[1]["code"] = "LOC-SHPO"
        self.assertHeld("unreadable", "stock", "place_code_unknown", places=places)

    def test_the_reader_says_why(self):
        for answer, code, reason in (
                ((422, b'{"ok":false,"reason":"LEVELS_HEADER_MISSING"}'), "unreadable", "LEVELS_HEADER_MISSING"),
                ((422, b'{"ok":false,"reason":"LEVELS_HEADER_TWICE"}'), "unreadable", "LEVELS_HEADER_TWICE"),
                ((422, b'{"ok":false,"reason":"free text, a cell value"}'), "unreadable", None),
                ((400, b'{"ok":false,"reason":"LEVELS_KEYS"}'), "unreadable", "LEVELS_KEYS"),
                ((502, b'{"ok":false,"reason":"LEVELS_GOOGLE_REFUSED"}'), "files_missing", "LEVELS_GOOGLE_REFUSED"),
                ((500, b""), "files_missing", None), ((404, b"<html>"), "files_missing", None),
                (OSError("no answer"), "files_missing", None), ((200, b"not json"), "unreadable", None)):
            with self.subTest(answer=str(answer)):
                self.reader_answer = answer
                self.assertHeld(code, "levels", reason)

    def test_an_answer_that_is_not_the_one_asked_for(self):
        self.now = self.at
        reply = lambda **over: (200, json.dumps(self.reader_reply(self.asked, **over)).encode())  # noqa: E731
        headers = [rl.ITEM_HEADER, *(HEADERS[k] for k in WATCHED)]
        original = self.fetcher
        for over in (dict(headers=headers[::-1]), dict(headers=headers[:-1]), dict(run_id="rw-other"), dict(schema="xb.other"),
                     dict(rows=[[2, "FAKE-MUG", 1]]), dict(rows=[["2", "FAKE-MUG", 1, None, None, None]]), dict(rows={}),
                     dict(rows=[[3, "A", 1, None, None, None], [3, "B", 1, None, None, None]]),
                     dict(read_at="soon"), dict(read_at="2026-12-20T00:00:00.000Z"), dict(ok=False), dict(extra=1)):
            with self.subTest(over=str(over)[:80]):
                def fetcher(url, sent, body, timeout, over=over):
                    self.asked = json.loads(body)
                    return reply(**over)
                self.fetcher = fetcher
                self.assertHeld("unreadable", "levels")
        self.fetcher = original
        # The job asks for exactly its own five columns, with the secret in the header and nowhere else.
        self.assertEqual(self.job(self.at).run()[0], 0)
        sent = self.requests[-1]
        self.assertEqual(sent["body"], {"schema": rl.REQUEST_SCHEMA, "run_id": sent["body"]["run_id"],
                                        "item_header": "ItemCode", "level_headers": [HEADERS[k] for k in WATCHED]})
        self.assertEqual((sent["headers"]["X-Fake-Auth"], sent["timeout"]), ("FAKE-SECRET-xb-fake-levels", 60))

    def test_a_secret_that_cannot_be_read(self):
        def no_secret(target):
            raise RuntimeError("FAKE-SECRET not found")
        job = self.job(self.at)
        job.cred_reader = no_secret
        summary = job.run()[1]
        self.assertEqual((summary["held_part"], summary["reason"], self.requests[1:]), ("levels", "secret_unavailable", []))
        self.assertNotIn("FAKE-SECRET", json.dumps(summary))

    def test_no_level_anywhere_is_a_fault_not_an_empty_list(self):
        for rows in ([], [[2, "FAKE-MUG", "", None, "  ", None]], [[2, "FAKE-MUG", "x", None, None, None]],
                     [[2, "FAKE-NONE", 5, None, None, None]]):
            self.rows = rows
            self.assertHeld("unreadable", "levels", "no_levels")


class FetchTests(RestockFolder):
    """The job's own request, over a real socket on this PC."""

    def setUp(self):
        super().setUp()
        self.replies, self.seen = [], []
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                test.seen.append((self.path, self.headers["X-Fake-Auth"], body))
                self.wfile.write(test.replies.pop(0))
                self.close_connection = True

            def do_GET(self):
                test.seen.append((self.path, "a redirect was followed", b""))

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        self.url = "http://127.0.0.1:%d/webhook/levels-test-0001" % server.server_port

    def fetch(self, reply):
        self.replies.append(reply)
        return rl.sw.fetch_answer(self.url, {"X-Fake-Auth": "FAKE", "Content-Type": "application/json"}, b"{}", 5)

    def test_an_answer_and_a_refusal_come_back_with_their_body(self):
        self.assertEqual(self.fetch(b'HTTP/1.0 200 OK\r\n\r\n{"ok":true}'), (200, b'{"ok":true}'))
        self.assertEqual(self.fetch(b'HTTP/1.0 422 No\r\n\r\n{"ok":false}'), (422, b'{"ok":false}'))
        self.assertEqual(self.seen, [("/webhook/levels-test-0001", "FAKE", b"{}")] * 2)

    def test_a_redirect_is_never_followed_with_the_secret(self):
        reply = b"HTTP/1.0 302 Found\r\nLocation: /elsewhere\r\n\r\n"
        self.assertEqual(self.fetch(reply)[0], 302)
        self.assertEqual(len(self.seen), 1)

    def test_an_endless_or_broken_answer_is_no_answer(self):
        with unittest.mock.patch.object(rl.sw, "MAX_ANSWER_BYTES", 10), self.assertRaises(OSError):
            self.fetch(b"HTTP/1.0 200 OK\r\n\r\n" + b"x" * 11)
        for reply, code in ((b"", "files_missing"), (b"not http at all\r\n\r\n", "files_missing"),
                            (b'HTTP/1.0 200 OK\r\nContent-Length: 50\r\n\r\n{"ok":tr', "unreadable")):
            with self.subTest(reply=reply):
                self.replies.append(reply)
                settings = rl.parse_settings(self.raw_settings(levels={"webhook_url": self.url, "timeout_seconds": 10}))
                with self.assertRaises(rl.Hold) as held:
                    rl.read_levels(settings, "rw-x", MONDAY, cred_reader=lambda t: "FAKE")
                self.assertEqual((held.exception.code, held.exception.channel), (code, "levels"))


class ColumnEmptiedTests(RestockFolder):
    def setUp(self):
        super().setUp()
        self.item("FAKE-1", units=dict(main=50, market=50))
        self.level("FAKE-1", total=1, market=1)

    def test_a_column_with_levels_last_week_and_none_now_is_named_and_warned_about(self):
        self.hour(MONDAY - timedelta(days=3))
        self.rows[0][4] = None
        code, summary = self.hour(MONDAY)
        self.assertEqual((code, summary["email"]), (0, "posted"))
        self.assertEqual(self.the_list()["problems"], [{"row": None, "place": "market", "code": None, "reason": "column_emptied"}])
        (notice,) = self.posted[0]["event"]["notices"]
        self.assertEqual(notice["report"]["status"], "WARN")
        self.assertEqual(self.cells(notice, "Please fix in the stock master sheet"),
                         [["Example marketplaces: the column had levels last week and has none now"]])
        # Emptied on purpose: said once, not every Monday.
        self.hour(MONDAY + timedelta(days=7))
        self.assertEqual(self.the_list()["problems"], [])

    def test_a_column_that_never_had_levels_is_not_a_fault(self):
        self.hour(MONDAY - timedelta(days=3))
        self.hour(MONDAY)
        self.assertEqual(self.the_list()["problems"], [])


class EmailTests(RestockFolder):
    def test_the_documented_example_is_what_the_job_builds(self):
        self.example()
        last_week = ["FAKE-J-L|shop", "FAKE-MUG|total", "FAKE-S-M|total", "FAKE-S-L|shop", "FAKE-SHELL|wholesale"]
        payload, notice = self.built(low_last_week=last_week)
        event = documented("send")
        self.assertEqual(notice, event["notices"][0])
        self.assertEqual(rl.notice_fault(notice, payload), "")
        self.assertEqual({k: v for k, v in self.job().event(notice).items() if k not in ("run_id", "notices")},
                         {k: v for k, v in event.items() if k not in ("run_id", "notices")})
        self.assertRegex(self.job().event(notice)["run_id"], r"\Arw-20261228T081500-[0-9a-f]{6}\Z")

    def test_a_size_with_nothing_on_order_is_never_hidden_by_units_of_another_size(self):
        """Row 93: S has nothing on order, M has 20. One item, two tables, each with its own figures."""
        for size, stock in (("S", 0), ("M", 5)):
            self.item("FAKE-" + size, size=size, units=dict(main=stock))
            self.level("FAKE-" + size, total=9)
        self.order("FAKE-M", 20)
        _, notice = self.built()
        first, second = (self.section(notice, h)["rows"] for h in ("Order, nothing on order yet", "Order, already on order"))
        self.assertEqual(first, [{"cells": ["Example Trail Jacket, Black", "0", "9"], "sub": "Shops and online total: S 0 of 9"}])
        self.assertEqual(second, [{"cells": ["Example Trail Jacket, Black", "5", "9", "20"],
                                   "sub": "Shops and online total: M 5 of 9 (20 on order)"}])
        self.assertEqual(notice["short"], "28 Dec 2026: 1 to order, 0 to move")

    def test_the_subject_status_and_next_step_of_each_kind_of_week(self):
        def week(units, on_order=0, **levels):
            self.items, self.stock, self.rows, self.orders = [], [], [], []
            self.item("FAKE-1", units=units)
            self.level("FAKE-1", **levels)
            if on_order:
                self.order("FAKE-1", on_order)
            payload, notice = self.built()
            self.assertEqual(rl.notice_fault(notice, payload), "")
            report = notice["report"]
            self.assertEqual(notice["short"], report["title"])
            return report["title"].split(": ")[1], report["status"], report["headline"], report.get("next")

        self.assertEqual(week(dict(main=1), total=1), (
            "1 to order, 0 to move", "TO DO", "1 of the 1 item on the list is low (1 of 1 size).", "Order the first list."))
        self.assertEqual(week(dict(main=9), shop=1), (
            "0 to order, 1 to move", "TO DO", "1 of the 1 item on the list is low (1 of 1 size).",
            "Move what the Move stock list shows."))
        self.assertEqual(week(dict(main=9), total=20, shop=1)[::3], (
            "1 to order, 1 to move", "Order the first list. Move what the Move stock list shows."))
        self.assertEqual(week(dict(main=1), total=1, on_order=5)[:2], ("nothing new to order or move", "OK"))
        self.assertEqual(week(dict(way=9), shop=1), (
            "nothing new to order or move", "OK", "1 of the 1 item on the list is low (1 of 1 size).", None))
        self.assertEqual(week(dict(main=9), total=1), (
            "nothing is low", "OK", "None of the 1 item on the list is low.", None))

    def test_a_size_low_in_total_is_listed_once_under_the_total_even_when_a_place_has_no_help(self):
        self.item("FAKE-1", units=dict(shop=1))
        self.level("FAKE-1", total=5, shop=2)
        payload, notice = self.built()
        self.assertEqual(self.section(notice, "Order, nothing on order yet")["rows"],
                         [{"cells": ["Example Trail Jacket, Black", "1", "5"], "sub": "Shops and online total: M 1 of 5"}])
        self.assertEqual(self.cells(notice, "By place")[0], ["Example shop and website", "1", "0", "1"])

    def test_by_place_is_always_there(self):
        self.item("FAKE-1", units=dict(main=9, market=9, way=3))
        self.level("FAKE-1", market=1)
        _, notice = self.built()
        self.assertEqual([(r["cells"], r["sub"]) for r in self.section(notice, "By place")["rows"]], [
            (["Example shop and website", "0", "0", "0"], "No levels typed yet"),
            (["Example marketplaces", "0", "0", "0"], "1 size watched"),
            (["Example wholesale", "0", "0", "0"], "No levels typed yet")])

    def many(self, count, on_order=False, **level):
        for n in range(count):
            code = "FAKE-%s%s-%03d" % ("O" if on_order else "N", "M" if "shop" in level else "T", n)
            self.item(code, name="Example Item %s" % code[5:], units=dict(main=9 if "shop" in level else 0))
            self.level(code, **level)
            if on_order:
                self.order(code, 6)

    def test_twenty_rows_are_shown_whole_and_the_twenty_first_makes_the_list_cut(self):
        self.many(20, total=4)
        payload, notice = self.built()
        self.assertEqual((len(self.cells(notice, "Order, nothing on order yet")), notice["report"]["status"]), (20, "TO DO"))
        self.assertNotIn("more on the restock page", json.dumps(notice))
        self.assertEqual(rl.notice_fault(notice, payload), "")
        self.item("FAKE-LAST", name="Example Last Item", units=dict(main=0))
        self.level("FAKE-LAST", total=5)
        payload, notice = self.built()
        rows = self.section(notice, "Order, nothing on order yet")["rows"]
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[-1], {"cells": ["And 2 more on the restock page", "", ""], "style": "muted"})
        self.assertEqual((notice["report"]["status"], notice["short"]), ("WARN", "28 Dec 2026: 21 to order, 0 to move"))
        self.assertIn("The full list is on the restock page.", notice["report"]["next"])
        self.assertEqual(rl.notice_fault(notice, payload), "")

    def test_the_least_covered_comes_first_so_a_cut_list_loses_the_least_urgent(self):
        for code, stock, level in (("B", 9, 10), ("A", 1, 10), ("D", 0, 0), ("C", -3, 10)):
            self.item("FAKE-" + code, name="Example " + code, units=dict(main=stock))
            self.level("FAKE-" + code, total=level)
        self.assertEqual([r[0] for r in self.cells(self.built()[1], "Order, nothing on order yet")],
                         ["Example C, Black", "Example D, Black", "Example A, Black", "Example B, Black"])

    def test_many_sizes_and_long_names_stay_within_the_limits(self):
        name = "Exampl\u00e9 \u767b\u5c71 Jacket\u2122 " + "with a very long name " * 5
        for n in range(40):
            self.item("FAKE-%02d" % n, name=name, size="Size-%02d" % n, units=dict(main=1000))
            self.level("FAKE-%02d" % n, total=90000)
        payload, notice = self.built()
        (row,) = self.section(notice, "Order, nothing on order yet")["rows"]
        self.assertLessEqual(len(row["cells"][0]), 60)
        self.assertTrue(row["cells"][0].endswith("..., Black"), row["cells"][0])
        self.assertLessEqual(len(row["sub"]), 200)
        self.assertRegex(row["sub"], r"; and \d+ more sizes$")
        shown = row["sub"].count(" of 90,000")
        self.assertTrue(row["sub"].endswith("and %d more sizes" % (40 - shown)), row["sub"])
        self.assertEqual((row["cells"][1:], rl.notice_fault(notice, payload)), (["40,000", "3,600,000"], ""))

    def test_an_item_without_plain_letters_still_has_a_name(self):
        self.item("FAKE-1", name="\u767b\u5c71", colour="", description="\u5c71")
        self.item("FAKE-2", name="", colour="", description="Loose strap", style_code="")
        for code in ("FAKE-1", "FAKE-2"):
            self.level(code, total=1)
        self.assertEqual(sorted(r[0] for r in self.cells(self.built()[1], "Order, nothing on order yet")),
                         ["FAKE-1", "Loose strap"])

    def test_ten_problems_at_most_and_the_last_says_how_many_more(self):
        self.item("FAKE-1")
        self.level("FAKE-1", total=1)
        for _ in range(14):
            self.level("FAKE-NONE", total=1)
        payload, notice = self.built()
        bullets = self.cells(notice, "Please fix in the stock master sheet")
        self.assertEqual(len(bullets), 10)
        self.assertEqual(bullets[0], ["Row 3: the item code is not an active item in AutoCount"])
        self.assertEqual(bullets[-1], ["And 5 more, all on the restock page"])

    def test_every_problem_has_plain_words_that_fit(self):
        labels = {p.id: "x" * rl.MAX_LABEL for p in PLACES}
        for reason, words in rl.REASON_WORDS.items():
            line = rl.problem_line({"row": 123456, "place": "shop", "code": "x", "reason": reason}, dict(labels, total="t"))
            self.assertIn(words, line)
            self.assertLessEqual(len(line), 120)

    def test_the_text_only_lines_say_the_same_and_stay_within_the_limits(self):
        self.many(30, total=4)
        payload, notice = self.built()
        lines = notice["lines"]
        self.assertTrue(lines[0].startswith("30 of the 30 items"))
        self.assertIn("Stock 0; Level 4; Shops and online total: M 0 of 4", lines[2])
        self.assertLessEqual(len(lines), 40)
        self.assertEqual(sw.notice_problem(notice, (rl.KIND,)), "")
        # With only moves, the lines hold the moves.
        self.items, self.stock, self.rows = [], [], []
        self.many(1, shop=1)
        self.assertEqual(self.built()[1]["lines"][1], "## Move stock")

    def test_new_is_said_only_when_last_weeks_email_is_known(self):
        self.example()
        rows = lambda notice: [r.get("tag") for s in notice["report"]["sections"][:3] for r in s["rows"]]  # noqa: E731
        self.assertEqual(set(rows(self.built(low_last_week=None)[1])), {None})
        self.assertEqual(set(rows(self.built(low_last_week=[])[1])), {"New"})

    def test_an_item_is_new_only_when_none_of_its_low_sizes_was_low_last_week(self):
        for size in "SM":
            self.item("FAKE-" + size, size=size, units=dict(main=0))
            self.level("FAKE-" + size, total=2, shop=0)
        tag = lambda *last: self.section(self.built(low_last_week=last)[1], "Order, nothing on order yet")["rows"][0].get("tag")  # noqa: E731
        self.assertIsNone(tag("FAKE-S|total"))
        self.assertIsNone(tag("FAKE-M|total"))
        self.assertEqual(tag("FAKE-S|shop"), "New", "low in another way last week")


class OwnCheckTests(RestockFolder):
    """Row 94: the job holds an email that breaks a rule of the runbook, and never sends it."""

    def setUp(self):
        super().setUp()
        self.example()
        self.payload, self.notice = self.built()

    def broken(self, change):
        notice = copy.deepcopy(self.notice)
        change(notice, {s["heading"]: s for s in notice["report"]["sections"]})
        return rl.notice_fault(notice, self.payload)

    def test_each_rule_broken_once(self):
        first, move, places = "Order, nothing on order yet", "Move stock", "By place"
        cases = {
            "price_or_cost": [
                lambda n, s: n["report"]["notes"].__setitem__(0, "The unit cost is not shown."),
                lambda n, s: s[first].update(intro="Selling Price below the level."),
                lambda n, s: s[first]["columns"][1].update(label="Cost"),
                lambda n, s: n["report"].update(next="Order 3 at $12."),
                lambda n, s: s[places]["rows"][0].update(sub="margin 5")],
            "blank_figure": [
                lambda n, s: s[first]["rows"][0]["cells"].__setitem__(1, ""),
                lambda n, s: s[move]["rows"][0]["cells"].__setitem__(3, "n/a"),
                lambda n, s: s[places]["rows"][0]["cells"].__setitem__(1, "-"),
                lambda n, s: s[first]["rows"][0]["cells"].__setitem__(2, "1.5")],
            "status": [lambda n, s: n["report"].pop("status"), lambda n, s: n["report"].update(status="OK")],
            "by_place": [
                lambda n, s: n["report"]["sections"].remove(s[places]),
                lambda n, s: s[places]["rows"].pop(),
                lambda n, s: s[places]["rows"][0]["cells"].__setitem__(1, "3"),
                lambda n, s: s[places]["rows"][1].update(sub="3 sizes watched")],
            "above_level": [lambda n, s: s[first]["rows"][0]["cells"].__setitem__(1, "99"),
                            lambda n, s: s[move]["rows"][0]["cells"].__setitem__(1, "99")],
            "counts": [
                lambda n, s: (n.update(short="28 Dec 2026: 4 to order, 2 to move"),
                              n["report"].update(title="28 Dec 2026: 4 to order, 2 to move")),
                lambda n, s: n.update(short="28 Dec 2026: nothing is low"),
                lambda n, s: s[first]["rows"].pop(),
                lambda n, s: n["report"]["sections"].remove(s[move])],
            "sender_check": [lambda n, s: n["report"].update(extra=1), lambda n, s: n.update(lines=[])],
        }
        self.assertEqual(set(cases), set(rl.NOTICE_FAULTS))
        self.assertEqual(rl.notice_fault(self.notice, self.payload), "")
        for fault, changes in cases.items():
            for n, change in enumerate(changes):
                with self.subTest(fault=fault, change=n):
                    self.assertEqual(self.broken(change), fault)

    def test_an_item_name_with_such_a_word_never_holds_the_email(self):
        self.items[3]["style_name"] = "Example Price Tag Holder"
        payload, notice = self.built()
        self.assertIn("Price Tag", json.dumps(notice))
        self.assertEqual(rl.notice_fault(notice, payload), "")

    def test_a_broken_email_is_held_and_never_sent(self):
        real = rl.build_notice

        def bad(*args, **more):
            notice = real(*args, **more)
            notice["report"]["notes"][0] = "Sold at a price."
            return notice
        with unittest.mock.patch.object(rl, "build_notice", bad):
            code, summary = self.hour(MONDAY.replace(hour=12))
        self.assertEqual((code, summary["hold_code"], summary["held_part"], summary["reason"]),
                         (1, "report_invalid", "report", "price_or_cost"))
        self.assertEqual([(p["event"]["outcome"], p["event"]["notices"]) for p in self.posted], [("held", [])])
        self.assertEqual(self.the_list()["counts"]["sizes"], 9, "the list itself is good and is written")


class MondayTests(RestockFolder):
    """Row 95: when the job tries, when it stops, and what is left to tell."""

    def setUp(self):
        super().setUp()
        self.example()

    def at(self, hour, day=0, **more):
        return self.hour(MONDAY.replace(hour=hour) + timedelta(days=day), **more)

    def events(self):
        return [(p["event"]["outcome"], p["event"]["hold_code"], p["event"]["held_part"]) for p in self.posted]

    def test_the_email_goes_once_on_monday_from_0815(self):
        self.assertEqual((self.at(7)[1]["email"], self.posted), ("not_due", []))
        self.assertEqual((self.at(8)[0], self.events()), (0, [("send", None, None)]))
        self.assertEqual(self.posted[0]["headers"]["X-Fake-Auth"], "FAKE-SECRET-xb-fake-send")
        self.assertEqual(self.at(9)[1]["email"], "already_sent")
        self.assertEqual(self.at(8, day=1)[1]["email"], "already_sent")
        self.assertEqual(len(self.posted), 1)
        self.at(8, day=7)
        self.assertEqual([p["event"]["week"] for p in self.posted], ["2026-12-28", "2027-01-04"])
        self.assertNotIn("New", json.dumps(self.posted[1]["event"]), "the same sizes were low last week")

    def test_a_failed_send_is_tried_again_every_hour_up_to_1215(self):
        self.answers = [OSError("down"), 503, 502, 200]
        self.assertEqual([self.at(h)[0] for h in (8, 9, 10, 11, 12)], [1, 1, 1, 0, 0])
        self.assertEqual(self.events(), [("send", None, None)] * 4)

    def test_a_check_that_fails_until_1215_sends_one_alert_and_no_later_email(self):
        good = self.rows
        self.rows = []
        for hour in (8, 9, 10, 11):
            self.assertEqual((self.at(hour)[1]["email"], self.posted), ("waiting", []))
        code, summary = self.at(12)
        self.assertEqual((code, summary["email"], self.events()), (1, "alert_posted", [("held", "unreadable", "levels")]))
        self.assertEqual({k: v for k, v in self.posted[0]["event"].items() if k != "run_id"},
                         {k: v for k, v in documented("held").items() if k != "run_id"})
        self.rows = good
        for hour, day in ((13, 0), (23, 0), (8, 1)):
            code, summary = self.at(hour, day)
            self.assertEqual((code, summary["outcome"], summary["email"]), (0, "listed", "held_this_week"))
        self.assertEqual(len(self.posted), 1)
        # By hand, up to Sunday.
        self.assertEqual(self.at(20, day=6, by_hand=True)[1]["email"], "posted")
        self.assertEqual(self.events()[-1], ("send", None, None))
        self.assertEqual(self.at(20, day=6, by_hand=True)[1]["email"], "already_sent")

    def test_the_check_recovers_before_1215(self):
        good, self.rows = self.rows, []
        self.at(8)
        self.rows = good
        self.assertEqual((self.at(9)[1]["email"], self.events()), ("posted", [("send", None, None)]))

    def test_a_send_that_fails_at_1215_ends_with_an_error_until_it_is_sent_by_hand(self):
        self.answers = [503] * 5
        for hour in (8, 9, 10, 11):
            self.at(hour)
        self.assertEqual(self.at(12)[:1], (1,))
        for hour, day in ((13, 0), (7, 1)):  # the 07:15 run before Tuesday's health check still says so
            code, summary = self.at(hour, day)
            self.assertEqual((code, summary["outcome"], summary["email"]), (1, "listed", "send_failed"))
        self.assertEqual(self.events(), [("send", None, None)] * 5, "no alert: it would use the same route")
        self.assertEqual(self.at(9, day=1, by_hand=True)[1]["email"], "posted")
        self.assertEqual(self.at(10, day=1)[0], 0)

    def test_an_alert_that_does_not_go_out_is_tried_until_2315_on_monday(self):
        good, self.rows = self.rows, []
        self.answers = [503] * 20
        self.at(11)
        for hour in range(12, 24):
            code, summary = self.at(hour)
            self.assertEqual((code, summary["email"]), (1, "alert_failed"), hour)
            self.rows = good  # the check passing later does not bring the email back, and the alert is still owed
        self.assertEqual(self.events(), [("held", "unreadable", "levels")] * 12)
        code, summary = self.at(0, day=1)
        self.assertEqual((code, summary["email"], len(self.posted)), (1, "alert_failed", 12))
        self.answers = []

    def test_an_alert_that_goes_on_a_later_try_is_done(self):
        good, self.rows = self.rows, []
        self.answers = [OSError("down"), 200]
        self.at(12)
        self.rows = good
        self.assertEqual(self.at(13)[:1], (0,))
        self.assertEqual(self.at(14)[1]["email"], "held_this_week")
        self.assertEqual(len(self.posted), 2)

    def test_a_pc_that_was_off_at_1215_makes_its_last_try_at_the_next_run(self):
        self.assertEqual((self.at(15)[1]["email"], self.events()), ("posted", [("send", None, None)]))
        self.posted.clear()
        self.rows = []
        self.assertEqual((self.at(15, day=7)[1]["email"], self.events()), ("alert_posted", [("held", "unreadable", "levels")]))

    def test_tuesday_writes_the_list_and_posts_nothing(self):
        code, summary = self.at(9, day=1)
        self.assertEqual((code, summary["email"], self.posted), (0, "not_due", []))
        self.assertEqual(self.the_list()["counts"]["sizes"], 9)

    def test_a_monday_without_a_run_ends_with_its_own_code_until_the_email_is_sent_by_hand(self):
        """#292 row 52: off all Monday and on again on Tuesday. The daily health check reads the exit code."""
        self.at(8, day=-5)                                                  # it runs since Wednesday
        for day, hour in ((1, 7), (1, 9), (6, 23)):
            code, summary = self.at(hour, day)
            self.assertEqual((code, summary["outcome"], summary["email"]), (rl.EXIT_MONDAY_MISSED, "listed", "monday_missed"))
        self.assertEqual(self.posted, [], "too late to send by itself")
        self.assertEqual(self.at(23, day=6, by_hand=True)[1]["email"], "posted")
        self.assertEqual(self.at(23, day=6)[:1], (0,))
        # The next Monday starts afresh.
        self.assertEqual((self.at(7, day=7)[1]["email"], self.at(8, day=7)[1]["email"]), ("not_due", "posted"))

    def test_a_monday_that_was_tried_and_then_cut_off_is_missed_too(self):
        good, self.rows = self.rows, []
        self.at(7)
        self.assertEqual(self.at(8)[1]["email"], "waiting")
        self.rows = good
        self.assertEqual(self.at(7, day=1)[:1], (rl.EXIT_MONDAY_MISSED,))

    def test_a_held_list_after_a_missed_monday_ends_with_the_error_first(self):
        self.at(8, day=-5)
        self.rows = []
        code, summary = self.at(7, day=1)
        self.assertEqual((code, summary["outcome"], summary["email"]), (1, "held", "monday_missed"))

    def test_a_monday_before_the_job_was_switched_on_is_not_missed(self):
        for day in (1, 2, 6):                                               # first run on Tuesday
            self.assertEqual(self.at(9, day)[0], 0)
        self.assertEqual(self.at(8, day=7)[1]["email"], "posted")

    def test_a_monday_while_sending_was_off_is_not_missed(self):
        off = dict(send={"enabled": False})
        self.at(8, day=-5)
        self.at(7, **off)
        self.assertEqual(self.at(12, **off)[1]["email"], "send_disabled")
        self.assertEqual(self.at(9, day=1, **off)[:1], (0,))
        self.assertEqual(self.at(9, day=2)[1]["email"], "not_due", "switched on again on Wednesday")

    def test_a_run_by_hand_does_not_switch_the_job_on(self):
        self.at(20, day=-3, by_hand=True)
        self.assertEqual(self.at(9, day=1)[1]["email"], "not_due")

    def test_a_run_by_hand_with_a_failed_check_tells_the_person_and_posts_no_alert(self):
        self.rows = []
        code, summary = self.at(9, day=2, by_hand=True)
        self.assertEqual((code, summary["outcome"], summary["hold_code"], self.posted), (1, "held", "unreadable", []))

    def test_nothing_is_posted_or_remembered_as_sent_while_sending_is_off(self):
        off = dict(send={"enabled": False})
        self.assertEqual(self.at(8, **off)[1]["email"], "send_disabled")
        good, self.rows = self.rows, []
        self.assertEqual(self.at(12, **off)[1]["email"], "send_disabled")
        self.assertEqual(self.posted, [])
        self.rows = good
        self.assertEqual(self.at(12)[1]["email"], "posted")

    def test_an_unreadable_record_is_never_overwritten_and_no_email_is_sent(self):
        self.record.mkdir()
        path = self.record / rl.STATE_FILE
        for text in ("half a file", '{"schema":"x"}', json.dumps({"schema": rl.STATE_SCHEMA, "weeks": {"2026-12-28": {}},
                                                                 "filled": {}, "listed": None}),
                     json.dumps({"schema": rl.STATE_SCHEMA, "weeks": {}, "filled": {}, "listed": None,
                                 "sending_since": "last week"})):
            path.write_text(text, encoding="utf-8")
            self.posted.clear()
            for hour in range(8, 15):
                code, summary = self.at(hour)
                self.assertEqual((code, summary["held_part"]), (1, "state"), hour)
            self.assertEqual(self.events(), [("held", "unreadable", "state")], "once: from the 12:15 run")
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            self.assertEqual(self.the_list()["counts"]["sizes"], 9, "the list does not need the record")
            for day in range(1, 7):
                self.assertEqual(self.at(12, day=day)[1]["email"], "record_unreadable")
            self.assertEqual(len(self.posted), 1, "no alert on another day")

    def test_no_alert_goes_about_an_unreadable_record_when_the_pc_was_off_at_1215(self):
        """As the runbook says: such an alert cannot be remembered, so only the 12:15 run may send it."""
        self.record.mkdir()
        (self.record / rl.STATE_FILE).write_text("half a file", encoding="utf-8")
        self.assertEqual([self.at(h)[1]["email"] for h in (11, 13, 14)], ["record_unreadable"] * 3)
        self.assertEqual(self.posted, [])

    def test_the_weeks_email_is_kept_as_it_was_built(self):
        self.answers = [503, 200]
        for hour, post in ((8, "failed"), (9, "posted")):
            self.at(hour)
            kept = json.loads((self.record / "restock_weekly_2026-12-28.json").read_text(encoding="utf-8"))
            self.assertEqual((kept["schema"], kept["notice"]), (rl.RECORD_SCHEMA, self.posted[-1]["event"]["notices"][0]))
            self.assertEqual(kept["post"] == "posted", post == "posted")

    def test_the_record_keeps_twelve_weeks(self):
        for week in range(14):
            self.at(8, day=7 * week)
        self.assertEqual(len(self.state()["weeks"]), 12)


class CommandTests(RestockFolder):
    def setUp(self):
        super().setUp()
        self.example()
        self.publish()
        self.now = MONDAY
        self.config = self.record.parent / "restock_list.local.json"
        self.config.write_text(json.dumps(self.raw_settings()), encoding="utf-8")

    def main(self, *args, **hooks):
        out = io.StringIO()
        hooks = dict(dict(poster=self.poster, fetcher=self.fetcher, cred_reader=lambda t: "FAKE-SECRET"), **hooks)
        with contextlib.redirect_stdout(out):
            code = rl.main([args[0], "--config", str(self.config), *args[1:]], now=MONDAY, **hooks)
        return code, out.getvalue()

    def test_check_posts_and_writes_nothing(self):
        event = self.record.parent / "event.json"
        code, out = self.main("check", "--write-event", str(event))
        self.assertEqual((code, json.loads(out)["outcome"], self.posted), (0, "checked", []))
        self.assertEqual(json.loads(event.read_text(encoding="utf-8"))["schema"], rl.EVENT_SCHEMA)
        self.assertFalse(self.record.exists())
        self.assertEqual(list(self.list_dir.iterdir()), [])

    def test_the_report_is_never_written_inside_the_repository(self):
        code, out = self.main("check", "--write-event", str(ROOT / "event.json"))
        self.assertEqual((code, json.loads(out)["code"]), (2, "event_out_inside_repo"))

    def test_the_line_in_the_task_log_holds_codes_and_counts_only(self):
        for command in (("run",), ("run", "--email"), ("check",)):
            _, out = self.main(*command)
            self.assertNotRegex(out, r"FAKE|Example|LOC-|SECRET|webhook")

    def test_an_unexpected_error_is_one_closed_code(self):
        with unittest.mock.patch.object(rl, "read_stock", side_effect=RuntimeError("C:/private FAKE-1")):
            self.assertEqual(self.main("run"), (3, '{"code":"internal_error","ok":false}\n'))


class SettingsTests(RestockFolder):
    def code(self, **over):
        try:
            rl.parse_settings(self.raw_settings(**over))
        except sw.SettingsError as exc:
            return exc.code
        return None

    def test_values(self):
        self.assertIsNone(self.code())

        def places(**change):
            out = copy.deepcopy(RAW_PLACES)
            out[1].update(change)
            return {"places": out}
        cases = {
            "settings_keys": [dict(extra=1)],
            "settings_schema": [dict(schema="x")],
            "settings_stock_folder_invalid": [dict(stock_folder="relative")],
            "settings_list_folder_invalid": [dict(list_folder="REPLACE")],
            "settings_folder_inside_repo": [dict(record_dir=str(ROOT / "x")), dict(list_folder=str(ROOT / "x"))],
            "settings_max_age_minutes_invalid": [dict(max_age_minutes=5), dict(max_age_minutes=True)],
            "settings_way_days_invalid": [dict(way_days=-1)],
            "settings_consignment_groups_invalid": [dict(consignment_groups="CONSIGN"), dict(consignment_groups=[""])],
            "settings_total_invalid": [dict(total={"label": "x"}), dict(total={"label": "x", "header": "Cost"}),
                                       dict(total={"label": "x" * 31, "header": HEADERS["total"]})],
            "settings_places_invalid": [
                dict(places=[]), dict(places=RAW_PLACES + RAW_PLACES[:1]), places(id="total"), places(id="Shop 1"),
                places(label="x" * 31), places(label="\u767b"), places(header="Margin"), places(header=HEADERS["total"]),
                places(code="REPLACE_WITH_X"), places(code="LOC-MAIN"), places(in_total=1), places(extra=1),
                places(on_the_way=True), dict(places=RAW_PLACES[:1])],
            "settings_send_url_invalid": [dict(send={"webhook_url": "https://example.com/webhook/abcdefgh"}),
                                          dict(levels={"webhook_url": "https://example.com/webhook/abcdefgh"})],
            "settings_send_keys": [dict(levels={"enabled": True})],
            "settings_levels_timeout_invalid": [dict(levels={"timeout_seconds": 500})],
        }
        for code, changes in cases.items():
            for change in changes:
                with self.subTest(code=code, change=str(change)[:90]):
                    self.assertEqual(self.code(**copy.deepcopy(change)), code)

    def test_the_example_is_off_made_up_and_refused_until_filled_in(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertIs(raw["send"]["enabled"], False)
        for place in raw["places"]:
            self.assertTrue(place["code"].startswith("REPLACE_WITH_"), place)
        with self.assertRaises(sw.SettingsError):
            rl.load_settings(EXAMPLE)
        # Left as it is, no private value passes as an answer, the consignment groups included.
        self.assertEqual(self.code(consignment_groups=raw["consignment_groups"]), "settings_consignment_groups_invalid")
        # With the REPLACE values filled in, the example is a good settings file.
        text = json.dumps(raw).replace("REPLACE_WITH_WEBHOOK_PATH", "example-path-0001")
        text = text.replace("REPLACE_WITH_LEVELS_WEBHOOK_PATH", "example-path-0002")
        raw = json.loads(re.sub(r"REPLACE_WITH_FULL_PATH_\w+", lambda m: json.dumps(str(self.record))[1:-1], text))
        filled = json.loads(json.dumps(raw).replace("REPLACE_WITH_", "FAKE-"))
        self.assertEqual(rl.parse_settings(filled)["way_days"], 14)


class InstallerStaticTests(unittest.TestCase):
    def test_hourly_disabled_from_a_pinned_clone(self):
        INSTALLER.read_bytes().decode("ascii")
        code = strip_comments(INSTALLER.read_text(encoding="utf-8"))
        for part in ('[string]$TaskName = "XB-RestockList"', '[string]$TaskPath = "\\XB\\"',
                     'Join-Path $RepoRoot "scripts\\restock_list.py"', "New-ScheduledTaskTrigger -Daily -At $startAt",
                     "(Get-Date).Date.AddMinutes(15)", "-RepetitionInterval (New-TimeSpan -Hours 1)",
                     "-RepetitionDuration (New-TimeSpan -Hours 23 -Minutes 5)", "-StartWhenAvailable", "-Disable",
                     "Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath", "Assert-XbPinnedClone $pinProblem",
                     "-MultipleInstances IgnoreNew", "-LogonType Interactive", "-RunLevel Limited", "check-settings"):
            self.assertIn(part, code)
        for part in ("Enable-ScheduledTask", "Start-ScheduledTask", "-Force"):
            self.assertNotIn(part, code)
        dry = code.index("if ($DryRun)")
        for later in ("Register-ScheduledTask", "Assert-XbPinnedClone"):
            self.assertGreater(code.index(later), dry, later)
        self.assertNotIn("$PSScriptRoot", code[code.index("param("):code.index("$ErrorActionPreference")])


class InstallerPowerShell51Tests(RestockFolder):
    """The installer under Windows PowerShell 5.1 with -DryRun only: nothing is registered."""

    TASK_NAME = "XB restock list installer test (never registered)"

    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("Windows PowerShell 5.1 runs only on Windows")
        super().setUp()
        self.config = self.record.parent / "restock_list.local.json"
        self.config.write_text(json.dumps(self.raw_settings()), encoding="utf-8")

    def run_installer(self, config=None):
        args = [shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                str(INSTALLER), "-PythonExe", sys.executable, "-UserId", "EXAMPLE-PC\\example-user", "-TaskName",
                self.TASK_NAME, "-ConfigPath", str(config or self.config), "-DryRun"]
        done = subprocess.run(args, capture_output=True, text=True, timeout=180, cwd=str(self.record.parent))
        return done.returncode, done.stdout + done.stderr

    def test_dry_run(self):
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        for line in ("Dry run: would register \\XB\\" + self.TASK_NAME + " (disabled)", "Runs every hour at :15",
                     'Settings check: {"ok":true}', "Pinned clone: NO", "Nothing was registered."):
            self.assertIn(line, out)

    def test_example_settings_are_refused_first(self):
        code, out = self.run_installer(EXAMPLE)
        self.assertNotEqual(code, 0, out)
        self.assertIn("settings_stock_folder_invalid", out)
        self.assertNotIn("Dry run:", out)


class RunbookTests(unittest.TestCase):
    def test_the_runbook_names_what_the_job_the_alert_and_the_list_use(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        for word in (*rl.HOLD_CODES, *rl.HELD_PARTS, *rl.REASON_WORDS.values(), *rl.NOTICE_FAULTS, "## A held week",
                     "XB-RestockList", "Reorder Levels - Read", rl.LIST_SCHEMA, rl.LIST_FILE, "run --email", "12:15", "23:15",
                     "live_kinds"):
            self.assertIn(word, text)
        # What a stopped run leaves, and the two cases that surprise: a new place, and an unreadable record.
        for word in ("place_code_unknown", "can_move_now", "half-written", "after goods have moved there", "no alert goes at all"):
            self.assertIn(word, text)
        # One end time, said the same way everywhere (row 95).
        for path in (RUNBOOK, SENDER_RUNBOOK, SCRIPTS / "restock_list.py",
                     ROOT / "n8n-workflows" / "stock_issues_monthly_send.workflow.json"):
            self.assertIn("12:15", path.read_text(encoding="utf-8"), path.name)

    def test_no_private_word_in_the_new_files(self):
        """Real place codes, sheet ids and addresses live in the private settings only."""
        for path in (RUNBOOK, EXAMPLE, INSTALLER, SCRIPTS / "restock_list.py",
                     ROOT / "n8n-workflows" / "reorder_levels_read.workflow.json"):
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.isascii(), path.name)
            self.assertIsNone(re.search(r"\bXB0\d\b|\bHQ\b|\bCSGN\b|\bGIT\b", text), path.name)
            self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@(?!example\.com)[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text), path.name)


if __name__ == "__main__":
    unittest.main()
