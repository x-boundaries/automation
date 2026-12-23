"""Tests for scripts/stock_issues_monthly.py (#197 row 13, #292 row 22): the monthly stock issue email.

The month files are made the real way: a fake AutoCount book goes through the real nightly builder
(scripts/autocount_consignment_month.py, driven as in tests/test_autocount_consignment_month.py), which writes
stock_issues_<YYYY-MM>.json.gz to a temp Drive folder; the manifest is made with the nightly job's own functions.
Everything is fake: items, brands, vendors, documents. Nothing posts anywhere: the poster and the credential
reader are fakes. The installer runs only with -DryRun.
"""

import contextlib
import copy
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for folder in (SCRIPTS, ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import stock_issues_monthly as si  # noqa: E402
import test_autocount_consignment_month as tcm  # noqa: E402  (the fake book and the real nightly builder)
from test_xb_pinned_clone_ps import strip_comments  # noqa: E402

sw = si.sw
EXAMPLE = ROOT / "config" / "stock_issues_monthly.example.json"
INSTALLER = SCRIPTS / "install_stock_issues_monthly_task.ps1"
RUNBOOK = ROOT / "docs" / "stock_issues_monthly.md"

DEC = "2026-12"
JAN_1 = date(2027, 1, 1)
NINE = datetime(2027, 1, 1, 9, 0)
NOON = datetime(2027, 1, 1, 12, 0)
FREE_TEXT = "FAKE-PERSON"
HAN = "\u767b\u5c71"  # a name with nothing left in plain letters


def fake_item(code, brand, model, style, description="Fake item", group="XB"):
    return dict(tcm.master(code, group=group, brand=brand, description=description), ItemClass=model, Desc2=style)


class StockFolder(tcm.NightTestCase):
    """A temp Drive folder as the nightly job leaves it early on 1 Jan 2027, with December closed."""

    def setUp(self):
        super().setUp()
        self.record = self.drive.parent / "record"
        for item in (fake_item("FAKE-A-M", "FAKE BRAND ONE", "FA-100", "Trail Jacket"),
                     fake_item("FAKE-A-L", "FAKE BRAND ONE", "FA-100", "Trail Jacket"),
                     fake_item("FAKE-B", "Fake Two", "FB-200", "Camp Mug"),
                     fake_item("FAKE-C", "", "", "", description="Loose strap")):
            self.items[item["ItemCode"]] = item
        self.posted = []
        self.answers = []

    def december(self):
        """7 documents, 21 units: 12 + 3 of one jacket model in two sizes, 4 mugs, 1 strap, 1 consignment bottle."""
        book = self.book
        book.pc("Example Consignor", ["FAKE-1"])
        book.issue("2026-12-02", FREE_TEXT + " staff purchase", [("FAKE-A-M", 10), ("FAKE-A-L", 2)])
        book.issue("2026-12-03", "customer exchange size", [("FAKE-A-M", 1, "LOC-B")])
        book.issue("2026-12-04", "customer exchange size", [("FAKE-A-L", 2, "LOC-B")])
        book.issue("2026-12-05", FREE_TEXT + " bday", [("FAKE-B", 4)])
        book.issue("2026-12-06", "", [("FAKE-C", 1)])
        book.issue("2026-12-31", "bday", [("FAKE-1", 1)])
        book.issue("2026-12-31", "bday", [("FAKE-B", 0)])
        book.issue("2026-12-20", "bday", [("FAKE-B", 50)], cancelled="T")

    def publish(self, today=JAN_1):
        """One night as the exporter ends it: the closed files, then the manifest that lists them."""
        result = self.ok(self.night(today))
        header = {"job": "fake_job", "run_id": "0" * 32, "as_of_local": today.isoformat() + "T00:00:00+08:00",
                  "timezone": "Asia/Singapore",
                  "built_from_close_day": date.fromordinal(today.toordinal() - 1).isoformat(),
                  "built_at": today.isoformat() + "T00:01:00+08:00"}
        self.write_manifest(tcm.an.manifest_payload(header, result.files, {"consignment": result.block}))

    @property
    def manifest_path(self):
        return self.drive / tcm.an.MANIFEST_NAME

    def manifest(self):
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def write_manifest(self, value):
        self.manifest_path.write_bytes(tcm.hourly.json_bytes(value))

    def edit_manifest(self, change):
        value = self.manifest()
        change(value)
        self.write_manifest(value)

    def entry(self, manifest, month=DEC):
        (found,) = [f for f in manifest["files"] if f["name"] == "stock_issues_%s.json.gz" % month]
        return found

    def edit_month(self, change):
        """Change the month file and list it again with its new hash: damage a hash alone cannot show."""
        payload = self.file("stock_issues", DEC)
        change(payload)
        self.write_month(tcm.hourly.gzip_json_bytes(payload))

    def write_month(self, data):
        self.path("stock_issues", DEC).write_bytes(data)
        self.edit_manifest(lambda m: self.entry(m).update(sha256=hashlib.sha256(data).hexdigest()))

    def raw_settings(self, **over):
        send = {"enabled": True, "webhook_url": "http://127.0.0.1:5678/webhook/stock-issues-test-0001",
                "auth_header_name": "X-Fake-Auth", "secret_credential_target": "xb-fake-target", "timeout_seconds": 10}
        raw = {"schema": si.SETTINGS_SCHEMA, "stock_folder": str(self.drive), "record_dir": str(self.record),
               "final_attempt_hour": 12, "send": dict(send, **over.pop("send", {}))}
        return dict(raw, **over)

    def poster(self, url, headers, body, timeout):
        self.posted.append({"url": url, "headers": headers, "event": json.loads(body), "timeout": timeout})
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return answer

    def job(self, now=NINE, **over):
        return si.StockIssuesRun(si.parse_settings(self.raw_settings(**over)), now, poster=self.poster,
                                 cred_reader=lambda target: "FAKE-SECRET")

    def state(self):
        return json.loads((self.record / si.STATE_FILE).read_text(encoding="utf-8"))["months"]

    def report(self, month=DEC):
        return si.build_report(si.read_month({"stock_folder": str(self.drive)}, month))

    @staticmethod
    def section(report, heading):
        (found,) = [s for s in report["sections"] if s["heading"] == heading]
        return found

    def cells(self, report, heading):
        return [r["cells"] for r in self.section(report, heading)["rows"]]


class ReportTests(StockFolder):
    def test_the_month_by_reason_brand_model_and_location(self):
        self.december()
        self.publish()
        report = self.report()
        self.assertEqual(report["title"], "Dec 2026: 21 units in 7 documents")
        self.assertEqual((report["status"], report["period"]), ("INFO", "1 to 31 Dec 2026 - units - AutoCount"))
        self.assertEqual(report["headline"],
                         "21 units left stock on stock issues. Largest reason: Staff purchase, 12 units.")
        self.assertEqual([(k["label"], k["value"]) for k in report["kpis"]],
                         [("Units", "21"), ("Documents", "7"), ("Items", "5"), ("Consignment units", "1")])
        self.assertEqual(self.cells(report, "By reason"), [
            ["Staff purchase", "12", "1", "57.1%"], ["Gift", "5", "3", "23.8%"], ["Exchange", "3", "2", "14.3%"],
            ["No reason", "1", "1", "4.8%"], ["Total", "21", "7", ""]])
        self.assertEqual(self.cells(report, "By brand"), [
            ["FAKE BRAND ONE", "2", "15", "71.4%"], ["Fake Two", "1", "4", "19.0%"], ["No brand", "1", "1", "4.8%"],
            ["Fake-Brand", "1", "1", "4.8%"], ["Total", "5", "21", ""]])
        # Two sizes of one model are one row, with every reason it left stock for; the code is small print.
        self.assertEqual([(r["cells"], r.get("sub")) for r in self.section(report, "By model")["rows"]], [
            (["Trail Jacket", "FAKE BRAND ONE", "Staff purchase 12, Exchange 3", "15"], "FA-100"),
            (["Camp Mug", "Fake Two", "Gift", "4"], "FB-200"),
            (["Loose strap", "-", "No reason", "1"], "FAKE-C"),
            (["V-FAKE-1", "Fake-Brand", "Gift", "1"], "FAKE-MODEL"),
            (["Total", "", "", "21"], None)])
        self.assertEqual(self.cells(report, "By location"),
                         [["LOC-A", "18", "85.7%"], ["LOC-B", "3", "14.3%"], ["Total", "21", ""]])
        self.assertEqual(sw.report_problem(report), "")

    def test_it_says_that_late_issues_are_left_out_and_what_the_reasons_are(self):
        self.december()
        self.publish()
        reasons, late = self.report()["notes"]
        self.assertIn("after 00:01 on 1 Jan 2027 is not in this or any later report", late)
        self.assertIn("Cancelled issues are left out", late)
        self.assertIn("No reason: the description is blank", reasons)
        # The claim holds: an issue keyed in January for December changes neither month's report.
        before = self.report()
        self.book.issue("2026-12-30", "bday", [("FAKE-B", 9)])
        self.publish(date(2027, 2, 1))
        self.assertEqual(self.report(), before)
        self.assertEqual(self.report("2027-01")["title"], "Jan 2027: no stock issues, please check")

    def test_a_month_with_no_issue_says_so_and_asks_for_a_check(self):
        self.publish()
        report = self.report()
        self.assertEqual((report["title"], report["status"]), ("Dec 2026: no stock issues, please check", "WARN"))
        self.assertEqual(report["headline"], "AutoCount has no stock issue dated in Dec 2026.")
        self.assertIn("key the stock issue in AutoCount", report["next"])
        self.assertEqual((report["kpis"], [s["kind"] for s in report["sections"]]), ([], ["bullets"]))
        self.assertEqual(sw.report_problem(report), "")

    def test_a_long_month_is_cut_to_the_top_rows_and_still_adds_up(self):
        for n in range(40):
            code = "FAKE-L%02d" % n
            self.items[code] = fake_item(code, "Brand %02d" % n, "M-%02d" % n, "Style %02d" % n)
            self.book.issue("2026-12-10", "bday", [(code, 100 - n, "LOC-%02d" % n)])
        self.publish()
        report = self.report()
        total = sum(100 - n for n in range(40))
        rest = sum(100 - n for n in range(23, 40))
        for heading, label, column in (("By brand", "Other brands (17)", 2), ("By model", "Other models (17)", 3),
                                       ("By location", "Other locations (17)", 1)):
            rows = self.cells(report, heading)
            with self.subTest(heading=heading):
                self.assertEqual(len(rows), 25)
                self.assertEqual((rows[0][column], rows[-2][0], rows[-2][column]), ("100", label, "{:,}".format(rest)))
                self.assertEqual((rows[-1][0], rows[-1][column]), ("Total", "{:,}".format(total)))
        self.assertEqual(self.cells(report, "By brand")[-2][1], "17")
        self.assertEqual(sw.notice_problem(si.build_notice(si.read_month({"stock_folder": str(self.drive)}, DEC)),
                                           (si.KIND,)), "")

    def test_odd_names_part_units_and_returned_units(self):
        self.items["FAKE-ODD"] = fake_item("FAKE-ODD", "Caf\u00e9 Trail\u2122", "ODD-1", "J\u00e4cket " + "very long " * 20)
        self.book.issue("2026-12-10", "bday", [("FAKE-ODD", 2.5), ("FAKE-B", -1)])
        self.publish()
        report = self.report()
        self.assertEqual(report["title"], "Dec 2026: 1.50 units in 1 document")
        name, brand, _reason, units = self.cells(report, "By model")[0]
        self.assertTrue(name.startswith("Jacket very long") and name.endswith("...") and len(name) <= 120, name)
        self.assertEqual((brand, units), ("Cafe TrailTM", "2.50"))
        self.assertEqual(self.cells(report, "By model")[1], ["Camp Mug", "Fake Two", "Gift", "-1"])
        self.assertEqual(sw.report_problem(report), "")

    def test_items_of_a_model_with_different_style_names_use_the_description(self):
        self.book.issue("2026-12-10", "bday", [("FAKE-1", 1), ("FAKE-2", 1)])
        self.publish()
        self.assertEqual(self.cells(self.report(), "By model")[0][0], "Fake bottle 750ml")

    def test_a_name_without_plain_letters_gets_another_name_and_never_holds_the_month(self):
        """One such brand, style or description once refused the whole report until the code was changed."""
        for change, name, brand in (({"ItemBrand": HAN}, "Camp Mug", "Brand name not shown"),
                                    ({"Desc2": HAN, "ItemDescription": "Mug 300ml"}, "Mug 300ml", "Fake Two"),
                                    ({"Desc2": HAN, "ItemDescription": HAN}, "FAKE-B", "Fake Two"),
                                    ({"Desc2": "", "ItemDescription": HAN}, "FAKE-B", "Fake Two")):
            with self.subTest(change=sorted(change)):
                self.doCleanups()  # a new book and folder for each case
                self.setUp()
                self.december()
                self.items["FAKE-B"] = dict(self.items["FAKE-B"], **change)
                self.publish()
                self.assertEqual(self.job().run()[1]["post"], "posted")
                report = self.posted[-1]["event"]["notices"][0]["report"]
                self.assertIn([name, brand, "Gift", "4"], self.cells(report, "By model"))
                self.assertIn([brand, "1", "4", "19.0%"], self.cells(report, "By brand"))

    def test_a_model_with_no_readable_name_at_all(self):
        item = si.Item(HAN, HAN, HAN, HAN, HAN, False)
        self.assertEqual(si.model_name([item]), "Name not shown")
        blank = si.Item("FAKE-1", "", "", "", "FM", False)
        self.assertEqual(si.model_name([blank, blank._replace(code="FAKE-2", description="Fake bottle")]), "Fake bottle")

    def test_a_month_with_more_returned_than_issued_reads_properly(self):
        self.book.issue("2026-12-10", "customer exchange", [("FAKE-B", -3)])
        self.book.issue("2026-12-11", "bday", [("FAKE-B", 1)])
        self.publish()
        report = self.report()
        self.assertEqual(report["headline"], "2 units more came back on stock issues than left. Largest return: Exchange, 3 units.")
        self.assertEqual((report["title"], report["kpis"][0]["value"]), ("Dec 2026: -2 units in 2 documents", "-2"))
        self.assertEqual(sw.report_problem(report), "")

    def test_no_free_text_vendor_or_item_code_of_a_model_reaches_the_email(self):
        self.december()
        self.publish()
        text = json.dumps(si.build_notice(si.read_month({"stock_folder": str(self.drive)}, DEC)))
        for hidden in (FREE_TEXT, "Example Consignor", "FAKE-A-M"):
            self.assertNotIn(hidden, text)


class HoldTests(StockFolder):
    """Every way the month file can be missing, old or damaged: held with its cause, never figures."""

    def setUp(self):
        super().setUp()
        self.december()
        self.publish()

    def held(self):
        with self.assertRaises(sw.Hold) as caught:
            si.read_month({"stock_folder": str(self.drive)}, DEC)
        return caught.exception.code, caught.exception.channel

    def restore_after(self):
        """Both files as they are now, put back after each case."""
        kept = {p: p.read_bytes() for p in (self.manifest_path, self.path("stock_issues", DEC))}

        def restore():
            for path, data in kept.items():
                path.write_bytes(data)
        return restore

    def test_the_good_folder_is_read(self):
        self.assertEqual(si.read_month({"stock_folder": str(self.drive)}, DEC).month, DEC)

    def test_missing_files(self):
        restore = self.restore_after()
        self.path("stock_issues", DEC).unlink()
        self.assertEqual(self.held(), ("files_missing", "month_file"))
        restore()
        self.manifest_path.unlink()
        self.assertEqual(self.held(), ("files_missing", "manifest"))
        restore()
        # Listed nowhere although the build ran after the month closed: the closing itself did not happen.
        self.edit_manifest(lambda m: m.update(files=[f for f in m["files"] if "stock_issues" not in f["name"]]))
        self.assertEqual(self.held(), ("files_missing", "month_file"))

    def test_old_files(self):
        restore = self.restore_after()

        def old_build(manifest):
            manifest.update(files=[], built_from_close_day="2026-12-30")
        self.edit_manifest(old_build)
        self.assertEqual(self.held(), ("stale_data", "manifest"))
        for change in ({"through_day": "2026-12-30"}, {"month_closed": False}, {"built_at": "2026-12-31T23:59:00+08:00"}):
            restore()
            with self.subTest(change=change):
                self.edit_month(lambda p, c=change: p.update(c))
                self.assertEqual(self.held(), ("stale_data", "month_file"))

    def test_a_closed_month_stays_good_when_later_nights_failed(self):
        self.edit_manifest(lambda m: m["consignment"].update(status="failed", failure_class="FAKE"))
        self.assertEqual(si.read_month({"stock_folder": str(self.drive)}, DEC).month, DEC)

    def test_damaged_files(self):
        restore = self.restore_after()
        good = self.path("stock_issues", DEC).read_bytes()
        for data in (b"", b"not gzip", good[:-20], gzip.compress(b"{"), gzip.compress(b"[]"), gzip.compress(b"\xff")):
            restore()
            with self.subTest(data=data[:12]):
                self.write_month(data)
                self.assertEqual(self.held(), ("unreadable", "month_file"))
        for data in (b"", b"{", b"[]"):
            restore()
            with self.subTest(manifest=data):
                self.manifest_path.write_bytes(data)
                self.assertEqual(self.held(), ("unreadable", "manifest"))
        for change in ({"schema": "xb.other"}, {"schema_version": 2}, {"files": {}}):
            restore()
            with self.subTest(manifest=change):
                self.edit_manifest(lambda m, c=change: m.update(c))
                self.assertEqual(self.held(), ("unreadable", "manifest"))
        for change in ({"sha256": None}, {"counts": None}):
            restore()
            with self.subTest(entry=change):
                self.edit_manifest(lambda m, c=change: self.entry(m).update(c))
                self.assertEqual(self.held(), ("unreadable", "manifest"))
        restore()
        self.edit_manifest(lambda m: m["files"].append(dict(self.entry(m))))
        self.assertEqual(self.held(), ("unreadable", "manifest"))

    def test_a_file_in_another_shape_is_never_guessed_at(self):
        restore = self.restore_after()
        cases = {
            "schema": lambda p: p.update(schema="xb.ac2.consignment_month"),
            "version": lambda p: p.update(schema_version=2),
            "other month": lambda p: p.update(month="2026-11"),
            "fields moved": lambda p: p.update(fields=["item", "location", "reason", "units", "docs"]),
            "no brand field": lambda p: p["item_fields"].__setitem__(p["item_fields"].index("brand"), "maker"),
            "no counts": lambda p: p.pop("counts"),
            "a count gone": lambda p: p["counts"].pop("units"),
            "no build time": lambda p: p.pop("built_at"),
            "short row": lambda p: p["rows"][0].pop(),
            "unknown item": lambda p: p["rows"][0].__setitem__(0, 999),
            "item from the end": lambda p: p["rows"][0].__setitem__(0, -1),
            "unknown reason": lambda p: p["rows"][0].__setitem__(2, 999),
            "units as text": lambda p: p["rows"][0].__setitem__(4, "10"),
            "units not a number": lambda p: p["rows"][0].__setitem__(4, float("nan")),
            "a reason twice": lambda p: p["reason_docs"].append(list(p["reason_docs"][0])),
            "a location number": lambda p: p["locations"].__setitem__(0, 7),
            "an item cut short": lambda p: p["items"][0].pop(),
            "locations as an object": lambda p: p.update(locations={str(i): v for i, v in enumerate(p["locations"])}),
            "reason fields moved": lambda p: p.update(reason_docs_fields=["docs", "reason"]),
            "an item as an object": lambda p: p["items"].__setitem__(0, dict(enumerate(p["items"][0]))),
            "an item code number": lambda p: p["items"][0].__setitem__(p["item_fields"].index("code"), 7),
            "a brand number": lambda p: p["items"][0].__setitem__(p["item_fields"].index("brand"), 7),
            "consignment as text": lambda p: p["items"][0].__setitem__(p["item_fields"].index("consignment"), "no"),
            "a row as an object": lambda p: p["rows"].__setitem__(0, dict(enumerate(p["rows"][0]))),
            "units as a flag": lambda p: p["rows"][0].__setitem__(4, True),
            "a reason as an object": lambda p: p["reason_docs"].__setitem__(0, dict(enumerate(p["reason_docs"][0]))),
            "a longer reason": lambda p: p["reason_docs"][0].append(1),
            "documents not a count": lambda p: p["reason_docs"][0].__setitem__(1, 1.5),
        }
        for name, change in cases.items():
            restore()
            with self.subTest(case=name):
                self.edit_month(change)
                self.assertEqual(self.held(), ("unreadable", "month_file"))

    def test_figures_that_do_not_add_up(self):
        restore = self.restore_after()
        self.path("stock_issues", DEC).write_bytes(gzip.compress(b"{}"))  # not the bytes the manifest lists
        self.assertEqual(self.held(), ("tie_out", "month_file"))
        cases = {
            "a row lost": lambda p: p["rows"].pop(),
            "units changed": lambda p: p["rows"][0].__setitem__(4, p["rows"][0][4] + 1),
            "a document lost": lambda p: p["reason_docs"][0].__setitem__(1, p["reason_docs"][0][1] + 1),
            "all rows lost": lambda p: p.update(rows=[]),
            "items": lambda p: p["counts"].update(items=99),
            # The counts agree, but a reason has documents and no line.
            "a reason without lines": lambda p: [r.__setitem__(2, p["rows"][0][2]) for r in p["rows"]],
        }
        for name, change in cases.items():
            restore()
            with self.subTest(case=name):
                self.edit_month(change)
                self.assertEqual(self.held(), ("tie_out", "month_file"))
        restore()
        self.edit_manifest(lambda m: self.entry(m)["counts"].update(units=1))
        self.assertEqual(self.held(), ("tie_out", "month_file"))


class RunTests(StockFolder):
    def test_the_email_goes_once_on_the_first(self):
        self.december()
        self.publish()
        code, summary = self.job().run()
        self.assertEqual((code, summary["outcome"], summary["post"]), (0, "send", "posted"))
        (post,) = self.posted
        self.assertEqual((post["url"], post["timeout"]), ("http://127.0.0.1:5678/webhook/stock-issues-test-0001", 10))
        self.assertEqual((post["headers"]["X-Fake-Auth"], post["headers"]["User-Agent"]),
                         ("FAKE-SECRET", "xb-stock-issues-monthly/1"))
        event = post["event"]
        self.assertRegex(event.pop("run_id"), r"^si-20270101T090000-[0-9a-f]{6}$")
        (notice,) = event.pop("notices")
        self.assertEqual(event, {"schema": "xb.stock_issues_monthly.v1", "event": "stock_issues_monthly", "month": DEC,
                                 "outcome": "send", "hold_code": None, "held_part": None})
        self.assertEqual((notice["kind"], notice["ref"], notice["short"]),
                         ("STOCK_ISSUES_MONTHLY", "month:2026-12", "Dec 2026: 21 units in 7 documents"))
        for now in (datetime(2027, 1, 1, 10, 0), datetime(2027, 1, 31, 12, 0)):
            self.assertEqual(self.job(now).run()[1]["outcome"], "already_sent")
        self.assertEqual(len(self.posted), 1)
        record = json.loads((self.record / "stock_issues_monthly_2026-12.json").read_text(encoding="utf-8"))
        self.assertEqual((record["notice"], record["post"]), (notice, "posted"))

    def test_the_next_month_is_sent_in_its_turn(self):
        self.december()
        self.publish()
        self.job().run()
        self.book.issue("2027-01-09", "bday", [("FAKE-B", 3)])
        self.publish(date(2027, 2, 1))
        self.assertEqual(self.job(datetime(2027, 2, 1, 9, 0)).run()[1]["month"], "2027-01")
        self.assertEqual([p["event"]["notices"][0]["short"] for p in self.posted],
                         ["Dec 2026: 21 units in 7 documents", "Jan 2027: 3 units in 1 document"])

    def test_a_held_month_waits_then_alerts_once_and_goes_when_the_file_is_there(self):
        results = [self.job(now).run() for now in (NINE, datetime(2027, 1, 1, 11, 0), NOON, datetime(2027, 1, 2, 9, 0))]
        self.assertEqual([(c, s["outcome"], s["hold_code"], s["held_part"], s["post"]) for c, s in results], [
            (0, "held", "files_missing", "manifest", "waiting"), (0, "held", "files_missing", "manifest", "waiting"),
            (0, "held", "files_missing", "manifest", "posted"), (0, "held", "files_missing", "manifest", "already_posted")])
        (alert,) = self.posted
        self.assertEqual((alert["event"]["outcome"], alert["event"]["hold_code"], alert["event"]["held_part"],
                          alert["event"]["notices"]), ("held", "files_missing", "manifest", []))
        # Another cause in the same month is its own alert.
        self.december()
        self.publish()
        self.path("stock_issues", DEC).write_bytes(b"damaged")
        self.job(datetime(2027, 1, 3, 9, 0)).run()
        self.assertEqual(self.posted[-1]["event"]["hold_code"], "tie_out")
        self.publish(date(2027, 1, 4))  # the nightly job puts the closed month's good copy back
        self.assertEqual(self.job(datetime(2027, 1, 4, 9, 0)).run()[1]["post"], "posted")
        self.assertEqual([p["event"]["outcome"] for p in self.posted], ["held", "held", "send"])

    def january(self):
        """The scheduled runs of January, 09:00 to 12:00 every day; what was posted, as (when, code, part)."""
        out = []
        for day in range(1, 32):
            for hour in range(9, 13):
                before = len(self.posted)
                self.job(datetime(2027, 1, day, hour, 0)).run()
                out += [((day, hour), p["event"]["hold_code"], p["event"]["held_part"]) for p in self.posted[before:]]
        return out

    def test_a_month_held_to_its_end_alerts_on_the_1st_and_in_the_last_three_days_then_is_given_up(self):
        self.assertEqual(self.january(), [((1, 12), "files_missing", "manifest"), ((29, 9), "files_missing", "manifest")])
        self.december()
        self.publish(date(2027, 2, 1))
        self.assertEqual(self.job(datetime(2027, 2, 1, 9, 0)).run()[1]["month"], "2027-01")
        self.assertIsNone(self.state()[DEC]["sent"])

    def test_a_new_cause_with_the_same_code_alerts_too(self):
        self.job(NOON).run()  # Google Drive is not there
        self.december()
        self.publish()
        self.edit_manifest(lambda m: m.update(files=[f for f in m["files"] if "stock_issues" not in f["name"]]))
        for hour in (9, 10):  # Drive is back, but the export did not write the month
            self.job(datetime(2027, 1, 2, hour, 0)).run()
        self.assertEqual([(p["event"]["hold_code"], p["event"]["held_part"]) for p in self.posted],
                         [("files_missing", "manifest"), ("files_missing", "month_file")])

    def test_an_unreadable_state_file_alerts_once_a_day(self):
        self.record.mkdir()
        (self.record / si.STATE_FILE).write_text("{", encoding="utf-8")
        self.assertEqual(self.january(), [((day, 12), "unreadable", "state") for day in range(1, 32)])

    def test_a_failed_post_is_tried_again_and_never_marked_sent(self):
        self.december()
        self.publish()
        self.answers = [503, OSError("refused"), ValueError("odd"), 200]
        results = [self.job(datetime(2027, 1, 1, hour, 0)).run() for hour in (9, 10, 11, 12)]
        self.assertEqual([(c, s["post"]) for c, s in results],
                         [(1, "http_status"), (1, "no_answer"), (1, "post_error"), (0, "posted")])
        self.answers = [502, 200]
        (self.record / si.STATE_FILE).unlink()
        self.manifest_path.unlink()
        self.assertEqual([self.job(NOON).run()[0] for _ in range(3)], [1, 0, 0])  # a held alert is retried too
        self.assertEqual(self.state()[DEC], {"sent": None, "held_posted": ["files_missing/manifest"]})

    def test_nothing_is_posted_while_sending_is_off(self):
        self.december()
        for publish in (lambda: None, self.publish):
            publish()
            code, summary = self.job(NOON, send={"enabled": False}).run()
            self.assertEqual((code, summary["post"]), (0, "send_disabled"))
        self.assertEqual((self.posted, self.state()[DEC]), ([], {"sent": None, "held_posted": []}))

    def test_an_unreadable_state_file_is_never_overwritten_and_nothing_is_sent_twice(self):
        self.december()
        self.publish()
        self.record.mkdir()
        path = self.record / si.STATE_FILE
        for text in ("{", "[]", '{"schema": "other", "months": {}}',
                     '{"schema": "%s", "months": {"2026-12": {"sent": true}}}' % si.STATE_SCHEMA):
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                self.assertEqual(self.job(NINE).run()[1]["post"], "waiting")
                code, summary = self.job(NOON).run()
                self.assertEqual((code, summary["hold_code"], summary["held_part"], summary["post"]),
                                 (0, "unreadable", "state", "posted"))
                self.assertEqual(path.read_text(encoding="utf-8"), text)
                self.assertEqual(self.job().check()[0]["held_part"], "state")
        self.assertEqual({p["event"]["outcome"] for p in self.posted}, {"held"})

    def test_a_report_the_sender_would_refuse_is_held_and_fails_the_task(self):
        self.december()
        self.publish()
        month = si.read_month({"stock_folder": str(self.drive)}, DEC)
        too_long = month._replace(docs={"R%d" % n: 1 for n in range(30)}, issues=[
            month.issues[0]._replace(reason="R%d" % n) for n in range(30)])
        job = self.job(NOON)
        job.reader = lambda settings, wanted: too_long
        code, summary = job.run()
        self.assertEqual((code, summary["hold_code"], summary["held_part"]), (1, "report_invalid", "report"))
        self.assertEqual(self.posted[0]["event"]["outcome"], "held")

    def test_the_state_file_keeps_thirteen_months(self):
        self.december()
        self.publish()
        self.record.mkdir()
        old = {"20%02d-01" % y: {"sent": "x", "held_posted": []} for y in range(10, 26)}
        (self.record / si.STATE_FILE).write_text(json.dumps({"schema": si.STATE_SCHEMA, "months": old}), encoding="utf-8")
        self.job().run()
        self.assertEqual((len(self.state()), max(self.state())), (13, DEC))


class CommandTests(StockFolder):
    def call(self, *args, now=NINE, raw=None):
        config = self.drive.parent / "settings.json"
        config.write_text(json.dumps(raw or self.raw_settings()), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = si.main([args[0], "--config", str(config), *args[1:]], now=now, poster=self.poster,
                           cred_reader=lambda target: "FAKE-SECRET")
        return code, json.loads(out.getvalue())

    def test_check_posts_and_records_nothing(self):
        self.december()
        self.publish()
        out = self.drive.parent / "event.json"
        code, summary = self.call("check", "--write-event", str(out))
        self.assertEqual((code, summary["outcome"], summary["short"]), (0, "send", "Dec 2026: 21 units in 7 documents"))
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["month"], DEC)
        self.assertEqual((self.posted, self.record.exists()), ([], False))
        self.path("stock_issues", DEC).unlink()
        code, summary = self.call("check")
        self.assertEqual((code, summary["hold_code"], summary["held_part"]), (0, "files_missing", "month_file"))

    def test_the_report_is_never_written_inside_the_repository(self):
        self.december()
        self.publish()
        inside = ROOT / "event-should-never-exist.json"
        code, answer = self.call("check", "--write-event", str(inside))
        self.assertEqual((code, answer["code"], inside.exists()), (2, "event_out_inside_repo", False))

    def test_only_last_month_can_be_named(self):
        self.december()
        self.publish()
        for month in ("2026-11", "2027-01", "December", ""):
            self.assertEqual(self.call("run", "--month", month), (2, {"ok": False, "code": "month_not_last_month"}))
        self.assertEqual(self.posted, [])
        self.assertEqual(self.call("run", "--month", DEC, now=datetime(2027, 1, 20, 15, 0))[1]["post"], "posted")

    def test_the_run_line_holds_codes_only(self):
        self.december()
        self.publish()
        code, summary = self.call("run")
        self.assertEqual((code, summary), (0, {"month": DEC, "outcome": "send", "hold_code": None, "held_part": None,
                                               "post": "posted"}))

    def test_an_unexpected_error_is_one_closed_code(self):
        self.record.write_text("a file where the record folder should be", encoding="utf-8")
        self.assertEqual(self.call("run"), (3, {"ok": False, "code": "internal_error"}))


class SettingsTests(StockFolder):
    def code(self, raw):
        try:
            si.parse_settings(raw)
        except sw.SettingsError as exc:
            return exc.code
        return "ok"

    def test_values(self):
        self.assertEqual(self.code(self.raw_settings()), "ok")
        cases = {
            "settings_keys": [self.raw_settings(extra=1), {k: v for k, v in self.raw_settings().items() if k != "send"}],
            "settings_schema": [self.raw_settings(schema="xb.sales_weekly.settings.v1")],
            "settings_stock_folder_invalid": [self.raw_settings(stock_folder=v) for v in ("", "relative", None)],
            "settings_record_dir_invalid": [self.raw_settings(record_dir="relative")],
            "settings_record_dir_inside_repo": [self.raw_settings(record_dir=str(ROOT / "outputs"))],
            "settings_final_attempt_hour_invalid": [self.raw_settings(final_attempt_hour=v) for v in (8, 24, "12", True)],
            "settings_send_url_invalid": [self.raw_settings(send={"webhook_url": "http://example.com/webhook/abcdefgh"})],
            "settings_send_target_invalid": [self.raw_settings(send={"secret_credential_target": "REPLACE_ME"})],
            "settings_not_object": [[]],
        }
        for want, raws in cases.items():
            for raw in raws:
                with self.subTest(want=want, raw=str(raw)[:60]):
                    self.assertEqual(self.code(raw), want)

    def test_the_example_is_off_and_refused_until_filled_in(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertIs(raw["send"]["enabled"], False)
        self.assertEqual(self.code(raw), "settings_stock_folder_invalid")
        filled = copy.deepcopy(raw)
        filled.update(stock_folder=str(self.drive), record_dir=str(self.record))
        filled["send"].update(webhook_url="http://127.0.0.1:5678/webhook/fake-path-0001", secret_credential_target="xb-fake")
        self.assertEqual(self.code(filled), "ok")


class InstallerStaticTests(unittest.TestCase):
    def setUp(self):
        self.text = INSTALLER.read_text(encoding="utf-8")
        self.code = strip_comments(self.text)

    def test_daily_disabled_from_a_pinned_clone(self):
        INSTALLER.read_bytes().decode("ascii")
        for part in ('[string]$TaskName = "XB-StockIssuesMonthly"', '[string]$TaskPath = "\\XB\\"',
                     'Join-Path $RepoRoot "scripts\\stock_issues_monthly.py"', "New-ScheduledTaskTrigger -Daily -At $startAt",
                     "(Get-Date).Date.AddHours(9)", "-RepetitionInterval (New-TimeSpan -Hours 1)",
                     "-RepetitionDuration (New-TimeSpan -Hours 3 -Minutes 5)", "-StartWhenAvailable", "-Disable",
                     "Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath", "Assert-XbPinnedClone $pinProblem",
                     "-MultipleInstances IgnoreNew", "-LogonType Interactive", "-RunLevel Limited", "check-settings"):
            self.assertIn(part, self.code)
        for part in ("Enable-ScheduledTask", "Start-ScheduledTask", "-Force"):
            self.assertNotIn(part, self.code)
        dry = self.code.index("if ($DryRun)")
        for later in ("Register-ScheduledTask", "Assert-XbPinnedClone"):
            self.assertGreater(self.code.index(later), dry, later)
        self.assertNotIn("$PSScriptRoot", self.code[self.code.index("param("):self.code.index("$ErrorActionPreference")])


class InstallerPowerShell51Tests(StockFolder):
    """The installer under Windows PowerShell 5.1 with -DryRun only: nothing is registered."""

    TASK_NAME = "XB stock issues installer test (never registered)"

    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("Windows PowerShell 5.1 runs only on Windows")
        super().setUp()
        self.shell = shutil.which("powershell")
        self.config = self.drive.parent / "stock_issues_monthly.local.json"
        self.config.write_text(json.dumps(self.raw_settings()), encoding="utf-8")

    def run_installer(self, *extra, config=None):
        args = [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                "-PythonExe", sys.executable, "-UserId", "EXAMPLE-PC\\example-user", "-TaskName", self.TASK_NAME,
                "-ConfigPath", str(config or self.config), "-DryRun", *extra]
        done = subprocess.run(args, capture_output=True, text=True, timeout=180, cwd=str(self.drive.parent))
        return done.returncode, done.stdout + done.stderr

    def test_dry_run(self):
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        for line in ("Dry run: would register \\XB\\" + self.TASK_NAME + " (disabled)",
                     "Runs daily at 09:00, again every hour until 12:00", 'Settings check: {"ok":true}',
                     "Pinned clone: NO", "Nothing was registered."):
            self.assertIn(line, out)

    def test_example_settings_are_refused_first(self):
        code, out = self.run_installer(config=EXAMPLE)
        self.assertNotEqual(code, 0, out)
        self.assertIn("settings_stock_folder_invalid", out)
        self.assertNotIn("Dry run:", out)


class RunbookTests(unittest.TestCase):
    def test_the_runbook_covers_what_the_task_and_the_email_name(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertEqual(os.path.basename(str(RUNBOOK)), si.DEFINITIONS)
        for word in si.HOLD_CODES + si.HELD_PARTS + ("## A held month", "XB-StockIssuesMonthly", "live_kinds"):
            self.assertIn(word, text)
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@(?!example\.com)[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text))


if __name__ == "__main__":
    unittest.main()
