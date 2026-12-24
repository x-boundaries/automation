"""Offline tests for the AutoCount list files of AP approvals (#197 row 26).

The two SELECT texts run for real, against an in-memory SQLite database that holds made-up tables under the same
names, and the files go through the committed Code nodes of AP Approvals - Refresh Lists (Node). No SQL Server,
AutoCount, Drive or n8n is touched. Every account, supplier, code and name here is invented.
"""

import contextlib
import io
import json
import sqlite3
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from tests import test_ap_approvals_workflows as approvals
from tests import test_autocount_arap_aging as base

arap = base.arap
lists = arap.ap_lists

ROOT = Path(__file__).resolve().parents[1]
LIST_NAMES = [lists.ACCOUNTS_NAME, lists.TAX_CODES_NAME]
STATUS_KEYS = ("ap_lists_status", "ap_lists_rows")

# (AccNo, ParentAccNo, Description, AccType)
ACCOUNTS = [
    ("300-0000", None, "Example Customer Control", "CA"),
    ("300-E001", "300-0000", "Example Customer", "CA"),
    ("400-0000", None, "Example Supplier Control", "CL"),
    ("400-E001", "400-0000", "Example Supplier", "CL"),
    ("6000-000", None, "Example Overheads", "EP"),
    ("6000-100", "6000-000", 'Water, power "and" gas', "EP"),
    ("6000-200", "6000-000", "Caf\u00e9 \u6c34\u7535 ", "EP"),
    ("6000-300", "6000-000", "Example Rent", "EP"),
    ("6000-400", "6000-000", "Example Rent", "EP"),
    ("-900-000", None, "=Odd name", "ZZ"),
    ("9000-000", None, None, "EP"),
]
ACC_TYPES = [("CA", "Current Assets"), ("CL", "Current Liabilities"), ("EP", "Expenses")]
# (TaxCode, TaxRate, Description, IsActive, SupplyPurchase)
TAX_CODES = [
    ("TX-9", "9.000000", 'Purchases, "standard"', "T", "P"),
    ("ZP-0", "0.000000", None, "T", "P"),
    ("TX-HALF", "8.500000", "Example half", "T", "P"),
    ("TX-OLD", "7.000000", "Example old rate", "F", "P"),
    ("SR-9", "9.000000", "Example sales", "T", "S"),
]
WANTED_ACCOUNTS = [
    ("-900-000", "=Odd name", "ZZ"),
    ("6000-100", 'Water, power "and" gas', "Expenses"),
    ("6000-200", "Caf\u00e9 \u6c34\u7535", "Expenses"),
    ("6000-300", "Example Rent", "Expenses"),
    ("6000-400", "Example Rent", "Expenses"),
    ("9000-000", "", "Expenses"),
]
WANTED_TAX_CODES = [("TX-9", "9", 'Purchases, "standard"'), ("TX-HALF", "8.5", "Example half"), ("ZP-0", "0", "")]


BOOKS = []


def book(accounts=ACCOUNTS, tax_codes=TAX_CODES):
    """The made-up AutoCount tables, under the schema name dbo, so the real SELECT texts run unchanged."""
    db = sqlite3.connect(":memory:")
    BOOKS.append(db)
    db.execute("ATTACH ':memory:' AS dbo")
    db.execute("CREATE TABLE dbo.GLMast (AccNo TEXT, ParentAccNo TEXT, Description TEXT, AccType TEXT)")
    db.execute("CREATE TABLE dbo.AccType (AccType TEXT, Description TEXT)")
    db.execute("CREATE TABLE dbo.Debtor (AccNo TEXT)")
    db.execute("CREATE TABLE dbo.Creditor (AccNo TEXT)")
    db.execute("CREATE TABLE dbo.TaxCode (TaxCode TEXT, TaxRate TEXT, Description TEXT, IsActive TEXT, SupplyPurchase TEXT)")
    db.executemany("INSERT INTO dbo.GLMast VALUES (?, ?, ?, ?)", accounts)
    db.executemany("INSERT INTO dbo.AccType VALUES (?, ?)", ACC_TYPES)
    db.executemany("INSERT INTO dbo.TaxCode VALUES (?, ?, ?, ?, ?)", tax_codes)
    db.execute("INSERT INTO dbo.Debtor VALUES ('300-E001')")
    db.execute("INSERT INTO dbo.Creditor VALUES ('400-E001')")
    return db


