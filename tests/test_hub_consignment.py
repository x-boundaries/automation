"""Offline tests for the Hub's Consignment page rules (dashboards/hub/hub_consignment.js, #197 row 13, slice S2).

The month files are built by the real nightly builder over its fake book (test_autocount_consignment_month.py),
so a change to the file shows here. Node runs the real module, table and Excel code the private page embeds;
Python reads the .xlsx back the way Excel reads its parts. Every vendor, item and unit is made up.
A missing Node runtime fails the tests.
"""

import base64
import copy
import io
import json
import re
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import test_autocount_consignment_month as nightly  # noqa: E402

HUB = ROOT / "dashboards" / "hub"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
ISSUE_WORDS = re.compile(r"issue|SI\b|adjust|late|return|not[ _]sold|write", re.I)

# Each call is [function, args...]. The parsed month is built once per call from its raw file.
DRIVER = r"""
const [C, X, T] = process.argv.slice(1).map((p) => require(p));
let buf = '';
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  const out = JSON.parse(buf).map(([fn, a, b]) => {
    try {
      if (fn === 'export') {
        const m = C.parse(a), v = m.vendors.findIndex((x) => x.name === b);
        return { name: T.fileName([C.exportTitle(m, v)]), b64: Buffer.from(X.build(C.exportBook(m, v))).toString('base64') };
      }
      if (fn === 'book') { const m = C.parse(a); return C.exportBook(m, m.vendors.findIndex((x) => x.name === b)); }
      if (fn === 'snapshot') return C.snapshot(C.parse(a), b);
      return C[fn](a, b);
    } catch (e) { return { error: e.code || String(e.stack) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run(*calls):
    proc = subprocess.run(["node", "-e", DRIVER] + [str(HUB / n) for n in ("hub_consignment.js", "hub_xlsx.js", "hub_tables.js")],
                          input=json.dumps(calls), capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


def one(fn, *args):
    return run([fn, *args])[0]


def sheet(data):
    """(sheet names, rows as lists of text or number) of an .xlsx."""
    book = zipfile.ZipFile(io.BytesIO(data))
    names = [s.get("name") for s in ET.fromstring(book.read("xl/workbook.xml")).iter("{%s}sheet" % NS["m"])]
    rows = []
    for r in ET.fromstring(book.read("xl/worksheets/sheet1.xml")).iter("{%s}row" % NS["m"]):
        row = [None] * 4
        for c in r.findall("m:c", NS):
            inline = c.get("t") == "inlineStr"
            if not inline and c.find("m:v", NS) is None:
                continue                                    # an empty cell has a look and no value
            row["ABCD".index(c.get("r")[0])] = "".join(c.find("m:is", NS).itertext()) if inline else float(c.findtext("m:v", None, NS))
        rows.append(row)
    return names, rows


class HubConsignmentTests(nightly.NightTestCase):
    """December 2026 closed on 1 Jan, January 2027 running to 14 Jan, from the real nightly builder."""

    def setUp(self):
        super().setUp()
        self.items = {c: dict(m) for c, m in nightly.ITEMS.items()}
        for code in ("FAKE-3", "FAKE-9", "FAKE-10"):
            self.items[code] = nightly.master(code)
        book = self.book
        book.pc("Fake Bottles Pte Ltd", ["FAKE-1", "FAKE-2", "FAKE-10", "FAKE-9", "FAKE-TWO"])
        book.pc("Fake Lamps", ["FAKE-3", "FAKE-TWO", "FAKE-XBPC"])
        book.pc("Fake Quiet Vendor", ["FAKE-QUIET"])
        book.move("FAKE-1", "2026-12-03", "IV", -7)
        book.move("FAKE-1", "2026-12-09", "CN", 2)
        book.issue("2026-12-10", "Fake warranty", [("FAKE-1", 3)])
        book.move("FAKE-2", "2026-12-05", "IV", -1)
        book.move("FAKE-2", "2026-12-06", "CN", 2)                 # more came back than was sold
        book.move("FAKE-10", "2026-12-06", "IV", -4)
        book.move("FAKE-9", "2026-12-06", "IV", -1)
        book.move("FAKE-9", "2026-12-07", "CN", 1)                 # nets to nothing
        book.move("FAKE-3", "2026-12-08", "IV", -2.5)
        book.move("FAKE-NOPC", "2026-12-08", "IV", -6)
        book.move("FAKE-TWO", "2026-12-08", "IV", -2)
        book.move("FAKE-XBPC", "2026-12-08", "IV", -1)
        self.ok(self.night(nightly.JAN_1))
        self.december = self.file("consignment", "2026-12")
        book.move("FAKE-1", "2026-12-30", "IV", -5)                # keyed after December closed
        book.move("FAKE-1", "2027-01-05", "IV", -1)
        result = self.ok(self.night(nightly.date(2027, 1, 15)))
        self.january = self.mtd[-1]
        self.manifest = {"files": [{"name": "stock_item_index.json.gz", "schema": "x", "sha256": "0" * 64}] + result.files,
                         "consignment": result.block}

    def vendor(self, model, name):
        return next(v for v in model["vendors"] if v["name"] == name)

    # ---- Which months there are.

    def test_months_come_from_the_manifest_newest_first_and_say_final_or_open(self):
        got = one("months", self.manifest)
        self.assertEqual(got["state"], "ready")
        self.assertEqual([(m["key"], m["month"], m["closed"], m["file"]["name"]) for m in got["months"]],
                         [("mtd", "2027-01", False, "consignment_mtd.json.gz"), ("2026-12", "2026-12", True, "consignment_2026-12.json.gz")])
        self.assertEqual([m["label"] for m in got["months"]], ["Jan 2027 (still open)", "Dec 2026 (final)"])
        self.assertEqual(got["first"], "2026-12")                  # opens on the newest final month
        self.assertFalse(got["failed"])

    def test_no_consignment_files_is_not_ready_yet_never_an_error(self):
        for man in ({"files": []}, {}, {"files": self.manifest["files"][:1], "consignment": None}):
            self.assertEqual(one("months", man), {"state": "not_ready", "months": [], "first": None, "failed": False, "missing": []})

    def test_a_failed_night_keeps_the_closed_months_and_drops_the_open_one(self):
        block = dict(self.manifest["consignment"], status="failed", failure_class="consignment_read_failed", month_to_date=None)
        got = one("months", dict(self.manifest, consignment=block))
        self.assertEqual(([m["key"] for m in got["months"]], got["failed"]), (["2026-12"], True))
        nothing = one("months", {"files": [], "consignment": dict(block, closed_months=[])})
        self.assertEqual((nothing["state"], nothing["failed"]), ("not_ready", True))

    def test_a_lost_private_record_is_never_called_not_ready(self):
        # The builder then lists no month at all, though earlier ones are final. Waiting does not help: only a restore does.
        (self.archive / "consignment_reported" / "2026-12.json").write_text("{", encoding="utf-8")
        result = self.night(nightly.date(2027, 1, 16))
        self.assertEqual((result.block["failure_class"], result.block["closed_months"]), ("consignment_record_failed", []))
        status = dict(result.block, failure_class="consignment_status_failed")
        for block in (result.block, status):
            got = one("months", {"files": result.files, "consignment": block})
            self.assertEqual((got["state"], got["months"], got["first"], got["failed"]), ("needs_restore", [], None, True))

    def test_a_month_file_lost_for_good_says_when_to_tell_the_owner(self):
        # Both copies of a final month's file are gone: the builder lists no month, and no later night puts it right.
        for root in (self.archive, self.drive):
            self.path("consignment", "2026-12", root).unlink()
        result = self.night(nightly.date(2027, 1, 16))
        self.assertEqual((result.block["failure_class"], result.block["closed_months"]), ("consignment_publish_failed", []))
        lost = one("months", {"files": result.files, "consignment": result.block})
        off = one("months", {"files": []})
        self.assertEqual((lost["state"], off["state"]), ("not_ready", "not_ready"))
        words, waiting = run(["notReady", lost], ["notReady", off])
        for text in words.values():
            self.assertRegex(text, r"could not be made.*for two days, tell the owner: .*restoring\.$")
        self.assertRegex(words["page"], "fills in by itself after the next good night")
        for text in waiting.values():                              # not switched on yet: nothing to tell the owner
            self.assertNotRegex(text, "two days|owner")

    def test_final_months_are_listed_newest_first(self):
        self.ok(self.night(nightly.date(2027, 3, 1)))
        result = self.ok(self.night(nightly.date(2027, 3, 2)))
        got = one("months", {"files": result.files, "consignment": result.block})
        self.assertEqual([m["key"] for m in got["months"]], ["mtd", "2027-02", "2027-01", "2026-12"])
        self.assertEqual(got["first"], "2027-02")

    def test_a_damaged_manifest_block_never_stops_the_hub(self):
        for block in ("on", {}, {"status": "published", "closed_months": "2026-12", "month_to_date": 5}, {"status": "published", "closed_months": [7, None]}):
            self.assertEqual(one("months", {"files": [None, {}], "consignment": block})["state"], "not_ready")

    def test_only_the_open_month_so_far(self):
        block = dict(self.manifest["consignment"], closed_months=[])
        got = one("months", dict(self.manifest, consignment=block))
        self.assertEqual(([m["key"] for m in got["months"]], got["first"]), (["mtd"], "mtd"))

    def test_a_closed_month_the_manifest_does_not_list_is_named(self):
        files = [f for f in self.manifest["files"] if f["name"] != "consignment_2026-12.json.gz"]
        self.assertEqual(one("months", dict(self.manifest, files=files))["missing"], ["Dec 2026"])

    # ---- The figures.

    def test_a_vendor_row_adds_up_from_left_to_right(self):
        m = one("parse", self.december)
        self.assertEqual((m["month"], m["label"], m["closed"], m["throughDay"]), ("2026-12", "Dec 2026", True, "2026-12-31"))
        self.assertEqual([v["name"] for v in m["vendors"]], ["Fake Bottles Pte Ltd", "Fake Lamps"])
        self.assertEqual(m["quiet"], ["Fake Quiet Vendor"])
        v = m["vendors"][0]
        # sold is before returns here: the file's own sold already has them taken off
        self.assertEqual([v[k] for k in ("sold", "returned", "issued", "late", "total")], [13, 5, 3, 0, 11])
        items = {i["code"]: [i[k] for k in ("sold", "returned", "issued", "late", "total")] for i in v["items"]}
        self.assertEqual(items, {"FAKE-1": [7, 2, 3, 0, 8], "FAKE-2": [1, 2, 0, 0, -1], "FAKE-9": [1, 1, 0, 0, 0], "FAKE-10": [4, 0, 0, 0, 4]})
        for row in m["vendors"] + [i for x in m["vendors"] for i in x["items"]] + [m["totals"]] + m["toFix"]:
            self.assertEqual(row["sold"] - row["returned"] + row["issued"] + row["late"], row["total"], row)
        self.assertEqual(m["totals"]["total"], 13.5)
        self.assertEqual(v["items"][0]["desc2"], "V-FAKE-1")

    def test_late_units_name_their_month(self):
        m = one("parse", self.january)
        self.assertEqual((m["closed"], m["throughDay"]), (False, "2027-01-14"))
        item = self.vendor(m, "Fake Bottles Pte Ltd")["items"][0]
        self.assertEqual((item["sold"], item["late"], item["total"]), (1, 5, 6))
        self.assertEqual(item["lateFrom"], [{"month": "Dec 2026", "units": 5}])

    def test_items_to_fix_say_why_and_what_to_do(self):
        m = one("parse", self.december)
        got = {f["code"]: f for f in m["toFix"]}
        self.assertEqual({c: (f["reason"], f["total"], f["vendors"]) for c, f in got.items()}, {
            "FAKE-NOPC": ("no_vendor", 6, []), "FAKE-TWO": ("two_vendors", 2, ["Fake Bottles Pte Ltd", "Fake Lamps"]),
            "FAKE-XBPC": ("other_group", 1, ["Fake Lamps"])})
        for f in got.values():
            self.assertTrue(f["why"] and f["fix"], f)
        self.assertEqual(m["toFixUnits"], 9)
        self.assertNotIn("FAKE-NOPC", [i["code"] for v in m["vendors"] for i in v["items"]])

    def test_a_two_vendor_item_says_correct_the_purchase_consignment(self):
        fix = next(f for f in one("parse", self.december)["toFix"] if f["reason"] == "two_vendors")
        self.assertRegex(fix["why"], "two or more vendors")
        self.assertRegex(fix["fix"], "wrong Purchase Consignment")

    def leave(self):
        """FAKE-1 was told to its vendor for December, then a December return is keyed and it leaves consignment."""
        self.book.move("FAKE-1", "2026-12-31", "CN", 2)
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL WHERE ItemCode='FAKE-1'")
        self.items["FAKE-1"] = nightly.master("FAKE-1", group="XB")

    def test_an_item_that_left_consignment_names_the_month_and_is_settled_once(self):
        self.leave()
        seen = []
        for today, month in ((nightly.date(2027, 2, 1), "2027-01"), (nightly.date(2027, 3, 1), "2027-02")):
            self.ok(self.night(today))
            raw = self.file("consignment", month)
            fix = next(f for f in one("parse", raw)["toFix"] if f["code"] == "FAKE-1")
            self.assertEqual(fix["reason"], "not_consignment")
            self.assertRegex(fix["why"], "No longer a consignment item")
            self.assertRegex(fix["fix"], r"by hand, once\..*Dec 2026.*every month.*already settled")
            self.assertIn({"month": "Dec 2026", "units": 3}, fix["lateFrom"])      # 5 keyed late, 2 back
            seen.append(fix["lateFrom"])
            chat = next(f for f in one("snapshot", raw, 0)["items_to_fix"]["list"] if f["item"] == "FAKE-1")
            self.assertEqual((chat["late_from"], chat["what_to_do"]), (fix["lateFrom"], fix["fix"]))
        self.assertGreater(len(seen[1]), len(seen[0]))              # January's own units come up again in February

    def test_an_item_that_left_names_the_vendor_it_was_told_to(self):
        # 2 units come back late, then the item leaves. Its vendor has nothing else in February: not "no units".
        self.book.pc("Fake Solo", ["FAKE-SOLO", "FAKE-SOLO-2"])
        self.items["FAKE-SOLO"] = nightly.master("FAKE-SOLO")
        self.book.move("FAKE-SOLO", "2027-01-08", "IV", -6)
        self.ok(self.night(nightly.date(2027, 2, 1)))
        self.book.move("FAKE-SOLO", "2027-01-30", "CN", 2)
        self.items["FAKE-SOLO"] = nightly.master("FAKE-SOLO", group="XB")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL WHERE ItemCode='FAKE-SOLO'")
        self.ok(self.night(nightly.date(2027, 3, 1)))
        raw = self.file("consignment", "2027-02")
        self.assertIn("Fake Solo", raw["vendors"])
        old = copy.deepcopy(raw)                                   # a file of the export before it named the vendor
        where = old["to_fix_fields"].index("reported_vendor")
        for r in [old["to_fix_fields"]] + old["to_fix"]:
            r.pop(where)
        m, chat, before = run(["parse", raw], ["snapshot", raw, 0], ["parse", old])
        fix = next(f for f in m["toFix"] if f["code"] == "FAKE-SOLO")
        self.assertEqual((fix["total"], fix["vendors"]), (-2, ["Fake Solo"]))
        self.assertRegex(fix["fix"], "settle these units with Fake Solo, the last vendor told about it, by hand, once")
        self.assertNotIn("Fake Solo", m["quiet"])
        self.assertIn("Fake Quiet Vendor", m["quiet"])
        self.assertNotIn("Fake Solo", chat["vendors_with_no_units"])
        line = next(f for f in chat["items_to_fix"]["list"] if f["item"] == "FAKE-SOLO")
        self.assertEqual((line["vendors"], line["what_to_do"]), (["Fake Solo"], fix["fix"]))
        fix = next(f for f in before["toFix"] if f["code"] == "FAKE-SOLO")
        self.assertEqual(fix["vendors"], [])
        self.assertRegex(fix["fix"], "with the vendor by hand, once.*every month")

    def test_a_told_item_now_on_two_vendors_names_those_two(self):
        # FAKE-10 was told to its vendor in December. A second Purchase Consignment is a mistake to correct, not a
        # last vendor to settle with.
        self.book.pc("Fake Second", ["FAKE-10"])
        self.book.move("FAKE-10", "2026-12-28", "IV", -3)
        self.ok(self.night(nightly.date(2027, 1, 20)))
        raw = self.mtd[-1]
        told = next(r for r in self.rows(raw, "to_fix") if r["item"] == "FAKE-10")
        self.assertEqual(told["reported_vendor"], "Fake Bottles Pte Ltd")
        fix = next(f for f in one("parse", raw)["toFix"] if f["code"] == "FAKE-10")
        self.assertEqual((fix["reason"], fix["vendors"]), ("two_vendors", ["Fake Bottles Pte Ltd", "Fake Second"]))
        self.assertEqual((fix["fix"], len(fix["lateFrom"])), ("Correct the wrong Purchase Consignment.", 1))

    def test_an_item_that_left_with_no_earlier_month_has_no_word_of_other_months(self):
        # FAKE-10 leaves in January with 3 units of January alone; December's were told and have not changed.
        self.book.move("FAKE-10", "2027-01-15", "IV", -3)
        self.items["FAKE-10"] = nightly.master("FAKE-10", group="XB")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL WHERE ItemCode='FAKE-10'")
        self.ok(self.night(nightly.date(2027, 1, 20)))
        fix = next(f for f in one("parse", self.mtd[-1])["toFix"] if f["code"] == "FAKE-10")
        self.assertEqual((fix["reason"], fix["total"], fix["lateFrom"]), ("not_consignment", 3, []))
        self.assertRegex(fix["fix"], r"by hand, once\.$")

    def test_late_units_of_an_item_that_left_untold_are_not_said_to_stay_on_the_list(self):
        self.items["FAKE-NEW"] = nightly.master("FAKE-NEW", group="CSGN")
        self.ok(self.night(nightly.date(2027, 1, 16)))
        self.book.move("FAKE-NEW", "2026-12-28", "IV", -5)
        self.items["FAKE-NEW"] = nightly.master("FAKE-NEW", group="XB")
        self.ok(self.night(nightly.date(2027, 1, 17)))
        fix = next(f for f in one("parse", self.mtd[-1])["toFix"] if f["code"] == "FAKE-NEW")
        self.assertEqual((fix["reason"], fix["vendors"], fix["lateFrom"]), ("not_consignment", [], [{"month": "Dec 2026", "units": 5}]))
        self.assertRegex(fix["fix"], r"with the vendor by hand, once\.$")

    def test_an_item_with_no_vendor_or_the_wrong_group_says_what_to_correct(self):
        got = {f["reason"]: f for f in one("parse", self.december)["toFix"]}
        self.assertRegex(got["no_vendor"]["why"], "^No vendor: it is on no Purchase Consignment")
        self.assertRegex(got["no_vendor"]["fix"], "^Key the vendor's Purchase Consignment with this item")
        self.assertRegex(got["other_group"]["why"], "On a Purchase Consignment, but its item group is not a consignment group")
        self.assertRegex(got["other_group"]["fix"], "^Correct the item group, or the Purchase Consignment")

    def test_the_second_vendor_of_a_two_vendor_item_is_not_said_to_have_no_units(self):
        self.book.pc("Fake Second", ["FAKE-TWO"])                  # sorts after both others, with nothing else sold
        self.ok(self.night(nightly.date(2027, 1, 16)))
        self.book.move("FAKE-TWO", "2027-01-15", "IV", -1)
        self.ok(self.night(nightly.date(2027, 1, 17)))
        m = one("parse", self.mtd[-1])
        fix = next(f for f in m["toFix"] if f["code"] == "FAKE-TWO")
        self.assertEqual(fix["vendors"], ["Fake Bottles Pte Ltd", "Fake Lamps", "Fake Second"])
        self.assertEqual(m["quiet"], ["Fake Quiet Vendor"])

    def test_only_an_item_that_left_is_told_to_settle_once(self):
        for f in one("parse", self.january)["toFix"]:
            self.assertNotRegex(f["fix"], "once|every month")
            self.assertEqual(f["lateFrom"], [{"month": "Dec 2026", "units": f["late"]}])

    def test_stock_issues_found_late_are_late_units(self):
        self.book.issue("2026-12-22", "Fake warranty", [("FAKE-3", 4)])
        self.ok(self.night(nightly.date(2027, 1, 16)))
        item = self.vendor(one("parse", self.mtd[-1]), "Fake Lamps")["items"][0]
        self.assertEqual([item[k] for k in ("code", "sold", "issued", "late", "total")], ["FAKE-3", 0, 0, 4, 4])
        self.assertEqual(item["lateFrom"], [{"month": "Dec 2026", "units": 4}])

    def test_a_vendor_with_units_on_items_to_fix_is_not_said_to_have_none(self):
        # Fake Lamps sold only the two-vendor item and the wrong-group item: no row of its own, but not "no units".
        raw = copy.deepcopy(self.december)
        for r in [r for r in raw["rows"] if raw["vendors"][r[0]] == "Fake Lamps"]:
            raw["rows"].remove(r)
            for name, n in zip(raw["fields"][2:], r[2:]):
                raw["counts"][name] -= n
            raw["counts"]["rows"] -= 1
            raw["counts"]["vendors_with_units"] -= 1
        m, chat = run(["parse", raw], ["snapshot", raw, 0])
        self.assertEqual([v["name"] for v in m["vendors"]], ["Fake Bottles Pte Ltd"])
        self.assertEqual((m["quiet"], chat["vendors_with_no_units"]), (["Fake Quiet Vendor"], ["Fake Quiet Vendor"]))

    def test_units_to_check_by_hand_are_listed(self):
        raw = copy.deepcopy(self.december)
        raw["own_stock"] = [[0, 0, "2026-12", 4, 1]]
        raw["counts"]["own_stock_units"] = 5
        raw["vendor_changed"] = [[0, "Fake Old Vendor", "Fake Lamps", 9]]
        m = one("parse", raw)
        code = raw["items"][0][0]
        self.assertEqual(m["ownStock"], [{"code": code, "desc": "Fake bottle 750ml", "vendor": "Fake Bottles Pte Ltd", "month": "Dec 2026", "units": 5}])
        self.assertEqual(m["vendorChanged"], [{"code": code, "desc": "Fake bottle 750ml", "from": "Fake Old Vendor", "to": "Fake Lamps", "units": 9}])

    def test_adjusted_out_units_are_shown_apart_and_never_counted(self):
        self.book.move("FAKE-10", "2027-01-06", "SA", -2)
        self.ok(self.night(nightly.date(2027, 1, 16)))
        m = one("parse", self.mtd[-1])
        self.assertEqual([(a["code"], a["vendor"], a["units"]) for a in m["adjusted"]], [("FAKE-10", "Fake Bottles Pte Ltd", 2)])
        v = self.vendor(m, "Fake Bottles Pte Ltd")
        self.assertEqual(([i["code"] for i in v["items"]], v["total"]), (["FAKE-1"], 6))

    def test_a_file_that_does_not_add_up_or_is_another_kind_is_refused(self):
        def broken(change):
            raw = copy.deepcopy(self.december)
            change(raw)
            return raw
        cases = {
            "another schema": (lambda r: r.update(schema="xb.ac2.other"), "consign_unreadable"),
            "newer version": (lambda r: r.update(schema_version=2), "consign_version"),
            "quantity not its parts": (lambda r: r["rows"][0].__setitem__(8, 99), "consign_unreadable"),
            "a quantity not its parts, though the totals agree": (lambda r: (r["rows"][0].__setitem__(8, r["rows"][0][8] + 1),
                                                                             r["counts"].update(qty=r["counts"]["qty"] + 1)), "consign_unreadable"),
            "a late row with no month": (lambda r: r["late"].append([0, 0, "2026-13", 1, 0]), "consign_unreadable"),
            "a row missing": (lambda r: r["rows"].pop(), "consign_unreadable"),
            "more rows counted than listed": (lambda r: r["counts"].update(rows=r["counts"]["rows"] + 1), "consign_unreadable"),
            "more vendors counted than listed": (lambda r: r["counts"].update(vendors_with_units=9), "consign_unreadable"),
            "an unknown reason": (lambda r: r["to_fix"][0].__setitem__(1, "new_reason"), "consign_unreadable"),
            "a vendor last told that is no name": (lambda r: r["to_fix"][0].__setitem__(r["to_fix_fields"].index("reported_vendor"), 7), "consign_unreadable"),
            "a to-fix row missing": (lambda r: r["to_fix"].pop(), "consign_unreadable"),
            "a total changed": (lambda r: r["counts"].update(sold=1), "consign_unreadable"),
            "no such vendor": (lambda r: r["rows"][0].__setitem__(0, 7), "consign_unreadable"),
            "no such item": (lambda r: r["to_fix"][0].__setitem__(0, 700), "consign_unreadable"),
            "a field gone": (lambda r: r["fields"].__setitem__(8, "quantity"), "consign_unreadable"),
            "a figure that is text": (lambda r: r["rows"][0].__setitem__(2, "5"), "consign_unreadable"),
            "no closed flag": (lambda r: r.pop("month_closed"), "consign_unreadable"),
            "no last day": (lambda r: r.pop("through_day"), "consign_unreadable"),
        }
        got = run(*[["parse", broken(change)] for change, _code in cases.values()])
        self.assertEqual({k: g.get("error") for k, g in zip(cases, got)}, {k: code for k, (_c, code) in cases.items()})

    def test_the_file_must_be_the_month_that_was_picked(self):
        self.assertEqual(run(["parse", self.december, {"month": "2027-01", "closed": False}],
                             ["parse", self.january, {"month": "2027-01", "closed": True}])[1]["error"], "consign_unreadable")
        self.assertEqual(one("parse", self.december, {"month": "2026-12", "closed": True})["month"], "2026-12")

    # ---- The vendor's file.

    def test_the_vendor_file_holds_four_columns_that_vendors_items_and_a_total(self):
        got = one("export", self.december, "Fake Bottles Pte Ltd")
        self.assertEqual(got["name"], "Fake Bottles Pte Ltd Sales Report Dec 2026.xlsx")
        names, rows = sheet(base64.b64decode(got["b64"]))
        self.assertEqual(names, ["Sales Report Dec 2026"])
        self.assertEqual(rows, [
            ["SKU", "Description", "Description 2", "Quantity"],
            ["FAKE-1", "Fake bottle 750ml", "V-FAKE-1", 8],
            ["FAKE-2", "Fake bottle 750ml", "V-FAKE-2", -1],
            ["FAKE-10", "Fake bottle 750ml", "V-FAKE-10", 4],
            ["Total", None, None, 11]])                             # FAKE-9 came to nothing, so it is not in the file

    def test_part_units_keep_their_decimals(self):
        got = one("export", self.december, "Fake Lamps")
        data = base64.b64decode(got["b64"])
        self.assertEqual(sheet(data)[1][1:], [["FAKE-3", "Fake bottle 750ml", "V-FAKE-3", 2.5], ["Total", None, None, 2.5]])
        rows = one("book", self.december, "Fake Lamps")["sheets"][0]["rows"]
        self.assertEqual([r[3]["fmt"] for r in rows], ["#,##0.00", "#,##0.00"])      # "3" on screen for 2.5 would be wrong

    def test_the_vendor_file_never_says_stock_issue_or_names_another_vendor(self):
        got = one("export", self.december, "Fake Bottles Pte Ltd")
        book = zipfile.ZipFile(io.BytesIO(base64.b64decode(got["b64"])))
        words = " ".join([got["name"]] + book.namelist())
        for name in book.namelist():
            body = book.read(name).decode("utf-8")
            words += " " + " ".join(re.findall(r">([^<]+)<", body)) + " " + " ".join(re.findall(r'\bname="([^"]*)"', body))
            self.assertNotIn("<comment", body)
        self.assertIsNone(ISSUE_WORDS.search(words), words)
        self.assertNotIn("Fake Lamps", words)
        self.assertNotRegex(words, r"FAKE-(3|TWO|NOPC|XBPC)\b")

    def test_an_open_month_has_no_vendor_file(self):
        self.assertEqual(run(["export", self.january, "Fake Bottles Pte Ltd"])[0]["error"], "consign_open")

    def test_a_vendor_whose_items_all_come_to_nothing_has_no_file(self):
        raw = copy.deepcopy(self.december)
        for r in raw["rows"]:
            if raw["vendors"][r[0]] == "Fake Lamps":
                raw["counts"]["returned"] += r[2]
                raw["counts"]["sold"] -= r[2]
                raw["counts"]["qty"] -= r[2]
                r[3], r[2], r[8] = r[2], 0, 0
        m, got = run(["parse", raw], ["export", raw, "Fake Lamps"])
        self.assertEqual((self.vendor(m, "Fake Lamps")["lines"], got.get("error")), (0, "consign_empty"))

    def test_the_file_name_keeps_the_month_and_drops_characters_windows_refuses(self):
        raw = copy.deepcopy(self.december)
        raw["vendors"][0] = 'Fake/Bottles: "A" ' + "x" * 200
        name = one("export", raw, raw["vendors"][0])["name"]
        self.assertTrue(name.startswith("Fake Bottles A xx") and name.endswith("x Sales Report Dec 2026.xlsx"), name)
        self.assertLessEqual(len(name), 150)

    # ---- What the chat may read.

    def test_the_chat_snapshot_names_the_period_and_whether_it_is_final(self):
        full, short = run(["snapshot", self.december, 0], ["snapshot", self.december, 4])
        self.assertEqual(full["period"], "Dec 2026, 1 Dec 2026 to 31 Dec 2026")
        self.assertIn("final", full["status"])
        self.assertEqual(full["vendors"][0]["total_units"], 11)
        self.assertEqual(full["items_to_fix"]["units"], 9)
        self.assertEqual(len(full["vendors"][0]["items"]), 4)
        self.assertEqual((len(short["vendors"][0]["items"]), short["vendors"][0]["items_not_listed"]), (0, 4))
        january = one("snapshot", self.january, 0)
        self.assertIn("still open", january["status"])
        self.assertEqual(january["vendors"][0]["items"][0]["late_from"], [{"month": "Dec 2026", "units": 5}])
        self.assertNotIn("late_from", full["vendors"][0]["items"][0])

    def test_a_big_month_still_fits_what_the_chat_may_read(self):
        # The chat refuses a view over 31,000 bytes, so long lists are cut, said so, and every total stays.
        raw = copy.deepcopy(self.december)
        for n in range(600):
            raw["items"].append(["FAKE-BIG-%03d" % n, "Fake item with a fairly long description", "", "", "", "CSGN"])
            at = len(raw["items"]) - 1
            if n % 2:
                raw["rows"].append([0, at, n, 0, 0, 0, 0, 0, n])
                raw["counts"]["rows"] += 1
                raw["counts"]["sold"] += n
                raw["counts"]["qty"] += n
            else:
                raw["to_fix"].append([at, "no_vendor", [], None, n + 1, 0, 0, 0, 0, 0, n + 1])
                raw["counts"]["to_fix_items"] += 1
                raw["counts"]["to_fix_units"] += n + 1
        got, small = run(["snapshot", raw, 0], ["snapshot", self.december, 0])
        self.assertLess(len(json.dumps(got, ensure_ascii=False).encode("utf-8")), 31000)
        v = got["vendors"][0]
        self.assertEqual((v["total_units"], v["items"][0]["item"], v["items"][0]["total_units"]), (11 + 90000, "FAKE-BIG-599", 599))
        self.assertEqual(v["items_not_listed"], 304 - len(v["items"]))
        self.assertEqual(got["items_to_fix"]["not_listed"], 303 - len(got["items_to_fix"]["list"]))
        self.assertEqual((small["vendors"][0]["items_not_listed"], small["items_to_fix"]["not_listed"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
