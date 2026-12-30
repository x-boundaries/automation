"""Offline tests for the delivery tracker page (dashboards/delivery_tracker/delivery_tracker.html, docs/delivery_tracker.md).

Headless Chrome loads the real page, with the shared modules embedded the way it is published, inside iframes behind
tests/fixtures/delivery_tracker_page_stub.js (a stand-in for claude.ai). The order files come from the real builder in
scripts/autocount_purchase_orders.py, so the page and the hourly file cannot drift apart. Two people saving at the
same moment is played with two real copies of the page on one fake Sheet.

Fake data only; no Google Drive, Google Sheets, Claude or AutoCount access (the web font link may fail offline).
A missing Chrome fails the tests (set XB_CHROME to the browser path if it is not in a standard place).

Screenshots for review: python tests/test_delivery_tracker_page.py --shots <folder>
"""

import base64
import gzip
import html as htmllib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import autocount_purchase_orders as orders  # noqa: E402
from scripts import dashboard_embed  # noqa: E402

PAGE = ROOT / "dashboards" / "delivery_tracker" / "delivery_tracker.html"
STUB = ROOT / "tests" / "fixtures" / "delivery_tracker_page_stub.js"
MODULE = ROOT / "dashboards" / "shared" / "xb_deliveries.js"
RANDOM_PLAY = ROOT / "tests" / "fixtures" / "delivery_tracker_random_play.js"
DOC = ROOT / "docs" / "delivery_tracker.md"

SHEET, OTHER, PICKED = ("FAKEsheet" + n + "0" * 24 for n in ("ONE", "TWO", "PICK"))
HEAD = ["delivery_id", "version", "based_on", "po_key", "po_no", "vendor", "expected_date", "note", "state", "units", "item_rows",
        "saved_by", "saved_at", "data_as_of", "change_id"]
ITEM_HEAD = ["change_id", "delivery_id", "item", "units", "received_at_save"]
NOW = "2026-12-22T15:30:00+08:00"

SIZES = ("S", "M", "L", "XL")
MASTER = {"TEE-%s" % s: {"ItemCode": "TEE-%s" % s, "ItemDescription": "Fake trail tee", "ItemBrand": "FAKE-TRAIL", "StockSize": s,
                         "StockColour": "NAVY"} for s in SIZES}
MASTER.update({"0012": {"ItemCode": "0012", "ItemDescription": "Fake headlamp", "ItemBrand": "FAKE-LIGHT"},
               "POLE-1": {"ItemCode": "POLE-1", "ItemDescription": "Fake trekking pole", "ItemBrand": "FAKE-LIGHT", "StockColour": "RED"}})
# key, number, day, vendor, cancelled, {item: (ordered, received)}
BOOK = [
    (101, "PO-FAKE-01", date(2026, 11, 17), "Example Outdoor Co", 0, {"TEE-S": (10, 0), "TEE-M": (20, 0), "TEE-L": (20, 0), "TEE-XL": (10, 0)}),
    (102, "PO-FAKE-02", date(2026, 12, 1), "Example Outdoor Co", 0, {"TEE-M": (12, 0)}),
    (103, "PO-FAKE-03", date(2026, 12, 3), "Sample Lights Ltd", 0, {"0012": (30, 6), "POLE-1": (8, 0)}),
    (104, "PO-FAKE-04", date(2026, 12, 4), "Sample Lights Ltd", 1, {"POLE-1": (5, 0)}),
]


def order_file(book=BOOK, master=MASTER, receipts=((103, "0012", "PI", date(2026, 12, 18), 6),), unlinked=(), as_of="2026-12-22T15:00:06+08:00"):
    """base64 of the gzip file the hourly export would publish for this fake book."""
    rows = {
        "order_items": [{"PoKey": k, "PoNo": no, "PoDay": day, "VendorName": vendor, "Cancelled": gone, "ItemCode": item,
                         "Ordered": Decimal(q), "Received": Decimal(r), "PoLines": 1}
                        for k, no, day, vendor, gone, lines in book for item, (q, r) in lines.items()],
        "receipts": [{"PoKey": k, "ItemCode": i, "DocKind": kind, "DocDay": day, "Units": Decimal(n)} for k, i, kind, day, n in receipts],
        "unlinked": [{"ItemCode": i, "VendorName": v, "GrDay": day, "Units": Decimal(n), "GrLines": 1} for i, v, day, n in unlinked],
    }
    attributes = orders.analysis.DEFAULT_ANALYSIS["attributes"]
    payload = orders.build(rows, master, lambda code: False, set(), lambda item: orders.analysis.item_attributes(item, attributes),
                           date(2026, 12, 22), 30, 70, {"job": "fake", "run_id": "0" * 32, "as_of_local": as_of, "timezone": "Asia/Singapore"})
    return packed(payload)


def change(delivery, n, key, day, items, by="u-ann", based="", state="active", note="", at="2026-12-10T10:00:00+08:00"):
    """One saved change: (its Deliveries row, its Delivery items rows). items: {code: (units, received then)}."""
    book = next(b for b in BOOK if b[0] == key)
    cid = "c-%s-%d" % (delivery[2:], n)
    return ([delivery, n, based, str(key), book[1], book[3], day, note, state, sum(u for u, _ in items.values()), len(items), by, at,
             "2026-12-10T09:00:06+08:00", cid], [[cid, delivery, i, u, r] for i, (u, r) in items.items()])


def tabs(*changes):
    return {"Deliveries": [HEAD] + [c[0] for c in changes], "Delivery items": [ITEM_HEAD] + [r for c in changes for r in c[1]]}


DEMO = tabs(
    change("d-sea", 1, 101, "2026-12-18", {"TEE-S": (10, 0), "TEE-M": (10, 0)}, note="By sea, first half"),
    change("d-air", 1, 101, "2027-01-08", {"TEE-M": (10, 0), "TEE-L": (12, 0)}, by="u-ben"),
    change("d-lamp", 1, 103, "2027-01-04", {"0012": (30, 0)}, by="u-ben", note="Two cartons"),
    change("d-pole", 1, 103, "", {"POLE-1": (3, 0)}, state="not_coming", note="Colour discontinued"),
    change("d-tee", 1, 102, "2027-01-05", {"TEE-M": (12, 0)}),
    change("d-tee", 2, 102, "2027-01-12", {"TEE-M": (12, 0)}, by="u-ann", based="c-tee-1"),
    change("d-tee", 3, 102, "2027-01-20", {"TEE-M": (6, 0)}, by="u-ben", based="c-tee-1"),
    change("d-gone", 1, 104, "2027-01-04", {"POLE-1": (5, 0)}),
)
ONE = tabs(change("d-one", 1, 101, "2027-01-08", {"TEE-S": (10, 0)}))

FILL = [["click", "[data-add='101']"], ["set", "#fDate", "2027-01-15"]]
EDIT = [["click", "[data-tab=order]"], ["click", "[data-change='d-one']"]]
SAVE = ["click", "#formSave"]
SIX = tabs(change("d-one", 1, 101, "2027-01-08", {"TEE-S": (6, 0)}))
CLASH = tabs(change("d-one", 1, 101, "2027-01-08", {"TEE-S": (10, 0)}), change("d-one", 2, 101, "2027-01-12", {"TEE-S": (10, 0)}, based="c-one-1"),
             change("d-one", 3, 101, "2027-01-20", {"TEE-S": (6, 0)}, by="u-ben", based="c-one-1"))
