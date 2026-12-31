"""The sheet reader of the item import (#546 slice sheet-reader), walked as a whole workflow.

It reads a made-up product sheet and AutoCount's made-up item list and leaves the rows file. The file is checked by the item
poster's own code, and the poster itself runs on it over its SQLite book. No n8n, Google or AutoCount is touched; every item,
price and name is invented.
"""

from __future__ import annotations

import base64
import copy
import gzip
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from _item_poster_support import GOOD, NOW, PosterCase, code, row as poster_row, rows  # noqa: E402
from tests import _item_import_support as support  # noqa: E402
from tests._item_import_support import b64, load, mails, subjects, text_of  # noqa: E402

START, BY_HAND = "Every 15 Minutes", "Run Once By Hand"
SETTINGS = {"spreadsheet_id": "made-up-sheet-0001", "sheet_tab": "Example Tab", "rows_folder_id": "rows-folder-0001",
            "item_list_folder_id": "stock-folder-0001", "by_hand_scope": "new"}
READ_AT = "2027-01-11T10:03:00+08:00"
# The sheet's own columns before the AutoCount ones: UOM and Rate are there twice, and other headings may be too.
STAFF = ["Item Name", "Duplicate Check", "PrimarySKU", "Margin", "UOM", "Rate", "Item Name"]
HEADINGS = STAFF + list(rows.HEADINGS)
NUMBERS = ("Rate", "Price", "Cost")


def sheet_row(n=1, item_code=None, **over) -> list:
    """One row as Google hands it out: numbers are numbers."""
    values = {**poster_row(n), "ItemCode": code(n) if item_code is None else item_code, **over}
    cells = [float(values[h]) if h in NUMBERS and h not in over else values[h] for h in rows.HEADINGS]
    return ["Example", "Unique", "x", 0.41, "WRONG-UNIT", 99, ""] + cells


def item_list(*codes, **over) -> dict:
    value = {"schema": "xb.ac2.stock_item_index", "schema_version": 1, "as_of_local": "2027-01-11T10:00:00+08:00",
             "item_fields": ["description", "code", "brand"], "items": [["Example", c, "BRAND-EX"] for c in codes], **over}
    return ["file", {"name": "stock_item_index.json.gz", "folder": SETTINGS["item_list_folder_id"], "content": b64(gzip.compress(json.dumps(value).encode("utf-8")))}]


def sheet(*lines, headings=HEADINGS) -> list:
    return ["set", {"sheet": [list(headings), *copy.deepcopy(list(lines))]}]


def reader(*events, **settings) -> list[dict]:
    return support.play(support.READER, [["at", READ_AT], item_list("AB-999"), *events], {**SETTINGS, **settings}, START)


RUN = ["run", {}]


def content(shot, name="item_rows.json") -> bytes:
    return base64.b64decode(shot["files"][name])


def payload(shot, name="item_rows.json") -> dict:
    return json.loads(content(shot, name))["payload"]


def columns(line: dict) -> dict:
    return dict(zip(rows.HEADINGS, line["values"]))


class ReaderCase(PosterCase):
    """The poster's test bench, so that the poster reads what the workflow wrote."""

    def read_by_poster(self, shot, name="item_rows.json", scope="new"):
        path = self.tmp / name
        path.write_bytes(content(shot, name))
        return rows.read_rows(path, scope)

    def one(self, *events, **settings) -> dict:
        shot = reader(*events, RUN, **settings)[-1]
        self.assertIsNone(shot["stopped_at"], shot["message"])
        self.assertEqual(shot["sent"][-1]["answer"]["outcome"], "saved")
        return shot

    def assert_stopped(self, shot, *words, subject=None):
        """Nothing is written, one alert goes out with these words, and the run ends as failed."""
        self.assertEqual(shot["stopped_at"], "End Run As Failed", shot["steps"])
        self.assertNotIn("item_rows.json", shot["files"])
        (message,) = mails(shot)
        for word in words:
            self.assertIn(word, text_of(message))
        self.assertNotIn("secret detail", text_of(message))
        if subject:
            self.assertEqual(str(message["Subject"]), subject)