class ListSession(base.FakeSession):
    """The lists' own connection: the committed SELECT texts, run on the made-up tables."""

    def __init__(self, books, **kwargs):
        super().__init__([{}], **kwargs)
        self.books = list(books)
        self.reads = []

    def read_rows(self, key):
        if self.lock_timeout:
            raise arap.SourceLockTimeout("lock")
        turn = self.reads.count(key)
        self.reads.append(key)
        cursor = self.books[min(turn, len(self.books) - 1)].execute(lists.QUERIES[key])
        names = [c[0] for c in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchall()]
        for row in rows:
            if isinstance(row.get("TaxRate"), str):
                row["TaxRate"] = Decimal(row["TaxRate"])  # pyodbc gives a decimal(18,6) as Decimal
        return rows


class ListsTestCase(base.TempDirTestCase):
    def tearDown(self):
        while BOOKS:
            BOOKS.pop().close()

    def on(self, delivery=True, **overrides):
        return self.settings(delivery=delivery, ap_lists={"enabled": True}, **overrides)

    def run_lists(self, *sessions, settings=None, data=None, **kwargs):
        """One whole export run: the AR/AP connection first, then the lists' own connection(s)."""
        data = data if data is not None else base.fixture_data()
        source = base.FakeSource(sessions=[base.FakeSession([data]), *(sessions or [ListSession([book()])])])
        return self.run_export(settings=settings or self.on(), source=source, **kwargs)

    def rows(self, name, root="drive"):
        return base.read_csv(self.tmp / root / name)

    def assert_arap_set_published(self, result):
        self.assertEqual((result["status"], result["delivery_status"]), ("success", "handed_to_drive_sync_folder"))
        for name in arap.PUBLISHED_FILES:
            self.assertTrue((self.tmp / "drive" / name).exists(), name)


class ContentTests(ListsTestCase):
    def test_only_ordinary_accounts_and_active_purchase_codes_are_listed(self):
        result = self.run_lists()
        self.assert_arap_set_published(result)
        self.assertEqual([result[k] for k in STATUS_KEYS], ["updated", {"accounts": 6, "tax_codes": 3}])
        accounts, taxes = self.rows(lists.ACCOUNTS_NAME), self.rows(lists.TAX_CODES_NAME)
        self.assertEqual(list(accounts[0]), ["as_at_local", "code", "name", "type", "active"])
        self.assertEqual(list(taxes[0]), ["as_at_local", "code", "rate", "description"])
        self.assertEqual({r["active"] for r in accounts}, {"true"})
        self.assertEqual({r["as_at_local"] for r in accounts + taxes}, {result["as_at_local"]})
        # A cell that starts with = + - @ carries the leading quote of every CSV of this job.
        self.assertEqual((accounts[0]["code"], accounts[0]["name"]), ("'-900-000", "'=Odd name"))
        self.assertEqual([(r["code"], r["name"], r["type"]) for r in accounts[1:]], WANTED_ACCOUNTS[1:])
        self.assertEqual([(r["code"], r["rate"], r["description"]) for r in taxes], WANTED_TAX_CODES)
        for name in LIST_NAMES:
            self.assertEqual((self.tmp / "archive" / name).read_bytes(), (self.tmp / "drive" / name).read_bytes())

    def test_refresh_lists_fills_the_lists_tab_from_these_files(self):
        # The real parties file and the two lists of one run, through the committed Code nodes of Refresh Lists.
        self.run_lists()
        refresh = approvals.RefreshListsTests()
        texts = {name: (self.tmp / "drive" / name).read_bytes().decode("utf-8") for name in approvals.LIST_FILES}
        built = refresh.build(csv=texts)
        self.assertEqual(built["counts"], {"creditors": 4, "accounts": 6, "tax_codes": 3})
        tab = [dict(zip(approvals.LISTS_HEADERS, cells)) for cells in built["values"][1:]]
        self.assertEqual([(r["account_code"], r["account_name"], r["account_type"]) for r in tab], WANTED_ACCOUNTS)
        self.assertEqual({r["account_active"] for r in tab}, {"TRUE"})
        self.assertEqual([(r["tax_code"], r["tax_rate"], r["tax_description"]) for r in tab[:3]], WANTED_TAX_CODES)
        self.assertEqual([r["creditor_code"] for r in tab[:4]], ["CRED-B01", "CRED-B02", "CRED-B03", "CRED-B04"])

    def test_the_queries_only_read(self):
        for text in lists.QUERIES.values():
            arap.assert_read_only(text)
        self.assertLessEqual(set(lists.QUERIES), set(arap.all_query_texts()))
        self.assertFalse(set(lists.QUERIES) & set(arap.BUSINESS_QUERY_KEYS))

    def test_the_real_database_session_sends_both_list_reads(self):
        """SqlServerSession itself, on a stand-in connection: ListSession above has its own read_rows."""
        sent = []

        class Connection:
            def __init__(self, db):
                self.db = db

            def cursor(self):
                db = self.db

                class Cursor:
                    def execute(self, sql):
                        sent.append(sql)
                        if not sql.startswith("SET "):  # the two session settings are SQL Server's own
                            self.found = db.execute(sql)
                            self.description = self.found.description

                    def fetchall(self):
                        return self.found.fetchall()

                return Cursor()

        session = arap.SqlServerSession(Connection(book()), self.on(), sqlite3.Error)
        read = {key: session.read_rows(key) for key in lists.QUERIES}
        self.assertEqual(sent[2:], list(lists.QUERIES.values()))
        self.assertEqual([row["AccNo"] for row in read["ap_list_accounts"]], sorted(a[0] for a in ACCOUNTS))
        self.assertEqual([row["TaxCode"] for row in read["ap_list_tax_codes"]], sorted(t[0] for t in TAX_CODES))

    def test_a_rate_that_ends_in_zero_stays_a_plain_number(self):
        # Decimal("10.000000").normalize() prints as 1E+1, which the Lists tab would show as the rate.
        rates = ["10.000000", "100.000000", "0.000000", "8.500000"]
        self.run_lists(ListSession([book(tax_codes=[("T%d" % n, rate, "Example", "T", "P") for n, rate in enumerate(rates)])]))
        self.assertEqual([r["rate"] for r in self.rows(lists.TAX_CODES_NAME)], ["10", "100", "0", "8.5"])