MARKUP = "<img src=x onerror=\"window.__xss=1\"><b>x</b>"


def packed(payload):
    return base64.b64encode(gzip.compress(json.dumps(payload).encode("utf-8"))).decode("ascii")


def random_worlds():
    """End states of random games, as the page would read them."""
    proc = subprocess.run(["node", str(RANDOM_PLAY), str(MODULE), "400", "1", "10"], capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("the random play failed: " + proc.stderr[-2000:])
    return [{"file": packed(k["file"]), "tabs": k["tabs"]} for k in json.loads(proc.stdout)["kept"]]


def scenarios():
    now, later = order_file(), order_file(
        [(k, no, d, v, c, dict(lines, **({"TEE-S": (10, 4)} if k == 101 else {}))) for k, no, d, v, c, lines in BOOK],
        receipts=((103, "0012", "PI", date(2026, 12, 18), 6), (101, "TEE-S", "GR", date(2026, 12, 22), 4)), as_of="2026-12-22T15:20:06+08:00")
    hostile = [(101, "PO-" + MARKUP, date(2026, 11, 17), "Vendor " + MARKUP, 0, {"TEE-S": (10, 0)})]
    big = {"BIG-%04d" % i: {"ItemCode": "BIG-%04d" % i, "ItemDescription": "Fake item %d" % i} for i in range(650)}
    order = ["click", "[data-tab=order]"]
    plain = {
        "demo": {"tabs": DEMO, "steps": [["shot", "vendor"], order, ["open"], ["shot", "order"], ["click", "[data-tab=history]"]]},
        "add": {"steps": [order, *FILL, ["click", "#pickAll"], ["set", "[data-units='TEE-M']", "15"], ["set", "#fNote", "By air"], SAVE, ["shot", "saved"],
                          ["file", 1], ["click", "#reloadBtn"]], "files": [now, later]},
        "over": {"tabs": ONE, "steps": [order, *FILL, ["click", "#pickAll"], ["set", "[data-units='TEE-M']", "21"], SAVE]},
        "nodate": {"steps": [order, ["click", "[data-add='101']"], ["click", "#pickAll"], SAVE]},
        "drop": {"steps": [order, ["click", "[data-drop='103']"], ["set", "#fNote", "Discontinued"], ["set", "[data-units='POLE-1']", "3"], SAVE]},
        "remove": {"tabs": ONE, "steps": [order, ["click", "[data-remove='d-one']"], ["click", "#askOk"]]},
        "keep": {"tabs": DEMO, "steps": [order, ["click", "[data-keep='c-tee-2']"]]},
        "refused": {"refuse": True, "steps": [order, *FILL, ["click", "#pickAll"], SAVE]},
        "dropanswer": {"dropAnswer": True, "steps": [order, *FILL, ["click", "#pickAll"], SAVE]},
        "nouser": {"noUser": True, "noDownloads": True, "steps": [order]},
        "stale": {"files": [order_file(as_of="2026-12-22T14:00:06+08:00")]},
        "damaged": {"tabs": {"Deliveries": [HEAD, ["d-x", 1, "", "101", "PO-FAKE-01", "V", "8/1/2027", "", "active", 4, 1, "u-ann", NOW, NOW, "c-x"]],
                             "Delivery items": [ITEM_HEAD, ["c-x", "d-x", "TEE-S", 4, 0]]}},
        "escape": {"files": [order_file(hostile, {"TEE-S": dict(MASTER["TEE-S"], ItemDescription=MARKUP)}, receipts=())],
                   "tabs": tabs(change("d-one", 1, 101, "2027-01-08", {"TEE-S": (4, 0)}, by=MARKUP, note=MARKUP)),
                   "steps": [["shot", "vendor"], order, ["open"], ["click", "[data-change='d-one']"], ["click", "#formCancel"], ["shot", "order"], ["click", "[data-tab=history]"]]},
        "big": {"files": [order_file([(101, "PO-FAKE-01", date(2026, 11, 17), "Example Outdoor Co", 0, {c: (2, 0) for c in big})], big, receipts=())],
                "steps": [["shot", "first"], ["click", "#nextPage"], ["click", "#nextPage"], ["shot", "last"], ["set", "#fText", "big-0007"]]},
        "table": {"tabs": DEMO, "files": [order_file(unlinked=[("TEE-L", "Sample Lights Ltd", date(2026, 12, 5), 9)])],
                  "steps": [["choose", "#fVendor", "Example Outdoor Co"], ["shot", "filtered"], ["click", "#view [data-sort='2']"], ["shot", "sorted"], ["click", "#exportBtn"],
                            ["choose", "#fVendor", ""], ["choose", "#fShow", "late"], ["shot", "late"], ["choose", "#fShow", ""]]},
        "nosheet": {"sheets": []}, "twosheets": {"sheets": [SHEET, OTHER]}, "nofolder": {"noFolder": True}, "nomcp": {"noMcp": True},
        "badfile": {"files": [base64.b64encode(b"not gzip").decode()]}, "driveerr": {"driveError": "needs_reauth"},
        "layout": {"tabs": {"Deliveries": [HEAD[1:]], "Delivery items": [ITEM_HEAD]}},
        "picked": {"sheets": [SHEET, OTHER], "steps": [["click", "#pickBtn"], ["set", "#pickInput", "https://docs.google.com/spreadsheets/d/%s/edit" % PICKED], ["click", "#pickForm [type=submit]"]]},
    }
    # A screen opened before the last hourly file: 4 of the TEE-S arrive while it is open.
    old = {
        "old-change": (SIX, [["click", "[data-change='d-one']"], ["file", 1], ["set", "#fDate", "2027-01-20"], SAVE, ["shot", "refused"], SAVE]),
        "old-keep": (CLASH, [["file", 1], ["click", "[data-keep='c-one-2']"], ["shot", "refused"], ["click", "[data-keep='c-one-2']"]]),
        "old-remove": (SIX, [["click", "[data-remove='d-one']"], ["file", 1], ["click", "#askOk"]]),
        "old-add": (tabs(), [*FILL, ["click", "#pickAll"], ["set", "[data-units='TEE-M']", "5"], ["file", 1], SAVE, ["shot", "refused"], SAVE]),
        "old-typed": (tabs(), [*FILL, ["set", "[data-units='TEE-S']", "5"], ["file", 1], SAVE, ["shot", "refused"], SAVE]),
        "old-lost": (SIX, [["click", "[data-change='d-one']"], ["set", "#fDate", "2027-01-20"], SAVE, ["shot", "refused"], SAVE]),
    }
    for name, (rows, steps) in old.items():
        plain[name] = {"files": [now, later], "tabs": rows, "steps": [order, *steps], "loseFirst": name == "old-lost"}
    gap = tabs(change("d-aa", 1, 101, "2027-01-08", {"TEE-S": (10, 0)}), change("d-bb", 1, 102, "2027-01-09", {"TEE-M": (12, 0)}, by="u-ben"))
    for name, tab in (("gap-items", "Delivery items"), ("gap-deliveries", "Deliveries")):
        rows = {k: list(v) for k, v in gap.items()}
        rows[tab].insert(2, [""] * 5)
        plain[name] = {"tabs": rows, "steps": [order, *FILL, ["click", "#pickAll"], SAVE]}
    # 10 ordered, 6 have a date, 4 arrive and the page is loaded again. Then someone enters the other 4.
    fresh, rest = [["file", 1], ["click", "#reloadBtn"], order], [["set", "[data-units='TEE-S']", "4"], SAVE, ["shot", "after"], ["click", "#reloadBtn"]]
    plain["rest-date"] = {"files": [now, later], "tabs": SIX, "steps": [*fresh, *FILL, *rest]}
    plain["rest-drop"] = {"files": [now, later], "tabs": SIX, "steps": [*fresh, ["click", "[data-drop='101']"], ["set", "#fNote", "Discontinued"], *rest]}
    # A form is open, 4 arrive, and an empty row stops the first save. The row is deleted and the person saves again, twice.
    two = tabs(change("d-one", 1, 101, "2027-01-08", {"TEE-S": (6, 0)}), change("d-two", 1, 102, "2027-01-09", {"TEE-M": (12, 0)}, by="u-ben"))
    plain["gap-resend"] = {"files": [now, later], "tabs": two, "steps": [order, ["click", "[data-change='d-one']"], ["file", 1], ["byhand", "Deliveries", 3, 0, 1], ["set", "#fDate", "2027-01-20"],
                           SAVE, ["shot", "gap"], ["byhand", "Deliveries", 3, 1], SAVE, ["shot", "again"], SAVE]}
    plain["deleted"] = {"tabs": two, "steps": [order, ["click", "[data-change='d-one']"], ["byhand", "Deliveries", 2, 1], ["byhand", "Delivery items", 2, 1], ["set", "#fDate", "2027-01-20"], SAVE]}
    # The 4 TEE-S of 8 Jan arrived. Then someone deals with the 5 TEE-M still to come with them.
    mixed = tabs(change("d-one", 1, 101, "2027-01-08", {"TEE-S": (4, 0), "TEE-M": (5, 0)}), change("d-two", 1, 101, "2027-01-20", {"TEE-S": (6, 0)}, by="u-ben"))
    for name, steps in (("later", [["click", "[data-change='d-one']"], ["set", "#fDate", "2027-01-29"], SAVE]),
                        ("fewer", [["click", "[data-change='d-one']"], ["set", "[data-units='TEE-M']", "3"], SAVE]),
                        ("removed", [["click", "[data-remove='d-one']"], ["click", "#askOk"]])):
        plain["part-" + name] = {"files": [later], "tabs": mixed, "steps": [order, *steps, ["shot", "after"], ["click", "#reloadBtn"]]}
    # The same, but the order is cancelled when the entry is removed, and comes back.
    cancelled = order_file([(k, no, d, v, 1 if k == 101 else c, lines) for k, no, d, v, c, lines in BOOK], as_of="2026-12-22T15:20:06+08:00")
    plain["part-cancelled"] = {"files": [later, cancelled], "tabs": mixed, "steps": [
        order, ["file", 1], ["click", "#reloadBtn"], ["click", "[data-remove='d-one']"], ["click", "#askOk"], ["file", 0], ["click", "#reloadBtn"], ["shot", "back"],
        ["click", "[data-check='101|TEE-S']"], ["shot", "asked"], ["click", "#askOk"], ["shot", "checked"], ["click", "[data-tab=history]"]]}
    # The same check, but a colleague changes the units while the question is open.
    fewer = change("d-two", 2, 101, "2027-01-20", {"TEE-S": (1, 4)}, by="u-ben", based="c-two-1")
    plain["asked-late"] = dict(plain["part-cancelled"], steps=[*plain["part-cancelled"]["steps"][:10], ["colleague", {"Deliveries": [fewer[0]], "Delivery items": fewer[1]}], ["click", "#askOk"], order])
    # The receipt of those 4 TEE-S is reversed, then keyed again. In between someone saves for the TEE-M, from a fresh screen or from one opened before.
    book = [(k, no, d, v, c, dict(lines, **({"TEE-S": (10, 0)} if k == 101 else {}))) for k, no, d, v, c, lines in BOOK]
    down, again = order_file(book, as_of="2026-12-22T15:25:06+08:00"), order_file(
        [(k, no, d, v, c, dict(lines, **({"TEE-S": (10, 4)} if k == 101 else {}))) for k, no, d, v, c, lines in BOOK],
        receipts=((103, "0012", "PI", date(2026, 12, 18), 6), (101, "TEE-S", "GR", date(2026, 12, 22), 4)), as_of="2026-12-22T15:28:06+08:00")
    reload, moved = ["click", "#reloadBtn"], [["click", "[data-change='d-one']"], ["set", "#fDate", "2027-01-11"], SAVE]
    back = [["file", 2], reload, ["shot", "again"]]
    for name, steps in (("fresh", [["file", 1], reload, ["click", "[data-change='d-one']"], ["set", "#fDate", "2027-01-12"], SAVE, ["shot", "saved"], *back]),
                        ("open", [["click", "[data-change='d-one']"], ["file", 1], ["set", "#fDate", "2027-01-12"], SAVE, ["shot", "saved"], *back]),
                        ("checked", [["file", 1], reload, ["click", "[data-check='101|TEE-S']"], ["shot", "asked"], ["click", "#askOk"], ["shot", "saved"], *back]),
                        ("units", [["file", 1], reload, ["click", "[data-change='d-one']"], ["click", "[data-pick='TEE-S']"], ["set", "[data-units='TEE-S']", "4"], SAVE, ["shot", "saved"], *back])):
        plain["reversed-" + name] = {"files": [later, down, again], "tabs": mixed, "steps": [order, *moved, *steps]}
    # All 4 TEE-S ordered arrive while the item is off the order and the delivery is changed. No entry holds it, and none can.
    few = {n: [(k, no, d, v, c, {"TEE-M": (20, 0), **({} if n == "off" else {"TEE-S": (4, 4 if n == "back" else 0)})} if k == 101 else lines) for k, no, d, v, c, lines in BOOK] for n in ("on", "off", "back")}
    plain["stuck"] = {"files": [order_file(few["on"]), order_file(few["off"], as_of="2026-12-22T15:20:06+08:00"), order_file(few["back"], as_of="2026-12-22T15:28:06+08:00")],
                      "tabs": tabs(change("d-one", 1, 101, "2027-01-08", {"TEE-S": (4, 0), "TEE-M": (5, 0)})), "steps": [
        ["file", 1], reload, order, ["click", "[data-change='d-one']"], ["click", "#pickNone"], ["set", "[data-units='TEE-M']", "5"], SAVE, ["file", 2], reload, ["shot", "back"],
        ["click", "[data-check='101|TEE-S']"], ["click", "#askOk"]]}
    # Order 101's 20 TEE-M are not coming. 20 then arrive with no order link, and order 102 waits for 12.
    plain["nolink"] = {"files": [now, order_file(unlinked=[("TEE-M", "Example Outdoor Co", date(2026, 12, 22), 20)], as_of="2026-12-22T15:20:06+08:00")], "steps": [order, ["file", 1], reload,
        ["shot", "came"], ["click", "[data-check='101|TEE-M']"], ["click", "#askOk"]],
        "tabs": tabs(change("d-old", 1, 101, "", {"TEE-M": (20, 0)}, state="not_coming", note="Discontinued"), change("d-new", 1, 102, "2026-12-20", {"TEE-M": (12, 0)}))}
    # 8 of 10 are not coming, in two entries. 4 arrive after all. Then one entry's note is changed.
    plain["twodrops"] = {"files": [now, later], "tabs": tabs(change("d-one", 1, 101, "", {"TEE-S": (4, 0)}, state="not_coming", note="Discontinued"),
                                                              change("d-two", 1, 101, "", {"TEE-S": (4, 0)}, state="not_coming", note="Discontinued", by="u-ben")),
                         "steps": [order, ["file", 1], reload, ["shot", "came"], ["click", "[data-change='d-one']"], ["set", "#fNote", "Vendor confirmed"], SAVE]}
    # Faults of the page itself, at the first read, at the check before a save and right after it.
    entry = [order, ["click", "[data-add='101']"], ["set", "#fDate", "2027-01-15"], ["click", "#pickAll"], SAVE]
    for name, what, at, steps in (("load", "all", 1, []), ("check", "all", 2, entry), ("rows", "rows", 2, entry), ("after", "all", 3, entry), ("draw", "draw", 1, []), ("draw-after", "draw", 3, entry),
                                  ("order", "order", 1, [["shot", "first"], order, ["click", "[data-add='103']"], ["set", "#fDate", "2027-01-15"], ["click", "#pickAll"], SAVE]),
                                  ("draw-remove", "draw", 3, [order, ["click", "[data-remove='d-one']"], ["click", "#askOk"]]), ("order-check", "order", 2, entry), ("order-after", "order", 3, entry)):
        plain["fault-" + name] = {"tabs": two, "fault": {"what": what, "from": at}, "steps": steps}
    plain["worlds"] = {"steps": [["worlds", random_worlds()]]}
    landed = change("d-new", 1, 102, "2027-01-09", {"TEE-M": (12, 0)}, by="u-ben")
    plain["between"] = {"between": {"Delivery items": landed[1], "Deliveries": [landed[0]]}, "steps": [["shot", "first"], ["click", "#reloadBtn"]]}
    plain["many"] = {"files": plain["big"]["files"], "steps": [order, *FILL, ["click", "#pickAll"], SAVE]}
    # TEE-S: 3 with no order link, then a linked receipt. 0012: an invoice for 6, then a goods receipt.
    plain["kinds"] = {"files": [order_file(
        [(k, no, d, v, c, dict(lines, **({"TEE-S": (10, 2)} if k == 101 else {"0012": (30, 8)} if k == 103 else {}))) for k, no, d, v, c, lines in BOOK],
        receipts=((101, "TEE-S", "GR", date(2026, 12, 20), 2), (103, "0012", "PI", date(2026, 12, 18), 6), (103, "0012", "GR", date(2026, 12, 21), 2)),
        unlinked=[("TEE-S", "Example Outdoor Co", date(2026, 12, 5), 3)])], "steps": [order, ["open"], ["click", "#exportBtn"]]}
    # Two real pages on one Sheet. "meet" holds each page's first row until the other page has also read and checked.
    for name, me in (("a", "u-ann"), ("b", "u-ben")):
        units = "7" if name == "a" else "8"
        plain["race-edit-" + name] = {"group": "edit", "me": me, "meet": True, "tabs": ONE,
                                      "steps": [*EDIT, ["set", "[data-units='TEE-S']", units], SAVE, ["shot", "after"], ["meet", "end"], ["click", "#reloadBtn"]]}
        plain["race-add-" + name] = {"group": "add", "me": me, "meet": True, "steps": [order, *FILL, ["click", "#pickAll"], SAVE, ["shot", "after"], ["meet", "end"], ["click", "#reloadBtn"]]}
        drop = [["click", "[data-drop='103']"], ["set", "#fNote", "Discontinued"]]
        for group, enter in (("mix", drop if name == "b" else [["click", "[data-add='103']"], ["set", "#fDate", "2027-01-15"]]), ("drops", drop)):
            plain["race-%s-%s" % (group, name)] = {"group": group, "me": me, "meet": True, "steps": [
                order, *enter, ["click", "#pickAll"], SAVE, ["shot", "after"], ["meet", "end"], ["click", "#reloadBtn"]]}
        mine = [["meet", "opened"], ["set", "[data-units='TEE-S']", units], SAVE, ["meet", "first saved"]] if name == "a" else \
            [["meet", "opened"], ["meet", "first saved"], ["set", "[data-units='TEE-S']", units], SAVE, ["shot", "refused"], ["click", "#loadTheirs"], ["shot", "theirs"], SAVE]
        plain["turns-" + name] = {"group": "turns", "me": me, "tabs": ONE, "steps": EDIT + mine}
    return {k: dict({"now": NOW, "files": [now], "sheets": [SHEET], "tabs": tabs(), "steps": []}, **v) for k, v in plain.items()}


SCENARIOS = scenarios()
PHONE = ("demo", "over")
RUNNER = """<!doctype html><meta charset="utf-8"><body style="margin:0"><pre id="out">pending</pre><script>
var PAGE = %s, STUB = %s, FRAMES = %s, frames = [];
FRAMES.forEach(function (f) {
  var el = document.createElement("iframe");
  el.style.cssText = "display:block;border:0;width:" + f[1] + "px;height:1600px";
  el.srcdoc = "<script>window.__XD = " + JSON.stringify(f[2]).replace(/</g, "\\\\u003c") + ";<\\/script><script>" + STUB + "<\\/script>" + PAGE;
  document.body.appendChild(el);
  frames.push(el);
});
var started = Date.now();
(function poll() {
  var all = frames.every(function (el) { try { return el.contentWindow.__xd_done; } catch (e) { return false; } });
  if (!all && Date.now() - started < 60000) return setTimeout(poll, 50);
  document.getElementById("out").textContent = JSON.stringify(frames.map(function (el, i) {
    var r = null; try { r = el.contentWindow.__xd_result || null; } catch (e) { r = { error: String(e) }; }
    return { scenario: FRAMES[i][0], width: FRAMES[i][1], result: r };
  }));
})();
</script>"""


def find_chrome():
    env = os.environ.get("XB_CHROME")
    if env and Path(env).is_file():
        return env
    for name in ("chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if Path(p).is_file():
            return p
    raise AssertionError("Google Chrome or Chromium is required for the page tests; set XB_CHROME to its path")


def chrome_cmd(tmp, name, *extra):
    cmd = [find_chrome(), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
           "--hide-scrollbars", "--user-data-dir=" + str(Path(tmp) / ("profile-" + name)), *extra]
    if sys.platform.startswith("linux"):
        cmd.insert(1, "--no-sandbox")
    return cmd


def js_string(text):
    return json.dumps(text).replace("</", "<\\/")  # also safe inside an inline <script>


def built_page():
    page, report = dashboard_embed.embed(PAGE.read_text(encoding="utf-8"))
    if len(report) != 5:
        raise AssertionError("the page must embed the shared headings and four modules, got %r" % (report,))
    return page


def run_chrome(tmp, frames):
    runner = Path(tmp) / "runner.html"
    runner.write_text(RUNNER % (js_string(built_page()), js_string(STUB.read_text(encoding="utf-8")),
                                js_string([[n, w, SCENARIOS[n]] for n, w in frames])), encoding="utf-8")
    cmd = chrome_cmd(tmp, "runner", "--window-size=1500,1200", "--virtual-time-budget=60000", "--dump-dom", runner.as_uri())
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
    start = proc.stdout.find('<pre id="out">')
    end = proc.stdout.find("</pre>", start)
    text = htmllib.unescape(proc.stdout[start + len('<pre id="out">'):end]) if start >= 0 and end >= 0 else ""
    if text in ("", "pending"):
        raise AssertionError("the pages did not finish in Chrome; stderr: " + proc.stderr[-2000:])
    return json.loads(text)


class PageContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")

    def test_sheet_columns_are_the_ones_in_the_runbook(self):
        module, doc = MODULE.read_text(encoding="utf-8"), DOC.read_text(encoding="utf-8")
        for name, headers in (("DELIVERY_HEADERS", HEAD), ("ITEM_HEADERS", ITEM_HEAD)):
            self.assertEqual(re.findall(r'"([a-z_]+)"', re.search(name + r" = \[(.*?)\];", module, re.S).group(1)), headers)
            self.assertIn("\t".join(headers), doc)
        for text in ("Expected deliveries", "Deliveries", "Delivery items", "AC2 Stock Balance (daily)", orders.FILE_NAME):
            self.assertIn("'" + text + "'", self.page)
            self.assertIn("`" + text + "`", doc)

    def test_page_holds_no_id_and_only_reads_or_adds_rows(self):
        self.assertEqual(re.findall(r"[A-Za-z0-9_-]{25,}", re.sub(r"https?://\S+", "", self.page)), [])
        self.assertEqual(set(re.findall(r"call\(DRIVE, '([a-z_]+)'", self.page)), {"search_files", "download_file_content"})
        shared = (ROOT / "dashboards" / "shared" / "xb_sheet.js").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'"([a-z]+_[a-z_]+)"', shared)) & {"get_values", "append_values", "update_values", "batch_clear_values", "update_spreadsheet", "insert_dimension"}, {"get_values", "append_values"})
        self.assertEqual(re.findall(r"\w*callTool\w*|\w+_values", self.page), [], "the Sheet is reached through the shared part only")
        self.assertNotIn("innerHTML", self.page)
        self.assertNotIn("window.confirm(", self.page)


class PageInChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        frames = [(n, 1400) for n in SCENARIOS] + [(n, 375) for n in PHONE]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            got = run_chrome(tmp, frames)
        cls.r = {}
        for f in got:
            res = f["result"]
            if res is None or res.get("error"):
                raise AssertionError("%s @ %dpx: %s" % (f["scenario"], f["width"], res and res["error"]))
            cls.r[f["scenario"], f["width"]] = res

    def one(self, name, width=1400):
        return self.r[name, width]

    def appends(self, name):
        return [c["input"] for c in self.one(name)["calls"] if c["tool"] == "append_values"]

    # ---- two people at once
    def test_two_people_changing_one_delivery_in_the_same_moment_keep_both_and_see_it(self):
        a, b = self.one("race-edit-a"), self.one("race-edit-b")
        self.assertEqual(len(a["tabs"]["Deliveries"]), 4, "header, the first entry and both changes")
        self.assertEqual({(r[1], r[2], r[9]) for r in a["tabs"]["Deliveries"][2:]}, {(2, "c-one-1", 7), (2, "c-one-1", 8)})
        self.assertIn("Two changes at once.", a["shots"]["after"]["notices"] + b["shots"]["after"]["notices"])
        for page in (a, b):
            (clash,) = page["clash"]
            self.assertIn("Two changes at once.", clash)
            self.assertRegex(clash, r"Ann Example.*7 units")
            self.assertRegex(clash, r"Ben Example.*8 units")

    def test_two_people_dating_the_same_units_in_the_same_moment_are_told(self):
        a, b = self.one("race-add-a"), self.one("race-add-b")
        self.assertEqual(len(a["tabs"]["Deliveries"]), 3, "nothing is lost")
        self.assertIn("now cover more than is still open", a["shots"]["after"]["notices"] + b["shots"]["after"]["notices"])
        for page in (a, b):
            self.assertIn("Entries cover more than is still open: check", page["view"])

    def test_dating_or_dropping_units_someone_else_drops_in_the_same_moment_is_flagged(self):
        for group in ("mix", "drops"):
            a, b = self.one("race-%s-a" % group), self.one("race-%s-b" % group)
            with self.subTest(group):
                self.assertEqual(len(a["tabs"]["Deliveries"]), 3, "nothing is lost")
                self.assertIn("cover more than is still open", a["shots"]["after"]["notices"] + b["shots"]["after"]["notices"])
                for page in (a, b):
                    self.assertIn("cover more than is still open: check", page["view"])

    # ---- a screen from before the last hourly file
    def test_an_old_screen_never_puts_arrived_units_back(self):
        for name, now in (("old-change", ["d-one", 2, 2]), ("old-lost", ["d-one", 2, 2]), ("old-keep", ["d-one", 4, 6])):
            r = self.one(name)
            with self.subTest(name):
                refused, row = r["shots"]["refused"], r["tabs"]["Deliveries"][-1]
                told = (refused["form"] or {"err": refused["notices"]})["err"]
                self.assertIn("TEE-S: received was 0, now 4", told)
                self.assertEqual([row[0], row[1], row[9]], now, "the second save, with the new count shown")
                self.assertEqual(r["tabs"]["Delivery items"][-1][2:], ["TEE-S", now[2], 4])
                self.assertIn("%d units to come, 4 arrived" % now[2], r["deliveries"][0])
        self.assertEqual(self.one("old-change")["shots"]["refused"]["form"]["count"], "1 item picked, 2 units")
        r = self.one("old-remove")
        self.assertIn("to come on this delivery was 6, now 2", r["notices"])
        self.assertEqual(len(r["tabs"]["Deliveries"]), 2, "the dialog said 6 units, so nothing is removed yet")

    def test_a_new_delivery_from_an_old_screen_is_checked_too(self):
        for name, count, saved in (("old-add", "4 items picked, 41 units", {"TEE-S": 6, "TEE-M": 5, "TEE-L": 20, "TEE-XL": 10}), ("old-typed", "1 item picked, 5 units", {"TEE-S": 5})):
            r = self.one(name)
            with self.subTest(name):
                self.assertIn("TEE-S: received was 0, now 4", r["shots"]["refused"]["form"]["err"])
                self.assertEqual(r["shots"]["refused"]["form"]["count"], count)
                self.assertEqual({i[2]: i[3] for i in r["tabs"]["Delivery items"][1:]}, saved)

    def test_a_save_sent_again_after_an_empty_row_was_deleted_does_not_put_arrived_units_back(self):
        r = self.one("gap-resend")
        self.assertIn("Deliveries row 3 is empty", r["shots"]["gap"]["form"]["err"])
        again = r["shots"]["again"]
        self.assertIn("TEE-S: received was 0, now 4; to come on this delivery was 6, now 2", again["form"]["err"])
        self.assertEqual(again["form"]["count"], "1 item picked, 2 units")
        self.assertEqual([row[9] for row in r["tabs"]["Deliveries"][1:]], [6, 12, 2], "only the save with the new count is there")
        self.assertIn("20 Jan 2027 Part arrived 2 units to come, 4 arrived", r["deliveries"])

    # ---- nothing stops the page for everyone
    def test_the_rest_of_a_part_arrived_item_can_be_entered(self):
        for name, tiles in (("rest-date", ["100", "6", "94", "0", "0"]), ("rest-drop", ["100", "2", "94", "0", "4"])):
            r = self.one(name)
            with self.subTest(name):
                self.assertIn("Saved.", r["shots"]["after"]["notices"])
                self.assertEqual((r["phase"], r["msg"], r["tiles"]), ("ready", "", tiles))
                self.assertIn("8 Jan 2027 Part arrived 2 units to come, 4 arrived", r["deliveries"])

    def test_arrived_units_stay_with_their_delivery_when_the_rest_is_changed(self):
        other = "20 Jan 2027 Upcoming 6 units to come"
        for name, said, tiles, deliveries in (("later", "Saved.", ["100", "11", "89", "0", "0"], [other, "29 Jan 2027 Part arrived 5 units to come, 4 arrived"]),
                                              ("fewer", "Saved.", ["100", "9", "91", "0", "0"], ["8 Jan 2027 Part arrived 3 units to come, 4 arrived", other]),
                                              ("removed", "Removed.", ["100", "6", "94", "0", "0"], ["8 Jan 2027 Removed 4 arrived on 22 Dec 2026", other])):
            r = self.one("part-" + name)
            with self.subTest(name):
                self.assertIn(said, r["shots"]["after"]["notices"])
                self.assertEqual((r["shots"]["after"]["deliveries"], r["deliveries"], r["tiles"]), (deliveries, deliveries, tiles))

    def test_an_entry_removed_while_its_order_was_cancelled_asks_for_a_check_when_the_order_is_back(self):
        r = self.one("part-cancelled")
        self.assertIn("Goods arrived, but it is not clear for which entry: check", r["shots"]["back"]["view"])
        self.assertIn("TEE-S on PO-FAKE-01: 4 of 10 received, 2 with a date, 4 with no date yet, 0 not coming.", r["shots"]["asked"]["ask"])
        self.assertIn("Marked as checked.", r["shots"]["checked"]["notices"])
        self.assertNotIn("not clear for which entry", r["shots"]["checked"]["view"])
        self.assertIn("Ann Example Marked as checked PO-FAKE-01 Example Outdoor Co TEE-S", r["rows"][0])

    REVERSED = "TEE-S: Receipt reversed in AutoCount: check"

    def test_a_save_for_another_item_keeps_the_reversed_check_and_the_receipt_keyed_again_right(self):
        for name in ("fresh", "open"):
            r = self.one("reversed-" + name)
            with self.subTest(name):
                self.assertIn("Saved.", r["shots"]["saved"]["notices"])
                self.assertIn(self.REVERSED, r["shots"]["saved"]["view"])
                self.assertNotIn(self.REVERSED, r["shots"]["again"]["view"])
                self.assertEqual(r["shots"]["again"]["deliveries"], ["12 Jan 2027 Part arrived 5 units to come, 4 arrived", "20 Jan 2027 Upcoming 6 units to come"])

    def test_settling_a_reversed_receipt_leaves_the_receipt_keyed_again_right(self):
        asked = self.one("reversed-checked")["shots"]["asked"]["ask"]
        self.assertIn("If the receipt is keyed again, it counts where it did before.", asked)
        for name, said, first in (("checked", "Marked as checked.", "5 units to come, 4 arrived"), ("units", "Saved.", "9 units to come")):
            r = self.one("reversed-" + name)
            with self.subTest(name):
                self.assertIn(said, r["shots"]["saved"]["notices"])
                self.assertNotIn(self.REVERSED, r["shots"]["saved"]["view"])
                self.assertEqual([d.split(" ", 3)[3].replace("Part arrived ", "").replace("Upcoming ", "") for d in r["shots"]["saved"]["deliveries"]], [first, "6 units to come"])
                self.assertEqual(r["deliveries"], ["11 Jan 2027 Part arrived 5 units to come, 4 arrived", "20 Jan 2027 Upcoming 6 units to come"])
                self.assertNotIn(self.REVERSED, r["view"])

    def test_counts_that_changed_after_the_question_cannot_be_confirmed(self):
        r = self.one("asked-late")
        self.assertIn("2 with a date, 4 with no date yet", r["shots"]["asked"]["ask"])
        self.assertIn("Nothing was saved.", r["notices"])
        self.assertIn("with a date was 2, now 1; with no date yet was 4, now 5", r["notices"])
        self.assertIn("not clear for which entry", r["view"])

    def test_the_check_of_an_item_no_entry_holds_can_be_cleared(self):
        r = self.one("stuck")
        self.assertIn("TEE-S: Goods arrived, but it is not clear for which entry: check", r["shots"]["back"]["view"])
        self.assertIn("Marked as checked.", r["notices"])
        self.assertNotIn("not clear for which entry", r["view"])

    def test_a_receipt_with_no_link_on_units_not_coming_asks_for_a_check_on_both_orders(self):
        r = self.one("nolink")
        here, there = "TEE-M: Goods with no order link used up units marked as not coming here", "TEE-M: Goods with no order link were counted on another order"
        self.assertIn(here, r["shots"]["came"]["view"])
        self.assertIn(there, r["shots"]["came"]["view"])
        self.assertIn("20 Dec 2026 Late 2 days 12 units to come", r["shots"]["came"]["deliveries"], "nothing moved to the later order")
        self.assertIn("Marked as checked.", r["notices"])
        for text in (here, there):
            self.assertNotIn(text, r["view"])

    def test_not_coming_units_that_came_after_all_blame_nobody(self):
        r = self.one("twodrops")
        self.assertEqual((r["shots"]["came"]["tiles"][4], r["tiles"][4]), ("6", "6"))
        self.assertIn("Saved.", r["notices"])
        for snap in (r["shots"]["came"], r):
            self.assertNotIn("cover more than is still open", snap["view"] + snap["notices"])

    def test_every_view_and_form_opens_on_randomly_played_sheets(self):
        worlds = self.one("worlds")["worlds"]
        self.assertEqual(len(worlds), 40)
        for n, w in enumerate(worlds):
            with self.subTest(n):
                self.assertEqual((w["phase"], w["msg"], len(w["views"])), ("ready", "", 3))
                self.assertNotIn("left out", w["notices"].replace("They are left out here.", ""))
        self.assertGreater(sum(w["forms"] for w in worlds), 100)

    def test_nothing_fails_unseen(self):
        for key, r in self.r.items():
            with self.subTest(key):
                self.assertEqual(r["broken"], [])

    def test_a_fault_of_the_page_is_never_called_a_connection_problem(self):
        fault = "The page could not work out the counts."
        for name in ("fault-load", "fault-draw"):
            r = self.one(name)
            with self.subTest(name):
                self.assertEqual((r["phase"], r["work"]), ("stopped", False))
                self.assertIn(fault, r["msg"])
                self.assertIn("Code: page_fault", r["msg"])
                self.assertIn("Tell the automation owner", r["msg"])
        check, after, drawn = self.one("fault-check"), self.one("fault-after"), self.one("fault-draw-after")
        self.assertIn("nothing was saved. " + fault, check["form"]["err"])
        self.assertEqual(self.appends("fault-check"), [])
        self.assertIn("Nothing was saved. " + fault, self.one("fault-rows")["form"]["err"], "it must not say that it was sent")
        self.assertEqual(self.appends("fault-rows"), [])
        self.assertIn("The save was sent, but could not be checked. " + fault, after["notices"])
        self.assertIn("The save was sent, but could not be checked. " + fault, drawn["form"]["err"])
        self.assertIn("The save was sent, but could not be checked. " + fault, self.one("fault-draw-remove")["notices"])
        self.assertEqual((len(self.appends("fault-after")), len(self.appends("fault-draw-after"))), (2, 2))
        for name in ("load", "check", "after", "draw", "draw-after", "draw-remove"):
            r = self.one("fault-" + name)
            self.assertNotIn("could not be reached", r["msg"] + r["notices"] + (r["form"] or {"err": ""})["err"])

    def test_a_fault_in_one_order_leaves_the_others_in_use(self):
        r = self.one("fault-order")
        first = r["shots"]["first"]
        self.assertEqual((first["phase"], first["tiles"][:2]), ("ready", ["44", "12"]))
        self.assertIn("1 order is left out: the page could not work out its counts.", first["notices"])
        self.assertIn("PO-FAKE-01 · Example Outdoor Co", first["notices"])
        self.assertIn("Saved.", r["notices"])
        self.assertEqual(r["tiles"][:2], ["44", "44"])
        refused, after = self.one("fault-order-check"), self.one("fault-order-after")
        self.assertIn("The page could not work out the counts of this order", refused["form"]["err"])
        self.assertEqual(self.appends("fault-order-check"), [])
        self.assertIn("The save was sent, but the page could not work out the counts of this order", after["notices"])
        self.assertNotIn("Not saved", after["notices"])

    def test_a_delivery_deleted_from_the_sheet_by_hand_is_refused_in_the_form(self):
        r = self.one("deleted")
        self.assertIn("This delivery is no longer in the Sheet", r["form"]["err"])
        self.assertEqual(self.appends("deleted"), [])

    # ---- the Sheet
    def test_nothing_is_saved_while_a_tab_has_an_empty_row_above_data(self):
        for name, tab in (("gap-items", "Delivery items"), ("gap-deliveries", "Deliveries")):
            r = self.one(name)
            with self.subTest(tab):
                self.assertEqual(self.appends(name), [])
                self.assertIn(tab + " row 3 is empty", r["form"]["err"])
                self.assertIn(tab + " row 3 is empty", r["notices"])

    def test_a_colleagues_save_landing_while_the_page_reads_is_not_called_damaged(self):
        r = self.one("between")
        self.assertEqual((r["shots"]["first"]["notices"], r["shots"]["first"]["tiles"][1], r["tiles"][1]), ("", "0", "12"))

    def test_a_large_order_is_written_in_parts_and_in_full(self):
        r = self.one("many")
        self.assertEqual([len(a["values"]) for a in self.appends("many")], [500, 150, 1])
        self.assertEqual((len(r["tabs"]["Delivery items"]), r["tabs"]["Deliveries"][-1][10], r["tiles"][1]), (651, 650, "1,300"))
        self.assertIn("Saved.", r["notices"])

    def test_the_second_person_is_refused_shown_the_newer_version_and_can_go_on_from_it(self):
        b = self.one("turns-b")
        refused = b["shots"]["refused"]["form"]
        self.assertIn("Someone changed this delivery after you opened it. Nothing was saved.", refused["err"])
        self.assertIn("8 Jan 2027, 7 units, saved by Ann Example", refused["err"])
        self.assertEqual(b["shots"]["theirs"]["form"]["count"], "1 item picked, 7 units")
        rows = b["tabs"]["Deliveries"]
        self.assertEqual([(r[1], r[9], r[11]) for r in rows[1:]], [(1, 10, "u-ann"), (2, 7, "u-ann"), (3, 7, "u-ben")])
        self.assertEqual(rows[3][2], rows[2][14])

    # ---- entering
    def test_add_a_delivery_for_every_item_with_no_date_then_a_receipt_comes_off_it(self):
        r = self.one("add")
        self.assertEqual([a["range"] for a in self.appends("add")], ["'Delivery items'!A1", "'Deliveries'!A1"], "the delivery row goes last")
        row = dict(zip(HEAD, r["tabs"]["Deliveries"][1]))
        self.assertEqual([row[k] for k in ("version", "po_key", "po_no", "vendor", "expected_date", "note", "state", "units", "item_rows", "saved_by")],
                         [1, "101", "PO-FAKE-01", "Example Outdoor Co", "2027-01-15", "By air", "active", 55, 4, "u-ann"])
        self.assertEqual({i[2]: i[3] for i in r["tabs"]["Delivery items"][1:]}, {"TEE-S": 10, "TEE-M": 15, "TEE-L": 20, "TEE-XL": 10})
        saved = r["shots"]["saved"]
        self.assertIn("Saved.", saved["notices"])
        self.assertEqual(saved["tiles"], ["104", "55", "49", "0", "0"])
        self.assertIsNone(saved["form"])
        self.assertEqual(r["tiles"], ["100", "51", "49", "0", "0"])
        self.assertIn("15 Jan 2027 Part arrived 51 units to come, 4 arrived", r["deliveries"])

    def test_more_units_than_open_and_a_missing_date_are_refused_in_the_form(self):
        r = self.one("over")
        self.assertIn("More units than are still open without a date. TEE-M: 21 entered, 20 can still be dated", r["form"]["err"])
        self.assertNotIn("TEE-S", [p[0] for p in r["form"]["picks"]], "all ten already have a date")
        self.assertIn("Pick the expected date.", self.one("nodate")["form"]["err"])
        self.assertEqual(self.appends("over") + self.appends("nodate"), [])

    def test_not_coming_remove_and_pick_a_version(self):
        self.assertEqual(self.one("drop")["tiles"], ["104", "0", "101", "0", "3"])
        self.assertEqual(self.one("remove")["tiles"], ["104", "0", "104", "0", "0"])
        self.assertEqual(self.one("remove")["tabs"]["Deliveries"][2][8], "removed")
        keep = self.one("keep")
        self.assertEqual((keep["clash"], keep["tabs"]["Deliveries"][-1][2], keep["tabs"]["Deliveries"][-1][6]), ([], "c-tee-2 c-tee-3", "2027-01-12"))

    def test_a_save_google_refuses_turns_saving_off_and_keeps_the_form(self):
        r = self.one("refused")
        self.assertIn("Not saved.", r["form"]["err"])
        self.assertIn("You can look, but not save.", r["notices"])
        self.assertEqual(len(self.appends("refused")), 1)
        self.assertEqual(r["writes"], 0)

    def test_a_save_whose_answer_is_lost_is_checked_and_never_repeated(self):
        r = self.one("dropanswer")
        self.assertIn("Saved.", r["notices"])
        self.assertEqual((len(self.appends("dropanswer")), len(r["tabs"]["Deliveries"])), (2, 2))

    def test_without_a_name_the_page_only_shows(self):
        r = self.one("nouser")
        self.assertIn("You can look, but not save.", r["notices"])
        self.assertEqual((r["writes"], r["exportShown"], r["tiles"][0]), (0, False, "104"))

    # ---- showing
    def test_the_three_views(self):
        for width in (1400, 375):
            r = self.one("demo", width)
            with self.subTest(width):
                self.assertEqual(r["shots"]["vendor"]["tiles"], ["104", "72", "29", "20", "3"])
                self.assertEqual(r["shots"]["vendor"]["heads"], ["Example Outdoor Co", "Sample Lights Ltd"])
                order = r["shots"]["order"]
                self.assertIn("PO-FAKE-01: 20 (20 / 0)", r["shots"]["vendor"]["view"])
                self.assertIn("32 still to arrive · 24 with a date · 5 no date yet · 3 not coming", r["shots"]["vendor"]["view"])
                for text in ("18 Dec 2026 Late 4 days 20 units to come", "8 Jan 2027 Upcoming 22 units to come",
                             "4 Jan 2027 Part arrived 24 units to come, 6 arrived", "Not coming 3 units"):
                    self.assertIn(text, order["deliveries"])
                self.assertIn("Order cancelled or removed in AutoCount", order["view"])
                self.assertIn("last 18 Dec 2026 6 by invoice", order["view"])
                self.assertIn("Saved by Ben Example", order["view"])
                self.assertEqual(len(r["rows"]), 8)

    def test_units_with_no_order_link_and_by_invoice_are_shown_whatever_came_last(self):
        r = self.one("kinds")
        for text in ("last 20 Dec 2026 3 with no order link", "last 21 Dec 2026 6 by invoice", "3 units received with no order link are counted on this order"):
            self.assertIn(text, r["view"])
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(r["saved"]["data"]))) as book:
            sheet = book.read("xl/worksheets/sheet1.xml").decode("utf-8")
        rows = [re.findall(r"<t[^>]*>([^<]*)</t>|<v>([^<]*)</v>", x) for x in re.findall(r"<row .*?</row>", sheet, re.S)]
        rows = [[a or b for a, b in x] for x in rows]
        self.assertEqual(rows[0][-2:], ["Received with no order link", "Received by invoice"])
        tail = {x[2]: x[-2:] for x in rows[1:]}
        self.assertEqual((tail["TEE-S"], tail["0012"]), (["3", "0"], ["0", "6"]))

    def test_phone_and_desktop_layout(self):
        for key, r in self.r.items():
            with self.subTest(key):
                for snap in [r, *r["shots"].values()]:
                    self.assertLessEqual(snap["scrollWidth"], snap["innerWidth"])
                    self.assertEqual(snap["small"], [], "controls under 44px")

    def test_the_heading_of_every_table_stands_on_the_band_of_its_columns(self):
        for width in (1400, 375):
            r = self.one("demo", width)
            self.assertEqual((r["shots"]["vendor"]["bands"], r["bands"]), (2, 1), "a table for each vendor, and the History")
            self.assertEqual([snap["bandless"] for snap in [r, *r["shots"].values()] if snap["bandless"]], [])

    def test_values_are_shown_as_text(self):
        r = self.one("escape")
        for snap in [r, *r["shots"].values()]:
            self.assertEqual((snap["xss"], snap["markup"]), (None, 0))
        self.assertIn("<img src=x", r["shots"]["order"]["view"])
        self.assertIn("Saved by Someone", r["shots"]["order"]["view"])

    def test_a_long_list_is_split_and_found(self):
        r = self.one("big")
        self.assertEqual((len(r["shots"]["first"]["rows"]), len(r["shots"]["last"]["rows"]), len(r["rows"])), (300, 50, 1))
        self.assertIn("Items 1 to 300 of 650", r["shots"]["first"]["pager"])

    def test_filter_sort_and_export_what_is_shown(self):
        r = self.one("table")
        self.assertEqual(r["shots"]["filtered"]["heads"], ["Example Outdoor Co"])
        self.assertEqual([re.match(r"\S+", x).group() for x in r["shots"]["sorted"]["rows"]], ["TEE-S", "TEE-M", "TEE-L", "TEE-XL"], "sizes in size order")
        self.assertEqual(len(r["shots"]["late"]["rows"]), 2)
        self.assertIn("Received with no order", r["view"])
        self.assertEqual(r["saved"]["filename"], "XB Expected deliveries - By vendor - 2026-12-22.xlsx")
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(r["saved"]["data"]))) as book:
            sheet = book.read("xl/worksheets/sheet1.xml").decode("utf-8")
        self.assertEqual(sheet.count("<row "), 5)
        self.assertNotIn("Sample Lights", sheet)

    # ---- stopping
    def test_old_data_and_damaged_rows_are_said_out_loud(self):
        self.assertIn("AutoCount data is old: 22 Dec 2026, 14:00.", self.one("stale")["notices"])
        r = self.one("damaged")
        self.assertIn("Deliveries row 2: the expected date is not a date", r["notices"])
        self.assertEqual(r["tiles"], ["104", "0", "104", "0", "0"])

    def test_the_page_stops_instead_of_guessing(self):
        for name, text in (("nosheet", 'No Sheet called "Expected deliveries" is shared with you.'), ("twosheets", '2 Sheets are called "Expected deliveries".'),
                           ("nofolder", 'The folder "AC2 Stock Balance (daily)" is not in your Google Drive.'), ("nomcp", "This view cannot read the orders."),
                           ("badfile", "The purchase order file is not one this page can read."), ("driveerr", "Google Drive needs to be reconnected."),
                           ("layout", "Row 1 of the Deliveries tab must be: delivery_id,")):
            with self.subTest(name):
                r = self.one(name)
                self.assertEqual((r["phase"], r["work"]), ("stopped", False))
                self.assertIn(text, r["msg"])
        r = self.one("picked")
        self.assertEqual((r["phase"], r["store"]), ("ready", {"xb-deliveries-pick": PICKED}))