class WhatItWrites(ReaderCase):
    def test_the_poster_takes_the_file_as_it_is(self):
        reading = self.read_by_poster(self.one(sheet(sheet_row(1), sheet_row(2))))
        self.assertEqual(reading.read_at, datetime.fromisoformat(READ_AT))
        self.assertEqual([(r.row, dict(r.values)) for r in reading.rows], [(2, poster_row(1)), (3, poster_row(2))])

    def test_a_row_becomes_an_item_after_two_readings_and_a_change_between_them_waits(self):
        self.start()
        first = sheet(sheet_row(1), sheet_row(2))
        changed = sheet(sheet_row(1), sheet_row(2, Price=139.9))
        for (lines, wanted) in ((first, ("WAITING", "WAITING")), (changed, ("CREATED", "WAITING")), (changed, ("CREATED", "CREATED"))):
            at = (self.now - timedelta(minutes=9)).isoformat()
            shot = support.play(support.READER, [["at", at], item_list("AB-999"), lines, RUN], SETTINGS, START)[-1]
            (self.tmp / "queue" / "rows" / "item_rows.json").write_bytes(content(shot))
            self.main("run")
            self.assertEqual((self.status(1)[0], self.status(2)[0]), wanted)
            self.later()
        self.assertEqual(next(e for e in self.audit() if e["event"] == "create_intent" and e["item_code"] == code(2))["fields"]["Price"], "139.9")

    def test_only_codes_autocount_lacks_are_sent_and_every_copy_of_them(self):
        lines = [sheet_row(1), sheet_row(2), sheet_row(item_code="ab-1 "), sheet_row(3), sheet_row(4), sheet_row(3)]
        shot = self.one(item_list(code(2), "AB-1"), sheet(*lines))
        self.assertEqual([(line["row"], line["values"][0]) for line in payload(shot)["rows"]], [(2, code(1)), (5, code(3)), (6, code(4)), (7, code(3))])
        self.assertEqual({line["kind"] for line in payload(shot)["rows"]}, {"new"})

    def test_the_other_rows_go_along_in_short_without_price_and_cost(self):
        shot = self.one(item_list(code(2), "AB-1"), sheet(sheet_row(1), sheet_row(2, UDF_StockSize=42, Cost=61.25), sheet_row(5, item_code="ab-1 ")))
        self.assertEqual(payload(shot)["known_headings"], list(rows.KNOWN_HEADINGS))
        self.assertFalse(set(rows.KNOWN_HEADINGS) & {"Price", "Cost"})
        self.assertEqual([line[:2] for line in payload(shot)["known"]], [[3, code(2)], [4, "ab-1 "]])
        reading = self.read_by_poster(shot)
        self.assertEqual([dict(line.values) for line in reading.known][0], {h: {**poster_row(2), "UDF_StockSize": "42"}[h] for h in rows.KNOWN_HEADINGS})
        self.assertEqual([line.row for line in reading.sheet], [2, 3, 4])

    def test_a_changed_and_a_doubled_line_reach_the_poster_through_the_real_file(self):
        """Row 108 from the sheet to the poster: item 1 gets a new code in its line, item 2 gets a second line."""
        self.start()
        self.book.add(poster_row(1))
        self.book.add(poster_row(2))
        self.book.stock(code(1), 3)
        before = sheet(sheet_row(9, item_code="AB-999"), sheet_row(1), sheet_row(2))
        after = sheet(sheet_row(2), sheet_row(1, item_code=code(11)), sheet_row(2, item_code=code(12)))
        for lines in (before, after, after):
            at = (self.now - timedelta(minutes=9)).isoformat()
            shot = support.play(support.READER, [["at", at], item_list("AB-999", code(1), code(2)), lines, RUN], SETTINGS, START)[-1]
            (self.tmp / "queue" / "rows" / "item_rows.json").write_bytes(content(shot))
            self.main("run")
            self.later()
        self.assertEqual(self.status(11), ("CREATED", ["code_changed:" + code(1)]))
        self.assertEqual(self.line(11)["message"], f"The sheet had this item as {code(1)} before. AutoCount still has 3 in stock under it.")
        self.assertEqual(self.status(12), ("HELD", ["same_item:" + code(2)]))
        self.assertIn(f"Same item as {code(2)} in row 2 of the sheet", self.line(12)["message"])

    def test_nothing_new_still_leaves_a_fresh_reading(self):
        shot = self.one(item_list(code(1)), sheet(sheet_row(1)))
        self.assertEqual((payload(shot)["rows"], payload(shot)["read_at"]), ([], READ_AT))
        self.assertEqual(self.read_by_poster(shot).rows, ())

    def test_a_row_without_a_code_is_left_out_and_a_half_typed_one_is_sent(self):
        empty = [""] * len(HEADINGS)
        shot = self.one(sheet(empty, sheet_row(item_code="  "), sheet_row(1, Price="", ItemBrand="")))
        (line,) = payload(shot)["rows"]
        self.assertEqual((line["row"], columns(line)["Price"], columns(line)["ItemBrand"]), (4, "", ""))

    def test_a_value_is_the_cells_own_as_plain_text(self):
        cases = [(129.9, "129.9"), (1299.5, "1299.5"), (0.1 + 0.2, "0.3"), (100, "100"), (0, "0"), (12.123456789, "12.12345679"), (0.0000001, "0.0000001"),
                 (-5, "-5"), ("1,299.00", "1,299.00"), (True, "TRUE"), ("#REF!", "#REF!"), ("  x ", "  x ")]
        shot = self.one(sheet(*(sheet_row(n + 1, Price=value) for n, (value, _) in enumerate(cases))))
        self.assertEqual([columns(line)["Price"] for line in payload(shot)["rows"]], [wanted for _, wanted in cases])

    def test_a_code_stays_exactly_as_it_is(self):
        cases = [(4006381333931, "4006381333931"), (" AB-1", " AB-1"), ("007", "007"), ("2.0E+12", "2.0E+12")]
        shot = self.one(sheet(*(sheet_row(item_code=value) for value, _ in cases)))
        self.assertEqual([line["values"][0] for line in payload(shot)["rows"]], [wanted for _, wanted in cases])
        # A number too long for a sheet has lost its last digits: the poster must see that, not a code that looks right.
        (line,) = self.read_by_poster(self.one(sheet(sheet_row(item_code=12345678901234567890)))).rows
        self.assertRegex(line.code, rows.ROUNDED_CODE_RE)

    def test_other_languages_arrive_whole(self):
        text = 'Caf\u00e9 "J\u00e4cket" \u5916\u5957 \U0001f9e5 \\ \u007f \u2028'
        shot = self.one(sheet(sheet_row(1, Description=text)))
        self.assertTrue(content(shot).isascii())
        (line,) = self.read_by_poster(shot).rows
        self.assertEqual(line.values["Description"], text)

    def test_one_endless_text_does_not_cost_the_other_rows(self):
        shot = self.one(sheet(sheet_row(1, Description="\U0001f9e5" * 1200), sheet_row(2)))
        reading = self.read_by_poster(shot)
        self.assertEqual([len(line.values["Description"]) for line in reading.rows], [1000, len(GOOD["Description"])])  # still far too long: held

    def test_a_big_reading_fits_and_one_too_many_stops(self):
        lines = [sheet_row(n) for n in range(1, 5001)]
        shot = self.one(sheet(*lines))
        self.assertGreater(len(content(shot)), 200_000)
        self.assertEqual(len(self.read_by_poster(shot).rows), 5000)
        self.assert_stopped(reader(sheet(*lines, sheet_row(5001)), RUN)[-1], "II_TOO_MANY_ROWS", "5001")

    def test_the_file_is_written_in_place(self):
        first, second = reader(sheet(sheet_row(1)), RUN, ["at", "2027-01-11T10:18:00+08:00"], sheet(sheet_row(2)), RUN)
        self.assertEqual([payload(shot)["rows"][0]["values"][0] for shot in (first, second)], [code(1), code(2)])
        self.assertEqual(first["sent"][-1]["answer"]["file_id"], second["sent"][-1]["answer"]["file_id"])
        self.assertLess(payload(first)["read_at"], payload(second)["read_at"])

    def test_the_whole_sheet_for_compare_only_by_hand_and_in_its_own_file(self):
        events = [item_list(code(1)), sheet(sheet_row(1), sheet_row(2))]
        by_hand = reader(*events, ["run", {"start": BY_HAND}], by_hand_scope="all")[-1]
        self.assertEqual(list(by_hand["files"]).count("item_rows.json"), 0)
        reading = self.read_by_poster(by_hand, "item_rows_all.json", "all")
        self.assertEqual(([line.code for line in reading.rows], reading.known), ([code(1), code(2)], ()))
        # Left on `all` by mistake, the timer still writes its own file.
        timer = reader(*events, RUN, by_hand_scope="all")[-1]
        self.assertEqual((payload(timer)["scope"], len(payload(timer)["rows"])), ("new", 1))
        self.assertNotIn("item_rows_all.json", timer["files"])
        self.assert_stopped(reader(*events, ["run", {"start": BY_HAND}], by_hand_scope="everything")[-1], "II_SETTINGS")


