"""Offline tests for the weekly marketplace job after the files are there (scripts/marketplace_weekly.py, #520 row 89).

Every order number, item code and price here is made up. Each test runs the real command, with the real match behind
it, over files that have the shape of the real ones, in a temp folder. Nothing is signed in to, opened or sent.
"""

import contextlib
import csv
import gzip
import hashlib
import io
import json
import shutil
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_match as mm  # noqa: E402
import marketplace_weekly as weekly  # noqa: E402
import sales_margin_outputs as outputs  # noqa: E402
import test_marketplace_items as items_tests  # noqa: E402
import test_marketplace_match as base  # noqa: E402
import test_marketplace_shopee_files as own_tests  # noqa: E402

ORDER = "2611FAKE000001"
HUB_NAME = "marketplace_net_sales.json"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree(folder):
    """Every file below a folder with its bytes, to show that nothing in it changed."""
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


class WeeklyCase(own_tests.OwnFilesCase):
    """A shop with an equal order every third day. The first run by hand was on 7 December; the job goes on from there."""

    def setUp(self):
        super().setUp()
        waits = mock.patch.object(weekly.time, "sleep")
        self.sleep = waits.start()
        self.addCleanup(waits.stop)
        self.sales = [row for row in self.sales if row[0] <= "2026-12-20"]
        self.months = ["2026-10", "2026-11", "2026-12", "2027-01"]
        for name in ("incoming", "finance", "sales", "shopee_drive", "receives", "work", "raw"):
            (self.dir / name).mkdir()
        self.hub = self.dir / "finance" / HUB_NAME
        self.settings_file = self.dir / "weekly.json"
        self.raw_settings = {
            "schema": "xb.marketplace_weekly.settings.v1", "route": "folder",
            "incoming_folder": str(self.dir / "incoming"), "match_settings": str(self.dir / "settings.json"),
            "autocount_finance_folder": str(self.dir / "finance"), "autocount_sales_folder": str(self.dir / "sales"),
            "shopee_folder": str(self.dir / "shopee_drive"), "stock_receives_folder": str(self.dir / "receives"), "hub_file": str(self.hub),
            "work_folder": str(self.dir / "work"), "raw_folder": str(self.dir / "raw"),
            "max_autocount_age_hours": 30, "max_files_age_days": 3,
        }
        self.shopee_sold(ORDER, 10900)
        self.every_day()
        self.on_screen = {}
        self.receives("20261201", ["SR-1", "2026-11-28", "SKU-A", "1", "yes"])

    # --- the files of one week
    def nightly(self, status="success"):
        """AutoCount's files of the night before `read_on`, with their manifest."""
        folder, names, day, written = self.dir / "sales", {}, date(2026, 8, 1), []
        for old in folder.iterdir():
            old.unlink()
        while str(day) <= self.read_on:
            month = str(day)[:7]
            following = (day + timedelta(days=31)).replace(day=1)
            path = folder / f"sales_lines_{month}.csv"
            last = min(str(following - timedelta(days=1)), self.read_on)
            with open(path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(base.SALES_HEADER)
                lines = [r for r in self.sales if r[0][:7] == month and r[0] <= self.read_on]
                writer.writerows(lines)
                written += lines
                writer.writerow([last, "IV", f"IV-S{month}", "1", "S1", "shopify", "", "FAKE-LOC", "", "SKU-S", "x", "product", "1.00", "1.00", "0.00", "1.00"])
            names[path.name] = sha(path)
            day = following
        self.feed.write_bytes(gzip.compress(json.dumps(items_tests.feed_of(written, {}, self.read_on)).encode("utf-8")))
        self.write_manifest(names, status)

    @property
    def feed(self):
        return self.dir / "finance" / "sales_margin_feed.json.gz"

    def write_manifest(self, names, status="success"):
        (self.dir / "finance" / "latest_manifest.json").write_text(json.dumps(
            {"status": status, "as_of_local": f"{self.read_on}T02:40:11", "outputs": {"finance": {self.feed.name: sha(self.feed)}, "sales": names}}), encoding="utf-8")

    def receives(self, day, *rows):
        """A list of the goods received back, as somebody puts it into its folder."""
        path = self.dir / "receives" / f"stock-receives-FAKE-{day}.csv"
        with open(path, "w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerows([["document_number", "date", "item_code", "quantity", "return"], *rows])
        return path

    def pull(self, read_on=None, months=None, returned=()):
        """A new set of files from SiteGiant, exported on the day of the run, with its receipt."""
        self.export_number += 1
        self.read_on = read_on or self.read_on
        self.list_goes_to(str(date.fromisoformat(self.read_on) - timedelta(days=1)))
        for order in returned:
            self.came_back(order, "SKU-A", number="R1", day=str(date.fromisoformat(self.read_on) - timedelta(days=2)))
        self.nightly()
        for old in (self.dir / "incoming").iterdir():
            old.unlink()
        newest = date.fromisoformat(self.read_on) - timedelta(days=5)
        if months is None:
            months = [str(newest)[:7]]
            for _ in range(2):
                months.insert(0, str(date.fromisoformat(f"{months[0]}-01") - timedelta(days=1))[:7])
        self.entries = []
        for month in months:
            for channel in ("Shopee", "Lazada"):
                rows = [r for r in self.payments[channel] if r["Order Date"][:7] == month and r["Order Date"][:10] <= self.read_on]
                self.put(f"{channel} payments", month, self.export(f"{channel.lower()}-{month}", self.headers[channel], rows, "incoming", zipped=True), len(rows))
        for left in (self.dir / "incoming").glob("*-2*.xlsx"):
            left.unlink()  # only the zip is what was downloaded
        self.put("returns", None, self.export("returns", self.headers["returns"], self.returns, "incoming"), len(self.returns))
        self.receipt()

    def put(self, what, month, path, rows):
        self.entries.append({"what": what, "name": path.name, "on_screen": rows, "sha256": sha(path), **({"month": month} if month else {})})

    def receipt(self, **changes):
        receipt = {"schema": "xb.sitegiant.pulled_files.v1", "pulled_on": self.read_on, "files": self.entries, **changes}
        (self.dir / "incoming" / "pulled_files.json").write_text(json.dumps(receipt), encoding="utf-8")

    def entry(self, what, month=None):
        return next(e for e in self.entries if (e["what"], e.get("month")) == (what, month))

    # --- running
    def command(self, *argv, expect=0, now=None):
        self.settings_file.write_text(json.dumps(self.raw_settings), encoding="utf-8")
        (self.dir / "settings.json").write_text(json.dumps(self.settings), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = weekly.main([*argv, "--config", str(self.settings_file)], now=lambda: now or datetime.fromisoformat(f"{self.read_on}T06:15:00"))
        self.said = out.getvalue() + err.getvalue()
        self.assertEqual(code, expect, self.said + self.stop_text())
        return self.said

    def stop_text(self):
        path = self.dir / "work" / "last_stop.txt"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def stops(self, code, *argv, where=None, **options):
        """The command ends with that code, and neither the chain nor the Hub's file moved."""
        before = self.kept()
        self.command(*(argv or ("run",)), expect=1, **options)
        self.assertIn(f"({code})", self.said)
        if where is not None:
            self.assertIn(where, self.said)
        self.assertEqual(self.kept(), before)

    def kept(self):
        return tree(self.dir / "work" / "runs"), self.hub.read_bytes() if self.hub.exists() else None

    def status(self):
        return json.loads((self.dir / "work" / "last_run_status.json").read_text(encoding="utf-8"))

    def runs(self):
        return sorted(p.name for p in (self.dir / "work" / "runs").iterdir())

    def record(self, name=None):
        return json.loads((self.dir / "work" / "runs" / (name or self.runs()[-1]) / "run.json").read_text(encoding="utf-8"))

    def by_hand(self, out="by_hand", read_on="2026-12-07"):
        """The first run, made by a person as in the runbook. Its result is on the Hub."""
        self.pull(read_on)
        payments = [str(self.dir / "incoming" / e["name"]) for e in self.entries if e["what"] != "returns"]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            (self.dir / "settings.json").write_text(json.dumps(self.settings), encoding="utf-8")
            code = mm.main(["--settings", str(self.dir / "settings.json"), "--out", str(self.dir / out), "--first-run", "--month", read_on[:7],
                            "--autocount-read-on", read_on, "--sales-lines", *map(str, (self.dir / "sales").iterdir()), "--sitegiant-payments", *payments,
                            "--sitegiant-returns", str(self.dir / "incoming" / "returns.xlsx")])
        self.assertEqual(code, 0, err.getvalue())
        shutil.copyfile(self.dir / out / HUB_NAME, self.hub)

    def started(self):
        self.by_hand(read_on="2026-12-07")
        self.command(*self.start_from())

    def start_from(self, folder="by_hand", returns="incoming/returns.xlsx"):
        return "start-from", "--folder", str(self.dir / folder), "--returns", str(self.dir / returns)

    def hub_data(self, path=None):
        return json.loads(Path(path or self.hub).read_text(encoding="utf-8"))

    def on_hub(self, order=ORDER, path=None):
        """[as shown in cents, mark, changed after Confirmed] of an order in the Hub's file."""
        return next(o[2:5] for m in self.hub_data(path)["months"] for o in m["orders"] if o[0] == order)


class ChainTest(WeeklyCase):
    """Four weeks in a row: Confirmed marks are never lost, and a change is told once."""

    def test_four_weeks(self):
        self.started()
        self.assertEqual(self.on_hub(), [10000, "Provisional", 0])

        self.pull("2026-12-14")
        self.command("run")
        self.assertEqual(self.on_hub(), [10000, "Provisional", 0])
        self.assertEqual((self.record()["month"], self.record()["previous"]), ("2026-12", "0001-20261207"))

        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual(self.on_hub(), [10000, "Confirmed", 0])
        self.assertEqual(self.status()["confirmed_changed"], 0)

        self.pull("2026-12-28", returned=[ORDER])  # row 20 of the plan's test matrix
        self.command("run")
        self.assertEqual(self.on_hub(), [10000, "Confirmed", -10000])
        self.assertEqual(self.status()["confirmed_changed"], 1)
        self.assertEqual([c for c in self.record()["changed_after_confirmed"] if c["new"]], [{
            "month": "2026-11", "channel": "Shopee", "orders": 1, "orders_confirmed": 10000, "orders_now": 0,
            "month_confirmed": None, "month_now": None, "new": True}])

        self.pull("2027-01-04")
        self.command("run")
        self.assertEqual(self.on_hub(), [10000, "Confirmed", -10000])
        self.assertEqual(self.status()["confirmed_changed"], 0)
        self.assertEqual([c["new"] for c in self.record()["changed_after_confirmed"]], [False])
        self.assertEqual(self.runs(), ["0001-20261207", "0002-20261214", "0003-20261221", "0004-20261228", "0005-20270104"])
        self.assertEqual([p.name for p in (self.dir / "finance").iterdir() if "net_sales" in p.name], [HUB_NAME])  # no second copy beside it

    def test_another_change_beside_an_old_one_is_new(self):
        self.shopee_sold("2611FAKE000002", 10900)
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        self.pull("2026-12-28", returned=[ORDER])
        self.command("run")
        self.pull("2027-01-04", returned=["2611FAKE000002"])
        self.command("run")
        self.assertEqual((self.status()["confirmed_changed"], self.record()["changed_after_confirmed"][0]["orders"]), (1, 2))

    def test_a_change_that_grows_is_new_again(self):
        order = "2611FAKE000002"
        self.shopee_sold(order, 21800, items=[("SKU-A", 1, 10900), ("SKU-B", 1, 10900)])
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        for number, item, day, now in (("R1", "SKU-A", "2026-12-28", 10000), ("R2", "SKU-B", "2027-01-04", 0)):
            self.came_back(order, item, number=number, day=day)
            self.pull(day)
            self.command("run")
            self.assertEqual((self.on_hub(order), self.status()["confirmed_changed"]), ([20000, "Confirmed", now - 20000], 1))

    def test_a_closed_month_that_changes_is_told_with_its_figures(self):
        """By a return, and then by a late order alone, on a day that had none: no order and no day of before changed."""
        self.started()
        self.pull("2027-01-04")
        self.command("run")
        change = {"month": "2026-11", "channel": "Shopee", "month_confirmed": 20000, "new": True}
        for day, returned, late, now in (("2027-01-11", [ORDER], None, 10000), ("2027-01-18", [], "2611FAKE000003", 20000)):
            if late:
                self.shopee_sold(late, 10900, day="2026-11-11")
            self.pull(day, returned=returned)
            self.command("run")
            told = self.record()["changed_after_confirmed"]
            self.assertEqual([{key: c[key] for key in change} for c in told], [change])
            self.assertEqual((told[0]["month_now"], self.status()["confirmed_changed"]), (now, 1))

    def test_a_missed_week_leaves_no_gap(self):
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        self.pull("2027-01-11", returned=[ORDER])  # nothing ran on 28 December and 4 January
        self.command("run")
        self.assertEqual(self.on_hub(), [10000, "Confirmed", -10000])
        self.assertEqual((self.record()["month"], [m["month"] for m in self.hub_data()["months"][::2]]),
                         ("2027-01", ["2026-10", "2026-11", "2026-12", "2027-01"]))

    def test_the_job_never_starts_a_chain_by_itself(self):
        self.by_hand()
        self.pull("2026-12-14")
        self.stops("no_chain")

    def test_a_damaged_last_run_is_not_passed_over(self):
        self.started()
        self.pull("2026-12-14")
        self.command("run")
        self.pull("2026-12-21")
        reported = self.dir / "work" / "runs" / "0002-20261214" / "reported.json"
        good = reported.read_bytes()
        other = good.replace(b'"confirmed": null', b'"confirmed": 1', 1)
        self.assertNotEqual(other, good)
        for damage in (lambda: reported.write_bytes(good[:-20]), lambda: reported.write_bytes(other), reported.unlink, lambda: (reported.parent / "run.json").write_text("{}", encoding="utf-8")):
            damage()
            self.stops("last_run_damaged")
            reported.write_bytes(good)

    def test_a_last_run_without_its_day_is_damaged(self):
        """Nobody would know which visit it was."""
        self.started()
        self.pull("2026-12-14")
        path = self.dir / "work" / "runs" / "0001-20261207" / "run.json"
        good = json.loads(path.read_text(encoding="utf-8"))
        for made_at in (None, "", "soon"):
            path.write_text(json.dumps({**good, "made_at": made_at}), encoding="utf-8")
            self.stops("last_run_damaged")
        path.write_text(json.dumps({key: value for key, value in good.items() if key != "made_at"}), encoding="utf-8")
        self.stops("last_run_damaged")

    def test_a_missing_last_run_is_not_passed_over(self):
        """Also when its result never reached the Hub, or when no run is left at all."""
        self.started()
        runs, away = self.dir / "work" / "runs", self.dir / "away"
        away.mkdir()
        self.pull("2026-12-14")
        self.hub.rename(away / HUB_NAME)
        self.command("run", expect=1)
        self.assertIn("(hub_missing)", self.said)
        (away / HUB_NAME).rename(self.hub)
        self.pull("2026-12-21")
        for gone in ("0002-20261214", "0001-20261207"):
            (runs / gone).rename(away / gone)
            for command in (("run",), ("run", "--no-hub"), ("check-files",), self.start_from()):
                self.stops("last_run_damaged", *command, where="0002-20261214")
        for back in ("0001-20261207", "0002-20261214"):
            (away / back).rename(runs / back)
        self.command("run")
        self.assertEqual(self.record()["previous"], "0002-20261214")

    def test_the_pc_stops_before_it_noted_the_newest_run(self):
        self.started()
        self.pull("2026-12-14")
        real = weekly._write_json

        def dies(path, raw):
            if path.name == "newest_run.json":
                raise KeyboardInterrupt
            real(path, raw)
        with mock.patch.object(weekly, "_write_json", dies), self.assertRaises(KeyboardInterrupt):
            self.command("run")
        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual(self.record()["previous"], "0002-20261214")

    def test_a_note_of_the_newest_run_that_cannot_be_read(self):
        """Taken for no note, a missing last run would be passed over."""
        self.started()
        self.pull("2026-12-14")
        for text in ("", "{", "[]", '{"run": 3}', '{"run": "../x"}', "\0" * 30):
            with self.subTest(text):
                (self.dir / "work" / "newest_run.json").write_text(text, encoding="utf-8")
                self.stops("work_folder_error")

    def test_the_folder_of_another_run_under_the_last_name(self):
        self.started()
        self.pull("2026-12-14")
        self.command("run")
        runs = self.dir / "work" / "runs"
        good = (runs / "0002-20261214" / "run.json").read_text(encoding="utf-8")
        for change in ({"run": "0001-20261207"}, {"schema": "xb.other.v1"}):
            (runs / "0002-20261214" / "run.json").write_text(json.dumps({**json.loads(good), **change}), encoding="utf-8")
            self.stops("last_run_damaged")

    def test_the_pc_stops_before_a_run_is_finished(self):
        """The half result is thrown away, the last good run stays, and the same files can be used again."""
        self.started()
        self.pull("2026-12-14")
        before = self.kept()
        with mock.patch.object(weekly.RunHistory, "commit", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.command("run")
        self.assertEqual(self.kept(), before)
        for left in ("runs/0002-20261214.partial", "raw/0002-20261214.partial", "raw/0002-20261214"):  # what a power cut leaves
            folder = self.dir / ("work" if left.startswith("runs") else "") / left
            folder.mkdir()
            (folder / "reported.json").write_text("half", encoding="utf-8")
        self.command("run")
        self.assertEqual(self.runs(), ["0001-20261207", "0002-20261214"])
        self.assertFalse((self.dir / "raw" / "0002-20261214" / "reported.json").exists())

    def test_a_result_that_lost_a_confirmed_figure_is_refused(self):
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        self.pull("2026-12-28")
        real = mm.run_sales

        def forgets(args, today):
            facts = real(args, today)
            path = Path(args.out) / "reported.json"
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["months"]["2026-11"]["Shopee"]["orders"][ORDER].update(confirmed=None, why="x")
            path.write_text(json.dumps(raw), encoding="utf-8")
            return facts
        with mock.patch.object(mm, "run_sales", forgets):
            self.stops("confirmed_lost")
        self.command("run")

    def test_a_confirmed_figure_at_another_amount_is_refused(self):
        """Of an order and a day, in the file for the next run and in the file for the Hub."""
        def kept(raw):
            return raw["months"]["2026-11"]["Shopee"]

        def shown(raw, what, key):
            month = next(m for m in raw["months"] if (m["month"], m["platform"]) == ("2026-11", "Shopee"))
            return next(entry for entry in month[what] if entry[0] == key)
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        self.pull("2026-12-28")
        real = mm.run_sales
        for name, change in (("reported.json", lambda raw: kept(raw)["orders"][ORDER].update(confirmed=9999)),
                             ("reported.json", lambda raw: kept(raw)["days"]["2026-11-10"].__setitem__(1, 9999)),
                             (HUB_NAME, lambda raw: shown(raw, "orders", ORDER).__setitem__(2, 9999)),
                             (HUB_NAME, lambda raw: shown(raw, "days", "2026-11-10").__setitem__(1, 9999)),
                             (HUB_NAME, lambda raw: shown(raw, "orders", ORDER).__setitem__(3, "Provisional"))):
            def other(args, today, name=name, change=change):
                facts = real(args, today)
                path = Path(args.out) / name
                raw = json.loads(path.read_text(encoding="utf-8"))
                change(raw)
                path.write_text(json.dumps(raw), encoding="utf-8")
                return facts
            with mock.patch.object(mm, "run_sales", other):
                self.stops("confirmed_lost")
        self.command("run")

    def test_another_run_at_the_same_time_changes_nothing(self):
        self.started()
        self.pull("2026-12-14")
        with weekly.RunLock(self.dir / "work"):
            self.stops("run_in_progress")
        self.assertFalse((self.dir / "work" / "last_run_status.json").exists())
        self.command("run")


class StartFromTest(WeeklyCase):
    def test_a_later_run_by_hand_can_take_over(self):
        self.started()
        self.pull("2026-12-14")
        self.command("run")
        out, last = self.dir / "second", self.dir / "work" / "runs" / "0002-20261214"
        shutil.copytree(last, out)
        self.command(*self.start_from("second"))
        self.assertNotIn("CHECK", self.said)
        self.assertEqual((self.runs()[-1], self.record()["started_from_hand"]), ("0003-20261214", True))

    def test_its_two_files_must_belong_together(self):
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        last = self.dir / "work" / "runs" / self.runs()[-1]
        shutil.copyfile(last / "reported.json", self.dir / "by_hand" / "reported.json")
        self.stops("not_a_result", *self.start_from())

    def test_the_job_does_not_copy_a_result_made_by_hand(self):
        self.started()
        self.hub.write_text(json.dumps({**self.hub_data(), "return_days": 34}), encoding="utf-8")
        self.stops("already_used")
        self.assertEqual(self.status()["hub"], "not_tried")

    def test_one_that_lacks_a_confirmed_figure_cannot(self):
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        self.stops("confirmed_lost", *self.start_from())

    def test_a_folder_without_a_result_is_refused(self):
        self.pull("2026-12-14")
        self.stops("not_a_result", *self.start_from("incoming"))

    def test_the_return_list_must_be_one_that_the_run_read(self):
        """Without it the first run could not see that a return is gone."""
        self.by_hand()
        shutil.copyfile(self.dir / "incoming" / "returns.xlsx", self.dir / "whole.xlsx")
        shutil.copyfile(self.dir / "incoming" / self.entry("Lazada payments", "2026-11")["name"], self.dir / "payments.zip")
        self.came_back(ORDER, "SKU-A", number="R7")
        self.pull("2026-12-14")
        self.stops("wrong_returns", *self.start_from())  # a newer list
        self.stops("wrong_returns", *self.start_from(returns="none.xlsx"))
        self.stops("wrong_returns", *self.start_from(returns="payments.zip"))  # read by that run, but another report
        self.command(*self.start_from(returns="whole.xlsx"))

    def test_the_first_run_knows_the_returns_of_the_run_by_hand(self):
        self.came_back(ORDER, "SKU-A", status="CLOSED", day="2026-11-28")
        self.started()
        self.returns = [r for r in self.returns if r["COID"] != ORDER]
        self.pull("2026-12-14")
        self.stops("returns_missing", where="returns, 1 missing")

    def test_a_set_older_than_the_run_by_hand(self):
        """Lazada took money back in between. The older set would put it on the Hub as a sale again."""
        order = "900000FAKE77"
        self.lazada_row(order, price=10900)
        self.invoice("Lazada", order, "IV-FAKE77", "2026-11-10", [("SKU-A", 1, 10900)])
        self.pull("2026-12-13")
        older = [(p.name, p.read_bytes()) for p in (self.dir / "incoming").iterdir()]
        self.payments["Lazada"][-1].update({"Reversal Item Price": "-109.00"})
        self.by_hand(read_on="2026-12-14")
        self.command(*self.start_from())
        for name, data in older:
            (self.dir / "incoming" / name).write_bytes(data)
        self.stops("old_export")

    def test_a_run_by_hand_older_than_the_last_run(self):
        """All of one day: by hand 09:00, Lazada takes money back, the good run 10:00. The run of 09:00 would bring the sale back."""
        order = "900000FAKE77"
        self.started()
        self.lazada_row(order, price=10900)
        self.invoice("Lazada", order, "IV-FAKE77", "2026-11-10", [("SKU-A", 1, 10900)])
        self.export_time = "T09:00:00+08:00"
        self.by_hand("second", read_on="2026-12-14")
        shutil.copyfile(self.dir / "incoming" / "returns.xlsx", self.dir / "second.xlsx")
        self.payments["Lazada"][-1].update({"Reversal Item Price": "-109.00"})
        self.export_time = "T10:00:00+08:00"
        self.pull("2026-12-14")
        self.command("run")
        self.stops("old_export", *self.start_from("second", "second.xlsx"), where="returns")

    def test_a_return_list_that_a_person_saved_again(self):
        """Excel and Python write the same time with a Z. Read as London time it would be the next day, and refuse good files."""
        self.export_time = "T23:19:12Z"
        self.started()
        self.export_time = "T06:10:00+08:00"
        self.pull("2026-12-08")
        self.command("run")

    def test_a_run_by_hand_without_a_return_of_the_last_run_is_said(self):
        """The way out when a return is rightly gone. A person decided it, so it goes on, but never silently."""
        self.came_back(ORDER, "SKU-A", status="CLOSED", day="2026-11-28")
        self.started()
        self.returns = [r for r in self.returns if r["COID"] != ORDER]
        self.by_hand(out="second", read_on="2026-12-08")
        self.command(*self.start_from("second"))
        self.assertIn("CHECK: returns of the last run that are not on this list: 1.", self.said)
        self.pull("2026-12-14")
        self.command("run")


class FileCheckTest(WeeklyCase):
    """Rows 16 and 17 of the plan's test matrix: a set is used whole or not at all."""

    def setUp(self):
        super().setUp()
        self.started()
        self.pull("2026-12-14")

    def incoming(self, name):
        return self.dir / "incoming" / name

    def test_a_good_set(self):
        self.assertIn("(files_ok)", self.command("check-files"))
        self.assertEqual(list((self.dir / "raw").iterdir()), [])

    def test_no_receipt_or_a_broken_one(self):
        self.incoming("pulled_files.json").unlink()
        self.stops("list_missing")
        self.command("check-files", "--files", str(self.dir / "nowhere"), expect=1)
        self.assertIn("(incoming_missing)", self.said)
        (self.dir / "empty").mkdir()
        (self.dir / "empty" / "desktop.ini").write_text("", encoding="utf-8")  # Windows puts it there by itself
        self.command("check-files", "--files", str(self.dir / "empty"), expect=1)
        self.assertIn("(no_files)", self.said)
        self.incoming("pulled_files.json").write_text("{", encoding="utf-8")
        self.stops("receipt_invalid")
        for change in ({"schema": "x"}, {"files": []}, {"files": [{**self.entries[0], "name": "../x.zip"}]}, {"files": [{**self.entries[0], "on_screen": "9"}]},
                       {"files": [*self.entries[1:], self.entries[1]]}, {"files": [*self.entries, {**self.entries[0], "name": "again.zip"}]},
                       {"files": [*self.entries[1:], {**self.entries[0], "name": self.entries[1]["name"]}]}, {"pulled_on": "today"}, {"more": 1}):
            self.receipt(**change)
            self.stops("receipt_invalid")

    def test_half_a_file(self):
        path = self.incoming("shopee-2026-11.zip")
        path.write_bytes(path.read_bytes()[:-100])
        self.stops("file_incomplete", where="Shopee payments 2026-11")
        self.entry("Shopee payments", "2026-11")["sha256"] = sha(path)  # a receipt written over half a file
        self.receipt()
        self.stops("file_unreadable", where="Shopee payments 2026-11")

    def test_a_file_is_missing(self):
        self.incoming("lazada-2026-10.zip").unlink()
        self.stops("file_missing", where="Lazada payments 2026-10")

    def test_a_month_or_the_return_list_is_not_in_the_set(self):
        for left_out in (("Shopee payments", "2026-10"), ("returns", None)):
            self.receipt(files=[e for e in self.entries if (e["what"], e.get("month")) != left_out])
            self.stops("set_incomplete", where=" ".join(filter(None, left_out)))

    def test_a_file_too_many(self):
        extra = self.export("shopee-2026-09", self.headers["Shopee"], self.payments["Shopee"], "incoming")
        self.put("Shopee payments", "2026-09", extra, 9)
        self.receipt()
        self.stops("set_incomplete", where="Shopee payments 2026-09")

    def test_the_months_must_be_the_newest_three(self):
        self.pull("2026-12-14", months=["2026-09", "2026-10", "2026-11"])
        self.stops("set_incomplete", where="Shopee payments 2026-12")

    def test_an_older_month_can_be_asked_for(self):
        self.pull("2026-12-14", months=["2026-10", "2026-11", "2026-12"])
        self.pull("2027-01-18", months=["2026-10", "2026-11", "2026-12"])
        self.command("run", "--month", "2026-12")
        self.assertEqual(self.record()["month"], "2026-12")

    def test_an_empty_report(self):
        entry = self.entry("Lazada payments", "2026-11")
        path = self.export("lazada-2026-11", self.headers["Lazada"], [], "incoming")
        entry.update(name=path.name, sha256=sha(path), on_screen=0)
        self.receipt()
        self.stops("empty_report", where="Lazada payments 2026-11")

    def test_two_reports_with_their_months_swapped(self):
        one, other = self.entry("Shopee payments", "2026-10"), self.entry("Shopee payments", "2026-11")
        for key in ("name", "sha256", "on_screen"):
            one[key], other[key] = other[key], one[key]
        self.receipt()
        self.stops("wrong_month", where="Shopee payments 2026-10")

    def test_two_reports_with_their_channels_swapped(self):
        one, other = self.entry("Shopee payments", "2026-11"), self.entry("Lazada payments", "2026-11")
        for key in ("name", "sha256", "on_screen"):
            one[key], other[key] = other[key], one[key]
        self.receipt()
        self.stops("wrong_report", where="2026-11")

    def test_shopee_and_the_return_list_must_have_the_rows_of_the_screen(self):
        for what, month in (("Shopee payments", "2026-11"), ("returns", None)):
            for more in (1, -1):
                with self.subTest(what=what, more=more):
                    self.entry(what, month)["on_screen"] += more
                    self.receipt()
                    self.stops("rows_differ", where=what)
                    self.entry(what, month)["on_screen"] -= more

    def test_a_return_with_two_items_is_one_on_the_screen(self):
        self.pull("2026-12-14", returned=[ORDER])
        self.returns.append({**self.returns[-1], "iSKU": "SKU-B"})
        self.returns.append({**self.returns[-1], "iSKU": "SKU-B"})
        path, entry = self.export("returns", self.headers["returns"], self.returns, "incoming"), self.entry("returns")
        entry["sha256"] = sha(path)
        self.receipt()
        self.command("check-files")

    def test_lazada_shows_more_than_it_exports_but_never_fewer(self):
        entry = self.entry("Lazada payments", "2026-11")
        entry["on_screen"] += 5
        self.receipt()
        self.command("check-files")
        entry["on_screen"] -= 6
        self.receipt()
        self.stops("rows_differ", where="Lazada payments 2026-11")

    def test_lazada_has_fewer_rows_than_last_time(self):
        self.command("run")
        self.payments["Lazada"].remove(next(r for r in self.payments["Lazada"] if r["Order Date"][:10] == "2026-11-10"))
        self.pull("2026-12-21")
        self.stops("fewer_rows", where="Lazada payments 2026-11")
        self.assertIn("(files_ok)", self.command("check-files", "--fewer-rows-ok"))

    def test_a_return_of_the_last_run_is_gone(self):
        """The order would be Confirmed at its full sale. The number of returns does not show it when another one is new."""
        closed = self.came_back(ORDER, "SKU-A", number="R7", status="CLOSED", day="2026-11-28")
        self.pull("2026-12-14")
        self.command("run")
        self.assertEqual(self.on_hub(), [10000, "Provisional", 0])
        self.returns.remove(closed)
        for more, now in ((None, "2026-12-21"), ("R8", "2026-12-21"), ("R9", "2026-12-28")):
            with self.subTest(more=more):
                if more:
                    self.came_back("2611FAKE000077", "SKU-Z", number=more, day="2026-12-10")
                self.pull(now)
                for command in (("run",), ("run", "--no-hub"), ("run", "--fewer-rows-ok"), ("check-files",)):
                    self.stops("returns_missing", *command, where="returns, 1 missing")
        self.command("run", expect=1)
        self.assertIn("order ..0001, return ..R7", self.stop_text())
        self.assertNotIn("0001", self.said + json.dumps(self.status()))
        self.returns.append(closed)
        self.pull("2026-12-28")
        self.command("run")
        self.assertEqual(self.on_hub(), [10000, "Provisional", 0])

    def test_a_return_may_change_its_status_and_items(self):
        returned = self.came_back(ORDER, "SKU-A", number="R7", status="PROCESSING", day="2026-11-28")
        self.pull("2026-12-14")
        self.command("run")
        returned.update({"Return Order Status": "ACCEPTED", "iSKU": "SKU-B"})
        self.pull("2026-12-21")
        self.command("check-files")

    def test_the_returns_are_remembered_by_a_run_for_an_older_month(self):
        self.command("run")
        closed = self.came_back(ORDER, "SKU-A", number="R7", status="CLOSED", day="2026-11-28")
        self.pull("2027-01-11", months=["2026-10", "2026-11", "2026-12"])
        self.command("run", "--month", "2026-12")
        self.returns.remove(closed)
        self.pull("2027-01-18")
        self.stops("returns_missing", where="returns, 1 missing")

    def test_the_rows_of_a_month_are_remembered_over_runs_that_did_not_read_it(self):
        self.command("run")
        self.pull("2027-01-11")
        self.command("run")
        self.payments["Lazada"].remove(next(r for r in self.payments["Lazada"] if r["Order Date"][:10] == "2026-10-10"))
        self.pull("2027-01-18", months=["2026-10", "2026-11", "2026-12"])
        self.stops("fewer_rows", "run", "--month", "2026-12", where="Lazada payments 2026-10")

    def test_an_old_export(self):
        self.read_on = "2026-12-20"
        self.nightly()
        self.stops("old_export")

    def test_a_set_older_than_the_last_one(self):
        """It was never used, but it cannot show what changed since. Its return list could even take a return away again."""
        older = [(p.name, p.read_bytes()) for p in (self.dir / "incoming").iterdir()]
        self.pull("2026-12-15")
        self.command("run")
        for name, data in older:
            self.incoming(name).write_bytes(data)
        self.stops("old_export")

    def test_two_sets_of_one_day(self):
        """Only the time inside SiteGiant's files tells which one is newer."""
        older = [(p.name, p.read_bytes()) for p in (self.dir / "incoming").iterdir()]
        self.export_time = "T10:05:00+08:00"
        self.pull("2026-12-14")
        self.command("run")
        for name, data in older:
            self.incoming(name).write_bytes(data)
        self.stops("old_export", where="Shopee payments 2026-10")
        self.pull("2026-12-14")  # other files of the very same second
        self.stops("old_export")
        self.export_time = "T10:05:01+08:00"
        self.pull("2026-12-14")
        self.command("run")

    def test_the_newest_file_of_the_last_set_counts(self):
        """The return list was exported first. A set from between the two is older than the reports of the last run."""
        self.export_time = "T10:20:00+08:00"
        self.pull("2026-12-14")
        self.export_time = "T10:10:00+08:00"
        path = self.export("returns", self.headers["returns"], self.returns, "incoming")
        self.entry("returns").update(sha256=sha(path))
        self.receipt()
        self.command("run")
        self.assertEqual(self.record()["exported"], "2026-12-14T10:20:00")
        self.export_time = "T10:15:00+08:00"
        self.pull("2026-12-14")
        self.stops("old_export")

    def test_one_older_file_in_a_newer_set(self):
        self.export_time = "T10:05:00+08:00"
        older = self.incoming("lazada-2026-11.zip").read_bytes()
        self.pull("2026-12-14")
        self.command("run")
        self.export_time = "T10:10:00+08:00"
        self.pull("2026-12-14")
        self.incoming("lazada-2026-11.zip").write_bytes(older)
        self.entry("Lazada payments", "2026-11").update(sha256=sha(self.incoming("lazada-2026-11.zip")))
        self.receipt()
        self.stops("old_export", where="Lazada payments 2026-11")

    def test_a_file_that_does_not_say_its_time(self):
        for time in ("", "Tsoon"):
            self.export_time = time
            self.pull("2026-12-14")
            self.stops("file_unreadable", where="Shopee payments 2026-10")

    def test_a_file_of_another_day_than_the_receipt_says(self):
        self.receipt(pulled_on="2026-12-13")
        self.stops("old_export", where="Shopee payments 2026-10")

    def test_files_that_were_used_before(self):
        self.command("run")
        self.stops("already_used")
        used = [e for e in self.entries if e["what"] == "Shopee payments" and e["month"] == "2026-10"][0]
        kept = self.incoming(used["name"]).read_bytes()
        self.pull("2026-12-14")
        self.incoming(used["name"]).write_bytes(kept)
        self.entry("Shopee payments", "2026-10").update(sha256=used["sha256"])
        self.receipt()
        self.stops("already_used", where="Shopee payments 2026-10")

    def test_a_used_list_beside_another_or_a_changed_file(self):
        """Somebody put new files there and left the old list. The folder must be emptied first (#520 row 151)."""
        self.command("run")
        self.incoming("Thumbs.db").write_bytes(b"x")
        self.incoming("DESKTOP.INI").write_bytes(b"x")
        if sys.platform == "win32":  # there it is one name, whatever its capitals
            self.incoming("returns.xlsx").rename(self.incoming("RETURNS.XLSX"))
        self.stops("already_used")
        for name in ("shopee-2027-01.zip", "pulled_files.json.txt"):
            self.incoming(name).write_bytes(b"new")
            self.stops("list_missing")
            self.stops("list_missing", "check-files")
            self.incoming(name).unlink()
        path = self.incoming("shopee-2026-11.zip")
        used = path.read_bytes()
        path.write_bytes(used + b"x")
        self.stops("list_missing")
        path.write_bytes(used)
        self.incoming("lazada-2026-11.zip").unlink()  # taken away is not changed
        self.stops("already_used")

    def test_a_used_file_that_cannot_be_opened_is_named(self):
        self.command("run")
        read = Path.read_bytes

        def locked(path):
            if path == self.incoming("returns.xlsx"):
                raise PermissionError("in use")
            return read(path)
        with mock.patch.object(Path, "read_bytes", locked):
            self.stops("file_unreadable", where="returns")

    def test_what_windows_puts_in_a_folder_is_no_file(self):
        for n, name in enumerate(("Thumbs.db", "THUMBS.DB", "Desktop.ini", "desktop.ini")):
            folder = self.dir / f"folder {n}"
            folder.mkdir()
            (folder / name).write_bytes(b"x")
            self.stops("no_files", "check-files", "--files", str(folder))

    def test_a_used_return_list_beside_new_reports(self):
        used = self.incoming("returns.xlsx").read_bytes()
        self.command("run")
        self.pull("2026-12-14")
        self.incoming("returns.xlsx").write_bytes(used)
        self.entry("returns").update(sha256=sha(self.incoming("returns.xlsx")))
        self.receipt()
        self.stops("already_used", where="returns")

    def test_the_files_given_are_left_alone(self):
        before = tree(self.dir / "incoming")
        self.command("run")
        self.assertEqual(tree(self.dir / "incoming"), before)
        self.assertEqual([p.name for p in (self.dir / "raw").iterdir()], ["0002-20261214"])

    def test_a_refused_set_leaves_no_copy(self):
        self.entry("Shopee payments", "2026-11")["on_screen"] += 1
        self.receipt()
        self.stops("rows_differ")
        self.assertEqual(list((self.dir / "raw").iterdir()), [])


class AutoCountFilesTest(WeeklyCase):
    def setUp(self):
        super().setUp()
        self.started()
        self.pull("2026-12-14")
        self.manifest = self.dir / "finance" / "latest_manifest.json"

    def test_older_than_30_hours(self):
        self.stops("autocount_old", now=datetime(2026, 12, 15, 9, 0))

    def test_older_than_those_of_the_last_run(self):
        self.command("run")
        self.export_time = "T10:05:00+08:00"
        self.pull("2026-12-14")
        self.read_on = "2026-12-13"
        self.nightly()
        self.stops("autocount_old", now=datetime(2026, 12, 14, 7, 0))

    def test_the_night_failed_or_left_no_manifest(self):
        self.nightly(status="failed")
        self.stops("autocount_failed")
        for change in ({"as_of_local": "2026-12-14T02:40:11+08:00"}, {"outputs": {"sales": []}}):
            self.nightly()
            self.manifest.write_text(json.dumps({**json.loads(self.manifest.read_text(encoding="utf-8")), **change}), encoding="utf-8")
            self.stops("autocount_missing")
        self.manifest.write_text("[]", encoding="utf-8")
        self.stops("autocount_missing")
        self.manifest.unlink()
        self.stops("autocount_missing")

    def test_a_half_synced_or_missing_file(self):
        path = self.dir / "sales" / "sales_lines_2026-11.csv"
        path.write_bytes(path.read_bytes()[:-5])
        self.stops("autocount_incomplete", where="2026-11")
        path.unlink()
        self.stops("autocount_missing", where="2026-11")

    def test_a_month_that_the_manifest_does_not_have(self):
        raw = json.loads(self.manifest.read_text(encoding="utf-8"))
        del raw["outputs"]["sales"]["sales_lines_2026-09.csv"]
        self.manifest.write_text(json.dumps(raw), encoding="utf-8")
        self.stops("autocount_missing", where="2026-09")

    def test_the_first_day_of_a_month_without_a_sale_yet(self):
        """The nightly builder writes no sales lines for it. The orders of the same night say whether that is right."""
        self.pull(read_on="2027-01-01")
        whole = json.loads(self.manifest.read_text(encoding="utf-8"))
        del whole["outputs"]["sales"]["sales_lines_2027-01.csv"]
        path = self.dir / "finance" / outputs.ORDER_LINES_NAME

        def orders_on(*days, **changes):
            path.write_bytes(gzip.compress(json.dumps({
                "schema": outputs.ORDER_LINES_SCHEMA, "version": outputs.ORDER_LINES_VERSION, "as_of_local": "2027-01-01T02:40:11", "data_from": "2026-08-01",
                "document_fields": list(outputs.DOCUMENT_FIELDS), "documents": [[(date.fromisoformat(day) - date(2026, 8, 1)).days, 0, "IV", "IV-1", "", None, []] for day in days],
                **changes}).encode("utf-8")))
            whole["outputs"]["finance"][path.name] = sha(path)
            self.manifest.write_text(json.dumps(whole), encoding="utf-8")

        self.manifest.write_text(json.dumps(whole), encoding="utf-8")
        self.stops("autocount_missing")  # no orders file: nobody can say
        orders_on("2026-12-31", "2027-01-01")
        self.stops("autocount_missing", where="2027-01")
        orders_on("2026-12-31", as_of_local="2026-12-31T02:40:11")
        self.stops("autocount_missing", where="2027-01")
        orders_on("2026-12-31")
        self.command("run")
        self.assertIn("(done)", self.said)


class MatchTest(WeeklyCase):
    def setUp(self):
        super().setUp()
        self.started()

    def test_the_match_stops(self):
        """Row 18. The words of the match stay in the private folder: they can hold the end of an order number."""
        self.came_back(ORDER, "SKU-A", status="BRAND_NEW")
        self.pull("2026-12-14")
        self.stops("match_stopped")
        self.assertIn("unknown return status 'BRAND_NEW'", self.stop_text())
        self.assertNotIn("BRAND_NEW", self.said + json.dumps(self.status()))
        self.assertEqual((self.status()["code"], self.status()["exit"]), ("match_stopped", 1))

    def test_a_return_that_was_only_just_asked_for_does_not_stop_the_run(self):
        """#520 row 95. Not decided: the order stays open for as long as the list says so."""
        order = "900000FAKE77"
        self.lazada_row(order, price=10900)
        self.invoice("Lazada", order, "IV-FAKE77", "2026-11-10", [("SKU-A", 1, 10900)])
        self.came_back(order, "SKU-A", platform="Lazada", status="REQUEST_INITIATE", day="2026-12-13")
        self.pull("2026-12-14")
        self.command("run")
        self.assertEqual(self.on_hub(order), [10000, "Provisional", 0])
        self.pull("2026-12-28")
        self.command("run")
        self.assertEqual(self.on_hub(order), [10000, "Provisional", 0])

    def test_an_order_without_a_reason_is_shown_all_the_same(self):
        """Row 19."""
        self.shopee_row("2611FAKE000007", 10900)
        self.invoice("Shopee", "2611FAKE000007", "IV-7", "2026-11-10", [("SKU-A", 1, 10000)])
        self.pull("2026-12-14")
        self.command("run")
        self.assertEqual((self.status()["code"], self.status()["orders_without_reason"]), ("done", 1))
        self.assertEqual(self.on_hub("2611FAKE000007")[0], 10000)

    def test_what_the_match_said_is_kept_beside_the_result(self):
        self.pull("2026-12-14")
        self.command("run")
        self.assertIn("2026-11 Shopee: Provisional", (self.dir / "work" / "runs" / self.runs()[-1] / "screen.txt").read_text(encoding="utf-8"))
        self.assertNotIn("Provisional", self.said)

    def february(self, last_seen, **returned):
        """The run of February reads December to February, so November is as it was when it was last seen."""
        self.months.append("2027-02")
        self.every_day()
        self.pull(last_seen)
        self.command("run")
        self.assertEqual(self.status()["run_again"], [])
        self.pull("2027-02-08", **returned)
        self.command("run")

    def test_an_older_month_that_was_closed_is_left_alone(self):
        self.february("2027-01-11")
        self.assertEqual((self.record()["month"], self.status()["run_again"]), ("2027-02", []))

    def test_an_older_month_that_can_close_now_is_named(self):
        self.february("2026-12-21")
        self.assertEqual(self.status()["run_again"], ["2026-11"])

    def test_an_older_month_with_a_new_return_is_named(self):
        self.february("2027-01-11", returned=[ORDER])
        self.assertEqual((self.record()["month"], self.status()["run_again"]), ("2027-02", ["2026-11"]))
        self.assertIn("CHECK: 2026-11 can settle now.", self.said)

    def test_an_older_month_whose_return_was_taken_back_is_named(self):
        self.months.append("2027-02")
        self.every_day()
        self.pull("2027-01-11", returned=[ORDER])
        self.command("run")
        self.assertEqual(self.on_hub(ORDER)[:2], [0, "Confirmed"])
        next(row for row in self.returns if row["COID"] == ORDER)["Return Order Status"] = "CANCELLED"
        self.pull("2027-02-08")
        self.command("run")
        self.assertEqual((self.record()["month"], self.status()["run_again"]), ("2027-02", ["2026-11"]))
        self.assertIn("CHECK: 2026-11 can settle now.", self.said)

    def test_nothing_private_is_said(self):
        """Row 28, over a good run and every kind of stop."""
        said = []
        self.pull("2026-12-14", returned=[ORDER])
        said.append(self.command("run") + json.dumps(self.status()))
        self.pull("2026-12-21")
        self.payments["Shopee"].append({**self.payments["Shopee"][0], "Shopee Payout Amount (SGD)": "1.00"})
        self.pull("2026-12-21")
        self.stops("match_stopped")
        said.append(self.said + json.dumps(self.status()))
        with mock.patch.object(mm, "run_sales", side_effect=KeyError(ORDER)):
            self.command("run", expect=3)
        said.append(self.said + json.dumps(self.status()))
        for text in said:
            for private in (ORDER, ORDER[-4:], str(self.dir), self.dir.name, "http", "Fake shop", "100.00", "10000", "109"):
                self.assertNotIn(private, text)


class HubCopyTest(WeeklyCase):
    """Rows 21 and 22."""

    def setUp(self):
        super().setUp()
        self.started()
        self.first = self.hub.read_bytes()
        self.pull("2026-12-14")

    def result(self, run="0002-20261214"):
        return (self.dir / "work" / "runs" / run / HUB_NAME).read_bytes()

    def failing(self, code, **options):
        """The run is good and kept, but the Hub's file did not change."""
        self.command("run", expect=1, **options)
        self.assertIn(f"({code})", self.said)
        self.assertEqual((self.status()["code"], self.runs()[-1]), (code, "0002-20261214"))

    def test_the_file_is_written_over_in_place(self):
        node = self.hub.stat().st_ino
        self.command("run")
        self.assertEqual((self.hub.read_bytes(), self.hub.stat().st_ino), (self.result(), node))

    def test_undo_gives_back_the_file_before_it(self):
        self.command("run")
        self.command("undo-hub-copy")
        self.assertEqual(self.hub.read_bytes(), self.first)
        self.assertEqual(self.runs()[-1], "0002-20261214")  # the result itself stays
        self.command("undo-hub-copy", expect=1)
        self.assertIn("(nothing_to_undo)", self.said)
        self.stops("already_used")  # and the job does not put it back by itself
        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual(self.hub.read_bytes(), self.result("0003-20261221"))
        self.command("undo-hub-copy")
        self.assertEqual(self.hub.read_bytes(), self.first)

    def test_undo_does_not_write_over_a_file_of_somebody_else(self):
        self.command("run")
        self.hub.write_bytes(self.first)
        self.stops("hub_changed_since", "undo-hub-copy")

    def test_nothing_to_undo(self):
        self.command("undo-hub-copy", expect=1)
        self.assertIn("(nothing_to_undo)", self.said)

    def test_missing(self):
        self.hub.unlink()
        self.failing("hub_missing")
        self.assertFalse(self.hub.exists())  # a wrong path or a drive that is not there: never make a new file

    def test_locked(self):
        with mock.patch.object(weekly, "_open_in_place", side_effect=PermissionError):
            self.failing("hub_copy_failed")
        self.assertTrue(self.sleep.called)
        self.assertEqual(self.hub.read_bytes(), self.first)
        self.command("run")  # next morning, with the same files
        self.assertIn("(hub_caught_up)", self.said)
        self.assertEqual(self.hub.read_bytes(), self.result())
        self.command("undo-hub-copy")
        self.assertEqual(self.hub.read_bytes(), self.first)

    def test_it_reads_back_something_else(self):
        real, calls = weekly._write_in_place, []

        def half(path, data):
            calls.append(len(data))
            real(path, data[:100] if len(calls) == 1 else data)
        with mock.patch.object(weekly, "_write_in_place", half):
            self.failing("hub_copy_failed")
        self.assertEqual((self.hub.read_bytes(), len(calls)), (self.first, 2))

    def test_the_pc_stops_in_the_middle_of_the_copy(self):
        real = weekly._write_in_place

        def dies(path, data):
            real(path, data[:100])
            raise KeyboardInterrupt
        with mock.patch.object(weekly, "_write_in_place", dies), self.assertRaises(KeyboardInterrupt):
            self.command("run")
        self.assertEqual(len(self.hub.read_bytes()), 100)
        self.command("run")
        self.assertIn("(hub_caught_up)", self.said)
        self.assertEqual(self.hub.read_bytes(), self.result())
        self.command("undo-hub-copy")
        self.assertEqual(self.hub.read_bytes(), self.first)

    def cut_short(self, command, new):
        """The power goes while the Hub's file is written: the new bytes up to a point, the old ones after it, and it still reads as a whole file."""
        old = self.hub.read_bytes()

        def dies(path, data):
            for at in range(1, len(old)):
                mix = data[:at] + old[at:]
                with contextlib.suppress(ValueError):
                    weekly.NetSales(mix)
                    if mix not in (old, data):
                        path.write_bytes(mix)
                        raise KeyboardInterrupt
            self.fail("no half-written file reads as a whole one")
        with mock.patch.object(weekly, "_write_in_place", dies), self.assertRaises(KeyboardInterrupt):
            self.command(command)
        self.assertNotIn(self.hub.read_bytes(), (old, new()))

    def test_a_half_written_file_that_reads_as_a_whole_one(self):
        for then in ("run", "undo-hub-copy"):
            with self.subTest(then=then):
                self.cut_short("run", lambda: self.result(self.runs()[-1]))
                self.command(then, expect=then == "undo-hub-copy")
                if then == "run":
                    self.assertIn("(hub_caught_up)", self.said)
                    self.command("undo-hub-copy")
                self.assertEqual(self.hub.read_bytes(), self.first)
                self.pull("2026-12-21")

    def test_an_undo_cut_short_that_reads_as_a_whole_file(self):
        self.command("run")
        self.cut_short("undo-hub-copy", lambda: self.first)
        self.command("undo-hub-copy", expect=1)
        self.assertIn("(nothing_to_undo)", self.said)
        self.assertEqual(self.hub.read_bytes(), self.first)

    def test_a_file_of_somebody_else_after_a_copy_that_was_cut_short(self):
        with mock.patch.object(weekly, "_write_in_place", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.command("run")
        theirs = json.dumps({**json.loads(self.first), "autocount_read_on": "2026-12-20"}).encode()
        self.hub.write_bytes(theirs)
        self.command("undo-hub-copy", expect=1)
        self.assertEqual(self.hub.read_bytes(), theirs)

    def test_half_a_file_whose_run_is_not_there(self):
        """Without the new file nobody can tell whose file is on the Hub, so it stays until the run is back."""
        self.cut_short("run", self.result)
        there, run = self.hub.read_bytes(), self.dir / "work" / "runs" / "0002-20261214"
        run.rename(self.dir / "away")
        self.stops("last_run_damaged", "undo-hub-copy", where="0002-20261214")
        self.assertEqual(self.hub.read_bytes(), there)
        (self.dir / "away").rename(run)
        self.command("undo-hub-copy", expect=1)
        self.assertEqual(self.hub.read_bytes(), self.first)

    def test_the_power_goes_during_the_undo(self):
        self.command("run")
        real = weekly._write_in_place
        for at in (0, 100):  # before the file, and in the middle of it
            def dies(path, data, at=at):
                if at:
                    real(path, data[:at])
                raise KeyboardInterrupt
            with self.subTest(at=at):
                with mock.patch.object(weekly, "_write_in_place", dies), self.assertRaises(KeyboardInterrupt):
                    self.command("undo-hub-copy")
                self.command("undo-hub-copy", expect=0 if at == 0 else 1)
                self.assertEqual(self.hub.read_bytes(), self.first)
                self.stops("already_used")  # and the job does not copy it again by itself
            if at == 0:
                self.pull("2026-12-21")
                self.command("run")

    def test_undo_never_gives_back_a_file_that_was_changed(self):
        self.command("run")
        next((self.dir / "work" / "hub_before").iterdir()).write_text("{}", encoding="utf-8")
        self.stops("work_folder_error", "undo-hub-copy")

    def test_the_drive_goes_away_in_the_middle(self):
        real = weekly._write_in_place

        def gone(path, data):
            if len(path.read_bytes()) != 100:
                real(path, data[:100])
            raise OSError
        with mock.patch.object(weekly, "_write_in_place", gone):
            self.failing("hub_restore_failed")
        self.command("run")
        self.assertIn("(hub_caught_up)", self.said)
        self.command("undo-hub-copy")
        self.assertEqual(self.hub.read_bytes(), self.first)

    def test_a_copy_that_still_waits_does_not_stop_a_new_run(self):
        self.hub.unlink()
        for day in ("2026-12-14", "2026-12-21"):
            self.pull(day)
            self.command("run", expect=1)
            self.assertIn("(hub_missing)", self.said)
        self.assertEqual(self.runs()[-1], "0003-20261221")
        self.hub.write_bytes(self.first)
        self.command("run")
        self.assertIn("(hub_caught_up)", self.said)

    def test_the_pc_stops_between_the_result_and_the_copy(self):
        with mock.patch.object(weekly.HubCopy, "copy", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.command("run")
        self.pull("2026-12-21")
        self.receipt(files=[])
        self.command("run", expect=1)  # a set that is no good does not hold up the result that waits
        self.assertEqual((self.hub.read_bytes(), self.status()["hub"]), (self.result(), "copied"))

    def test_the_pc_stops_before_the_next_copy(self):
        self.command("run")
        self.pull("2026-12-21")
        with mock.patch.object(weekly.HubCopy, "copy", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.command("run")
        self.command("run")
        self.assertIn("(hub_caught_up)", self.said)
        self.assertEqual(self.hub.read_bytes(), self.result("0003-20261221"))

    def test_a_confirmed_figure_on_the_hub_is_never_dropped(self):
        """Somebody put a newer result there by hand, which the job's own chain does not know."""
        data = json.loads(self.first)
        november = next(m for m in data["months"] if (m["month"], m["platform"]) == ("2026-11", "Shopee"))
        for order in november["orders"]:
            if order[0] == ORDER:
                order[3:] = ["Confirmed", 0, ""]
                november["open"] -= 1
        self.hub.write_text(json.dumps(data), encoding="utf-8")
        there = self.hub.read_bytes()
        self.failing("hub_has_more")
        self.assertEqual(self.hub.read_bytes(), there)

    def test_a_newer_file_on_the_hub_stays(self):
        data = json.loads(self.first)
        data["autocount_read_on"] = "2026-12-15"
        self.hub.write_text(json.dumps(data), encoding="utf-8")
        self.failing("hub_has_more")

    def test_another_file_at_that_place(self):
        for text in ("{}", "{", '{"schema": "xb.marketplace.net_sales", "version": 2}'):
            self.hub.write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                self.command("run", expect=1)
                self.assertEqual((self.status()["hub"], self.hub.read_text(encoding="utf-8")), ("hub_unreadable", text))

    def test_a_trial_changes_nothing(self):
        before = self.kept()
        self.command("run", "--no-hub")
        self.assertIn("(tried)", self.said)
        self.assertEqual(self.kept(), before)
        self.assertFalse((self.dir / "work" / "last_run_status.json").exists())
        trial = next((self.dir / "work" / "trials").iterdir())
        self.command("run")  # the same files are not used up
        self.assertEqual((trial / HUB_NAME).read_bytes(), self.result())


class ShopeeFilesTest(WeeklyCase):
    """Rows 29 to 32: finance's files are an extra, and never needed."""

    CHECK = ("shopee_checked_from", "shopee_checked_to")

    def setUp(self):
        super().setUp()
        self.started()
        self.released(ORDER, 10900)
        self.drive = self.dir / "shopee_drive"

    def finance(self, last="2026-12-19", first="2026-10-01"):
        """Finance saves a new pair, with the names Shopee gives them."""
        days = (first, last)
        names = [f"Income.released.sg.{first.replace('-', '')}_{last.replace('-', '')}.xlsx",
                 f"my_balance_transaction_report.shopee.{first.replace('-', '')}_{last.replace('-', '')}.xlsx"]
        self.income_file(f"shopee_drive/{names[0]}", period=days)
        self.balance_file(f"shopee_drive/{names[1]}", period=days)
        return [self.drive / name for name in names]

    def checked(self):
        return [self.hub_data()[key] for key in self.CHECK]

    def test_a_new_pair_is_used_once_and_the_day_moves(self):
        self.pull("2026-12-14")
        self.command("run")
        self.assertEqual((self.checked(), self.status()["shopee_checked_to"], self.status()["shopee_note"]), ([None, None], None, "no_new_file"))
        self.finance()
        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual((self.checked(), self.status()["shopee_checked_to"], self.status()["shopee_note"]), (["2026-10-01", "2026-12-18"], "2026-12-18", "used"))
        self.pull("2026-12-28")
        self.command("run")
        self.assertEqual((self.checked()[1], self.status()["shopee_note"]), ("2026-12-18", "no_new_file"))
        self.assertEqual(self.record()["shopee_used"], sorted(sha(p) for p in self.drive.iterdir()))
        self.adjusted(ORDER, -10900, day="2026-12-22")
        self.finance("2026-12-31", "2026-12-19")
        self.pull("2027-01-04")
        self.command("run")
        self.assertEqual((self.checked()[1], self.on_hub()), ("2026-12-30", [10000, "Confirmed", -10000]))
        self.assertEqual(self.record()["shopee_used"], sorted(sha(p) for p in self.drive.iterdir()))

    def test_the_monthly_statement_takes_its_two_files_along(self):
        """It can come later than they do. Then they are read again with it, and their last day counts."""
        self.finance("2026-11-30")
        self.pull("2026-12-14")
        self.command("run")
        self.assertEqual((self.checked()[1], self.status()["shopee_note"]), ("2026-11-29", "used"))
        for name in ("monthly_report_20261101.pdf", "monthly_report_20261001.pdf"):  # October has no pair that ends with it
            (self.drive / name).write_bytes(name.encode("ascii"))
        said = weekly.ms.IncomeStatement(date(2026, 11, 1), date(2026, 11, 30), 10900)
        for error, day, note in ((weekly.ms.StatementError("no program"), "2026-11-29", "file_not_readable"), (None, "2026-11-30", "used"), (None, "2026-11-30", "no_new_file")):
            with self.subTest(note), mock.patch.object(weekly.ms, "read_shopee_statement", side_effect=error, return_value=said):
                self.pull(str(date.fromisoformat(self.read_on) + timedelta(days=3)))
                self.command("run")
                self.assertEqual((self.checked()[1], self.status()["shopee_note"]), (day, note))
        self.assertEqual(self.record()["shopee_used"], sorted(sha(p) for p in self.drive.iterdir() if p.name != "monthly_report_20261001.pdf"))

    def test_no_folder(self):
        self.pull("2026-12-14")
        for hour, drop in ((7, lambda: self.drive.rmdir()), (8, lambda: self.raw_settings.update(shopee_folder=None))):
            drop()
            self.command("run", "--no-hub", now=datetime(2026, 12, 14, hour))
            self.assertIn("no_folder", self.said)

    def test_half_a_pair_waits_for_the_other_half(self):
        pair = self.finance()
        late = pair[1].read_bytes()
        pair[1].unlink()
        self.pull("2026-12-14")
        self.command("run")
        self.assertEqual((self.checked(), self.status()["shopee_note"]), ([None, None], "check_not_done"))
        pair[1].write_bytes(late)
        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual((self.checked()[1], self.status()["shopee_note"]), ("2026-12-18", "used"))

    def test_a_file_that_cannot_be_read_is_left_out(self):
        self.pull("2026-12-14")
        self.command("run", "--no-hub")
        without = next((self.dir / "work" / "trials").iterdir())
        figures = tree(without)
        for damage in ("half", "sheet", "not a workbook"):
            with self.subTest(damage=damage):
                for old in self.drive.iterdir():
                    old.unlink()
                income, balance = self.finance()
                balance.unlink()
                if damage == "half":
                    income.write_bytes(income.read_bytes()[:-200])
                elif damage == "sheet":
                    self.income_workbook(income, period=("2026-10-01", "2026-12-19"), sheets=("New sheet",))
                else:
                    income.write_text("synchronising", encoding="utf-8")
                shutil.rmtree(self.dir / "work" / "trials")
                self.command("run", "--no-hub")
                self.assertIn("file_not_readable", self.said)
                self.assertEqual(tree(next((self.dir / "work" / "trials").iterdir())), figures)

    def test_a_part_refund_is_the_same_from_one_file_as_from_both(self):
        """Three items, two of them taken back. The first week only one of the files is there, or the other cannot be read."""
        order = "2611FAKE000099"
        self.shopee_sold(order, 32700, items=(("SKU-A", 1, 10900), ("SKU-B", 1, 10900), ("SKU-C", 1, 10900)), commission=5700, ams=2700)
        self.released(order, 24300, price=32700, commission=-5700, ams=-2700)
        self.adjusted(order, -16200, own_tests.PART)
        self.pull("2026-12-21")
        both = [path.read_bytes() for path in self.finance()]
        results = []
        for there in ((0,), (1,), (0, "broken"), (0, 1)):
            for path in self.drive.iterdir():
                path.unlink()
            for path, data, n in zip(self.finance(), both, (0, 1)):
                if n in there:
                    path.write_bytes(data)
                elif "broken" in there:
                    path.write_text("synchronising", encoding="utf-8")
                else:
                    path.unlink()
            with self.subTest(there=there):
                self.command("run", "--no-hub")
                trial = next((self.dir / "work" / "trials").iterdir())
                self.assertEqual(self.on_hub(order, trial / HUB_NAME)[0], 10000)
                results.append(self.on_hub(order, trial / HUB_NAME))
                shutil.rmtree(trial)
        self.assertEqual(len({str(result) for result in results}), 1)
        (self.drive / "my_balance_transaction_report.shopee.20261001_20261219.xlsx").unlink()
        self.command("run")
        first = self.on_hub(order)
        self.finance()
        self.pull("2026-12-28")
        self.command("run")
        self.assertEqual((self.on_hub(order), first[0], self.status()["confirmed_changed"]), (first, 10000, 0))

    def test_an_adjustment_nobody_knows_yet_is_not_left_out(self):
        """The order waits for a person. Without the file it would be Confirmed as if Shopee had taken nothing."""
        self.adjust(ORDER, -5000, "Something new", "", day="2026-12-05")
        self.finance()
        self.drive.joinpath("my_balance_transaction_report.shopee.20261001_20261219.xlsx").unlink()
        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual((self.on_hub()[1], self.status()["shopee_note"]), ("Provisional", "check_not_done"))

    def test_a_file_that_is_open_in_another_program_is_left_out(self):
        self.finance()
        self.pull("2026-12-21")
        real = Path.read_bytes

        def locked(path):
            if path.name.startswith("Income"):
                raise PermissionError
            return real(path)
        with mock.patch.object(Path, "read_bytes", locked):
            self.command("run")
        self.assertEqual(self.status()["shopee_note"], "file_not_readable")

    def test_a_broken_file_does_not_hold_up_a_good_pair(self):
        self.finance()
        (self.drive / "Income.released.sg.20260901_20260930.xlsx").write_text("x", encoding="utf-8")
        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual((self.checked()[1], self.status()["shopee_note"]), ("2026-12-18", "file_not_readable"))

    def test_other_files_are_ignored_and_the_folder_stays_as_it_was(self):
        self.finance()
        for name in ("Notes for Income.released.txt", "Order.completed.20261101_20261130.xlsx", "~$Income.released.sg.20261101_20261130.xlsx"):
            (self.drive / name).write_text("made up", encoding="utf-8")
        before = tree(self.drive)
        self.pull("2026-12-21")
        self.command("run")
        self.assertEqual((tree(self.drive), self.status()["shopee_note"]), (before, "used"))


class PaymentReportTest(WeeklyCase):
    """Every money line of SiteGiant's payment reports reaches the Hub's file, and stays there for the months before (#520 row 96)."""

    def reports(self):
        return {(m["month"], m["platform"]): m for m in self.hub_data()["payment_reports"]["months"]}

    def test_the_hub_gets_them_and_an_earlier_month_stays(self):
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        october = self.reports()[("2026-10", "Shopee")]
        self.assertEqual((october["read_on"], october["steps"][-1]["cents"]), ("2026-12-21", next(
            m["figure"][0] for m in self.hub_data()["months"] if (m["month"], m["platform"]) == ("2026-10", "Shopee"))))
        self.pull("2027-01-11")  # reads November to January
        self.command("run")
        self.assertEqual(self.reports()[("2026-10", "Shopee")], october)
        self.assertEqual(self.reports()[("2026-11", "Shopee")]["read_on"], "2027-01-11")
        self.assertEqual(sorted({month for month, _ in self.reports()}), ["2026-10", "2026-11", "2026-12", "2027-01"])

    def test_the_job_goes_on_from_a_run_of_the_tool_before_it(self):
        self.by_hand()
        for name in ("reported.json", HUB_NAME):
            path = self.dir / "by_hand" / name
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw.pop("payment_reports")
            path.write_text(json.dumps(raw), encoding="utf-8")
        shutil.copyfile(self.dir / "by_hand" / HUB_NAME, self.hub)
        self.command(*self.start_from())
        self.pull("2026-12-14")
        self.command("run")
        self.assertIn(("2026-11", "Shopee"), self.reports())

    def test_a_month_without_its_lines_is_said(self):
        """The tool before did not keep them, and this job does not read that month again by itself (#520 row 165)."""
        self.by_hand(read_on="2026-12-07")
        for name in ("reported.json", HUB_NAME):
            path = self.dir / "by_hand" / name
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw.pop("payment_reports")
            path.write_text(json.dumps(raw), encoding="utf-8")
        shutil.copyfile(self.dir / "by_hand" / HUB_NAME, self.hub)
        self.command(*self.start_from())
        self.pull("2027-01-11")
        self.command("run")
        missing = sorted({m["month"] for m in self.hub_data()["payment_reports"]["months_missing"]})
        self.assertTrue(missing)
        self.assertIn(f"CHECK: the payment report lines of {', '.join(missing)} are not in the file", self.said)

    def test_the_way_back_to_the_tool_before(self):
        """As the runbook says it: both folders away, the last run of that tool as the first one, and the same set again (row 164)."""
        self.started()
        self.pull("2026-12-14")
        self.command("run")
        kept = self.dir / "kept"
        kept.mkdir()
        for name in ("work", "raw"):
            (self.dir / name).rename(kept / name)
        returns = next((kept / "raw" / "0002-20261214").rglob("returns.xlsx"))
        self.command("start-from", "--folder", str(kept / "work" / "runs" / "0002-20261214"), "--returns", str(returns))
        self.pull("2026-12-21")
        hub = self.hub.read_bytes()
        self.command("run")
        good = self.hub_data()
        for name in ("work", "raw"):
            shutil.rmtree(self.dir / name)
        self.assertNotEqual(self.hub.read_bytes(), hub)
        self.command("start-from", "--folder", str(kept / "work" / "runs" / "0002-20261214"), "--returns", str(returns))
        self.command("run")
        self.assertEqual(self.hub_data(), good)


class MarginTest(WeeklyCase):
    """What the margin per item needs: AutoCount's margin feed of the night, and the newest list of goods received back."""

    ROW = ["SR-1", "2026-11-28", "SKU-A", "1", "yes"]

    def setUp(self):
        super().setUp()
        self.started()
        self.pull("2026-12-21", returned=[ORDER])

    def margins(self):
        return self.hub_data()["sitegiant"]

    def item(self):
        """The one item of the returned order, by column."""
        block = self.margins()
        order = next(o for m in block["months"] for o in m["orders"] if o[0] == ORDER)
        return dict(zip(block["item_columns"], order[-1][0]))

    def test_the_hub_gets_the_margin_per_item(self):
        self.receives("20261220", ["SR-9", "2026-12-20", "SKU-A", "1", "yes"])  # newer than the list of setUp
        before = tree(self.dir / "receives")
        self.command("run")
        block = self.margins()
        self.assertEqual([block[k] for k in ("reports_read_on", "cost_read_on", "stock_receives_read_on")], ["2026-12-21", "2026-12-21", "2026-12-20"])
        self.assertEqual([m["month"] for m in block["months"][::2]], ["2026-10", "2026-11", "2026-12"])
        self.assertEqual([self.item()[k] for k in ("back", "back_in_stock", "cost")], [1, 1, 0])
        self.assertEqual(tree(self.dir / "receives"), before)
        self.assertEqual({p.name for p in (self.dir / "raw" / "0002-20261221").rglob("*") if p.is_file()} & {self.feed.name, "stock-receives-FAKE-20261220.csv"},
                         {self.feed.name, "stock-receives-FAKE-20261220.csv"})

    def test_a_feed_that_is_not_there_or_not_of_that_night(self):
        good = self.feed.read_bytes()
        self.feed.write_bytes(good[:-1])
        self.stops("autocount_incomplete", where="margin feed")
        self.feed.unlink()
        self.stops("autocount_missing", where="margin feed")
        self.feed.write_bytes(good)
        path = self.dir / "finance" / "latest_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["outputs"]["finance"] = {}
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.stops("autocount_missing", where="margin feed")

    def test_no_list_is_wanted(self):
        self.raw_settings["stock_receives_folder"] = None
        self.command("run")
        self.assertEqual((self.margins()["stock_receives_read_on"], self.item()["cost"]), (None, 3000))

    def test_a_list_that_is_wanted_must_be_there(self):
        """Without it every returned item would look lost, so the profit would fall for no reason."""
        for left in (self.dir / "receives").iterdir():
            left.rename(left.with_name("stock-receives-FAKE.csv"))  # no day in its name
        self.stops("receives_missing")
        shutil.rmtree(self.dir / "receives")
        self.stops("receives_missing")

    def test_a_list_that_got_shorter_is_not_whole(self):
        self.receives("20261220", self.ROW, ["SR-2", "2026-12-02", "SKU-B", "1", "yes"])
        self.command("run")
        self.pull("2026-12-28")
        self.receives("20261227", self.ROW)
        self.stops("fewer_rows", where="stock receives")
        self.command("run", "--fewer-rows-ok")
        self.assertEqual(self.margins()["stock_receives_read_on"], "2026-12-27")

    def test_the_same_list_again_is_fine_and_shows_its_day(self):
        self.command("run")
        self.pull("2026-12-28")
        self.command("run")
        self.assertEqual((self.margins()["stock_receives_read_on"], self.margins()["cost_read_on"]), ("2026-12-01", "2026-12-28"))

    def test_the_day_of_the_list_is_said_and_kept(self):
        self.receives("20261221", self.ROW)
        self.command("run")
        self.assertIn("Goods received back: list of 2026-12-21.", self.said)
        self.assertNotIn("CHECK", self.said)
        for kept in (self.status(), self.record(), self.margins()):
            self.assertEqual((kept["stock_receives_read_on"], kept["stock_receives_warning"]), ("2026-12-21", ""))

    def test_an_old_list_is_used_and_told(self):
        """The list of setUp is of 1 December, and the goods came back on the 19th."""
        self.command("run")
        said = self.margins()["stock_receives_warning"]
        self.assertIn("is of 2026-12-01, more than 7 days before", said)
        self.assertIn("1 returned piece came back after that day", said)
        self.assertIn(f"CHECK: {said}.", self.said)
        for kept in (self.status(), self.record()):
            self.assertEqual((kept["stock_receives_read_on"], kept["stock_receives_warning"]), ("2026-12-01", said))
        self.pull("2026-12-28")
        self.command("run", "--no-hub")
        self.assertIn("CHECK: The list of goods received back is of 2026-12-01", self.said)

    def test_without_a_list_the_run_says_so(self):
        self.raw_settings["stock_receives_folder"] = None
        self.command("run")
        self.assertIn("Goods received back: no list, only goods with a credit note count.", self.said)
        self.assertEqual((self.status()["stock_receives_read_on"], self.status()["stock_receives_warning"]), (None, ""))

    def test_a_list_of_a_day_that_is_still_to_come(self):
        """2029 typed for 2026 would stay the newest for three years, and every right list after it would not be read."""
        self.receives("20261221", self.ROW)
        for day in ("20291220", "20261222", "20261320"):
            wrong = self.receives(day, self.ROW)
            self.stops("receives_wrong_day", where=wrong.name)
            self.assertEqual(self.status()["where"], wrong.name)
            wrong.unlink()
        self.command("run")
        self.assertEqual(self.margins()["stock_receives_read_on"], "2026-12-21")

    def test_the_platforms_files_for_returned_items_are_told_and_stop_nothing(self):
        """Without them the run says that they could not be read, and goes on."""
        self.settings["returned_items_folder"] = str(self.dir / "Marketplace")
        for more in (("--no-hub",), ()):
            self.command("run", *more)
            self.assertIn("CHECK: the income files of Shopee, the income files of Lazada could not be read, so some returned items can stand as SiteGiant has them.", self.said)
        self.assertEqual(self.record()["returned_items_not_read"], ["the income files of Shopee", "the income files of Lazada"])

    def test_a_file_name_that_the_screen_cannot_show_does_not_end_the_job_with_an_error(self):
        """When the output goes to a file, Windows writes it in a set of letters without Chinese ones (#520 row 247)."""
        folder = self.dir / "Marketplace" / "Lazada"
        folder.mkdir(parents=True)
        (folder / "\u6536\u5165_IncomeReport.csv").write_bytes(b"\xff\xfe\x00 not a report")
        self.settings["returned_items_folder"] = str(folder.parent)
        self.command("check-settings")  # writes both settings files
        out = io.BytesIO()
        screen = io.TextIOWrapper(out, encoding="cp1252", write_through=True)
        with contextlib.redirect_stdout(screen), contextlib.redirect_stderr(screen):
            code = weekly.main(["run", "--config", str(self.settings_file)], now=lambda: datetime.fromisoformat(f"{self.read_on}T06:15:00"))
        said = out.getvalue().decode("cp1252")
        self.assertEqual(code, 0, said)
        self.assertIn("CHECK: the income files of Shopee, ??_IncomeReport.csv could not be read", said)
        self.assertEqual(self.record()["returned_items_not_read"], ["the income files of Shopee", "\u6536\u5165_IncomeReport.csv"])

    def test_a_list_that_cannot_be_read_stops_the_run(self):
        self.receives("20261220", ["SR-1", "yesterday", "SKU-A", "1", "yes"])
        self.stops("match_stopped")
        self.assertIn("row 2", self.stop_text())


class SettingsTest(WeeklyCase):
    def test_good(self):
        self.assertIn("(settings_ok)", self.command("check-settings"))

    def test_every_wrong_value_is_named(self):
        good = dict(self.raw_settings)
        for key, value in (("schema", "x"), ("route", "script"), ("work_folder", "work"), ("raw_folder", str(REPO / "raw")), ("work_folder", str(REPO)),
                           ("incoming_folder", str(REPO / "incoming")), ("autocount_sales_folder", str(self.dir / "finance" / ".." / "sales")),
                           ("hub_file", str(self.dir / "finance" / "other.json")), ("incoming_folder", "REPLACE_WITH_THE_FOLDER"), ("max_files_age_days", 0),
                           ("max_autocount_age_hours", True), ("raw_folder", str(self.dir / "work" / "raw")), ("shopee_folder", ""), ("stock_receives_folder", ""), ("unknown", 1)):
            with self.subTest(key=key, value=value):
                self.raw_settings = {**good, key: value}
                self.command("check-settings", expect=2)
                self.assertIn(f"(settings_invalid): {key}", self.said)

    def test_the_settings_of_the_match(self):
        del self.settings["return_days"]
        self.command("check-settings", expect=2)
        self.assertIn("(settings_invalid): match_settings", self.said)

    def test_a_key_is_missing(self):
        del self.raw_settings["hub_file"]
        self.command("run", expect=2)
        self.assertIn("(settings_invalid): hub_file", self.said)

    def test_the_example_has_every_key_and_no_real_value(self):
        example = json.loads((REPO / "config" / "marketplace_weekly.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(example) - {"notes", "email"}, set(self.raw_settings))
        self.raw_settings = example
        self.command("check-settings", expect=2)


class StatusTest(unittest.TestCase):
    def test_every_code_has_a_plain_sentence_and_every_code_used_is_known(self):
        import re
        source = (REPO / "scripts" / "marketplace_weekly.py").read_text(encoding="utf-8")
        used = set(re.findall(r'(?:JobError|_said)\("([a-z_]+)"', source))
        self.assertLessEqual(used, set(weekly.CODES))
        for code, (number, sentence) in weekly.CODES.items():
            self.assertTrue(number in (0, 1, 2, 3) and sentence.endswith("."), code)


if __name__ == "__main__":
    unittest.main()