def write_screenshots(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    order = [["click", "[data-tab=order]"]]
    shots = [("vendor", [], 1400, 1250), ("order", order, 1400, 2300), ("history", [["click", "[data-tab=history]"]], 1400, 1100),
             ("form", order + FILL + [["click", "#pickAll"]], 1400, 900), ("vendor", [], 375, 2600), ("order", order, 375, 3600),
             ("form", order + FILL + [["click", "#pickAll"]], 375, 812)]
    page, stub = built_page(), STUB.read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for name, steps, width, height in shots:
            scenario = dict(SCENARIOS["demo"], steps=steps)
            inner = "<script>window.__XD = %s;</script><script>%s</script>%s" % (js_string(scenario), stub, page)
            src, target = Path(tmp) / ("%s-%d.html" % (name, width)), out / ("delivery-tracker-%s-%d.png" % (name, width))
            src.write_text('<!doctype html><meta charset="utf-8"><body style="margin:0"><iframe style="border:0;display:block;width:%dpx;height:%dpx" '
                           'srcdoc="%s"></iframe>' % (width, height, htmllib.escape(inner, quote=True)), encoding="utf-8")
            subprocess.run(chrome_cmd(tmp, src.stem, "--window-size=%d,%d" % (width, height), "--virtual-time-budget=10000",
                                      "--screenshot=" + str(target), src.as_uri()), capture_output=True, timeout=120)
            print(target, "written" if target.is_file() else "MISSING")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--shots":
        write_screenshots(sys.argv[2])
    else:
        unittest.main()