class HeadingsAndFailures(ReaderCase):
    def test_a_moved_column_is_found_by_its_heading(self):
        order = STAFF + ["ItemCode", "Note"] + [h for h in reversed(rows.HEADINGS) if h != "ItemCode"] + ["Note"]
        plain = dict(zip(HEADINGS[len(STAFF):], sheet_row(1)[len(STAFF):]))
        line = sheet_row(1)[:len(STAFF)] + [plain.get(h, "n") for h in order[len(STAFF):]]
        (found,) = self.read_by_poster(self.one(sheet(line, headings=order))).rows
        self.assertEqual(dict(found.values), poster_row(1))

    def test_a_heading_that_is_missing_or_there_twice_stops_and_is_named(self):
        def without(name):
            return ["Other" if h == name and i >= len(STAFF) else h for i, h in enumerate(HEADINGS)]
        subject = "[ Item Import ] Sheet Not Read: A Heading Is Missing or There Twice"
        cases = {"missing": (without("Price"), ("Missing: Price.",)), "UOM only before ItemCode": (without("UOM"), ("Missing: UOM.",)),
                 "spelled otherwise": (["price" if h == "Price" else h for h in HEADINGS], ("Missing: Price.",)),
                 "blank after it": (["Cost " if h == "Cost" else h for h in HEADINGS], ("Missing: Cost.",)),
                 "twice": (HEADINGS + ["Cost"], ("There twice: Cost.",)), "code twice": (["ItemCode"] + HEADINGS[1:], ("There twice: ItemCode.",)),
                 "both": (without("Price") + ["Cost", "Desc2"], ("Missing: Price.", "There twice: Desc2, Cost.")),
                 "no code": (without("ItemCode"), ("Missing: ItemCode.",)), "empty sheet": ([], ("Missing: ItemCode.",))}
        for name, (headings, words) in cases.items():
            with self.subTest(name):
                self.assert_stopped(reader(sheet(sheet_row(1), headings=headings), RUN)[-1], *words, subject=subject)

    def test_a_column_that_moves_while_it_reads_stops(self):
        shot = reader(sheet(sheet_row(1)), ["set", {"faults": [{"step": "Read Item Columns", "move": [20, 3]}]}], RUN)[-1]
        self.assert_stopped(shot, "II_SHEET_CHANGED", subject="[ Item Import ] Reading the Sheet Stopped")

    def test_every_failure_writes_nothing_and_tells_once(self):
        empty_list = item_list()
        broken = ["file", {"name": "stock_item_index.json.gz", "folder": SETTINGS["item_list_folder_id"], "content": b64(b"<html>")}]
        steps = {"Read Heading Row": "II_SHEET_READ", "Read Item Columns": "II_SHEET_READ", "Find Item List": "II_ITEM_LIST_FIND", "Download Item List": "II_ITEM_LIST_DOWNLOAD"}
        cases = {f"{step} {how}": (["set", {"faults": [{"step": step, **fault}]}], word)
                 for step, word in steps.items() for how, fault in (("refused", {"status": 403}), ("lost", {"lost": True}))}
        cases.update({"list gone": (["file", {"name": "stock_item_index.json.gz", "content": None}], "II_ITEM_LIST_FIND"),
                      "list there twice": (["file", {**item_list("AB-1")[1], "another": True}], "II_ITEM_LIST_FIND"),
                      "list empty": (empty_list, "II_ITEM_LIST_READ"), "list of another kind": (item_list("AB-1", schema="other"), "II_ITEM_LIST_READ"),
                      "list without codes": (item_list("AB-1", item_fields=["description", "sku", "brand"]), "II_ITEM_LIST_READ"), "an error page": (broken, "II_ITEM_LIST_DOWNLOAD"),
                      "not saved": (["set", {"faults": [{"step": "Write File Content", "status": 500}]}], "II_ROWS_FILE_SAVE"),
                      "saver did not run": (["set", {"down": ["Save Rows File"]}], "II_ROWS_FILE_SAVE")})
        for name, (event, word) in cases.items():
            with self.subTest(name):
                shot = reader(sheet(sheet_row(1)), event, RUN)[-1]
                if name == "not saved":  # the empty new file is there; the poster refuses it
                    shot["files"].pop("item_rows.json")
                self.assert_stopped(shot, word, "HTTP 403" if name.endswith("refused") else "no answer, ECONNRESET" if name.endswith("lost") else "")

    def test_a_busy_google_is_asked_again(self):
        for step in ("Read Heading Row", "Read Item Columns", "Find Item List", "Download Item List"):
            for status in (429, 503):
                with self.subTest(step, status=status):
                    shot = self.one(sheet(sheet_row(1)), ["set", {"faults": [{"step": step, "status": status, "times": 2}]}])
                    self.assertEqual((len(payload(shot)["rows"]), subjects(shot)), (1, []))

    def test_a_sheet_without_a_single_code_is_not_handed_over(self):
        empty = [""] * len(HEADINGS)
        for name, lines in {"only the headings": (), "empty rows": (empty, empty), "rows without a code": (sheet_row(item_code=""), sheet_row(item_code=" "))}.items():
            with self.subTest(name):
                self.assert_stopped(reader(sheet(*lines), RUN)[-1], "II_NO_CODES", "version history", subject="[ Item Import ] Reading the Sheet Stopped")

    def test_a_step_n8n_could_not_run_writes_nothing(self):
        workflow = load(support.READER)
        steps = [n["name"] for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.code"]
        self.assertGreaterEqual(len(steps), 4)
        for step in steps:
            for error in (False, True):
                with self.subTest(step, error=error):
                    shot = reader(sheet(sheet_row(1)), ["set", {"runner": {"step": step, "error": error}}], RUN)[-1]
                    self.assert_stopped(shot)

    def test_the_same_trouble_is_mailed_once_an_hour(self):
        events = [sheet(sheet_row(1), headings=HEADINGS + ["Cost"])]
        for at in ("10:03", "10:18", "10:33", "10:48"):
            events += [["at", f"2027-01-11T{at}:00+08:00"], RUN]
        self.assertEqual([len(subjects(shot)) for shot in reader(*events)], [1, 0, 0, 0])


class Export(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load(support.READER)
        cls.nodes = {n["name"]: n for n in cls.workflow["nodes"]}

    def test_it_is_switched_off_with_placeholders_and_keeps_no_runs(self):
        self.assertIs(self.workflow["active"], False)
        self.assertIsNone(self.workflow["staticData"])
        settings = self.workflow["settings"]
        self.assertEqual((settings["saveDataErrorExecution"], settings["saveDataSuccessExecution"], settings["saveManualExecutions"], settings["timezone"]),
                         ("none", "none", False, "Asia/Singapore"))  # a run holds cost prices
        self.assertEqual(settings["errorWorkflow"], "REPLACE_WITH_ITEM_IMPORT_ERROR_ALERT_WORKFLOW_ID")
        self.assertFalse([n["name"] for n in self.workflow["nodes"] if "credentials" in n])
        given = {a["name"]: a["value"] for a in self.nodes["Reader Settings"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(given.pop("by_hand_scope"), "new")
        self.assertEqual(set(given), set(SETTINGS) - {"by_hand_scope"})
        for value in given.values():
            self.assertRegex(value, r"^REPLACE_WITH_[A-Z0-9_]+$")

    def test_it_only_reads_and_runs_well_before_the_poster(self):
        for node in self.workflow["nodes"]:
            if node["type"] == "n8n-nodes-base.httpRequest":
                self.assertEqual(node["parameters"]["method"], "GET", node["name"])
        (rule,) = self.nodes[START]["parameters"]["rule"]["interval"]
        self.assertEqual(rule["expression"], "3,18,33,48 * * * *")  # the poster runs at :12, :27, :42 and :57

    def test_its_headings_are_the_posters(self):
        for name in ("Find Item Columns", "Build Rows File"):
            source = self.nodes[name]["parameters"]["jsCode"]
            if "const KNOWN_HEADINGS" in source:
                self.assertEqual(json.loads(source.split("const KNOWN_HEADINGS = ")[1].split(";")[0].replace("'", '"')), list(rows.KNOWN_HEADINGS))
            source = source.replace("KNOWN_HEADINGS", "")
            listed = source.split("const HEADINGS = [")[1].split("];")[0] if "const HEADINGS" in source else None
            if listed:
                self.assertEqual([h.strip(" '\n") for h in listed.replace("\n", " ").split(",") if h.strip()], list(rows.HEADINGS))
        self.assertIn("const KNOWN_HEADINGS = [", self.nodes["Build Rows File"]["parameters"]["jsCode"])
        self.assertIn("const HEADINGS = [", self.nodes["Find Item Columns"]["parameters"]["jsCode"])


if __name__ == "__main__":
    unittest.main()