class SeparationTests(ListsTestCase):
    """A list that cannot be made keeps its last good files and never touches the AR/AP set, emails or exit code."""

    def assert_kept(self, status, *sessions, settings=None):
        self.run_lists()
        before = {n: (self.tmp / r / n).read_bytes() for n in LIST_NAMES for r in ("archive", "drive")}
        result = self.run_lists(*sessions, settings=settings)
        self.assert_arap_set_published(result)
        self.assertEqual([result[k] for k in STATUS_KEYS], [status, None])
        self.assertEqual({n: (self.tmp / r / n).read_bytes() for n in LIST_NAMES for r in ("archive", "drive")}, before)
        saved = json.loads((self.tmp / "drive" / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved["ap_lists_status"]), ("success", status))
        return result

    def test_an_unusable_list_is_not_published(self):
        purchase = [t for t in TAX_CODES if t[4] == "P"]
        cases = {
            "no accounts": book(accounts=[]),
            "no purchase codes": book(tax_codes=[t for t in TAX_CODES if t[4] == "S"]),
            "empty code": book(accounts=[*ACCOUNTS, ("  ", None, "Example", "EP")]),
            "code twice": book(accounts=[*ACCOUNTS, ("9000-000 ", None, "Example", "EP")]),
            "code Refresh Lists refuses": book(accounts=[*ACCOUNTS, ("9\u00e90", None, "Example", "EP")]),
            "odd active mark": book(tax_codes=[*purchase, ("TX-X", "9", "Example", "Y", "P")]),
            "odd purchase mark": book(tax_codes=[*purchase, ("TX-X", "9", "Example", "T", "X")]),
            "no rate": book(tax_codes=[*purchase, ("TX-X", None, "Example", "T", "P")]),
            "more than the tab holds": book(accounts=[("A%05d" % n, None, "Example", "EP") for n in range(2001)]),
        }
        for label, db in cases.items():
            with self.subTest(label):
                self.assert_kept("not_usable", ListSession([db]))

    def test_a_list_that_changes_while_it_is_read_is_read_again_then_given_up(self):
        half = book(accounts=ACCOUNTS[:7])
        result = self.run_lists(ListSession([half, book()]), ListSession([book()]))
        self.assertEqual(result["ap_lists_status"], "updated")
        self.assert_kept("read_failed", ListSession([half, book()]), ListSession([half, book()]))

    def test_a_lock_or_a_lost_connection_keeps_the_last_lists(self):
        locked = [ListSession([book()], lock_timeout=True) for _ in range(2)]
        self.assert_kept("read_failed", *locked)
        self.assertTrue(all(session.closed for session in locked))

        class Down(ListSession):
            def read_rows(self, key):
                raise arap.SourceReadError("Example secret detail")

        self.assert_kept("read_failed", Down([book()]))

    def test_the_identity_is_checked_on_the_lists_connection_too(self):
        wrong = {"login": "sa", "user": "dbo", "database": base.FAKE_DB, "is_sysadmin": 1, "is_db_owner": 1}
        session = ListSession([book()], identity=wrong)
        self.assert_kept("read_failed", session)
        self.assertEqual(session.reads, [], "no list is read before the identity check")

    def test_an_unexpected_error_is_contained(self):
        with mock.patch.object(lists, "render", side_effect=ValueError("bug")):
            result = self.run_lists()
        self.assert_arap_set_published(result)
        self.assertEqual(result["ap_lists_status"], "error")

    def failing_write(self, folder):
        real = arap.stock.copy_bytes_exclusive

        def refuse(path, data):
            if Path(path).parent.name == folder and "ac2_" in Path(path).name:
                raise OSError("disk full")
            real(path, data)

        return mock.patch.object(arap.stock, "copy_bytes_exclusive", refuse)

    def test_a_failed_write_and_a_failed_drive_copy_have_their_own_status(self):
        for folder, status in (("archive", "write_failed"), ("drive", "delivery_failed")):
            with self.subTest(folder), self.failing_write(folder):
                result = self.run_lists()
                self.assert_arap_set_published(result)
                self.assertEqual(result["ap_lists_status"], status)
                self.assertFalse((self.tmp / "drive" / lists.ACCOUNTS_NAME).exists())

    def test_the_two_files_are_prepared_together(self):
        """A tax code file that cannot be prepared leaves the accounts file as it was, so the two never differ in age."""
        real = arap.stock.copy_bytes_exclusive
        for folder, status in (("archive", "write_failed"), ("drive", "delivery_failed")):
            with self.subTest(folder):
                self.run_lists()
                before = {n: (self.tmp / folder / n).read_bytes() for n in LIST_NAMES}

                def refuse(path, data, folder=folder):
                    if Path(path).parent.name == folder and lists.TAX_CODES_NAME in Path(path).name:
                        raise OSError("disk full")
                    real(path, data)

                changed = ListSession([book(accounts=ACCOUNTS[:7])])
                with mock.patch.object(arap.stock, "copy_bytes_exclusive", refuse):
                    self.assertEqual(self.run_lists(changed)["ap_lists_status"], status)
                self.assertEqual({n: (self.tmp / folder / n).read_bytes() for n in LIST_NAMES}, before)

    def test_the_lists_come_after_every_email(self):
        order = []

        class Watched(ListSession):
            def read_identity(self):
                order.append("lists")
                return super().read_identity()

        def seen(name, real):
            def call(*args, **kwargs):
                order.append(name)
                return real(*args, **kwargs)
            return call

        with mock.patch.object(arap.tracking.ApDueReminder, "run", seen("reminder", arap.tracking.ApDueReminder.run)), \
                mock.patch.object(arap, "send_run_alert", seen("alert", arap.send_run_alert)):
            self.run_lists(Watched([book()]))
        self.assertEqual(order, ["reminder", "alert", "lists"])

    def test_a_failed_arap_run_still_updates_the_lists(self):
        bad = base.fixture_data()
        bad["ar_invoice"][0]["Outstanding"] = Decimal("1.00")
        result = self.run_lists(data=bad)
        self.assertEqual((result["failure_class"], result["ap_lists_status"]), ("outstanding_mismatch", "updated"))
        self.assertFalse((self.tmp / "drive" / arap.AP_PARTIES_NAME).exists())
        self.assertEqual(len(self.rows(lists.ACCOUNTS_NAME)), 6)

    def test_a_run_that_does_not_hold_the_lock_leaves_the_lists_alone(self):
        archive = self.tmp / "archive"
        archive.mkdir(parents=True)
        (archive / arap.LOCK_NAME).write_text(json.dumps(
            {"run_id": "f" * 32, "pid": 4242, "started_at": base.FIXED_NOW.isoformat()}), encoding="utf-8")
        source = base.FakeSource(sessions=[])
        result = self.run_export(settings=self.on(), source=source)
        self.assertEqual((result["failure_class"], result["ap_lists_status"]), ("already_running", "skipped_locked"))
        self.assertEqual(source.opened, 0)

    def test_the_lists_wait_at_most_a_short_time_for_the_server(self):
        settings = self.on(read={"query_timeout_seconds": 600, "lock_timeout_ms": 60000})
        read = lists.bounded(settings)["read"]
        self.assertEqual((read["query_timeout_seconds"], read["lock_timeout_ms"]), (15, 5000))
        self.assertEqual(settings["read"]["query_timeout_seconds"], 600, "the AR/AP reads keep their own limits")
        # A real run gives the lists their own connection with those limits, and the AR/AP reads theirs.
        opened = []

        class Server(base.FakeSource):
            def __init__(self, given):
                super().__init__(sessions=[base.FakeSession([base.fixture_data()]) if given is settings
                                           else ListSession([book()])])
                self.given = given

            def open_session(self):
                opened.append(self.given["read"]["query_timeout_seconds"])
                return super().open_session()

        with mock.patch.object(arap, "SqlServerSource", Server):
            result = arap.run_once(settings, environ=base.ENV, clock=lambda: base.FIXED_NOW)
        self.assertEqual((result["status"], result["ap_lists_status"], opened), ("success", "updated", [600, 15]))
        short = lists.bounded(self.on(read={"query_timeout_seconds": 5, "lock_timeout_ms": 100}))["read"]
        self.assertEqual((short["query_timeout_seconds"], short["lock_timeout_ms"]), (5, 100))


class SettingsTests(ListsTestCase):
    def test_off_by_default_and_then_nothing_is_read_or_written(self):
        source = base.FakeSource(base.fixture_data())
        result = self.run_export(settings=self.settings(delivery=True), source=source)
        self.assertEqual([result[k] for k in STATUS_KEYS], ["disabled", None])
        self.assertEqual(source.opened, 1)
        for name in LIST_NAMES:
            self.assertFalse((self.tmp / "archive" / name).exists())

    def test_the_setting_is_closed(self):
        for bad in ({"enabled": "yes"}, {"enabled": 1}, {"enabled": True, "folder": "x"}, True):
            with self.subTest(bad=bad), self.assertRaises(arap.ConfigError):
                self.settings(ap_lists=bad)

    def test_the_settings_check_shows_the_switch_and_bad_settings_skip_the_lists(self):
        raw = {"source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
               "output": {"archive_root": str(self.tmp / "archive")}, "ap_lists": {"enabled": True}}
        config = self.tmp / "settings.json"
        config.write_text(json.dumps(raw), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(arap.main(["--config", str(config), "--dry-run-config"]), arap.EXIT_OK)
        self.assertIs(json.loads(out.getvalue())["ap_lists_enabled"], True)
        config.write_text(json.dumps(dict(raw, ap_lists={"enabled": "yes"})), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(arap.main(["--config", str(config)], clock=lambda: base.FIXED_NOW), arap.EXIT_FAILED)
        saved = json.loads((self.tmp / "archive" / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(saved["ap_lists_status"], "skipped_config_invalid")

    def test_check_latest_does_not_look_at_the_lists(self):
        settings = self.on()
        self.run_lists(settings=settings)
        (self.tmp / "drive" / lists.ACCOUNTS_NAME).write_text("changed", encoding="utf-8")
        code, _ = arap.check_latest(settings, clock=lambda: base.FIXED_NOW + timedelta(minutes=5))
        self.assertEqual(code, arap.EXIT_OK)

    def test_status_and_console_carry_no_account_or_tax_code(self):
        result = self.run_lists()
        text = json.dumps({k: v for k, v in result.items() if not k.startswith("_")})
        for value in ("6000-", "Example", "TX-9", "Expenses"):
            self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
