"""AutoCount AP poster (#117 G1-AP2): offline tests with a fake book and a
fake bridge. Fake data only: example creditor codes, items and numbers.

Covers the decision matrix (dry run, switch, guards, post, read-back,
refusals, crash recovery, undo) and the settings and file-contract readers.
"""

from __future__ import annotations

import copy
import io
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
import os
import stat
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "autocount-ap-poster"))

import xb_ap_poster as ap  # noqa: E402

SGT = timezone(timedelta(hours=8))
NOW = datetime(2027, 1, 10, 10, 0, tzinfo=SGT)
CREDITOR = "400-X001"
PINS = {name: "a" * 64 for name in ap.BRIDGE_ASSEMBLIES}
# The bridge's answer to a refused AutoCount login, as Bridge._call keeps it (error_answer).
LOGIN_REFUSED_ANSWER = {"error": "autocount_session_initialization_failed", "stage": "before_save", "step": "Bridge.Login"}


def at(day: int, hour: int, minute: int) -> datetime:
    """A run start in SGT, January 2027."""
    return datetime(2027, 1, day, hour, minute, tzinfo=SGT)


def base_settings(tmp: Path, **over) -> dict:
    value = json.loads((ROOT / "autocount-ap-poster" / "settings.example.json").read_text(encoding="utf-8"))
    value["queue_root"] = str(tmp / "queue")
    value["state_root"] = str(tmp / "state")
    value["ac2"]["assembly_pins"] = dict(PINS)
    supplier = over.pop("supplier", {})
    value["suppliers"]["brimag"].update(supplier)
    value.update(over)
    return value


BRIDGE_SOURCE = (ROOT / "autocount-ap-poster" / "ac2_ap_poster_bridge.ps1").read_text(encoding="utf-8")
# The bridge's own line checks, read from its source, so the fake bridge
# refuses exactly what the real one refuses (post_request_invalid).
BRIDGE_LINE_RULES = {key: re.compile(rule) for key, rule in re.findall(r"\$line\.(qty|unit_price) -cnotmatch '([^']+)'", BRIDGE_SOURCE)}


def sql8(value: str) -> Decimal:
    """A value as pyodbc returns AutoCount's decimal(18,8) columns."""
    return Decimal(value).quantize(Decimal("0.00000001"))


class FakeBook:
    """In-memory AutoCount book: open PC lines, PIs, AP invoices."""

    def __init__(self):
        self.creditors = {CREDITOR: True}
        self.admins = {"ADMIN-USER"}
        # AutoCount's detail columns carry 8 decimals, so SQL returns 5.00000000.
        self.pc = [
            {"pc_doc_key": 1, "pc_doc_no": "PC-EX01", "pc_dtl_key": 11, "item_code": "ITEMA01", "uom": "UNIT", "qty": sql8("5"), "unit_price": sql8("10"),
             "tax_code": "NR", "transfered_qty": sql8("0")},
            {"pc_doc_key": 1, "pc_doc_no": "PC-EX01", "pc_dtl_key": 12, "item_code": "ITEMB02", "uom": "UNIT", "qty": sql8("5"), "unit_price": sql8("4.5"),
             "tax_code": "NR", "transfered_qty": sql8("0")},
            {"pc_doc_key": 1, "pc_doc_no": "PC-EX01", "pc_dtl_key": 13, "item_code": "ITEMC03", "uom": "UNIT", "qty": sql8("5"), "unit_price": sql8("7.25"),
             "tax_code": "NR", "transfered_qty": sql8("0")},
        ]
        self.pis: dict[int, dict] = {}
        self.ap_invoices: list[dict] = []
        self.next_key = 100
        self.reads = 0
        self.returns_qty_on_cancel = True
        self.counts_transfers = True
        self.transfers: list[dict] = []  # DocTransfer

    # reader interface -------------------------------------------------
    def creditor_active(self, code):
        self.reads += 1
        return self.creditors.get(code)

    def user_is_admin(self, user):
        return user in self.admins

    def pc_lines(self, creditor):
        self.reads += 1
        rows = []
        for line in self.pc:
            # DocTransfer rows stay after a cancel, so only links to a live PI count
            used = sum((t["qty"] for t in self.transfers if t["from_dtl_key"] == line["pc_dtl_key"] and self.pis[t["pi_doc_key"]]["head"]["cancelled"] == "F"),
                       Decimal(0))
            rows.append({**line, "pi_qty": used})
        return copy.deepcopy(rows) if creditor == CREDITOR else []

    def duplicates(self, creditor, invoice_no):
        """(live, cancelled) holders, PIs and AP invoices, as the pinned SQL counts them."""
        docs = [pi["head"] for pi in self.pis.values()] + self.ap_invoices
        held = [d for d in docs if d["creditor_code"] == creditor and d["supplier_invoice_no"].upper() == invoice_no.upper()]
        return sum(1 for d in held if d.get("cancelled", "F") == "F"), sum(1 for d in held if d.get("cancelled", "F") != "F")

    def marker_docs(self, marker):
        return [{"doc_key": k, "doc_no": pi["head"]["doc_no"], "cancelled": pi["head"]["cancelled"]} for k, pi in sorted(self.pis.items())
                if pi["head"]["ref_no2"] == marker]

    def pi(self, doc_key):
        pi = self.pis.get(doc_key)
        return (dict(pi["head"]), [dict(l) for l in pi["lines"]]) if pi else (None, [])

    def counts(self):
        return {"pi_rows": len(self.pis), "pi_max_key": max(self.pis, default=0), "ap_rows": len(self.ap_invoices)}

    def missing_columns(self):
        return []

    def db_name(self):
        return "AED_TESTINGAPI"

    def close(self):
        pass

    # what the fake bridge does ---------------------------------------
    def save_pi(self, payload, *, tamper=None):
        # As AutoCount 2.2 (VM proof r9): PIDTL has no PC line link; one DocTransfer row per line holds it.
        self.next_key += 1
        key = self.next_key
        lines = [{"dtl_key": key * 10 + i, "item_code": l["item_code"], "qty": Decimal(l["qty"]), "unit_price": Decimal(l["unit_price"]),
                  "from_doc_type": "PG",
                  # PartialTransfer copies the tax code from the PC line
                  "tax_code": next(pc["tax_code"] for pc in self.pc if pc["pc_dtl_key"] == l["pc_dtl_key"])} for i, l in enumerate(payload["lines"])]
        links = [{"pi_doc_key": key, "pi_dtl_key": key * 10 + i, "from_doc_type": "PG", "from_doc_key": l["pc_doc_key"], "from_dtl_key": l["pc_dtl_key"],
                  "qty": Decimal(l["qty"])} for i, l in enumerate(payload["lines"])]
        head = {"doc_key": key, "doc_no": f"PI-EX{key}", "doc_date": date.fromisoformat(payload["doc_date"]), "creditor_code": payload["creditor_code"],
                "supplier_invoice_no": payload["supplier_invoice_no"], "ref_no2": payload["ref_no2"], "cancelled": "F"}
        if tamper:
            tamper(head, lines, links)
        self.pis[key] = {"head": head, "lines": lines}
        self.transfers += links
        # AutoCount's own counter on the source PC line moves at Save.
        if self.counts_transfers:
            self.move_transfered(links, +1)
        return head["doc_no"], key

    def pi_links(self, doc_key):
        return [{k: v for k, v in t.items() if k != "pi_doc_key"} for t in self.transfers if t["pi_doc_key"] == doc_key]

    def move_transfered(self, links, sign):
        for link in links:
            for pc in self.pc:
                if pc["pc_dtl_key"] == link["from_dtl_key"]:
                    pc["transfered_qty"] += sign * link["qty"]


class FakeBridge:
    def __init__(self, book: FakeBook, mode="ok", cancel_mode="ok", tamper=None):
        self.book = book
        self.mode = mode
        self.cancel_mode = cancel_mode
        self.tamper = tamper
        self.posts: list[dict] = []
        self.cancels: list[dict] = []
        self.previews: list[dict] = []

    def post(self, fence, deadline, payload, claims):
        assert fence.startswith("fence-") and deadline > NOW
        self.posts.append(payload)
        if any(not rule.match(str(line[key])) for line in payload["lines"] for key, rule in BRIDGE_LINE_RULES.items()):
            return {"error": "post_request_invalid", "stage": "request", "exception_type": ""}
        if self.mode == "ok":
            doc_no, key = self.book.save_pi(payload, tamper=self.tamper)
            return {"ok": True, "doc_no": doc_no, "doc_key": key}
        if self.mode == "refused":
            return {"error": "ac2_refused_duplicate", "stage": "save", "exception_type": "AutoCount.Example.DuplicateException"}
        if self.mode == "surface":
            return {"error": "sdk_surface_transfer_unknown", "stage": "before_save", "exception_type": ""}
        if self.mode == "load_failed":
            return {"error": "ac2_call_failed", "stage": "before_save", "exception_type": "System.IO.FileLoadException",
                    "call": "PurchaseInvoice.PartialTransfer", "load_exception_type": "System.IO.FileLoadException",
                    "assembly": "Example.Dependency, Version=1.2.3.4", "hresult": "0x80131040",
                    "inner_exception_type": "not a type name!"}
        if self.mode == "unnamed":
            # What Bridge._call returns for an error that is not one of the bridge's codes (VM proof r6).
            return {"error": "bridge_failed", "stage": "before_save", "step": "Bridge.CheckTransfer",
                    "exception_type": "System.InvalidCastException", "at": "ac2_ap_poster_bridge.ps1:512"}
        if self.mode == "mismatch":
            return {"error": "transfer_result_mismatch", "stage": "before_save", "step": "Bridge.CheckTransfer",
                    "check_field": "FromDocDtlKey", "check_problem": "differs", "check_line": "2"}
        if self.mode == "claims_ok_no_save":
            return {"ok": True, "doc_no": "PI-GHOST", "doc_key": 999}
        if self.mode == "error_but_saved":
            self.book.save_pi(payload)
            return {"error": "ac2_call_failed", "stage": "save", "exception_type": "System.TimeoutException"}
        if self.mode == "crashed":
            raise ap.BridgeOutcomeUnknown("bridge_output_unreadable", {"stage": "bridge_crashed", "exit_code": "0xC00000FD",
                                                                      "last_step": "PurchaseInvoice.PartialTransfer"})
        if self.mode == "unknown_saved":
            self.book.save_pi(payload)
            raise ap.BridgeOutcomeUnknown("bridge_timeout")
        if self.mode == "killed_after_save":
            self.book.save_pi(payload, tamper=self.tamper)
            raise KeyboardInterrupt  # the whole program stops here: no answer, no `posted` line
        if self.mode == "killed_before_save":
            raise KeyboardInterrupt
        if self.mode == "login_refused":
            # What the real bridge answers when AutoCount refuses the login (no seat, wrong password, inactive
            # user): the member adapter turns every login failure into this one code (bridge test below).
            return dict(LOGIN_REFUSED_ANSWER)
        if self.mode == "login_refused_but_saved":
            self.book.save_pi(payload)
            return dict(LOGIN_REFUSED_ANSWER)
        raise AssertionError(self.mode)

    def transfer_preview(self, payload):
        self.previews.append(payload)
        return {"ok": True, "header_ok": True, "problem": None, "rows_expected": len(payload["lines"]), "rows_found": len(payload["lines"]),
                "source_columns": [], "rows": [], "steps": ["Bridge.PreviewDone"]}

    def cancel(self, fence, deadline, payload, claims):
        self.cancels.append(payload)
        if self.cancel_mode == "killed_before_cancel":
            raise KeyboardInterrupt
        if self.cancel_mode in ("ok", "killed_after_cancel"):
            self.book.pis[payload["doc_key"]]["head"]["cancelled"] = "T"
            if self.book.returns_qty_on_cancel:  # the DocTransfer rows stay (VM proof r9)
                self.book.move_transfered(self.book.pi_links(payload["doc_key"]), -1)
            if self.cancel_mode == "killed_after_cancel":
                raise KeyboardInterrupt  # the whole program stops here: no answer, no `cancelled` line
            return {"ok": True, "route": "command"}
        if self.cancel_mode == "login_refused":
            return dict(LOGIN_REFUSED_ANSWER)
        return {"error": "ac2_refused_cancel", "stage": "save", "exception_type": "AutoCount.Example.TransferedDocNotAllowToCancelException"}


def payload(**over) -> dict:
    value = {
        "supplier": "brimag", "creditor_name": "Example Supplier Pte Ltd", "invoice_no": "INV-EX-0001", "invoice_date": "2027-01-05",
        "due_date": "2027-01-12", "currency": "SGD", "check_result": "MATCH",
        "lines": [{"item_code": "ITEMA01", "description": "Example tent", "qty": "2", "unit_cost": "10.00"},
                  {"item_code": "ITEMB02", "description": "Example pegs", "qty": "5", "unit_cost": "4.50"}],
        "subtotal": "42.50", "tax": "0.00", "total": "42.50", "pdf_sha256": "b" * 64, "drive_link": "https://example.com/file/1",
    }
    value.update(over)
    return value


def approved(row_id="consign-ex000001", approved_at="2027-01-09T09:00:00+08:00", body=None, sha=None) -> dict:
    body = payload() if body is None else body
    return {"schema": ap.APPROVED_SCHEMA, "row_id": row_id, "approved_at": approved_at, "payload": body,
            "payload_sha256": sha or ap.sha256_hex(ap.canonical_bytes(body))}


class PosterCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-ap-poster-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for sub in ("approved", "undo", "results"):
            (self.tmp / "queue" / sub).mkdir(parents=True)
        self.book = FakeBook()
        self.bridge = FakeBridge(self.book)
        self.bridge_made = 0
        self.now = NOW

    def settings(self, **over) -> ap.Settings:
        return ap.parse_settings(base_settings(self.tmp, **over))

    def posting(self, **over) -> ap.Settings:
        return self.settings(dry_run=False, supplier={"enabled": True}, **over)

    def put(self, record: dict, sub="approved"):
        (self.tmp / "queue" / sub / f"{record['row_id']}.json").write_text(json.dumps(record), encoding="utf-8")

    def undo(self, row_id="consign-ex000001", at="2027-01-10T09:30:00+08:00"):
        self.put({"schema": ap.UNDO_SCHEMA, "row_id": row_id, "requested_at": at}, "undo")

    def make_bridge(self):
        self.bridge_made += 1
        return self.bridge

    def run_poster(self, settings: ap.Settings) -> tuple[int, ap.Poster]:
        ledger = ap.Ledger(settings.state_root / "audit.jsonl", lambda: self.now)
        poster = ap.Poster(settings, ledger, ap.QueueFolder(settings.queue_root), self.book, self.make_bridge, lambda: self.now)
        return poster.run(), poster

    def result(self, row_id="consign-ex000001") -> dict:
        return json.loads((self.tmp / "queue" / "results" / f"{row_id}.json").read_text(encoding="utf-8"))

    def audit(self) -> list[dict]:
        return [json.loads(l) for l in (self.tmp / "state" / "audit.jsonl").read_text(encoding="utf-8").splitlines()]


class DryRunTests(PosterCase):
    def test_dry_run_default_opens_no_bridge_and_writes_nothing_to_the_book(self):
        self.put(approved())
        before = self.book.counts()
        code, _ = self.run_poster(self.settings())
        self.assertEqual(code, ap.EXIT_OK)
        self.assertEqual(self.bridge_made, 0)
        self.assertEqual(self.book.counts(), before)
        result = self.result()
        self.assertEqual((result["status"], result["would"], result["dry_run"], result["ac2_doc_no"]), ("DRY_RUN", "post", True, None))

    def test_switch_off_is_dry_run_even_when_dry_run_false(self):
        self.put(approved())
        code, _ = self.run_poster(self.settings(dry_run=False))
        self.assertEqual((code, self.bridge_made, self.result()["status"]), (ap.EXIT_OK, 0, "DRY_RUN"))

    def test_dry_run_reports_what_would_be_held(self):
        self.put(approved(body=payload(invoice_date="2026-12-20")))
        self.run_poster(self.settings())
        result = self.result()
        self.assertEqual((result["status"], result["would"], result["reason"]), ("DRY_RUN", "hold", "before_from_date"))

    def test_unchanged_rerun_adds_no_evaluation_line_and_keeps_result(self):
        self.put(approved())
        self.run_poster(self.settings())
        first = len([e for e in self.audit() if e["event"] in ("evaluated", "result_written")])
        self.run_poster(self.settings())
        self.assertEqual(len([e for e in self.audit() if e["event"] in ("evaluated", "result_written")]), first)


class GuardTests(PosterCase):
    """Each guard holds the row in posting mode without calling the bridge."""

    CASES = [
        ("check_result_not_match", lambda: approved(body=payload(check_result="MISMATCH"))),
        ("before_from_date", lambda: approved(body=payload(invoice_date="2026-12-31"))),
        ("invoice_date_in_future", lambda: approved(body=payload(invoice_date="2027-02-01"))),
        ("lines_do_not_add_to_subtotal", lambda: approved(body=payload(subtotal="50.00", total="50.00"))),
        ("subtotal_plus_tax_not_total", lambda: approved(body=payload(total="43.50"))),
        ("tax_on_non_gst_supplier", lambda: approved(body=payload(tax="1.00", total="43.50"))),
        ("supplier_not_configured", lambda: approved(body=payload(supplier="other"))),
        ("line_item_not_on_pc", lambda: approved(body=payload(lines=[{"item_code": "ITEMZ99", "qty": "1", "unit_cost": "10.00"}], subtotal="10.00",
                                                                     total="10.00"))),
        ("line_unit_cost_not_pc_price", lambda: approved(body=payload(lines=[{"item_code": "ITEMA01", "qty": "1", "unit_cost": "11.00"}],
                                                                             subtotal="11.00", total="11.00"))),
        ("pc_qty_not_enough", lambda: approved(body=payload(lines=[{"item_code": "ITEMA01", "qty": "6", "unit_cost": "10.00"}], subtotal="60.00",
                                                                   total="60.00"))),
    ]

    def test_each_guard_holds(self):
        for reason, make in self.CASES:
            with self.subTest(reason=reason):
                self.setUp()
                self.put(make())
                code, _ = self.run_poster(self.posting())
                self.assertEqual(code, ap.EXIT_OK)
                self.assertEqual(self.bridge.posts, [])
                result = self.result()
                self.assertEqual(result["status"], "HELD")
                self.assertIn(reason, result["reason"].split(","))

    def test_creditor_missing_inactive_duplicate_marker_and_tax_code(self):
        def missing():
            self.book.creditors.clear()

        def inactive():
            self.book.creditors[CREDITOR] = False

        def duplicate():
            self.book.ap_invoices.append({"creditor_code": CREDITOR, "supplier_invoice_no": "inv-ex-0001"})

        def marker():
            self.book.save_pi({"lines": [], "doc_date": "2027-01-05", "creditor_code": CREDITOR, "supplier_invoice_no": "OTHER",
                               "ref_no2": ap.marker_for("consign-ex000001")})

        def tax():
            self.book.pc[0]["tax_code"] = "TX"

        def no_uom():
            self.book.pc[0]["uom"] = "  "

        for reason, mutate in (("creditor_not_found", missing), ("creditor_inactive", inactive), ("supplier_invoice_no_used", duplicate),
                               ("marker_already_used", marker), ("pc_tax_code_mismatch", tax), ("pc_uom_missing", no_uom)):
            with self.subTest(reason=reason):
                self.setUp()
                mutate()
                self.put(approved())
                self.run_poster(self.posting())
                self.assertEqual(self.bridge.posts, [])
                self.assertIn(reason, self.result()["reason"].split(","))

    def test_remaining_qty_uses_the_smaller_of_counter_and_live_pis(self):
        self.book.pc[0]["transfered_qty"] = Decimal("4")  # AutoCount's own counter says only 1 left
        self.put(approved(body=payload(lines=[{"item_code": "ITEMA01", "qty": "2", "unit_cost": "10.00"}], subtotal="20.00", total="20.00")))
        self.run_poster(self.posting())
        self.assertEqual(self.result()["reason"], "pc_qty_not_enough")

    def test_invalid_files_are_held_with_one_code(self):
        bad = {
            "approval_payload_sha256_mismatch": approved(sha="c" * 64),
            "approval_row_id_mismatch": {**approved(), "row_id": "consign-ex000999"},
            "approval_currency_not_sgd": approved(body=payload(currency="USD")),
            "approval_payload_keys_invalid": approved(body={**payload(), "unit_price_total": "1"}),
            "approval_line_qty_invalid": approved(body=payload(lines=[{"item_code": "ITEMA01", "qty": "0", "unit_cost": "10.00"}])),
            "approval_shape_invalid": {"schema": "other"},
        }
        for code, record in bad.items():
            with self.subTest(code=code):
                self.setUp()
                (self.tmp / "queue" / "approved" / "consign-ex000001.json").write_text(json.dumps(record), encoding="utf-8")
                for _ in range(2):  # a file that names no tick of its own is held from the second run on
                    self.run_poster(self.posting())
                self.assertEqual(self.bridge.posts, [])
                self.assertEqual((self.result()["status"], self.result()["reason"]), ("HELD", code))


class PostTests(PosterCase):
    def test_post_transfers_from_pc_and_reads_back(self):
        self.put(approved())
        code, poster = self.run_poster(self.posting())
        self.assertEqual(code, ap.EXIT_OK, poster.summary.attention)
        sent = self.bridge.posts[0]
        self.assertEqual((sent["book"], sent["creditor_code"], sent["from_doc_type"], sent["ref_no2"]),
                         ("AED_TESTINGAPI", CREDITOR, "PG", ap.marker_for("consign-ex000001")))
        # The real PartialTransfer takes the PC document number, item code, UOM, quantity and PC line key.
        self.assertEqual([(l["pc_doc_no"], l["pc_dtl_key"], l["item_code"], l["uom"], l["qty"]) for l in sent["lines"]],
                         [("PC-EX01", 11, "ITEMA01", "UNIT", "2"), ("PC-EX01", 12, "ITEMB02", "UNIT", "5")])
        result = self.result()
        self.assertEqual((result["status"], result["ac2_doc_no"], result["reason"], result["dry_run"]), ("POSTED", "PI-EX101", None, False))
        # second run: nothing new is posted
        self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.posts), 1)

    def test_one_line_split_across_two_pc_lines(self):
        self.book.pc.append({"pc_doc_key": 2, "pc_doc_no": "PC-EX02", "pc_dtl_key": 21, "item_code": "itema01", "uom": "UNIT", "qty": sql8("3"),
                             "unit_price": sql8("10"), "tax_code": "NR", "transfered_qty": sql8("0")})
        self.put(approved(body=payload(lines=[{"item_code": "ITEMA01", "qty": "7", "unit_cost": "10.00"}], subtotal="70.00", total="70.00")))
        self.run_poster(self.posting())
        # The first quantity is the PC line's remaining 5.00000000 from SQL, sent as "5".
        self.assertEqual([(l["pc_dtl_key"], l["qty"]) for l in self.bridge.posts[0]["lines"]], [(11, "5"), (21, "2")])
        self.assertEqual(self.result()["status"], "POSTED")

    def test_sql_scale_prices_are_sent_as_plain_decimals(self):
        # VM proof r3: SQL's 10.00000000 was sent as is and the bridge refused it (post_request_invalid).
        self.put(approved())
        code, poster = self.run_poster(self.posting())
        self.assertEqual(code, ap.EXIT_OK, poster.summary.attention)
        self.assertEqual([(l["qty"], l["unit_price"]) for l in self.bridge.posts[0]["lines"]], [("2", "10"), ("5", "4.5")])
        self.assertEqual(self.result()["status"], "POSTED")

    def test_plain_and_fits_places(self):
        self.assertEqual([ap.plain(sql8(v)) for v in ("10", "4.5", "0.0001", "120", "0")], ["10", "4.5", "0.0001", "120", "0"])
        self.assertTrue(ap.fits_places(sql8("7.123456"), ap.PRICE_PLACES))
        self.assertFalse(ap.fits_places(sql8("7.1234567"), ap.PRICE_PLACES))
        self.assertTrue(ap.fits_places(sql8("2.5"), ap.QTY_PLACES))
        self.assertFalse(ap.fits_places(sql8("2.33333333"), ap.QTY_PLACES))

    def test_values_finer_than_the_bridge_allows_hold_without_rounding(self):
        def price():
            self.book.pc[0]["unit_price"] = Decimal("10.00000049")  # within the 0.01 price match, but 8 decimals

        def qty():
            self.book.pc[0]["qty"] = Decimal("1.33333333")  # the rest of the 2 comes from a second line
            self.book.pc.append({"pc_doc_key": 2, "pc_doc_no": "PC-EX02", "pc_dtl_key": 21, "item_code": "ITEMA01", "uom": "UNIT", "qty": sql8("5"),
                                 "unit_price": sql8("10"), "tax_code": "NR", "transfered_qty": sql8("0")})

        for reason, mutate in (("pc_price_too_precise", price), ("pc_qty_too_precise", qty)):
            with self.subTest(reason=reason):
                self.setUp()
                mutate()
                self.put(approved())
                self.run_poster(self.posting())
                self.assertEqual(self.bridge.posts, [])
                self.assertEqual((self.result()["status"], self.result()["reason"]), ("HELD", reason))

    def test_readback_mismatch_is_posted_with_reason_and_attention(self):
        self.bridge.tamper = lambda head, lines, links: lines[0].update(qty=Decimal("3"))
        self.put(approved())
        code, _ = self.run_poster(self.posting())
        self.assertEqual(code, ap.EXIT_ATTENTION)
        # the PI line no longer matches its DocTransfer row, so neither its plan line nor its tax code can be proven
        self.assertEqual((self.result()["status"], self.result()["reason"]),
                         ("POSTED", "readback_mismatch_line_link,readback_mismatch_lines,readback_mismatch_tax_code"))

    def test_after_save_docTransfer_ties_each_pi_line_to_exactly_its_planned_pc_line(self):
        # VM proof r9: PIDTL.FromDocDtlKey stays NULL even after Save; AutoCount keeps the link in DocTransfer.
        # That shape (the fake's default) is a clean post.
        self.put(approved())
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.result()["status"], self.result()["reason"]), (ap.EXIT_OK, "POSTED", None))
        self.assertEqual([pc["transfered_qty"] for pc in self.book.pc], [Decimal("2"), Decimal("5"), Decimal("0")])
        self.assertTrue(all("from_dtl_key" not in line for pi in self.book.pis.values() for line in pi["lines"]))
        # every failing check is named, each once, in a fixed order
        cases = {
            # no DocTransfer row for line 1: its link, plan line and tax code are unproven, and its PC line's counter never moved
            "line_link,lines,tax_code,pc_transfered_qty": dict(tamper=lambda head, lines, links: links.pop(0)),
            # linked to another PC line (same tax code): the plan line differs and the counters moved on the wrong lines
            "lines,pc_transfered_qty": dict(tamper=lambda head, lines, links: links[0].update(from_dtl_key=13)),
            # linked to the planned line number but on another PC document
            "lines": dict(tamper=lambda head, lines, links: links[0].update(from_doc_key=2)),
            # a link from a document that is not a PC
            "line_link,lines,tax_code": dict(tamper=lambda head, lines, links: links[1].update(from_doc_type="PO")),
            # a link to a PI line that is not on this PI
            "line_link": dict(tamper=lambda head, lines, links: links.append(dict(links[0], pi_dtl_key=999, from_dtl_key=0))),
            # the PI line's tax code is not its PC line's
            "tax_code": dict(tamper=lambda head, lines, links: lines[1].update(tax_code="TX")),
            # AutoCount's counter on the PC line did not move
            "pc_transfered_qty": dict(counts_transfers=False),
            # a head and a line check fail together: both are named
            "supplier_invoice_no,tax_code": dict(tamper=lambda head, lines, links: (head.update(supplier_invoice_no="OTHER-0001"), lines[0].update(tax_code="TX"))),
        }
        for reasons, case in cases.items():
            with self.subTest(reasons=reasons):
                self.setUp()
                self.book.counts_transfers = case.get("counts_transfers", True)
                self.bridge.tamper = case.get("tamper")
                self.put(approved())
                code, _ = self.run_poster(self.posting())
                want = ",".join("readback_mismatch_" + r for r in reasons.split(","))
                self.assertEqual((code, self.result()["status"], self.result()["reason"]), (ap.EXIT_ATTENTION, "POSTED", want))
        # the counter must grow by exactly the planned quantity, not just move
        self.setUp()
        self.bridge.tamper = lambda head, lines, links: self.book.pc[1].update(transfered_qty=self.book.pc[1]["transfered_qty"] + 1)
        self.put(approved())
        self.run_poster(self.posting())
        self.assertEqual(self.result()["reason"], "readback_mismatch_pc_transfered_qty")

    def test_live_pi_qty_on_a_pc_line_comes_from_docTransfer_rows_of_live_pis(self):
        # VM proof r9: the PIDTL-based sum was always 0. DocTransfer rows stay after a cancel, so only live PIs count.
        self.put(approved())
        self.run_poster(self.posting())
        reader_rows = {r["pc_dtl_key"]: r["pi_qty"] for r in self.book.pc_lines(CREDITOR)}
        self.assertEqual(reader_rows, {11: Decimal("2"), 12: Decimal("5"), 13: Decimal("0")})
        sql = ap.SQL["pc_lines"]
        self.assertIn("FROM DocTransfer t JOIN PI x ON x.DocKey = t.ToDocKey", sql)
        self.assertIn("t.FromDocDtlKey = d.DtlKey AND x.Cancelled = 'F'", sql)
        self.assertNotIn("FromDocDtlKey", ap.SQL["pi_lines"])
        self.assertEqual(ap.REQUIRED_COLUMNS["DocTransfer"], ("FromDocType", "FromDocKey", "FromDocDtlKey", "ToDocType", "ToDocKey", "ToDocDtlKey", "Qty"))
    def test_ac2_refusal_is_held_not_retried_and_not_an_alert(self):
        self.bridge.mode = "refused"
        self.put(approved())
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.result()["status"], self.result()["reason"]), (ap.EXIT_OK, "HELD", "ac2_refused_duplicate"))
        self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.posts), 1)
        # a new tick (new approved_at) tries again
        self.bridge.mode = "ok"
        self.put(approved(approved_at="2027-01-10T09:00:00+08:00"))
        self.run_poster(self.posting())
        self.assertEqual(self.result()["status"], "POSTED")

    def test_a_post_not_made_hold_says_only_a_new_tick_tries_again(self):
        # G2 #444 F1: a refused approval was never retried while the Sheet promised a retry. Every post_not_made
        # hold now says retry "new_tick" (the sync offers the row for a new tick); the cause fixed alone posts nothing.
        answers = {
            "ac2_refused_other": {"error": "ac2_refused_other", "stage": "save", "exception_type": "AutoCount.AppException",
                                  "refusal_hints": "period_closed"},
            "autocount_build_not_qualified": {"error": "autocount_build_not_qualified", "stage": "before_save"},
            "ac2_call_failed": {"error": "ac2_call_failed", "stage": "before_save"},
            "transfer_result_mismatch": {"error": "transfer_result_mismatch", "stage": "before_save"},
            "post_unconfirmed": {"doc_no": "PI-EX-9999"},  # an answer with no live PI behind it
            "bridge_no_answer": None,
        }
        for code, answer in answers.items():
            with self.subTest(code=code):
                self.setUp()
                self.put(approved())
                self.bridge.post = lambda fence, deadline, payload, claims, answer=answer: None if answer is None else dict(answer)
                self.run_poster(self.posting())
                first = self.result()
                self.assertEqual(("HELD", code, "new_tick"), (first["status"], first["reason"], first["retry"]))
                del self.bridge.post  # the cause is fixed: a post now saves
                self.run_poster(self.posting())
                self.assertEqual((0, "HELD", "new_tick"), (len(self.book.pis), self.result()["status"], self.result()["retry"]))
                self.put(approved(approved_at="2027-01-10T09:00:00+08:00"))  # a new tick
                self.run_poster(self.posting())
                self.assertEqual((1, "POSTED"), (len(self.book.pis), self.result()["status"]))
                self.assertNotIn("retry", self.result())

    def test_a_guard_hold_says_auto_and_posts_by_itself_once_the_cause_is_fixed(self):
        self.put(approved(body=payload(invoice_date="2027-01-20")))
        self.run_poster(self.posting())
        self.assertEqual(("HELD", "invoice_date_in_future", "auto"), (self.result()["status"], self.result()["reason"], self.result()["retry"]))
        self.now = self.now + timedelta(days=15)  # the same approval, no new tick
        self.run_poster(self.posting())
        self.assertEqual("POSTED", self.result()["status"])

    def test_a_payload_changed_under_the_same_tick_is_held_until_a_new_tick(self):
        # G2 #444 L4: the hold lasted one run, then the changed payload posted under the first tick.
        self.put(approved(body=payload(lines=[{"item_code": "ITEMA01", "qty": "9", "unit_cost": "10.00"}], subtotal="90.00", total="90.00")))
        self.run_poster(self.posting())
        first = self.result()
        self.assertEqual(("HELD", "pc_qty_not_enough", "auto"), (first["status"], first["reason"], first["retry"]))
        self.put(approved())  # the same approved_at, another payload
        for _ in range(2):
            self.run_poster(self.posting())
            changed = self.result()
            self.assertEqual(("HELD", "approval_changed_after_tick", "new_tick", first["payload_sha256"]),
                             (changed["status"], changed["reason"], changed["retry"], changed["payload_sha256"]))
        self.assertEqual(([], 1), (self.bridge.posts, len([e for e in self.audit() if e.get("reasons") == ["approval_changed_after_tick"]])))
        self.put(approved(approved_at="2027-01-10T09:00:00+08:00"))  # a new tick posts it
        self.run_poster(self.posting())
        self.assertEqual("POSTED", self.result()["status"])

    def test_failed_call_detail_goes_to_the_audit_and_the_result(self):
        # VM proof r4: only the exception type was kept, so the failing call and assembly were unknown.
        self.bridge.mode = "load_failed"
        self.put(approved())
        code, poster = self.run_poster(self.posting())
        want = {"stage": "before_save", "exception_type": "System.IO.FileLoadException", "call": "PurchaseInvoice.PartialTransfer",
                "load_exception_type": "System.IO.FileLoadException", "assembly": "Example.Dependency, Version=1.2.3.4", "hresult": "0x80131040"}
        self.assertEqual((code, poster.summary.attention), (ap.EXIT_ATTENTION, ["ac2_call_failed"]))
        self.assertEqual([e["detail"] for e in self.audit() if e["event"] == "post_not_made"], [want])
        result = self.result()
        self.assertEqual((result["status"], result["reason"], result["detail"]), ("HELD", "ac2_call_failed", want))
        # a new tick that posts clears the detail
        self.bridge.mode = "ok"
        self.put(approved(approved_at="2027-01-10T09:00:00+08:00"))
        self.run_poster(self.posting())
        self.assertEqual(self.result()["status"], "POSTED")
        self.assertNotIn("detail", self.result())

    def test_bridge_crash_leaves_its_exit_code_and_last_step(self):
        # VM proof r5: a stack overflow killed the bridge; the row was HELD with no detail at all.
        self.bridge.mode = "crashed"
        self.put(approved())
        code, poster = self.run_poster(self.posting())
        want = {"stage": "bridge_crashed", "exit_code": "0xC00000FD", "last_step": "PurchaseInvoice.PartialTransfer"}
        self.assertEqual((code, poster.summary.attention), (ap.EXIT_ATTENTION, ["bridge_output_unreadable", "bridge_no_answer"]))
        self.assertEqual([e["detail"] for e in self.audit() if e["event"] == "post_not_made"], [want])
        result = self.result()
        self.assertEqual((result["status"], result["reason"], result["detail"]), ("HELD", "bridge_no_answer", want))

    def test_unnamed_bridge_failure_keeps_its_step_type_and_line(self):
        # VM proof r6: HELD bridge_failed with only {"stage": "before_save"}, so the failing step was unknown.
        self.bridge.mode = "unnamed"
        self.put(approved())
        code, poster = self.run_poster(self.posting())
        want = {"stage": "before_save", "step": "Bridge.CheckTransfer", "exception_type": "System.InvalidCastException",
                "at": "ac2_ap_poster_bridge.ps1:512"}
        self.assertEqual((code, poster.summary.attention), (ap.EXIT_ATTENTION, ["bridge_failed"]))
        self.assertEqual([e["detail"] for e in self.audit() if e["event"] == "post_not_made"], [want])
        result = self.result()
        self.assertEqual((result["status"], result["reason"], result["detail"]), ("HELD", "bridge_failed", want))

    def test_a_transfer_mismatch_keeps_the_field_and_plan_line_it_names(self):
        # VM proof r7: HELD transfer_result_mismatch at Bridge.CheckTransfer, with no word of which check failed.
        self.bridge.mode = "mismatch"
        self.put(approved())
        code, _ = self.run_poster(self.posting())
        want = {"stage": "before_save", "step": "Bridge.CheckTransfer", "check_field": "FromDocDtlKey", "check_problem": "differs", "check_line": "2"}
        self.assertEqual(code, ap.EXIT_ATTENTION)
        self.assertEqual([e["detail"] for e in self.audit() if e["event"] == "post_not_made"], [want])
        self.assertEqual((self.result()["reason"], self.result()["detail"]), ("transfer_result_mismatch", want))
        # only names and small numbers are kept
        self.assertEqual(ap.bridge_detail({"check_field": "row_count", "check_problem": "differs", "rows_found": "3", "rows_expected": "2"}),
                         {"check_field": "row_count", "check_problem": "differs", "rows_found": "3", "rows_expected": "2"})
        for key, bad in (("check_field", "Description"), ("check_problem", "10.00"), ("check_problem", "missing"), ("check_line", "0"), ("check_line", "ITEMA01"),
                         ("rows_found", "-1"), ("rows_expected", "0")):
            self.assertNotIn(key, ap.bridge_detail({key: bad}), (key, bad))

    def test_sdk_surface_problem_is_held_and_alerts(self):
        self.bridge.mode = "surface"
        self.put(approved())
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.result()["reason"]), (ap.EXIT_ATTENTION, "sdk_surface_transfer_unknown"))

    def test_bridge_says_saved_but_sql_finds_nothing(self):
        self.bridge.mode = "claims_ok_no_save"
        self.put(approved())
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.result()["status"], self.result()["reason"]), (ap.EXIT_ATTENTION, "HELD", "post_unconfirmed"))

    def test_bridge_error_but_sql_finds_the_pi(self):
        for mode in ("error_but_saved", "unknown_saved"):
            with self.subTest(mode=mode):
                self.setUp()
                self.bridge.mode = mode
                self.put(approved())
                code, _ = self.run_poster(self.posting())
                self.assertEqual(code, ap.EXIT_ATTENTION)
                self.assertEqual((self.result()["status"], self.result()["reason"]), ("POSTED", "posted_after_bridge_error"))

    def test_max_posts_per_run(self):
        self.book.pc[0]["qty"] = Decimal("100")
        for i in range(3):
            body = payload(invoice_no=f"INV-EX-{i}", lines=[{"item_code": "ITEMA01", "qty": "1", "unit_cost": "10.00"}], subtotal="10.00", total="10.00")
            self.put(approved(row_id=f"consign-ex00000{i}", body=body))
        self.run_poster(self.posting(max_posts_per_run=2))
        self.assertEqual(len(self.bridge.posts), 2)
        self.run_poster(self.posting(max_posts_per_run=2))
        self.assertEqual(len(self.bridge.posts), 3)

    def test_new_approval_while_posted_is_ignored(self):
        self.put(approved())
        self.run_poster(self.posting())
        self.put(approved(approved_at="2027-01-10T09:00:00+08:00"))
        self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.posts), 1)
        self.assertEqual([e["event"] for e in self.audit()].count("approval_used_up"), 1)
        # seen again on the next run: already used up, no new line
        self.run_poster(self.posting())
        self.assertEqual([e["event"] for e in self.audit()].count("approval_used_up"), 1)

    def test_stop_file_stops_everything(self):
        self.put(approved())
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "STOP").write_text("", encoding="utf-8")
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.book.reads, self.bridge_made), (ap.EXIT_STOPPED, 0, 0))
        self.assertFalse((self.tmp / "queue" / "results" / "consign-ex000001.json").exists())


class CrashRecoveryTests(PosterCase):
    def _intent(self, deadline: datetime):
        settings = self.posting()
        ledger = ap.Ledger(settings.state_root / "audit.jsonl", lambda: self.now)
        ledger.append("post_intent", row_id="consign-ex000001", approval_key="consign-ex000001@2027-01-09T09:00:00+08:00",
                      payload_sha256=ap.sha256_hex(ap.canonical_bytes(payload())),
                      marker=ap.marker_for("consign-ex000001"), fence="fence-" + "0" * 32, deadline=deadline.isoformat(), lines=2, proof=False)
        self.put(approved())
        return settings

    def test_open_intent_waits_until_deadline(self):
        settings = self._intent(NOW + timedelta(minutes=5))
        self.run_poster(settings)
        self.assertEqual(self.bridge.posts, [])
        self.assertIn("intent_waiting", [e["event"] for e in self.audit()])

    def test_after_deadline_without_pi_is_released_and_posted(self):
        settings = self._intent(NOW - timedelta(minutes=1))
        self.run_poster(settings)
        self.assertEqual(len(self.bridge.posts), 1)
        self.assertEqual(self.result()["status"], "POSTED")

    def test_after_deadline_with_pi_is_recorded_posted_without_a_second_post(self):
        settings = self._intent(NOW - timedelta(minutes=1))
        self.book.save_pi({"lines": [], "doc_date": "2027-01-05", "creditor_code": CREDITOR, "supplier_invoice_no": "INV-EX-0001",
                           "ref_no2": ap.marker_for("consign-ex000001")})
        code, _ = self.run_poster(settings)
        self.assertEqual((code, self.bridge.posts, self.result()["status"]), (ap.EXIT_ATTENTION, [], "POSTED"))

    def test_damaged_audit_tail_stops_the_poster(self):
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "audit.jsonl").write_bytes(b'{"schema": "xb.ap_poster.audit.v1"')
        with self.assertRaises(ap.PosterError) as caught:
            ap.Ledger(self.tmp / "state" / "audit.jsonl", lambda: NOW)
        self.assertEqual(caught.exception.code, "audit_tail_invalid")


class RecoveredPostReadBackTests(PosterCase):
    """A program that dies right after Save: the next run finds the PI by its marker and proves it line by line from
    the plan stored with the intent, as a post that got its answer is proven."""

    def die_after_save(self, tamper=None):
        self.bridge.mode, self.bridge.tamper = "killed_after_save", tamper
        with self.assertRaises(KeyboardInterrupt):
            self.run_poster(self.posting())
        self.bridge.mode = "ok"
        self.now = NOW + timedelta(minutes=30)

    def test_a_recovered_post_is_read_back_from_the_stored_plan(self):
        self.put(approved())
        self.die_after_save()
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, len(self.bridge.posts), self.result()["status"], self.result()["reason"]),
                         (ap.EXIT_ATTENTION, 1, "POSTED", "posted_after_bridge_error"))

    def test_a_wrong_line_in_a_recovered_post_is_named_and_raises_the_read_back_alert(self):
        wrong = {
            "readback_mismatch_doc_date": lambda head, lines, links: head.update(doc_date=date(2027, 1, 6)),
            "readback_mismatch_supplier_invoice_no": lambda head, lines, links: head.update(supplier_invoice_no="OTHER-0001"),
            "readback_mismatch_unit_price": lambda head, lines, links: lines[0].update(unit_price=Decimal("11")),
            "readback_mismatch_pc_transfered_qty": lambda head, lines, links: self.book.pc[1].update(transfered_qty=Decimal("1")),
        }
        for reason, tamper in wrong.items():
            with self.subTest(reason=reason):
                self.setUp()
                self.put(approved())
                self.die_after_save(tamper)
                _code, poster = self.run_poster(self.posting())
                self.assertEqual(self.result()["reason"], "posted_after_bridge_error," + reason)
                self.assertIn("readback_mismatch", poster.summary.attention)

    def test_the_stored_plan_holds_no_supplier_invoice_number(self):
        self.put(approved())
        self.run_poster(self.posting())
        plan = next(e for e in self.audit() if e["event"] == "post_intent")["plan"]
        self.assertEqual([(line["pc_dtl_key"], line["qty"], line["unit_price"]) for line in plan["lines"]], [(11, "2", "10"), (12, "5", "4.5")])
        self.assertNotIn("INV-EX-0001", (self.tmp / "state" / "audit.jsonl").read_text(encoding="utf-8"))

    def test_an_intent_without_a_plan_says_that_nothing_was_read_back(self):
        # An audit line written before plans were stored, or one that cannot be read: never a silent "all fine".
        for plan in ({}, {"plan": None}, {"plan": {"kind": "other"}}):
            with self.subTest(plan=plan):
                self.setUp()
                settings = self.posting()
                ap.Ledger(settings.state_root / "audit.jsonl", lambda: self.now).append(
                    "post_intent", row_id="consign-ex000001", approval_key="consign-ex000001@2027-01-09T09:00:00+08:00",
                    payload_sha256=ap.sha256_hex(ap.canonical_bytes(payload())), marker=ap.marker_for("consign-ex000001"),
                    fence="fence-" + "0" * 32, deadline=(NOW - timedelta(minutes=1)).isoformat(), lines=0, proof=False, **plan)
                self.put(approved())
                self.book.save_pi({"lines": [], "doc_date": "2027-01-05", "creditor_code": CREDITOR, "supplier_invoice_no": "INV-EX-0001",
                                   "ref_no2": ap.marker_for("consign-ex000001")})
                _code, poster = self.run_poster(settings)
                self.assertEqual(self.result()["reason"], "posted_after_bridge_error,readback_plan_missing")
                self.assertIn("readback_mismatch", poster.summary.attention)


class BilledWhileJudgedTests(PosterCase):
    """A person bills the same goods right after the poster looked at them. After its first look (the judging) nothing is
    posted, and the next run holds the bill. After its last look, just before the post, only the read-back can tell: the
    counter moved by more than the plan."""

    def stock_case(self):
        case = StockCase("setUp")
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def bill_after_look(self, look, book, name, bill):
        read, looks = getattr(book, name), []

        def read_then_bill(key):
            rows = read(key)
            looks.append(key)
            if len(looks) == look:
                bill()
            return rows
        setattr(book, name, read_then_bill)

    def check(self, look, case, settings, row, reader, bill, held, mismatch):
        self.bill_after_look(look, case.book, reader, lambda: bill(case.book))
        code, poster = case.run_poster(settings)
        if look == 1:
            self.assertEqual((code, poster.summary.attention, case.bridge.posts), (ap.EXIT_OK, [], []))
            self.assertEqual([e["reason"] for e in case.audit() if e["event"] == "post_deferred"], ["source_line_moved"])
            case.run_poster(settings)
            self.assertEqual((case.result(row)["status"], case.result(row)["reason"], case.bridge.posts), ("HELD", held, []))
        else:
            self.assertEqual((code, poster.summary.attention), (ap.EXIT_ATTENTION, ["readback_mismatch"]))
            self.assertEqual((case.result(row)["status"], case.result(row)["reason"]), ("POSTED", "readback_mismatch_" + mismatch))

    def test_consignment_lines(self):
        def bill(book):
            book.save_pi({"lines": [{"pc_doc_key": 1, "pc_dtl_key": 11, "item_code": "ITEMA01", "qty": "5", "unit_price": "10"}],
                          "doc_date": "2027-01-05", "creditor_code": CREDITOR, "supplier_invoice_no": "OTHER", "ref_no2": None})

        for look in (1, 2):
            with self.subTest(look=look):
                self.setUp()
                self.put(approved())
                self.check(look, self, self.posting(), "consign-ex000001", "pc_lines", bill, "pc_qty_not_enough", "pc_transfered_qty")

    def test_receipt_lines(self):
        for look in (1, 2):
            with self.subTest(look=look):
                case = self.stock_case()
                case.put(stock_approved())
                self.check(look, case, case.stock(), STOCK_ROW, "receipt_lines", lambda book: book.staff_invoice("OTHER", take=[(5011, "4"), (5012, "10")]),
                           "receipt_already_billed", "receipt_transfered_qty")

    def test_the_total_that_was_checked_is_the_one_the_row_speaks_of(self):
        case = self.stock_case()
        read, looks = case.book.pi_figures, []

        def then_someone_edits(key):
            looks.append(key)
            return {**read(key), "total": Decimal("82.50") if len(looks) == 1 else Decimal("99.00")}
        case.book.pi_figures = then_someone_edits
        case.put(stock_approved())
        case.run_poster(case.stock())
        self.assertEqual(case.answer(), ("POSTED", None, None))


class LimitTests(PosterCase):
    def test_a_supplier_invoice_number_has_at_most_30_characters(self):
        # AutoCount's PI.SupplierInvoiceNo holds 30 characters. The approval workflow takes 40, so a longer number is
        # read and held, and the answer names its tick: without that the reason never reaches the Sheet.
        for length, want in ((30, ("POSTED", None)), (31, ("HELD", "invoice_no_too_long")), (40, ("HELD", "invoice_no_too_long")),
                             (41, ("HELD", "approval_invoice_no_invalid"))):
            with self.subTest(length=length):
                self.setUp()
                self.put(approved(body=payload(invoice_no="N" * length)))
                self.run_poster(self.posting())
                result = self.result()
                self.assertEqual((result["status"], result["reason"], result["approved_at"]), (*want, "2027-01-09T09:00:00+08:00"))

    def test_a_refused_file_still_answers_the_tick_it_names(self):
        tick = "2027-01-09T09:00:00+08:00"
        broken = dict(approved(), payload_sha256="0" * 64)
        cases = [(broken, "approval_payload_sha256_mismatch", tick), (dict(approved(), more=1), "approval_shape_invalid", tick),
                 (stock_approved(row_id="consign-ex000001", invoice_no=" x"), "approval_invoice_no_invalid", tick),
                 # a file that names no tick of its own, or another row's, answers none
                 (dict(approved(), approved_at="yesterday"), "approval_approved_at_invalid", None), ({"row_id": "consign-ex000001"}, "approval_shape_invalid", None)]
        for record, reason, answers in cases:
            with self.subTest(reason=reason, answers=answers):
                self.setUp()
                self.put(record)
                for _ in range(1 if answers else 2):
                    self.run_poster(self.posting())
                result = self.result()
                self.assertEqual((result["status"], result["reason"], result["approved_at"]), ("HELD", reason, answers))
        (self.tmp / "queue" / "approved" / "consign-ex000001.json").write_text(json.dumps(approved(row_id="consign-ex000002")), encoding="utf-8")
        self.run_poster(self.posting())
        self.assertEqual((self.result()["reason"], self.result()["approved_at"]), ("approval_row_id_mismatch", None))

    def test_a_new_tick_on_a_file_that_is_still_refused_is_answered_too(self):
        self.put(dict(approved(), more=1))
        self.run_poster(self.posting())
        self.put(dict(approved(approved_at="2027-01-10T09:00:00+08:00"), more=1))
        self.run_poster(self.posting())
        self.assertEqual(self.result()["approved_at"], "2027-01-10T09:00:00+08:00")
        lines = len(self.audit())
        self.run_poster(self.posting())
        self.assertEqual([e["event"] for e in self.audit()[lines:]], ["run_start", "run_end"])  # nothing new to say
        self.put(approved(approved_at="2027-01-10T09:00:00+08:00"))  # the file put right: the same tick posts
        self.run_poster(self.posting())
        self.assertEqual(self.result()["status"], "POSTED")

    def test_an_invoice_has_at_most_400_lines(self):
        line = {"item_code": "ITEMA01", "qty": "1", "unit_cost": "10.00"}
        for count, want in ((400, ("POSTED", None)), (401, ("HELD", "approval_lines_invalid"))):
            with self.subTest(count=count):
                self.setUp()
                self.book.pc[0]["qty"] = sql8("400")
                total = "%d.00" % (10 * count)
                self.put(approved(body=payload(lines=[line] * count, subtotal=total, total=total)))
                self.run_poster(self.posting())
                self.assertEqual((self.result()["status"], self.result()["reason"]), want)


STOCK_CREDITOR = "400-S001"
STOCK_ROW = "sb-ex0000000001"


class StockBook(FakeBook):
    """The fake book with two goods receipts of a supplier that bills in USD and charges no GST."""

    def __init__(self):
        super().__init__()
        self.creditors[STOCK_CREDITOR] = True
        head = {"creditor_code": STOCK_CREDITOR, "cancelled": "F", "currency_code": "USD", "currency_rate": Decimal("1.350000000000"), "inclusive_tax": "F"}
        self.receipts = {501: dict(head, doc_key=501, doc_no="GR-EX01"), 502: dict(head, doc_key=502, doc_no="GR-EX02")}
        self.receipt_rows = [self.receipt_row(501, 5011, "ITEMS01", "4", "12.5"), self.receipt_row(501, 5012, "ITEMS02", "10", "3.25"),
                             self.receipt_row(502, 5021, "ITEMS01", "2", "12.5")]
        self.items = {"X-FREIGHT": {"active": "T", "stock_control": "F", "uom": "UNIT"}, "ITEMS01": {"active": "T", "stock_control": "T", "uom": "UNIT"}}
        self.stock_rows: dict[int, int] = {}  # StockDTL rows by PI
        self.ap_of_pi: list[dict] = [{}]  # the A/P invoices of each PI: what each says differently from the PI
        self.ap_stays_on_cancel = False

    @staticmethod
    def receipt_row(doc_key, dtl_key, item, qty, price):
        return {"doc_key": doc_key, "dtl_key": dtl_key, "item_code": item, "uom": "UNIT", "qty": sql8(qty), "foc_qty": sql8("0"), "unit_price": sql8(price),
                "discount_amt": sql8("0"), "tax_code": None, "tax": sql8("0"), "transfered_qty": sql8("0")}

    def gst(self, code="TX", inclusive="F", rate="0.09"):
        """Every receipt line with GST, on top of the price or taken out of it."""
        for row in self.receipt_rows:
            amount = row["qty"] * row["unit_price"]
            tax = amount * Decimal(rate) if inclusive == "F" else amount * Decimal(rate) / (1 + Decimal(rate))
            row.update(tax_code=code, tax=tax.quantize(Decimal("0.01")))
        for head in self.receipts.values():
            head["inclusive_tax"] = inclusive

    # reader interface -------------------------------------------------
    def receipt_lines(self, doc_key):
        rows = []
        for row in self.receipt_rows:
            if row["doc_key"] == doc_key and doc_key in self.receipts:
                used = sum((t["qty"] for t in self.transfers if t["from_doc_type"] == "GR" and t["from_dtl_key"] == row["dtl_key"]
                            and self.pis[t["pi_doc_key"]]["head"]["cancelled"] == "F"), Decimal(0))
                rows.append({**self.receipts[doc_key], **row, "pi_qty": used})
        return copy.deepcopy(rows)

    def supplier_numbers(self, creditor):
        docs = [pi["head"] for pi in self.pis.values()] + self.ap_invoices
        return [(d["supplier_invoice_no"], d.get("cancelled", "F") == "F") for d in docs if d["creditor_code"] == creditor]

    def live_totals(self, creditor, currency, first, last):
        return [pi["head"]["total"] for pi in self.pis.values() if pi["head"]["creditor_code"] == creditor and pi["head"]["cancelled"] == "F"
                and pi["head"]["currency_code"] == currency and first <= pi["head"]["doc_date"] <= last]

    def item(self, code):
        return dict(self.items[code]) if code in self.items else None

    def staff_invoice(self, number, total="1.00", doc_date=date(2027, 1, 4), currency="USD", cancelled="F", take=()):
        """An invoice a person keyed: no marker; `take` is (receipt line key, quantity)."""
        self.next_key += 1
        key = self.next_key
        links = [{"pi_doc_key": key, "pi_dtl_key": key * 10 + i, "from_doc_type": "GR", "from_doc_key": dtl // 10, "from_dtl_key": dtl, "qty": Decimal(qty)}
                 for i, (dtl, qty) in enumerate(take)]
        self.pis[key] = {"lines": [], "head": {"doc_key": key, "doc_no": f"PI-EX{key}", "doc_date": doc_date, "creditor_code": STOCK_CREDITOR,
                                               "supplier_invoice_no": number, "ref_no2": None, "cancelled": cancelled, "currency_code": currency,
                                               "total": Decimal(total)}}
        self.transfers += links
        if cancelled == "F":
            self.move_transfered(links, +1)
        return key

    def pi_figures(self, doc_key):
        head = self.pis[doc_key]["head"]
        return {**{k: head[k] for k in ("currency_code", "currency_rate", "inclusive_tax", "tax", "total")}, "stock_rows": self.stock_rows.get(doc_key, 0)}

    def pi_ap_invoices(self, doc_key):
        """AutoCount makes one A/P invoice with each PI, and cancels it with the PI."""
        head = self.pis[doc_key]["head"]
        cancelled = "F" if self.ap_stays_on_cancel else head["cancelled"]
        return [{"currency_code": head["currency_code"], "currency_rate": head["currency_rate"], "total": head["total"], "cancelled": cancelled, **over}
                for over in self.ap_of_pi]

    # what the fake bridge does ---------------------------------------
    def save_pi(self, payload, *, tamper=None):
        """As AutoCount: the lines carry the receipt lines' tax code, a charge line links to nothing, tax is worked out line by line."""
        if payload["from_doc_type"] != "GR":
            return super().save_pi(payload, tamper=tamper)
        figures = payload["figures"]
        rate = Decimal("0.09") if figures["tax_code"] else Decimal(0)
        self.next_key += 1
        key = self.next_key
        lines = [{"item_code": l["item_code"], "qty": Decimal(l["qty"]), "unit_price": Decimal(l["unit_price"]), "from_doc_type": payload["from_doc_type"],
                  "tax_code": next(r["tax_code"] for r in self.receipt_rows if r["dtl_key"] == l["pc_dtl_key"])} for l in payload["lines"]]
        lines += [{"item_code": c["item_code"], "qty": Decimal(1), "unit_price": Decimal(c["amount"]), "from_doc_type": None, "tax_code": figures["tax_code"] or None}
                  for c in figures["charges"]]
        for i, line in enumerate(lines):
            line["dtl_key"] = key * 10 + i
        links = [{"pi_doc_key": key, "pi_dtl_key": key * 10 + i, "from_doc_type": "GR", "from_doc_key": l["pc_doc_key"], "from_dtl_key": l["pc_dtl_key"],
                  "qty": Decimal(l["qty"])} for i, l in enumerate(payload["lines"])]
        amounts = [(l["qty"] * l["unit_price"]).quantize(ap.CENT) for l in lines]
        tax = sum(((a * rate / (1 + rate) if figures["inclusive"] else a * rate).quantize(ap.CENT, ROUND_HALF_UP) for a in amounts), Decimal(0))
        head = {"doc_key": key, "doc_no": f"PI-EX{key}", "doc_date": date.fromisoformat(payload["doc_date"]), "creditor_code": payload["creditor_code"],
                "supplier_invoice_no": payload["supplier_invoice_no"], "ref_no2": payload["ref_no2"], "cancelled": "F", "currency_code": figures["currency"],
                "currency_rate": Decimal(figures["rate"]), "inclusive_tax": "T" if figures["inclusive"] else "F", "tax": tax,
                "total": sum(amounts, Decimal(0)) + (Decimal(0) if figures["inclusive"] else tax)}
        self.pis[key] = {"head": head, "lines": lines}
        self.transfers += links
        self.move_transfered(links, +1)
        if tamper:
            tamper(head, lines, links)
        return head["doc_no"], key

    def move_transfered(self, links, sign):
        super().move_transfered(links, sign)
        for link in links:
            for row in self.receipt_rows:
                if row["dtl_key"] == link["from_dtl_key"]:
                    row["transfered_qty"] += sign * link["qty"]


def stock_line(dtl_key=5011, **over) -> dict:
    value = {5011: {"receipt_no": "GR-EX01", "receipt_key": 501, "line_key": 5011, "item_code": "ITEMS01", "uom": "UNIT", "qty": "4", "unit_price": "12.5"},
             5012: {"receipt_no": "GR-EX01", "receipt_key": 501, "line_key": 5012, "item_code": "ITEMS02", "uom": "UNIT", "qty": "10", "unit_price": "3.25"},
             5021: {"receipt_no": "GR-EX02", "receipt_key": 502, "line_key": 5021, "item_code": "ITEMS01", "uom": "UNIT", "qty": "2", "unit_price": "12.5"}}[dtl_key]
    return {**value, **over}


def stock_payload(**over) -> dict:
    """A bill for the whole receipt GR-EX01."""
    value = {"supplier": "example-supplier", "creditor_code": STOCK_CREDITOR, "invoice_no": "EX-70001", "invoice_date": "2027-01-05", "currency": "USD",
             "tax_treatment": "none", "item_match": "exact", "lines": [stock_line(5011), stock_line(5012)], "charges": [], "goods_total": "82.50",
             "charges_total": "0.00", "tax_total": "0.00", "total": "82.50"}
    value.update(over)
    return value


def stock_approved(row_id=STOCK_ROW, approved_at="2027-01-09T09:00:00+08:00", check_id="c-0123456789abcdef", **over) -> dict:
    body = stock_payload(**over)
    return {"schema": ap.STOCK_APPROVED_SCHEMA, "row_id": row_id, "approved_at": approved_at, "kind": "stock_pi", "check_id": check_id, "payload": body,
            "payload_sha256": ap.sha256_hex(ap.canonical_bytes(body))}


class StockCase(PosterCase):
    def setUp(self):
        super().setUp()
        self.book = StockBook()
        self.bridge = FakeBridge(self.book)

    def stock(self, mode="post", *, dry_run=False, supplier=None, **over) -> ap.Settings:
        entry = {"mode": mode, "creditor_code": STOCK_CREDITOR, "from_date": "2027-01-01", "tax_treatment": "none", "freight_item": None,
                 "other_charge_item": None, "description": "Supplier invoice (auto)", **(supplier or {})}
        return self.settings(dry_run=dry_run, stock_suppliers={"example-supplier": entry}, **over)

    def result(self, row_id=STOCK_ROW) -> dict:
        return super().result(row_id)

    def undo(self, row_id=STOCK_ROW, at="2027-01-10T09:30:00+08:00"):
        super().undo(row_id, at)

    def answer(self) -> tuple:
        result = self.result()
        return result["status"], result["reason"], result.get("retry")


class StockDryRunTests(StockCase):
    def test_a_dry_run_says_what_would_happen_and_opens_no_bridge(self):
        for settings in (lambda: self.stock("dry_run"), lambda: self.stock("post", dry_run=True)):
            for body, want in (({}, ("post", None)), ({"goods_total": "90.00", "total": "90.00"}, ("hold", "bill_differs_from_receipt"))):
                with self.subTest(want=want):
                    self.setUp()
                    self.put(stock_approved(**body))
                    code, _ = self.run_poster(settings())
                    result = self.result()
                    self.assertEqual((code, self.bridge_made, self.book.pis), (ap.EXIT_OK, 0, {}))
                    self.assertEqual((result["status"], result["would"], result["reason"]), ("DRY_RUN", *want))

    def test_two_receipts_on_one_bill_would_post(self):
        self.put(stock_approved(lines=[stock_line(5011), stock_line(5012), stock_line(5021)], goods_total="107.50", total="107.50"))
        self.run_poster(self.stock("dry_run"))
        self.assertEqual((self.result()["status"], self.result()["would"], self.result()["reason"]), ("DRY_RUN", "post", None))

    def test_a_dry_run_hold_is_judged_again_on_every_run(self):
        self.put(stock_approved())
        self.book.receipts[501]["cancelled"] = "T"  # a new tick would be needed, were posting on
        self.run_poster(self.stock("dry_run"))
        self.assertEqual(self.result()["reason"], "receipt_cancelled")
        self.book.receipts[501]["cancelled"] = "F"
        self.run_poster(self.stock("dry_run"))
        self.assertEqual((self.result()["would"], self.result()["reason"]), ("post", None))


class StockHoldTests(StockCase):
    """Every hold of the plan (#197 row 52, 5.3): the reason in the row, and who acts next. None reaches the bridge."""

    def receipt(self, **over):
        return lambda: self.book.receipts[501].update(over)

    def row(self, **over):
        return lambda: self.book.receipt_rows[0].update(over)

    def cases(self):
        """(reason, retry, what the file says otherwise, what is otherwise in AutoCount, the supplier's settings)"""
        hand, tick, auto = "by_hand", "new_tick", "auto"
        nine = {"tax_code": "TX", "tax": sql8("4.5")}
        added = {"tax_treatment": "added", "tax_total": "7.43", "total": "89.93"}
        charge = {"charges_total": "8.00", "total": "90.50"}
        return [
            # the bill against the receipt
            ("bill_differs_from_receipt", hand, {"goods_total": "82.56", "total": "82.56"}, None, {}),
            ("bill_line_not_on_receipt", hand, {"lines": [stock_line(5011), stock_line(5012), stock_line(receipt_no=None, receipt_key=None, line_key=None)]}, None, {}),
            ("totals_do_not_fit", hand, {"total": "82.56"}, None, {}),
            ("totals_do_not_fit", hand, {"goods_total": "82.55", "total": "82.60"}, None, {}),  # each within 5 cents of the next, not of the receipt
            ("totals_do_not_fit", hand, {"charges_total": "8.00", "total": "90.50"}, None, {}),
            ("whole_bill_discount", hand, {"charges": [{"kind": "discount", "amount": "5.00"}], "charges_total": "-5.00", "total": "77.50"}, None, {}),
            ("credit_note", hand, {"goods_total": "-82.50", "total": "-82.50"}, None, {}),
            ("billed_more_than_received", tick, {"lines": [stock_line(5011, qty="5"), stock_line(5012)], "goods_total": "95.00", "total": "95.00"}, None, {}),
            ("part_of_receipt_not_exact", hand, {"lines": [stock_line(5011)], "goods_total": "50.00", "total": "50.00", "item_match": "style"}, None, {}),
            ("invoice_no_too_long", hand, {"invoice_no": "N" * 31}, None, {}),
            ("too_many_lines", hand, {"lines": [stock_line(line_key=9000 + i) for i in range(401)]}, None, {}),
            ("invoice_no_unusable", hand, {"invoice_no": "#"}, None, {}),
            # GST
            ("receipt_has_gst", tick, {}, self.row(**nine), {}),
            ("receipt_has_gst", tick, {}, self.row(tax=sql8("0.01")), {}),
            ("receipt_tax_code_wrong", tick, added, None, {"tax_treatment": "added"}),
            ("receipt_inclusive_wrong", tick, added, lambda: self.book.gst(inclusive="T"), {"tax_treatment": "added"}),
            ("receipt_inclusive_wrong", tick, {"tax_treatment": "included", "tax_total": "6.81"}, lambda: self.book.gst(), {"tax_treatment": "included"}),
            ("gst_does_not_fit", hand, {"tax_total": "1.00", "total": "83.50"}, None, {}),
            ("gst_does_not_fit", hand, {**added, "tax_total": "7.00", "total": "89.50"}, lambda: self.book.gst(), {"tax_treatment": "added"}),
            ("tax_treatment_not_the_suppliers", tick, {"tax_treatment": "added"}, None, {}),
            # freight and other charges
            ("charge_item_not_set", auto, {"charges": [{"kind": "freight", "amount": "8.00"}], **charge}, None, {}),
            ("charge_item_not_set", auto, {"charges": [{"kind": "other", "amount": "8.00"}], **charge}, None, {"freight_item": "X-FREIGHT"}),
            ("charge_item_not_usable", auto, {"charges": [{"kind": "freight", "amount": "8.00"}], **charge}, None, {"freight_item": "ITEMS01"}),
            ("charge_item_not_usable", auto, {"charges": [{"kind": "freight", "amount": "8.00"}], **charge}, None, {"freight_item": "X-NONE"}),
            # the receipt
            ("receipt_cancelled", tick, {}, self.receipt(cancelled="T"), {}),
            ("receipt_line_gone", tick, {}, lambda: self.book.receipt_rows.pop(0), {}),
            ("receipt_changed", tick, {}, self.row(unit_price=sql8("12.51")), {}),
            ("receipt_changed", tick, {}, self.row(item_code="ITEMS09"), {}),
            ("receipt_changed", tick, {}, self.row(uom="BOX"), {}),
            ("receipt_other_supplier", hand, {}, self.receipt(creditor_code="400-S002"), {}),
            ("receipt_free_quantity", hand, {}, self.row(foc_qty=sql8("1")), {}),
            ("receipt_line_discount", hand, {}, self.row(discount_amt=sql8("2")), {}),
            ("receipt_too_precise", hand, {"lines": [stock_line(5011, unit_price="12.50000001"), stock_line(5012)]}, self.row(unit_price=sql8("12.50000001")), {}),
            ("receipt_already_billed", hand, {}, lambda: self.book.staff_invoice("OTHER", take=[(5011, "4")]), {}),
            ("receipt_already_billed", hand, {}, self.row(transfered_qty=sql8("1")), {}),
            ("gst_does_not_fit", hand, {"tax_total": "0.05"}, None, {}),  # no GST means none at all, not a rounding
            ("receipt_has_gst", tick, {}, self.row(tax_code="NR"), {}),  # any code at all, also one that charges nothing
            ("receipt_has_gst", tick, {}, self.row(tax_code="-"), {}),
            # an invoice that links to the line, though AutoCount's own counter does not show it
            ("receipt_already_billed", hand, {}, lambda: (self.book.staff_invoice("OTHER", take=[(5011, "4")]), self.row(transfered_qty=sql8("0"))()), {}),
            ("currency_differs", hand, {}, self.receipt(currency_code="EUR"), {}),
            ("currency_rate_invalid", hand, {}, self.receipt(currency_rate=None), {}),
            ("currency_rate_invalid", hand, {}, self.receipt(currency_rate=Decimal("1")), {}),
            ("currency_rate_invalid", hand, {"currency": "SGD"}, self.receipt(currency_code="SGD"), {}),
            # the number, and a bill that looks the same
            ("supplier_invoice_no_used", hand, {}, lambda: self.book.staff_invoice("ex 70001"), {}),
            ("supplier_invoice_no_used_by_cancelled", hand, {}, lambda: self.book.staff_invoice("Ex/70001", cancelled="T"), {}),
            ("looks_like_another_invoice", hand, {}, lambda: self.book.staff_invoice("", total="82.50"), {}),
            ("looks_like_another_invoice", hand, {}, lambda: self.book.staff_invoice("X", total="82.45", doc_date=date(2026, 11, 6)), {}),
            ("looks_like_another_invoice", hand, {}, lambda: self.book.staff_invoice("X", total="82.55", doc_date=date(2027, 3, 6)), {}),
            ("marker_already_used", hand, {}, lambda: self.book.staff_invoice("X") and self.book.pis[101]["head"].update(ref_no2=ap.marker_for(STOCK_ROW)), {}),
            # the supplier and the date
            ("supplier_not_configured", auto, {"supplier": "someone-else"}, None, {}),
            ("creditor_not_the_suppliers", tick, {"creditor_code": "400-S002"}, None, {}),
            ("stock_supplier_off", auto, {}, None, {"mode": "off"}),
            ("creditor_not_found", auto, {}, lambda: self.book.creditors.clear(), {}),
            ("creditor_inactive", auto, {}, lambda: self.book.creditors.update({STOCK_CREDITOR: False}), {}),
            ("before_from_date", auto, {"invoice_date": "2026-12-31"}, None, {}),
            ("invoice_date_in_future", auto, {"invoice_date": "2027-01-11"}, None, {}),
            # the approval
            ("approval_withdrawn", tick, {"withdrawn": True}, None, {}),
        ]

    def test_each_hold_names_its_reason_and_its_retry_and_never_reaches_the_bridge(self):
        seen = set()
        for number in range(len(self.cases())):
            self.setUp()
            reason, retry, body, book, supplier = self.cases()[number]
            with self.subTest(case=number, reason=reason):
                if book:
                    book()
                pis = len(self.book.pis)
                self.put(stock_approved(**body))
                code, _ = self.run_poster(self.stock(supplier=supplier))
                self.assertEqual((code, self.answer()), (ap.EXIT_OK, ("HELD", reason, retry)))
                self.assertEqual((self.bridge_made, len(self.book.pis)), (0, pis))
                seen.add(reason)
        self.assertEqual(seen | {"currency_rates_differ", ap.NOT_JUDGED}, set(ap.STOCK_RETRY), "every reason has a case, and only these reasons exist")

    def test_a_bill_that_cannot_be_judged_is_held_and_every_other_row_gets_its_answer(self):
        def text_line():
            row = self.book.receipt_row(501, 5013, "", "0", "0")
            row.update(qty=None, unit_price=None, item_code=None, uom=None)
            self.book.receipt_rows.append(row)

        for name, spoil, body in (("a text line on the receipt", text_line, {"item_match": "style"}),
                                  ("a billed line without a price", self.row(unit_price=None), {}), ("without a quantity", self.row(qty=None), {})):
            for settings, want in ((self.stock, ("HELD", "bill_cannot_be_judged", "new_tick")),
                                   (lambda: self.stock("dry_run"), ("DRY_RUN", "bill_cannot_be_judged", None))):
                with self.subTest(name=name, want=want[0]):
                    self.setUp()
                    spoil()
                    self.put(stock_approved(**body))
                    self.put(approved())
                    code, poster = self.run_poster(settings())
                    self.assertEqual((code, poster.summary.attention, self.answer()), (ap.EXIT_ATTENTION, ["bill_cannot_be_judged"], want))
                    self.assertEqual((self.result("consign-ex000001")["status"], self.bridge.posts), ("DRY_RUN", []))

    def test_a_consignment_invoice_that_cannot_be_judged_is_held_too(self):
        self.book.pc[0]["qty"] = None
        self.put(approved())
        self.put(stock_approved())
        code, _ = self.run_poster(self.posting())
        result = self.result("consign-ex000001")
        self.assertEqual((code, result["status"], result["reason"], result["retry"]), (ap.EXIT_ATTENTION, "HELD", "bill_cannot_be_judged", "new_tick"))
        self.assertEqual(self.answer(), ("HELD", "stock_supplier_off", "auto"))

    def test_a_date_at_either_end_of_the_calendar_is_held(self):
        for day, reason in (("9999-12-31", "invoice_date_in_future"), ("0001-01-01", "before_from_date")):
            with self.subTest(day=day):
                self.setUp()
                self.put(stock_approved(invoice_date=day))
                code, _ = self.run_poster(self.stock())
                self.assertEqual((code, self.answer()), (ap.EXIT_OK, ("HELD", reason, "auto")))

    def test_a_database_error_still_ends_the_run(self):
        self.put(stock_approved())
        self.book.receipt_lines = lambda key: (_ for _ in ()).throw(ap.PosterError("sql_read_failed"))
        code, poster = self.run_poster(self.stock())
        self.assertEqual((code, poster.summary.failed), (ap.EXIT_ATTENTION, "sql_read_failed"))

    def test_the_second_receipts_gst_tick_counts_too(self):
        self.book.gst()
        self.book.receipts[502]["inclusive_tax"] = "T"
        self.put(stock_approved(lines=[stock_line(5011), stock_line(5012), stock_line(5021)], goods_total="107.50", tax_treatment="added", tax_total="9.68", total="117.18"))
        self.run_poster(self.stock(supplier={"tax_treatment": "added"}))
        self.assertEqual(self.answer(), ("HELD", "receipt_inclusive_wrong", "new_tick"))

    def test_receipts_with_different_rates_are_held(self):
        self.book.receipts[502]["currency_rate"] = Decimal("1.36")
        self.put(stock_approved(lines=[stock_line(5011), stock_line(5012), stock_line(5021)], goods_total="107.50", total="107.50"))
        self.run_poster(self.stock())
        self.assertEqual(self.answer(), ("HELD", "currency_rates_differ", "by_hand"))

    def test_several_reasons_are_all_named_and_the_strictest_retry_wins(self):
        self.book.receipts[501]["cancelled"] = "T"
        self.put(stock_approved(invoice_date="2027-01-11"))
        self.run_poster(self.stock())
        self.assertEqual(self.answer(), ("HELD", "invoice_date_in_future,receipt_cancelled", "new_tick"))
        self.setUp()
        self.book.receipts[501]["cancelled"] = "T"
        self.book.staff_invoice("70001 ex")
        self.book.staff_invoice("EX70001")
        self.put(stock_approved())
        self.run_poster(self.stock())
        self.assertEqual(self.answer(), ("HELD", "receipt_cancelled,supplier_invoice_no_used", "by_hand"))

    def test_an_auto_hold_posts_by_itself_and_the_others_wait_for_a_new_tick(self):
        for reason, retry, spoil, repair in (
                ("invoice_date_in_future", "auto", lambda: None, lambda: setattr(self, "now", NOW + timedelta(days=5))),
                ("receipt_cancelled", "new_tick", self.receipt(cancelled="T"), lambda: self.receipt(cancelled="F")()),
                ("receipt_free_quantity", "by_hand", self.row(foc_qty=sql8("1")), lambda: self.row(foc_qty=sql8("0"))())):
            with self.subTest(reason=reason):
                self.setUp()
                spoil()
                body = {"invoice_date": "2027-01-12"} if retry == "auto" else {}
                self.put(stock_approved(**body))
                self.run_poster(self.stock())
                self.assertEqual(self.answer(), ("HELD", reason, retry))
                repair()
                self.run_poster(self.stock())
                self.assertEqual(len(self.bridge.posts), 1 if retry == "auto" else 0)
                if retry != "auto":
                    self.assertEqual(self.answer(), ("HELD", reason, retry))
                    self.put(stock_approved(approved_at="2027-01-10T09:00:00+08:00", **body))
                    self.run_poster(self.stock())
                    self.assertEqual(len(self.bridge.posts), 1)

    def test_a_withdrawn_approval_stays_dead_when_the_mark_goes_away(self):
        self.put(stock_approved(invoice_date="2027-01-12"))
        self.run_poster(self.stock())
        self.put(stock_approved(invoice_date="2027-01-12", withdrawn=True))
        self.run_poster(self.stock())
        self.assertEqual(self.answer(), ("HELD", "approval_withdrawn", "new_tick"))
        self.put(stock_approved(invoice_date="2027-01-12"))
        self.now = NOW + timedelta(days=5)
        self.run_poster(self.stock())
        self.assertEqual((self.bridge.posts, self.answer()), ([], ("HELD", "approval_withdrawn", "new_tick")))

    def test_a_number_typed_another_way_is_the_same_number(self):
        spellings = json.loads((ROOT / "tests" / "fixtures" / "stock_bill_number_spellings.fake.fixture").read_text(encoding="utf-8"))["spellings"]
        for typed, key in spellings:
            with self.subTest(typed=typed):
                self.assertEqual(ap.number_key(typed), key)
        self.assertGreater(len(spellings), 10)
        # an invoice without a number is never "the same number" as another without one
        self.book.staff_invoice("--")
        self.put(stock_approved(invoice_no="#"))
        self.run_poster(self.stock())
        self.assertEqual(self.answer(), ("HELD", "invoice_no_unusable", "by_hand"))

    def test_yen_has_a_limit_of_5_and_other_currencies_of_5_cents(self):
        for currency, off, held in (("USD", "82.55", False), ("USD", "82.56", True), ("JPY", "87.50", False), ("JPY", "88.00", True)):
            with self.subTest(currency=currency, off=off):
                self.setUp()
                self.book.receipts[501]["currency_code"] = currency
                self.put(stock_approved(currency=currency, goods_total=off, total=off))
                self.run_poster(self.stock("dry_run"))
                self.assertEqual(self.result()["reason"], "bill_differs_from_receipt" if held else None)

    def test_a_file_that_is_not_exactly_a_v3_file_is_held_with_one_code(self):
        def with_line(**over):
            return stock_approved(lines=[stock_line(5011, **over), stock_line(5012)])

        def without(key):
            body = stock_payload()
            del body[key]
            return {**stock_approved(), "payload": body, "payload_sha256": ap.sha256_hex(ap.canonical_bytes(body))}

        for code, record in (
                ("approval_shape_invalid", {**stock_approved(), "kind": "expense"}),
                ("approval_shape_invalid", {**stock_approved(), "extra": 1}),
                ("approval_shape_invalid", {**stock_approved(), "schema": "xb.ap_posting.approved.v2"}),
                ("approval_row_id_mismatch", {**stock_approved(), "row_id": "sb-ex0000000002"}),
                ("approval_check_id_invalid", stock_approved(check_id="0123")),
                ("approval_payload_sha256_mismatch", {**stock_approved(), "payload_sha256": "0" * 64}),
                ("approval_payload_keys_invalid", without("item_match")),
                ("approval_payload_keys_invalid", stock_approved(note="x")),
                ("approval_supplier_invalid", stock_approved(supplier="Example Supplier")),
                ("approval_creditor_code_invalid", stock_approved(creditor_code="")),
                ("approval_invoice_no_invalid", stock_approved(invoice_no=" x")),
                ("approval_invoice_date_invalid", stock_approved(invoice_date="05/01/2027")),
                ("approval_currency_invalid", stock_approved(currency="usd")),
                ("approval_tax_treatment_invalid", stock_approved(tax_treatment="TX")),
                ("approval_item_match_invalid", stock_approved(item_match="maybe")),
                ("approval_lines_invalid", stock_approved(lines=[])),
                ("approval_line_invalid", with_line(description="x")),
                ("approval_line_invalid", with_line(receipt_key="501")),
                ("approval_line_invalid", with_line(receipt_key=None)),
                ("approval_line_twice", stock_approved(lines=[stock_line(5011), stock_line(5011)])),
                ("approval_line_item_code_invalid", with_line(item_code="")),
                ("approval_line_qty_invalid", with_line(qty="0")),
                ("approval_line_qty_invalid", with_line(qty=4)),
                ("approval_line_unit_price_invalid", with_line(unit_price="-1")),
                ("approval_charges_invalid", stock_approved(charges=[{"kind": "tip", "amount": "1.00"}])),
                ("approval_amounts_invalid", stock_approved(total="82.505")),
                ("approval_withdrawn_invalid", stock_approved(withdrawn="yes"))):
            with self.subTest(code=code):
                self.setUp()
                (self.tmp / "queue" / "approved" / f"{STOCK_ROW}.json").write_text(json.dumps(record), encoding="utf-8")
                for _ in range(2):  # a file that names no tick of its own is held from the second run on
                    self.run_poster(self.stock())
                self.assertEqual((self.answer(), self.bridge_made), (("HELD", code, "auto"), 0))


class StockSettingsTests(StockCase):
    def test_stock_suppliers_are_read_default_deny(self):
        self.assertEqual(self.stock().stock_suppliers["example-supplier"].mode, "post")
        self.assertEqual(self.settings(stock_suppliers={"a": {"creditor_code": "400-S001", "from_date": "2027-01-01", "tax_treatment": "none"}})
                         .stock_suppliers["a"].mode, "off")
        for code, over in (("settings_stock_supplier_invalid", {"typo": 1}), ("settings_stock_supplier_mode_invalid", {"mode": "on"}),
                           ("settings_stock_supplier_creditor_code_invalid", {"creditor_code": None}),
                           ("settings_stock_supplier_from_date_invalid", {"from_date": None}),
                           ("settings_stock_supplier_tax_treatment_invalid", {"tax_treatment": "TX"}),
                           ("settings_stock_supplier_charge_item_invalid", {"freight_item": " "}),
                           ("settings_stock_supplier_charge_item_invalid", {"other_charge_item": 5})):
            with self.subTest(code=code), self.assertRaises(ap.PosterError) as caught:
                self.stock(supplier=over)
            self.assertEqual(str(caught.exception), code)
        one = {"creditor_code": "400-S001", "from_date": "2027-01-01", "tax_treatment": "none"}
        with self.assertRaises(ap.PosterError) as caught:
            self.settings(stock_suppliers={"a": one, "b": one})
        self.assertEqual(str(caught.exception), "settings_stock_supplier_creditor_code_duplicate")

    def test_a_stock_supplier_on_post_needs_the_assembly_pins(self):
        value = base_settings(self.tmp, dry_run=False, stock_suppliers={"a": {"mode": "post", "creditor_code": "400-S001", "from_date": "2027-01-01",
                                                                              "tax_treatment": "none"}})
        value["ac2"]["assembly_pins"] = {}
        with self.assertRaises(ap.PosterError) as caught:
            ap.parse_settings(value)
        self.assertEqual(str(caught.exception), "settings_ac2_assembly_pins_required")

    def test_one_bill_per_run_unless_the_settings_say_more(self):
        for over, want in (({}, 1), ({"max_stock_posts_per_run": 2}, 2)):
            with self.subTest(want=want):
                self.setUp()
                self.put(stock_approved())
                self.put(stock_approved(row_id="sb-ex0000000002", invoice_no="EX-70002", lines=[stock_line(5021)], goods_total="25.00", total="25.00"))
                self.run_poster(self.stock(**over))
                self.assertEqual(len(self.bridge.posts), want)


class StockPostTests(StockCase):
    def test_a_bill_is_sent_with_its_receipt_lines_and_figures_and_read_back_clean(self):
        self.put(stock_approved())
        code, poster = self.run_poster(self.stock())
        self.assertEqual((code, poster.summary.attention, self.answer()), (ap.EXIT_OK, [], ("POSTED", None, None)))
        self.assertEqual(self.bridge.posts, [{
            "book": "AED_TESTINGAPI", "creditor_code": STOCK_CREDITOR, "doc_date": "2027-01-05", "supplier_invoice_no": "EX-70001",
            "ref_no2": ap.marker_for(STOCK_ROW), "description": "Supplier invoice (auto)", "from_doc_type": "GR",
            "lines": [{"pc_doc_key": 501, "pc_doc_no": "GR-EX01", "pc_dtl_key": 5011, "item_code": "ITEMS01", "uom": "UNIT", "qty": "4", "unit_price": "12.5"},
                      {"pc_doc_key": 501, "pc_doc_no": "GR-EX01", "pc_dtl_key": 5012, "item_code": "ITEMS02", "uom": "UNIT", "qty": "10", "unit_price": "3.25"}],
            "figures": {"currency": "USD", "rate": "1.35", "inclusive": False, "tax_code": "", "tax_total": "0", "total": "82.5", "limit": "0.05", "charges": []}}])
        self.run_poster(self.stock())
        self.assertEqual((len(self.bridge.posts), len(self.book.pis)), (1, 1))

    def test_each_tax_treatment_and_freight_reach_the_invoice(self):
        freight = {"charges": [{"kind": "freight", "amount": "8.00"}, {"kind": "other", "amount": "0"}], "charges_total": "8.00"}
        items = {"freight_item": "X-FREIGHT"}
        for treatment, inclusive, body, want in (
                ("none", "F", {**freight, "total": "90.50"}, ("90.50", "0", False, "")),
                ("added", "F", {**freight, "tax_total": "8.15", "total": "98.65"}, ("98.65", "8.15", False, "TX")),
                ("included", "T", {**freight, "tax_total": "7.47", "total": "90.50"}, ("90.50", "7.47", True, "TX"))):
            with self.subTest(treatment=treatment):
                self.setUp()
                if treatment != "none":
                    self.book.gst(inclusive=inclusive)
                self.put(stock_approved(tax_treatment=treatment, **body))
                code, _ = self.run_poster(self.stock(supplier={"tax_treatment": treatment, **items}))
                self.assertEqual((code, self.answer()), (ap.EXIT_OK, ("POSTED", None, None)))
                figures = self.bridge.posts[0]["figures"]
                self.assertEqual((Decimal(figures["total"]), Decimal(figures["tax_total"]), figures["inclusive"], figures["tax_code"]),
                                 (Decimal(want[0]), Decimal(want[1]), *want[2:]))
                self.assertEqual(figures["charges"], [{"item_code": "X-FREIGHT", "uom": "UNIT", "amount": "8"}])

    def test_every_charge_of_a_bill_gets_its_own_line(self):
        self.book.items["X-OTHER"] = {"active": "T", "stock_control": "F", "uom": "UNIT"}
        self.put(stock_approved(charges=[{"kind": "freight", "amount": "8.00"}, {"kind": "other", "amount": "2.00"}], charges_total="10.00", total="92.50"))
        code, _ = self.run_poster(self.stock(supplier={"freight_item": "X-FREIGHT", "other_charge_item": "X-OTHER"}))
        self.assertEqual((code, self.answer()), (ap.EXIT_OK, ("POSTED", None, None)))
        self.assertEqual([(line["item_code"], line["unit_price"]) for line in self.book.pis[101]["lines"][2:]], [("X-FREIGHT", Decimal("8")), ("X-OTHER", Decimal("2"))])

    def test_an_invoice_that_cannot_be_read_back_is_said_so_and_stops_no_other_row(self):
        self.bridge.tamper = lambda head, lines, links: lines[0].update(qty=None)
        self.put(stock_approved())
        self.put(approved())
        code, poster = self.run_poster(self.stock())
        self.assertEqual((code, poster.summary.attention, self.answer()), (ap.EXIT_ATTENTION, ["readback_mismatch"], ("POSTED", "readback_mismatch_unreadable", None)))
        self.assertEqual(self.result("consign-ex000001")["status"], "DRY_RUN")

    def test_a_rounding_is_posted_as_the_receipt_has_it_and_said_in_the_row(self):
        self.put(stock_approved(goods_total="82.53", total="82.53"))
        code, poster = self.run_poster(self.stock())
        self.assertEqual((code, poster.summary.attention, self.answer()), (ap.EXIT_OK, [], ("POSTED", "rounding_difference", None)))

    def test_a_receipt_line_without_a_tax_code_may_hold_nothing_or_an_empty_text(self):
        # no such line exists in AutoCount yet (step L0), so both are taken, and nothing else is
        for empty in (None, "", " "):
            with self.subTest(empty=empty):
                self.setUp()
                for row in self.book.receipt_rows:
                    row["tax_code"] = empty
                self.put(stock_approved())
                self.run_poster(self.stock())
                self.assertEqual(self.answer(), ("POSTED", None, None))

    def test_a_receipt_billed_in_parts_is_billed_once(self):
        def part(row, number, qty, total):
            return stock_approved(row_id=row, invoice_no=number, lines=[stock_line(5012, qty=qty)], goods_total=total, total=total)

        for row, record in (("sb-ex0000000001", part("sb-ex0000000001", "EX-1", "4", "13.00")), ("sb-ex0000000002", part("sb-ex0000000002", "EX-2", "6", "19.50"))):
            self.put(record)
            self.run_poster(self.stock())
            self.assertEqual((self.result(row)["status"], self.result(row)["reason"]), ("POSTED", None))
        self.put(part("sb-ex0000000003", "EX-3", "1", "3.25"))
        self.run_poster(self.stock())
        self.assertEqual((self.result("sb-ex0000000003")["reason"], self.result("sb-ex0000000003")["retry"], len(self.bridge.posts)),
                         ("receipt_already_billed", "by_hand", 2))

    def test_each_wrong_value_in_autocount_has_its_own_alert(self):
        head = lambda **over: lambda h, lines, links: h.update(over)  # noqa: E731
        line = lambda **over: lambda h, lines, links: lines[0].update(over)  # noqa: E731
        book = lambda act: lambda h, lines, links: act(h)  # noqa: E731
        charged = {"charges": [{"kind": "freight", "amount": "8.00"}], "charges_total": "8.00", "total": "90.50"}
        cases = [
            ("creditor", head(creditor_code="400-S002"), {}), ("supplier_invoice_no", head(supplier_invoice_no="EX-70002"), {}),
            ("doc_date", head(doc_date=date(2027, 1, 6)), {}), ("currency", head(currency_code="EUR"), {}), ("currency_rate", head(currency_rate=Decimal("1.36")), {}),
            ("inclusive", head(inclusive_tax="T"), {}), ("tax", head(tax=Decimal("0.01")), {}), ("total", head(total=Decimal("82.56")), {}),
            ("tax_code", line(tax_code="TX"), {}), ("unit_price", line(unit_price=Decimal("12.52")), {}), ("line_not_from_receipt", line(from_doc_type="PO"), {}),
            ("charges", lambda h, lines, links: lines[-1].update(unit_price=Decimal("9")), charged), ("charges", lambda h, lines, links: lines.pop(), charged),
            ("charges", lambda h, lines, links: lines.append({**lines[-1], "dtl_key": 1}), charged),
            ("receipt_transfered_qty", lambda h, lines, links: self.book.move_transfered(links[:1], +1), {}),
            ("stock_movement", book(lambda h: self.book.stock_rows.update({h["doc_key"]: 1})), {}),
            ("ap_invoice", book(lambda h: self.book.ap_of_pi.clear()), {}), ("ap_invoice", book(lambda h: self.book.ap_of_pi.append({})), {}),
            ("ap_invoice", book(lambda h: self.book.ap_of_pi[0].update(total=Decimal("82.49"))), {}),
            ("ap_invoice", book(lambda h: self.book.ap_of_pi[0].update(currency_rate=Decimal("1"))), {}),
        ]
        for number, (code, tamper, body) in enumerate(cases):
            for recovered in (False, True):  # the same proof when the program died right after Save
                with self.subTest(case=number, code=code, recovered=recovered):
                    self.setUp()
                    self.bridge.tamper = tamper
                    self.put(stock_approved(**body))
                    settings = self.stock(supplier={"freight_item": "X-FREIGHT"})
                    if recovered:
                        self.bridge.mode = "killed_after_save"
                        with self.assertRaises(KeyboardInterrupt):
                            self.run_poster(settings)
                        self.now = NOW + timedelta(minutes=30)
                    _code, poster = self.run_poster(settings)
                    status, reason, _retry = self.answer()
                    first = ["posted_after_bridge_error"] if recovered else []
                    self.assertEqual((status, reason.split(",")), ("POSTED", first + ["readback_mismatch_" + code]))
                    self.assertIn("readback_mismatch", poster.summary.attention)

    def test_undo_cancels_the_invoice_and_proves_counters_and_the_ap_invoice(self):
        for spoil, reason in ((lambda: None, None), (lambda: setattr(self.book, "returns_qty_on_cancel", False), "undo_readback_receipt_transfered_qty"),
                              (lambda: setattr(self.book, "ap_stays_on_cancel", True), "undo_readback_ap_invoice")):
            with self.subTest(reason=reason):
                self.setUp()
                self.put(stock_approved())
                self.run_poster(self.stock())
                spoil()
                self.undo()
                _code, poster = self.run_poster(self.stock())
                self.assertEqual((self.answer()[:2], poster.summary.attention), (("CANCELLED", reason), ["undo_readback_mismatch"] if reason else []))

    def test_a_consignment_invoice_and_a_stock_bill_post_side_by_side(self):
        # one queue, one ledger: the consignment supplier's switch and the stock supplier's mode do not touch each other
        for stock_mode, consignment_on, want in (("post", False, ("POSTED", "DRY_RUN")), ("dry_run", True, ("DRY_RUN", "POSTED")),
                                                 ("post", True, ("POSTED", "POSTED"))):
            with self.subTest(stock=stock_mode, consignment=consignment_on):
                self.setUp()
                self.put(stock_approved())
                self.put(approved())
                stock_suppliers = {"example-supplier": {"mode": stock_mode, "creditor_code": STOCK_CREDITOR, "from_date": "2027-01-01", "tax_treatment": "none"}}
                code, _ = self.run_poster(self.settings(dry_run=False, supplier={"enabled": consignment_on}, stock_suppliers=stock_suppliers))
                self.assertEqual((code, self.result()["status"], self.result("consign-ex000001")["status"]), (ap.EXIT_OK, *want))


class StockClosureMatrixTests(StockCase):
    """Who may do what, in which state (plan #197 row 52, 5.4): every cell once, seen from the poster. What the
    approver, the check and staff do reaches it only as a queue file or as a document in AutoCount; that the Sheet
    and the check then write exactly these files is proven with the hand-over (PR 2)."""

    LATER = "2027-01-10T09:00:00+08:00"

    def new_tick(self):
        self.book.receipts[501]["cancelled"] = "F"
        self.put(stock_approved(approved_at=self.LATER))

    def staff_key_it(self, number="ex 70001", take=((5011, "4"), (5012, "10"))):
        self.book.staff_invoice(number, total="82.50", take=take)

    # the states ---------------------------------------------------------
    def check(self):
        """The bill is on the Sheet only."""

    approved_not_sent = check

    def sent(self):
        self.put(stock_approved())

    def held(self):
        self.book.receipts[501]["cancelled"] = "T"
        self.sent()
        self.go()

    def posting(self):  # the program stopped right before Save; the deadline has not passed
        self.sent()
        self.bridge.mode = "killed_before_save"
        with self.assertRaises(KeyboardInterrupt):
            self.go()
        self.bridge.mode = "ok"

    def posted(self):
        self.sent()
        self.go()

    def cancelled(self):
        self.posted()
        self.undo()
        self.go()

    def in_autocount(self):
        self.staff_key_it()
        self.sent()

    def go(self):
        return self.run_poster(self.stock())

    # what each may do ---------------------------------------------------
    def nothing(self):
        """The Sheet or the check writes nothing."""

    def withdraw(self):
        self.put(stock_approved(withdrawn=True))

    def same_file(self):
        self.put(stock_approved())

    def after_deadline(self):
        self.go()
        self.assertEqual(len(self.bridge.posts), 1, "nothing is tried before the deadline has passed")
        self.now = NOW + timedelta(minutes=30)
        self.go()

    def staff_bill_it_while_we_do(self):
        self.book.save_pi(self.bridge.posts[0])  # our Save did go through
        self.staff_key_it()
        self.now = NOW + timedelta(minutes=30)

    def another_bill_for_the_same_goods(self):
        self.put(stock_approved(row_id="sb-ex0000000002", invoice_no="EX-9", goods_total="82.45", total="82.45"))

    NOT_SENT = (None, None, None)
    WITHDRAWN = ("HELD", "approval_withdrawn", "new_tick")
    STILL_HELD = ("HELD", "receipt_cancelled", "new_tick")
    POSTED = ("POSTED", None, None)
    CANCELLED = ("CANCELLED", None, None)
    NUMBER_USED = ("HELD", "supplier_invoice_no_used_by_cancelled", "by_hand")
    THEIRS = ("HELD", "looks_like_another_invoice,receipt_already_billed,supplier_invoice_no_used", "by_hand")

    # (state, who): what they do, the row's answer after two runs, posts tried, our live invoices
    CELLS = {
        ("check", "tick"): (nothing, NOT_SENT, 0, 0),
        ("check", "hand_over"): (nothing, NOT_SENT, 0, 0),
        ("check", "post"): (nothing, NOT_SENT, 0, 0),
        ("check", "undo"): (StockCase.undo, NOT_SENT, 0, 0),
        ("check", "staff"): (staff_key_it, NOT_SENT, 0, 0),
        ("approved_not_sent", "tick"): (nothing, NOT_SENT, 0, 0),
        ("approved_not_sent", "hand_over"): (sent, POSTED, 1, 1),
        ("approved_not_sent", "post"): (nothing, NOT_SENT, 0, 0),
        ("approved_not_sent", "undo"): (StockCase.undo, NOT_SENT, 0, 0),
        ("approved_not_sent", "staff"): (staff_key_it, NOT_SENT, 0, 0),
        ("sent", "tick"): (withdraw, WITHDRAWN, 0, 0),
        ("sent", "hand_over"): (same_file, POSTED, 1, 1),
        ("sent", "post"): (nothing, POSTED, 1, 1),
        ("sent", "undo"): (StockCase.undo, POSTED, 1, 1),  # an undo from before the post is refused: unticking stops a sent bill
        ("sent", "staff"): (staff_key_it, THEIRS, 0, 0),
        ("held", "tick"): (withdraw, STILL_HELD, 0, 0),
        ("held", "hand_over"): (new_tick, POSTED, 1, 1),
        ("held", "post"): (nothing, STILL_HELD, 0, 0),
        ("held", "undo"): (StockCase.undo, STILL_HELD, 0, 0),
        ("held", "staff"): (staff_key_it, STILL_HELD, 0, 0),
        ("posting", "tick"): (withdraw, NOT_SENT, 1, 0),
        ("posting", "hand_over"): (same_file, NOT_SENT, 1, 0),
        ("posting", "post"): (after_deadline, POSTED, 2, 1),
        ("posting", "undo"): (StockCase.undo, NOT_SENT, 1, 0),
        ("posting", "staff"): (staff_bill_it_while_we_do, ("POSTED", "posted_after_bridge_error,readback_mismatch_receipt_transfered_qty", None), 1, 1),
        ("posted", "tick"): (withdraw, POSTED, 1, 1),
        ("posted", "hand_over"): (same_file, POSTED, 1, 1),
        ("posted", "post"): (nothing, POSTED, 1, 1),
        ("posted", "undo"): (StockCase.undo, CANCELLED, 1, 0),
        ("posted", "staff"): (another_bill_for_the_same_goods, POSTED, 1, 1),
        ("cancelled", "tick"): (new_tick, NUMBER_USED, 1, 0),
        ("cancelled", "hand_over"): (same_file, CANCELLED, 1, 0),
        ("cancelled", "post"): (nothing, CANCELLED, 1, 0),
        ("cancelled", "undo"): (lambda case: case.undo(at="2027-01-10T09:45:00+08:00"), CANCELLED, 1, 0),
        ("cancelled", "staff"): (staff_key_it, CANCELLED, 1, 0),
        ("in_autocount", "tick"): (new_tick, THEIRS, 0, 0),
        ("in_autocount", "hand_over"): (withdraw, WITHDRAWN, 0, 0),
        ("in_autocount", "post"): (nothing, THEIRS, 0, 0),
        ("in_autocount", "undo"): (StockCase.undo, THEIRS, 0, 0),
        ("in_autocount", "staff"): (nothing, THEIRS, 0, 0),
    }

    def test_every_cell(self):
        states = ("check", "approved_not_sent", "sent", "held", "posting", "posted", "cancelled", "in_autocount")
        self.assertEqual(set(self.CELLS), {(state, who) for state in states for who in ("tick", "hand_over", "post", "undo", "staff")})
        for (state, who), (act, answer, posts, live) in self.CELLS.items():
            with self.subTest(state=state, who=who):
                self.setUp()
                getattr(self, state)()
                act(self)
                self.go()
                self.go()
                sent = (self.tmp / "queue" / "results" / f"{STOCK_ROW}.json").exists()
                self.assertEqual(self.answer() if sent else self.NOT_SENT, answer)
                ours = [pi for pi in self.book.pis.values() if pi["head"]["ref_no2"] == ap.marker_for(STOCK_ROW) and pi["head"]["cancelled"] == "F"]
                self.assertEqual((len(self.bridge.posts), len(ours)), (posts, live))
                self.assertEqual(len(self.bridge.cancels), 1 if state == "cancelled" or (state, who) == ("posted", "undo") else 0)

    def test_goods_we_billed_are_never_billed_again_on_another_row(self):
        self.posted()
        self.another_bill_for_the_same_goods()
        self.go()
        self.assertEqual(self.result("sb-ex0000000002")["reason"], "looks_like_another_invoice,receipt_already_billed")

    def test_an_undo_waits_while_the_post_is_open_and_then_cancels(self):
        self.posting()
        self.undo()
        self.go()
        self.assertEqual([e for e in self.audit() if e["event"] == "undo_processed"], [])
        self.book.save_pi(self.bridge.posts[0])
        self.now = NOW + timedelta(minutes=30)
        self.go()
        self.assertEqual((self.result()["status"], len(self.bridge.cancels)), ("CANCELLED", 1))


class UndoTests(PosterCase):
    def posted(self):
        self.put(approved())
        self.run_poster(self.posting())
        self.assertEqual(self.result()["status"], "POSTED")

    def test_undo_cancels_reads_back_and_frees_pc_qty(self):
        self.posted()
        self.undo()
        code, _ = self.run_poster(self.posting())
        self.assertEqual(code, ap.EXIT_OK)
        self.assertEqual(self.bridge.cancels[0]["doc_no"], "PI-EX101")
        self.assertEqual((self.result()["status"], self.result()["ac2_doc_no"]), ("CANCELLED", "PI-EX101"))
        remaining = {r["pc_dtl_key"]: r["qty"] - r["pi_qty"] for r in self.book.pc_lines(CREDITOR)}
        self.assertEqual(remaining[11], Decimal("5"))
        # processed once; the old approval is not posted again
        self.run_poster(self.posting())
        self.assertEqual((len(self.bridge.cancels), len(self.bridge.posts)), (1, 1))

    def test_undo_read_back_proves_the_pc_quantities_came_back_through_docTransfer(self):
        # VM proof r9: after the cancel, the DocTransfer rows stay and AutoCount gives TransferedQty back.
        self.posted()
        self.assertEqual(len(self.book.pi_links(101)), 2)
        self.undo()
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.result()["status"], self.result()["reason"]), (ap.EXIT_OK, "CANCELLED", None))
        self.assertEqual(len(self.book.pi_links(101)), 2)
        self.assertEqual([pc["transfered_qty"] for pc in self.book.pc], [Decimal("0"), Decimal("0"), Decimal("0")])
        self.assertEqual({r["pc_dtl_key"]: r["pi_qty"] for r in self.book.pc_lines(CREDITOR)}, {11: 0, 12: 0, 13: 0})
        # a cancel that leaves the PC quantities taken is still CANCELLED, but named and flagged for a person
        self.setUp()
        self.book.returns_qty_on_cancel = False
        self.posted()
        self.undo()
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.result()["status"], self.result()["reason"]), (ap.EXIT_ATTENTION, "CANCELLED", "undo_readback_pc_transfered_qty"))

    def test_repost_after_cancel_of_the_same_supplier_invoice_no_is_held_before_autocount(self):
        # VM proof r10, C7: with only the cancelled PI and its cancelled AP invoice holding the number, the
        # guard let the repost through and AutoCount refused it at Save (ac2_refused_other).
        self.posted()
        self.undo()
        self.run_poster(self.posting())
        self.put(approved(approved_at="2027-01-10T11:00:00+08:00"))
        code, _ = self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.posts), 1)
        result = self.result()
        self.assertEqual((code, result["status"], result["reason"], result["approved_at"]),
                         (ap.EXIT_OK, "HELD", "supplier_invoice_no_used_by_cancelled", "2027-01-10T11:00:00+08:00"))
        self.assertNotIn("requested_at", result)
        # the same invoice re-keyed with a new supplier invoice number posts
        self.put(approved(approved_at="2027-01-10T12:00:00+08:00", body=payload(invoice_no="INV-EX-0001-R1")))
        self.run_poster(self.posting())
        self.assertEqual((len(self.bridge.posts), self.result()["status"]), (2, "POSTED"))

    def test_supplier_invoice_no_holders_live_first_then_cancelled(self):
        # only a cancelled AP invoice holds it
        self.book.ap_invoices.append({"creditor_code": CREDITOR, "supplier_invoice_no": "inv-ex-0001", "cancelled": "T"})
        self.put(approved())
        self.run_poster(self.posting())
        self.assertEqual((self.bridge.posts, self.result()["reason"]), ([], "supplier_invoice_no_used_by_cancelled"))
        # a live holder as well: the live reason alone
        self.setUp()
        self.book.ap_invoices += [{"creditor_code": CREDITOR, "supplier_invoice_no": "inv-ex-0001", "cancelled": "T"},
                                  {"creditor_code": CREDITOR, "supplier_invoice_no": "INV-EX-0001", "cancelled": "F"}]
        self.put(approved())
        self.run_poster(self.posting())
        self.assertEqual((self.bridge.posts, self.result()["reason"]), ([], "supplier_invoice_no_used"))
        # another creditor's cancelled document does not count
        self.setUp()
        self.book.ap_invoices.append({"creditor_code": "OTHER-EX", "supplier_invoice_no": "INV-EX-0001", "cancelled": "T"})
        self.put(approved())
        self.run_poster(self.posting())
        self.assertEqual(self.result()["status"], "POSTED")
        sql = ap.SQL["duplicates"]
        self.assertNotIn("Cancelled = 'F')", sql)  # the counts are no longer live only
        self.assertEqual(sql.count("?"), 4)

    def test_cancel_refused_stays_posted_with_reason(self):
        self.posted()
        self.bridge.cancel_mode = "refused"
        self.undo()
        code, _ = self.run_poster(self.posting())
        self.assertEqual(code, ap.EXIT_ATTENTION)
        self.assertEqual((self.result()["status"], self.result()["reason"]), ("POSTED", "undo_ac2_refused_cancel"))
        # the same undo file is not retried; a new tick is
        self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.cancels), 1)
        self.bridge.cancel_mode = "ok"
        self.undo(at="2027-01-10T12:00:00+08:00")
        self.run_poster(self.posting())
        self.assertEqual(self.result()["status"], "CANCELLED")

    def results_written(self) -> int:
        return [e["event"] for e in self.audit()].count("result_written")

    def test_trace_a_a_new_tick_held_again_for_the_same_reason_gets_a_fresh_answer(self):
        # G2 of the approval workflow, trace A: the second tick left the result as it
        # was, so the Sheet could not tell it had been answered and the row stayed APPROVED.
        self.put(approved(body=payload(invoice_date="2026-12-31")))
        self.run_poster(self.posting())
        self.assertEqual((self.result()["status"], self.result()["reason"]), ("HELD", "before_from_date"))
        first_answer = self.result()
        written = self.results_written()
        self.put(approved(approved_at="2027-01-10T10:00:00+08:00", body=payload(invoice_date="2026-12-31")))
        self.run_poster(self.posting())
        self.assertEqual(self.results_written(), written + 1)
        result = self.result()
        self.assertEqual((result["status"], result["reason"], result["approved_at"]), ("HELD", "before_from_date", "2027-01-10T10:00:00+08:00"))
        self.assertNotIn("requested_at", result)
        self.assertEqual(first_answer["approved_at"], "2027-01-09T09:00:00+08:00")

    def test_trace_c_a_tick_seen_while_posted_never_posts_after_the_undo(self):
        # Trace C: K2 written while the poster had the row POSTED was ignored but not
        # used up; after the Undo cancelled the PI, the next run posted K2 as a second PI.
        self.posted()
        self.put(approved(approved_at="2027-01-10T08:00:00+08:00"))
        self.run_poster(self.posting())
        posted_answer = self.result()
        self.undo()
        self.run_poster(self.posting())
        self.run_poster(self.posting())
        self.run_poster(self.posting())
        self.assertEqual((len(self.bridge.posts), self.result()["status"]), (1, "CANCELLED"))
        self.assertEqual([pi["head"]["cancelled"] for pi in self.book.pis.values()], ["T"])
        # K2 was answered (POSTED) while the PI stood; the Undo was answered too
        self.assertEqual((posted_answer["status"], posted_answer["approved_at"]), ("POSTED", "2027-01-10T08:00:00+08:00"))
        self.assertEqual(self.result()["requested_at"], "2027-01-10T09:30:00+08:00")
        # a tick made after the Undo is answered as a new tick (the same supplier invoice number is then held, VM proof r10)
        self.put(approved(approved_at="2027-01-10T11:00:00+08:00"))
        self.run_poster(self.posting())
        self.assertEqual((len(self.bridge.posts), self.result()["status"], self.result()["reason"]), (1, "HELD", "supplier_invoice_no_used_by_cancelled"))
        self.assertNotIn("requested_at", self.result())

    def test_trace_d_a_retried_undo_refused_again_gets_a_fresh_answer(self):
        # Trace D: the second Undo was tried and refused for the same reason, and the
        # result was not rewritten, so the row stayed UNDO_REQUESTED with no alert.
        self.posted()
        self.bridge.cancel_mode = "refused"
        self.undo()
        self.run_poster(self.posting())
        first_answer = self.result()
        written = self.results_written()
        self.undo(at="2027-01-10T12:00:00+08:00")
        self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.cancels), 2)
        self.assertEqual(self.results_written(), written + 1)
        result = self.result()
        self.assertEqual((result["status"], result["reason"], result["requested_at"], result["approved_at"]),
                         ("POSTED", "undo_ac2_refused_cancel", "2027-01-10T12:00:00+08:00", "2027-01-09T09:00:00+08:00"))
        self.assertEqual(first_answer["requested_at"], "2027-01-10T09:30:00+08:00")

    def test_undo_for_a_row_not_posted_is_ignored(self):
        self.undo()
        self.run_poster(self.posting())
        self.assertEqual(self.bridge.cancels, [])
        self.assertIn("ignored_row_not_posted", [e.get("outcome") for e in self.audit()])

    def test_undo_waits_in_dry_run(self):
        self.posted()
        self.undo()
        code, _ = self.run_poster(self.settings(supplier={"enabled": True}))
        self.assertEqual((code, self.bridge.cancels), (ap.EXIT_ATTENTION, []))

    def test_undo_refuses_a_pi_that_lost_its_marker(self):
        self.posted()
        self.book.pis[101]["head"]["ref_no2"] = "CHANGED"
        self.undo()
        code, _ = self.run_poster(self.posting())
        self.assertEqual((code, self.bridge.cancels, self.result()["reason"]), (ap.EXIT_ATTENTION, [], "undo_pi_not_ours"))


class RecoveredCancelReadBackTests(StockCase):
    """A program that dies during a cancel: the next run proves that the source lines' counters came back, from the
    counters noted before the cancel, as a cancel that got its answer is proven (#197 row 158)."""

    RECOVERED = "cancel_recovered_after_crash"

    def kinds(self):
        """(row, approved file, settings, the name of the source's counter)"""
        return (("consign-ex000001", approved(), self.posting(), "pc_transfered_qty"), (STOCK_ROW, stock_approved(), self.stock(), "receipt_transfered_qty"))

    def die(self, row, record, settings, mode="killed_after_cancel"):
        self.put(record)
        self.run_poster(settings)
        self.assertEqual(self.result(row)["status"], "POSTED")
        self.undo(row)
        self.bridge.cancel_mode = mode
        with self.assertRaises(KeyboardInterrupt):
            self.run_poster(settings)
        self.bridge.cancel_mode = "ok"
        self.now = NOW + timedelta(minutes=30)

    def each(self):
        for kind in range(2):
            self.setUp()
            row, record, settings, counter = self.kinds()[kind]
            yield row, record, settings, counter

    def test_counters_that_came_back_raise_no_read_back_alert(self):
        for row, record, settings, _counter in self.each():
            self.die(row, record, settings)
            _code, poster = self.run_poster(settings)
            self.assertEqual((self.result(row)["status"], self.result(row)["reason"], poster.summary.attention), ("CANCELLED", None, [self.RECOVERED]))
            self.run_poster(settings)
            self.assertEqual((self.result(row)["status"], len(self.bridge.cancels)), ("CANCELLED", 1))

    def test_counters_that_did_not_come_back_are_named_and_raise_the_alert(self):
        for row, record, settings, counter in self.each():
            self.book.returns_qty_on_cancel = False
            self.die(row, record, settings)
            code, poster = self.run_poster(settings)
            self.assertEqual((code, self.result(row)["status"], self.result(row)["reason"]), (ap.EXIT_ATTENTION, "CANCELLED", "undo_readback_" + counter))
            self.assertEqual(sorted(poster.summary.attention), [self.RECOVERED, "undo_readback_mismatch"])

    def test_counters_that_cannot_be_compared_raise_the_alert_and_stop_no_run(self):
        # an audit line from before the counters were noted, a damaged one, and a quantity that cannot be read
        for spoil in ("missing", "damaged", "quantity"):
            for row, record, settings, _counter in self.each():
                with self.subTest(spoil=spoil):
                    self.die(row, record, settings)
                    if spoil == "quantity":
                        self.book.transfers[0]["qty"] = None
                    else:
                        audit = self.tmp / "state" / "audit.jsonl"
                        lines = self.audit()
                        (intent,) = [e for e in lines if e["event"] == "cancel_intent"]
                        intent["transfered_before"] = {"11": "x"}
                        if spoil == "missing":
                            del intent["transfered_before"]
                        audit.write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
                    _code, poster = self.run_poster(settings)
                    self.assertEqual((self.result(row)["status"], self.result(row)["reason"]), ("CANCELLED", "undo_readback_unreadable"))
                    self.assertEqual(sorted(poster.summary.attention), [self.RECOVERED, "undo_readback_mismatch"])

    def test_only_the_lines_the_invoice_took_are_noted(self):
        for row, record, settings, counter in self.each():
            self.die(row, record, settings)
            (intent,) = [e for e in self.audit() if e["event"] == "cancel_intent"]
            self.assertEqual(intent["transfered_before"], {"11": "2", "12": "5"} if counter.startswith("pc") else {"5011": "4", "5012": "10"})

    def test_a_cancel_that_never_happened_is_tried_again(self):
        for row, record, settings, _counter in self.each():
            self.die(row, record, settings, "killed_before_cancel")
            self.run_poster(settings)
            self.assertEqual((self.result(row)["status"], self.result(row)["reason"], len(self.bridge.cancels)), ("CANCELLED", None, 2))


class UnreadableApprovedFileTests(StockCase):
    """An approved file that cannot be read for a run, for example while Drive writes it: what is on record for its tick
    stays (#197 row 161)."""

    TICK = "2027-01-09T09:00:00+08:00"
    LATER = "2027-01-10T09:00:00+08:00"

    def kinds(self):
        """(row, approved file, the same tick with other content, settings), each for a final hold once spoiled."""
        return (("consign-ex000001", approved, approved(body=payload(invoice_no="INV-EX-0002")), self.posting()),
                (STOCK_ROW, stock_approved, stock_approved(invoice_no="EX-70002"), self.stock()))

    def each(self):
        for kind in range(2):
            self.setUp()
            row, make, changed, settings = self.kinds()[kind]
            yield row, make, changed, settings

    def cut(self, row, record):
        """The file as it is halfway through a write."""
        text = json.dumps(record)
        (self.tmp / "queue" / "approved" / f"{row}.json").write_text(text[:len(text) // 2], encoding="utf-8")

    def refuse(self, row, record, settings):
        self.bridge.mode = "refused"
        self.put(record)
        self.run_poster(settings)
        first = self.result(row)
        self.assertEqual((first["status"], first["reason"], first["retry"], first["approved_at"]), ("HELD", "ac2_refused_duplicate", "new_tick", self.TICK))
        self.bridge.mode = "ok"
        return first

    def test_a_final_hold_keeps_its_answer_and_its_tick_stays_used_up(self):
        for row, make, changed, settings in self.each():
            first = self.refuse(row, make(), settings)
            for record in (None, make(), changed):  # cut short for one run, then whole again, then other content under the same tick
                self.cut(row, make()) if record is None else self.put(record)
                code, poster = self.run_poster(settings)
                self.assertEqual((code, poster.summary.attention, self.result(row), len(self.bridge.posts)), (ap.EXIT_OK, [], first, 1))
            self.put(make(approved_at=self.LATER))  # a new tick posts it
            self.run_poster(settings)
            self.assertEqual((self.result(row)["status"], len(self.bridge.posts)), ("POSTED", 2))

    def test_a_final_hold_keeps_its_answer_when_its_file_is_refused_under_the_same_tick(self):
        for row, make, _changed, settings in self.each():
            first = self.refuse(row, make(), settings)
            for record in (dict(make(), more=1), dict(make(), payload_sha256="0" * 64)):
                self.put(record)
                code, _ = self.run_poster(settings)
                self.assertEqual((code, self.result(row)), (ap.EXIT_OK, first))

    def test_a_hold_that_is_tried_again_keeps_its_answer_and_the_content_first_seen(self):
        for row, make, changed, settings in self.each():
            good = dict(self.book.creditors)
            self.book.creditors.clear()
            self.put(make())
            self.run_poster(settings)
            first = self.result(row)
            self.assertEqual((first["reason"], first["retry"]), ("creditor_not_found", "auto"))
            self.cut(row, make())
            code, _ = self.run_poster(settings)
            self.assertEqual((code, self.result(row)), (ap.EXIT_OK, first))
            self.book.creditors.update(good)
            # refused under its own tick: that is said, and the first content still counts
            self.put(dict(changed, more=1))
            self.run_poster(settings)
            self.assertEqual((self.result(row)["reason"], self.result(row)["approved_at"]), ("approval_shape_invalid", self.TICK))
            self.put(changed)
            self.run_poster(settings)
            answer = self.result(row)
            self.assertEqual((answer["reason"], answer["retry"], answer["payload_sha256"]), ("approval_changed_after_tick", "new_tick", first["payload_sha256"]))
            self.put(make())  # `new_tick` is final: also the first content waits for a new tick
            self.run_poster(settings)
            self.assertEqual((self.result(row), self.bridge.posts), (answer, []))

    def test_a_hold_that_is_tried_again_posts_once_its_file_reads_again(self):
        for row, make, _changed, settings in self.each():
            self.now = NOW - timedelta(days=6)  # the bill's date is still to come
            self.put(make())
            self.run_poster(settings)
            self.assertEqual(self.result(row)["reason"], "invoice_date_in_future")
            self.now = NOW
            self.cut(row, make())
            self.run_poster(settings)
            self.assertEqual(self.bridge.posts, [])
            self.put(make())
            self.run_poster(settings)
            self.assertEqual((self.result(row)["status"], len(self.bridge.posts)), ("POSTED", 1))

    def test_a_posted_and_a_cancelled_row_keep_their_answer(self):
        for row, make, _changed, settings in self.each():
            self.put(make())
            self.run_poster(settings)
            for status in ("POSTED", "CANCELLED"):
                if status == "CANCELLED":
                    self.put(make())
                    self.undo(row)
                    self.run_poster(settings)
                first = self.result(row)
                self.assertEqual(first["status"], status)
                self.cut(row, make())
                code, poster = self.run_poster(settings)
                self.assertEqual((code, poster.summary.attention, self.result(row)), (ap.EXIT_OK, [], first))
                self.put(make())
                self.assertEqual(self.run_poster(settings)[0], ap.EXIT_OK)
            self.assertEqual((len(self.bridge.posts), len(self.bridge.cancels)), (1, 1))

    def test_a_file_that_stays_unreadable_raises_an_alert_from_the_second_run_until_it_reads_again(self):
        for row, make, _changed, settings in self.each():
            first = self.refuse(row, make(), settings)
            self.cut(row, make())
            seen = [self.run_poster(settings)[1].summary.attention for _ in range(3)]
            self.assertEqual(seen, [[], ["approval_shape_invalid"], ["approval_shape_invalid"]])
            self.assertEqual(self.result(row), {**first, "at": self.now.isoformat(), "approved_file_unreadable": "approval_shape_invalid"})
            self.assertEqual(len([e for e in self.audit() if e["event"] == "approval_unreadable"]), 2)  # one bad moment, then for good
            self.put(make())
            self.assertEqual(self.run_poster(settings)[1].summary.attention, [])
            self.cut(row, make())  # another moment, on another day
            self.assertEqual(self.run_poster(settings)[1].summary.attention, [])

    def test_a_first_file_that_is_never_readable_raises_an_alert_from_the_second_run(self):
        # #197 row 182: a row without any answer yet. A stock bill then said "Approved and sent" for good, with no alert.
        for row, make, _changed, settings in self.each():
            result = self.tmp / "queue" / "results" / f"{row}.json"
            self.cut(row, make())
            code, poster = self.run_poster(settings)
            self.assertEqual((code, poster.summary.attention, poster.summary.counts.get("held", 0), result.exists()), (ap.EXIT_OK, [], 0, False))
            for _ in range(3):
                code, poster = self.run_poster(settings)
                answer = self.result(row)
                self.assertEqual((code, poster.summary.attention, answer["status"], answer["reason"], answer["approved_at"]),
                                 (ap.EXIT_ATTENTION, ["approval_shape_invalid"], "HELD", "approval_shape_invalid", None))
            self.assertEqual([e["event"] for e in self.audit() if e.get("row_id") == row], ["approval_unreadable", "approval_unreadable", "evaluated", "result_written", "result_written", "result_written"])
            self.put(make())  # whole at last: the same tick posts
            code, poster = self.run_poster(settings)
            self.assertEqual((code, poster.summary.attention, self.result(row)["status"], self.result(row)["approved_at"]), (ap.EXIT_OK, [], "POSTED", self.TICK))

    def test_a_first_file_that_is_cut_short_for_one_run_posts_without_an_alert(self):
        for row, make, _changed, settings in self.each():
            self.cut(row, make())
            self.assertEqual(self.run_poster(settings)[0], ap.EXIT_OK)
            self.put(make())
            code, _ = self.run_poster(settings)
            self.assertEqual((code, self.result(row)["status"], len(self.bridge.posts)), (ap.EXIT_OK, "POSTED", 1))

    def status_rows(self, settings) -> dict:
        """What the `status` command says, as a person at the server reads it."""
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(base_settings(self.tmp)), encoding="utf-8")
        said = io.StringIO()
        with redirect_stdout(said):
            code = ap.main(["status", "--settings", str(path)], reader_factory=lambda _s: self.book, clock=lambda: self.now)
        self.assertEqual(code, ap.EXIT_OK)
        return json.loads(said.getvalue())["rows"]

    def test_a_second_tick_whose_file_never_reads_is_named_in_the_answer_and_in_status(self):
        # #197 row 186: the alert came on every run, and nothing said which bill it was about.
        for row, make, _changed, settings in self.each():
            first = self.refuse(row, make(), settings)
            self.cut(row, make(approved_at=self.LATER))
            self.now += timedelta(minutes=15)
            self.assertEqual(self.run_poster(settings)[1].summary.attention, [])
            self.assertEqual((self.result(row), "approved_file_unreadable" in self.status_rows(settings)[row]), (first, False))  # one bad moment
            for _ in range(3):
                self.now += timedelta(minutes=15)
                code, poster = self.run_poster(settings)
                self.assertEqual((code, poster.summary.attention), (ap.EXIT_ATTENTION, ["approval_shape_invalid"]))
                # The earlier answer stays the answer of its own tick; `at` says when the file was last tried.
                self.assertEqual(self.result(row), {**first, "at": self.now.isoformat(), "approved_file_unreadable": "approval_shape_invalid"})
                said = self.status_rows(settings)[row]
                self.assertEqual((said["status"], said["reasons"], said["approved_file_unreadable"]), ("HELD", ["ac2_refused_duplicate"], "approval_shape_invalid"))
            self.assertEqual(len(self.bridge.posts), 1)
            self.put(make(approved_at=self.LATER))  # whole at last: the second tick posts, once
            for _ in range(2):
                self.assertEqual(self.run_poster(settings)[1].summary.attention, [])
            answer = self.result(row)
            self.assertEqual((answer["status"], answer["approved_at"], "approved_file_unreadable" in answer, len(self.bridge.posts)), ("POSTED", self.LATER, False, 2))
            self.assertNotIn("approved_file_unreadable", self.status_rows(settings)[row])

    def test_a_posted_bill_whose_file_is_damaged_later_is_named_in_status_only(self):
        for row, make, _changed, settings in self.each():
            self.put(make())
            self.run_poster(settings)
            first = self.result(row)
            self.cut(row, make())
            for _ in range(3):
                self.now += timedelta(minutes=15)
                self.run_poster(settings)
            self.assertEqual((first["status"], self.result(row)), ("POSTED", first))
            self.assertEqual(self.status_rows(settings)[row]["approved_file_unreadable"], "approval_shape_invalid")

    def gone(self, row):
        """The poster's folder has no approved file, for whatever reason."""
        (self.tmp / "queue" / "approved" / f"{row}.json").unlink()

    def stays_held(self, row, settings, runs=3):
        """The file is gone: every run, each a fresh start of the program, leaves the bill named, without an alert."""
        first = self.result(row)
        for _ in range(runs):
            self.now += timedelta(minutes=15)
            code, poster = self.run_poster(settings)
            self.assertEqual((code, poster.summary.attention, self.result(row)), (ap.EXIT_OK, [], first))
            self.assertEqual(self.status_rows(settings)[row]["approved_file_unreadable"], "approval_shape_invalid")
        self.assertEqual((first["status"], first["approved_file_unreadable"]), ("HELD", "approval_shape_invalid"))

    def posts_once_it_reads(self, row, record, settings, posts):
        self.put(record)
        for _ in range(2):
            self.assertEqual(self.run_poster(settings)[1].summary.attention, [])
        answer = self.result(row)
        self.assertEqual((answer["status"], answer["approved_at"], "approved_file_unreadable" in answer, len(self.bridge.posts)),
                         ("POSTED", record["approved_at"], False, posts))
        self.assertNotIn("approved_file_unreadable", self.status_rows(settings)[row])

    def test_a_file_that_is_gone_after_it_could_not_be_read_stays_named_until_it_reads(self):
        # #197 row 188: the bill went back to "Approved", with no alert, while nothing could be posted.
        for refused_before in (False, True):
            for row, make, _changed, settings in self.each():
                if refused_before:
                    self.refuse(row, make(), settings)
                tick = make(approved_at=self.LATER)
                self.cut(row, tick)
                for _ in range(2):
                    self.run_poster(settings)
                self.gone(row)
                self.stays_held(row, settings)
                self.cut(row, tick)  # back, and still not whole: an alert at once
                self.assertEqual(self.run_poster(settings)[1].summary.attention, ["approval_shape_invalid"])
                self.gone(row)
                self.stays_held(row, settings, runs=1)
                self.posts_once_it_reads(row, tick, settings, posts=1 + refused_before)

    def test_a_stop_before_the_answer_is_written_loses_no_bill_whose_file_is_then_gone(self):
        # The program can stop after any line of the audit and before the answer file: the next start says it all the same.
        appended, written = ap.Ledger.append, ap.QueueFolder.write_result

        def stop_at_the_second_line(ledger, event, **fields):
            appended(ledger, event, **fields)
            if fields.get("again"):
                raise KeyboardInterrupt

        def stop_at_the_answer(queue, row_id, result):
            raise KeyboardInterrupt

        for owner, name, stop in ((ap.Ledger, "append", stop_at_the_second_line), (ap.QueueFolder, "write_result", stop_at_the_answer)):
            for refused_before in (False, True):
                for row, make, _changed, settings in self.each():
                    if refused_before:
                        self.refuse(row, make(), settings)
                    tick = make(approved_at=self.LATER)
                    self.cut(row, tick)
                    self.run_poster(settings)
                    with mock.patch.object(owner, name, stop), self.assertRaises(KeyboardInterrupt):
                        self.run_poster(settings)
                    self.gone(row)
                    self.now += timedelta(minutes=15)
                    self.run_poster(settings)
                    self.stays_held(row, settings)
                    self.posts_once_it_reads(row, tick, settings, posts=1 + refused_before)
        self.assertIs(ap.QueueFolder.write_result, written)

    def test_a_post_that_did_not_happen_is_named_when_its_file_cannot_be_read_after_that(self):
        # The server stopped in the middle of the post: the bill had no answer, so nothing on its row said that it waits.
        for row, make, changed, settings in self.each():
            self.put(make())
            self.bridge.mode = "killed_before_save"
            with self.assertRaises(KeyboardInterrupt):
                self.run_poster(settings)
            self.bridge.mode = "ok"
            self.now += timedelta(minutes=30)  # past the deadline: the post is released
            self.cut(row, make())
            self.run_poster(settings)
            self.assertFalse((self.tmp / "queue" / "results" / f"{row}.json").exists())  # one bad moment
            self.assertEqual(self.run_poster(settings)[1].summary.attention, ["approval_shape_invalid"])
            self.assertEqual((self.result(row)["approved_at"], self.result(row)["retry"]), (self.TICK, "auto"))
            self.gone(row)
            self.stays_held(row, settings)
            self.put(changed)  # the content that was approved still counts
            self.run_poster(settings)
            self.assertEqual((self.result(row)["reason"], len(self.bridge.posts)), ("approval_changed_after_tick", 1))
        for row, make, _changed, settings in self.each():  # and the same content posts, once
            self.put(make())
            self.bridge.mode = "killed_before_save"
            with self.assertRaises(KeyboardInterrupt):
                self.run_poster(settings)
            self.bridge.mode = "ok"
            self.now += timedelta(minutes=30)
            self.cut(row, make())
            for _ in range(2):
                self.run_poster(settings)
            self.posts_once_it_reads(row, make(), settings, posts=2)
            self.assertEqual(len(self.book.pis), 1)

    def test_an_answer_that_only_says_again_that_a_file_cannot_be_read_comes_last(self):
        # It is written on every run, so a Drive that takes no writes must not hold back the answers of the other bills.
        settings = self.posting()
        self.refuse("consign-ex000001", approved(), settings)
        self.cut("consign-ex000001", approved(approved_at=self.LATER))
        for _ in range(2):
            self.run_poster(settings)
        self.put(approved(row_id="consign-ex000002", body=payload(invoice_no="INV-EX-0002")))
        written, real = [], ap.QueueFolder.write_result
        with mock.patch.object(ap.QueueFolder, "write_result", lambda queue, row_id, result: (written.append(row_id), real(queue, row_id, result))[1]):
            self.run_poster(settings)
        self.assertEqual(written, ["consign-ex000002", "consign-ex000001"])

    # The three edges that no test noticed (review g2-197-20: M10a, M11a, M13).
    def test_a_cancelled_row_stays_cancelled_when_its_file_is_refused_under_the_posted_tick(self):
        for row, make, _changed, settings in self.each():
            self.put(make())
            self.run_poster(settings)
            self.undo(row)
            self.run_poster(settings)
            first = self.result(row)
            self.assertEqual(first["status"], "CANCELLED")
            self.put(dict(make(), more=1))
            code, _ = self.run_poster(settings)
            self.assertEqual((code, self.result(row)), (ap.EXIT_OK, first))

    def test_a_new_tick_refused_once_posts_when_its_file_is_put_right(self):
        for row, make, changed, settings in self.each():
            good = dict(self.book.creditors)
            self.book.creditors.clear()
            self.put(make())
            self.run_poster(settings)  # held; its content stays on record for this tick only
            self.assertEqual(self.result(row)["reason"], "creditor_not_found")
            self.book.creditors.update(good)
            again = dict(changed, approved_at=self.LATER)
            self.put(dict(again, more=1))
            self.run_poster(settings)
            self.assertEqual((self.result(row)["reason"], self.result(row)["approved_at"]), ("approval_shape_invalid", self.LATER))
            self.put(again)
            self.run_poster(settings)
            self.assertEqual((self.result(row)["status"], self.result(row)["reason"]), ("POSTED", None))

    def test_a_refused_file_that_names_its_tick_ends_the_unreadable_runs(self):
        for row, make, _changed, settings in self.each():
            self.cut(row, make())
            self.run_poster(settings)
            self.put(dict(make(), more=1))
            self.run_poster(settings)
            self.cut(row, make())  # another moment: the first of its kind again
            self.assertEqual(self.run_poster(settings)[1].summary.attention, [])

    def test_a_refused_new_tick_on_a_posted_row_still_raises_the_alert_at_once(self):
        for row, make, _changed, settings in self.each():
            self.put(make())
            self.run_poster(settings)
            first = self.result(row)
            self.put(dict(make(approved_at=self.LATER), more=1))
            code, poster = self.run_poster(settings)
            self.assertEqual((code, poster.summary.attention, self.result(row)), (ap.EXIT_ATTENTION, ["approval_shape_invalid"], first))


class ProofTests(PosterCase):
    def test_native_duplicate_proof_only_on_the_test_book_and_only_dup_guard(self):
        self.put(approved())
        self.run_poster(self.posting())
        self.bridge.mode = "refused"
        body = payload(lines=[{"item_code": "ITEMC03", "qty": "1", "unit_cost": "7.25"}], subtotal="7.25", total="7.25")
        self.put(approved(row_id="consign-ex000002", body=body))
        settings = self.posting()
        ledger = ap.Ledger(settings.state_root / "audit.jsonl", lambda: self.now)
        poster = ap.Poster(settings, ledger, ap.QueueFolder(settings.queue_root), self.book, self.make_bridge, lambda: self.now)
        out = poster.proof_native_duplicate("consign-ex000002")
        self.assertEqual((out["row_status"], out["reasons"], out["pi_rows_before"], out["pi_rows_after"]), ("HELD", ["ac2_refused_duplicate"], 1, 1))
        with self.assertRaises(ap.PosterError) as caught:
            poster.proof_native_duplicate("consign-ex000001")
        self.assertEqual(caught.exception.code, "proof_row_not_open")

    def test_proof_refuses_other_failing_guards_and_dry_run(self):
        self.put(approved(body=payload(invoice_date="2026-12-01")))
        settings = self.posting()
        poster = ap.Poster(settings, ap.Ledger(settings.state_root / "audit.jsonl", lambda: NOW), ap.QueueFolder(settings.queue_root), self.book,
                           self.make_bridge, lambda: NOW)
        with self.assertRaises(ap.PosterError) as caught:
            poster.proof_native_duplicate("consign-ex000001")
        self.assertEqual(caught.exception.code, "proof_guards_not_only_duplicate")
        dry = self.settings(supplier={"enabled": True})
        poster = ap.Poster(dry, ap.Ledger(dry.state_root / "audit.jsonl", lambda: NOW), ap.QueueFolder(dry.queue_root), self.book, self.make_bridge,
                           lambda: NOW)
        with self.assertRaises(ap.PosterError) as caught:
            poster.proof_native_duplicate("consign-ex000001")
        self.assertEqual(caught.exception.code, "proof_needs_test_book_posting_on")


ROWS = ("consign-ex000001", "consign-ex000002", "consign-ex000003")


def small(n: int) -> dict:
    """A one-line approval body that passes every guard; three of them fit the fake PC lines."""
    return payload(invoice_no=f"INV-EX-010{n}", lines=[{"item_code": "ITEMA01", "description": "Example tent", "qty": "1", "unit_cost": "10.00"}],
                   subtotal="10.00", total="10.00")


class LoginRefusalTests(PosterCase):
    """A refused AutoCount login (no free seat, a wrong password, an inactive user) is the STOP class
    `ac2_login_refused`: the run stops calling AutoCount, every approval and undo is kept, and the poster
    tries again by itself once a night, in its runs that start 00:00-00:59 SGT (G0 plan 15 Dec, 4.1-4.2)."""

    def put_three(self):
        for n, row_id in enumerate(ROWS, 1):
            self.put(approved(row_id=row_id, body=small(n)))

    def run_at(self, when: datetime, settings: ap.Settings | None = None) -> tuple[int, ap.Poster]:
        self.now = when
        return self.run_poster(settings or self.posting())

    def events(self) -> list[str]:
        return [e["event"] for e in self.audit()]

    def last_run(self) -> list[dict]:
        """The audit lines of the latest run."""
        lines = self.audit()
        start = max(i for i, e in enumerate(lines) if e["event"] == "run_start")
        return lines[start:]

    def ledger(self) -> ap.Ledger:
        return ap.Ledger(self.tmp / "state" / "audit.jsonl", lambda: self.now)

    def test_a_refused_login_no_longer_uses_up_the_approval(self):
        # The escaped bug (G0 plan 15 Dec, 2): a refused login was held `new_tick`, so accounts had to clear
        # Approve and tick again, and every later approval in the run logged in again and was used up too.
        self.put_three()
        self.bridge.mode = "login_refused"
        code, poster = self.run_at(at(10, 14, 20))
        self.assertEqual(code, ap.EXIT_ATTENTION)
        self.assertEqual(len(self.bridge.posts), 1, "the run makes no further AutoCount call after a refused login")
        for row_id in ROWS:
            result = self.result(row_id)
            self.assertEqual((result["status"], result["reason"], result["retry"]), ("HELD", "ac2_login_refused", "auto"), row_id)
            self.assertEqual(result["approved_at"], "2027-01-09T09:00:00+08:00")
            self.assertEqual(poster.ledger.row(row_id).refused_keys, set(), row_id)
        first = self.result(ROWS[0])
        self.assertEqual(first["detail"], {"stage": "login", "step": "Bridge.Login", "code": "autocount_session_initialization_failed"})
        self.assertIn("login_refused", self.events())
        self.assertIn("ac2_login_refused", self.audit()[-1]["attention"])
        self.assertEqual(self.audit()[-1]["event"], "run_end")
        # the same approvals, never ticked again, post at the night run
        self.bridge.mode = "ok"
        code, _ = self.run_at(at(11, 0, 5))
        self.assertEqual(code, ap.EXIT_OK)
        self.assertEqual([self.result(r)["status"] for r in ROWS], ["POSTED"] * 3)
        self.assertEqual([self.result(r)["approved_at"] for r in ROWS], ["2027-01-09T09:00:00+08:00"] * 3)
        self.assertEqual(len(self.book.pis), 3)

    def test_sql_still_decides_a_pi_with_the_marker_is_posted(self):
        self.put(approved())
        self.bridge.mode = "login_refused_but_saved"
        self.run_at(at(10, 14, 20))
        self.assertEqual((self.result()["status"], self.result()["reason"]), ("POSTED", "posted_after_bridge_error"))
        self.assertIsNone(self.ledger().login_hold)
        self.assertNotIn("login_refused", self.events())

    def test_other_failures_at_or_after_login_are_unchanged(self):
        answers = {
            "same code at a later step": {"error": "autocount_session_initialization_failed", "stage": "before_save",
                                          "step": "PurchaseInvoice.PartialTransfer"},
            "another code at the login step": {"error": "autocount_password_missing", "stage": "before_save", "step": "Bridge.Login"},
            "the code with no step": {"error": "autocount_session_initialization_failed", "stage": "before_save"},
        }
        for name, answer in answers.items():
            with self.subTest(name=name):
                self.setUp()
                self.put(approved())
                self.bridge.post = lambda fence, deadline, payload, claims, answer=answer: dict(answer)
                self.run_at(at(10, 14, 20))
                self.assertEqual((self.result()["status"], self.result()["retry"]), ("HELD", "new_tick"))
                self.assertIsNone(self.ledger().login_hold)
        with self.subTest(name="no answer, last step the login"):
            self.setUp()
            self.put(approved())

            def no_answer(*args):
                raise ap.BridgeOutcomeUnknown("bridge_timeout", {"stage": "bridge_timeout", "last_step": "Bridge.Login"})

            self.bridge.post = no_answer
            self.run_at(at(10, 14, 20))
            self.assertEqual((self.result()["status"], self.result()["reason"], self.result()["retry"]), ("HELD", "bridge_no_answer", "new_tick"))
            self.assertIsNone(self.ledger().login_hold)

    def test_a_hold_waits_by_day_with_no_login_and_no_new_audit_line_per_row(self):
        self.put_three()
        self.bridge.mode = "login_refused"
        self.run_at(at(10, 14, 20))
        made, results = self.bridge_made, {r: self.result(r) for r in ROWS}
        self.bridge.mode = "ok"  # a seat is free again: still no daytime login (decision D1)
        code, _ = self.run_at(at(10, 14, 35))
        self.assertEqual(code, ap.EXIT_ATTENTION)
        self.assertEqual((len(self.bridge.posts), self.bridge_made), (1, made), "no AutoCount call and no credential read by day")
        self.assertEqual([e["event"] for e in self.last_run()], ["run_start", "run_end"])
        self.assertEqual({r: self.result(r) for r in ROWS}, results)
        # an approval ticked later that day waits for the night too (D1 A)
        self.put(approved(row_id="consign-ex000004", approved_at="2027-01-10T15:00:00+08:00", body=small(4)))
        self.run_at(at(10, 15, 5))
        self.assertEqual(len(self.bridge.posts), 1)
        self.assertEqual((self.result("consign-ex000004")["reason"], self.result("consign-ex000004")["retry"]), ("ac2_login_refused", "auto"))
        self.run_at(at(11, 0, 5))
        self.assertEqual(len(self.book.pis), 4)

    def test_one_try_a_night_and_each_failed_night_is_counted(self):
        self.put_three()
        self.bridge.mode = "login_refused"
        self.run_at(at(10, 14, 20))
        self.assertEqual((self.ledger().login_hold.since, self.ledger().login_hold.night_failures), ("2027-01-10", 0))
        # first night: the 00:05 run tries once and is refused again
        self.run_at(at(11, 0, 5))
        self.assertEqual(len(self.bridge.posts), 2)
        self.assertIn("night_try", [e["event"] for e in self.last_run()])
        for minute in (20, 35, 50):
            code, _ = self.run_at(at(11, 0, minute))
            self.assertEqual(code, ap.EXIT_ATTENTION)
        self.assertEqual(len(self.bridge.posts), 2, "at most one try a night")
        hold = self.ledger().login_hold
        self.assertEqual((hold.since, hold.night_failures, hold.night_try), ("2027-01-10", 1, "2027-01-11"))
        self.run_at(at(11, 1, 5))
        self.run_at(at(11, 23, 50))
        self.assertEqual(len(self.bridge.posts), 2)
        # second night: one more try, refused again
        self.run_at(at(12, 0, 5))
        self.assertEqual((len(self.bridge.posts), self.ledger().login_hold.night_failures), (3, 2))
        # third night: the login works, every row posts and the hold clears
        self.bridge.mode = "ok"
        code, _ = self.run_at(at(13, 0, 5))
        self.assertEqual(code, ap.EXIT_OK)
        self.assertIsNone(self.ledger().login_hold)
        self.assertIn("login_ok", [e["event"] for e in self.last_run()])
        self.assertEqual([self.result(r)["status"] for r in ROWS], ["POSTED"] * 3)

    def posted(self, row_id="consign-ex000001", n=1):
        self.put(approved(row_id=row_id, body=small(n)))
        self.run_at(at(10, 10, 0))
        self.assertEqual(self.result(row_id)["status"], "POSTED")

    def test_an_undo_whose_cancel_login_is_refused_stays_pending_for_the_night(self):
        self.posted()
        posted_answer = self.result()
        self.undo(at="2027-01-10T14:10:00+08:00")
        self.bridge.cancel_mode = "login_refused"
        code, poster = self.run_at(at(10, 14, 20))
        self.assertEqual(code, ap.EXIT_ATTENTION)
        self.assertEqual(len(self.bridge.cancels), 1)
        self.assertNotIn("undo_processed", self.events(), "the undo is not used up")
        self.assertIn("cancel_login_refused", self.events())
        self.assertEqual(poster.ledger.row("consign-ex000001").status, "POSTED")
        # the row's answer is still the post: the Sheet keeps waiting for the undo instead of showing it refused
        self.assertEqual(self.result(), posted_answer)
        self.assertNotIn("requested_at", self.result())
        self.run_at(at(10, 14, 35))
        self.assertEqual(len(self.bridge.cancels), 1)
        self.assertEqual([e["event"] for e in self.last_run()], ["run_start", "run_end"])
        self.bridge.cancel_mode = "ok"
        self.run_at(at(11, 0, 5))
        self.assertEqual((self.result()["status"], self.result()["requested_at"]), ("CANCELLED", "2027-01-10T14:10:00+08:00"))
        self.assertIsNone(self.ledger().login_hold)

    def test_a_retried_undo_refused_at_login_keeps_the_earlier_undo_answer(self):
        # G2 15 Dec F1: the first undo was refused by AutoCount, accounts cleared Undo and ticked it again, and the
        # new cancel's login was refused. The result became POSTED with the old undo reason and no requested_at,
        # which the approval workflow reads as an undo answer with no key (AP_RESULT_KEY_MISMATCH every run).
        self.posted()
        self.bridge.cancel_mode = "refused"
        self.undo(at="2027-01-10T13:50:00+08:00")
        self.run_at(at(10, 14, 0))
        refused_answer = self.result()
        self.assertEqual((refused_answer["status"], refused_answer["reason"], refused_answer["requested_at"]),
                         ("POSTED", "undo_ac2_refused_cancel", "2027-01-10T13:50:00+08:00"))
        self.undo(at="2027-01-10T14:10:00+08:00")
        self.bridge.cancel_mode = "login_refused"
        _, poster = self.run_at(at(10, 14, 20))
        self.assertEqual(len(self.bridge.cancels), 2)
        self.assertEqual(self.result(), refused_answer, "the earlier undo answer stands until the retried undo is answered")
        self.assertNotIn("result_written", [e["event"] for e in self.last_run()])
        replay = self.ledger()
        self.assertEqual(replay.rows, poster.ledger.rows)
        self.bridge.cancel_mode = "ok"
        self.run_at(at(11, 0, 5))
        self.assertEqual((self.result()["status"], self.result()["requested_at"]), ("CANCELLED", "2027-01-10T14:10:00+08:00"))

    def test_a_first_undo_refused_at_login_keeps_the_post_answer_with_its_detail(self):
        # G2 15 Dec F1, first undo: a post answer that carries detail (posted after a bridge error) lost it.
        self.put(approved(body=small(1)))
        self.bridge.mode = "error_but_saved"
        self.run_at(at(10, 10, 0))
        posted_answer = self.result()
        self.assertEqual((posted_answer["status"], posted_answer["reason"]), ("POSTED", "posted_after_bridge_error"))
        self.assertIn("detail", posted_answer)
        self.undo(at="2027-01-10T14:10:00+08:00")
        self.bridge.cancel_mode = "login_refused"
        _, poster = self.run_at(at(10, 14, 20))
        self.assertEqual(len(self.bridge.cancels), 1)
        self.assertEqual(self.result(), posted_answer)
        self.assertEqual(self.ledger().rows, poster.ledger.rows)

    def test_an_undo_ticked_during_a_hold_waits_for_the_night(self):
        self.posted("consign-ex000001")
        self.put(approved(row_id="consign-ex000002", body=small(2)))
        self.bridge.mode = "login_refused"
        self.run_at(at(10, 14, 20))
        self.undo(at="2027-01-10T14:30:00+08:00")
        self.run_at(at(10, 14, 35))
        self.assertEqual(len(self.bridge.cancels), 0)
        waiting = [e for e in self.last_run() if e["event"] == "undo_waiting"]
        self.assertEqual([(e["row_id"], e["reason"]) for e in waiting], [("consign-ex000001", "ac2_login_refused")])
        self.run_at(at(10, 14, 50))
        self.assertEqual([e["event"] for e in self.last_run()], ["run_start", "run_end"], "one waiting line per undo, not one per run")
        self.bridge.mode = "ok"
        self.run_at(at(11, 0, 5))
        self.assertEqual((self.result("consign-ex000001")["status"], self.result("consign-ex000002")["status"]), ("CANCELLED", "POSTED"))

    def test_a_refused_login_also_stops_the_undos_behind_it(self):
        self.posted("consign-ex000002", 2)
        self.undo(row_id="consign-ex000002", at="2027-01-10T14:00:00+08:00")
        self.put(approved(row_id="consign-ex000001", body=small(1)))
        self.bridge.mode = "login_refused"
        self.run_at(at(10, 14, 20))
        self.assertEqual((len(self.bridge.posts), len(self.bridge.cancels)), (2, 0))  # the first post at 10:00, the refused one now
        self.assertNotIn("undo_processed", self.events())

    def test_a_hold_with_nothing_for_autocount_clears_without_a_login(self):
        self.put(approved())
        self.bridge.mode = "login_refused"
        self.run_at(at(10, 14, 20))
        (self.tmp / "queue" / "approved" / "consign-ex000001.json").unlink()  # the row was dropped
        code, _ = self.run_at(at(10, 14, 35))
        self.assertEqual((code, len(self.bridge.posts)), (ap.EXIT_OK, 1))
        self.assertEqual([(e["event"], e.get("reason")) for e in self.last_run()][1:-1], [("login_hold_cleared", "no_work")])
        self.assertIsNone(self.ledger().login_hold)

    def test_dry_run_never_logs_in_and_leaves_the_hold(self):
        self.put(approved())
        self.bridge.mode = "login_refused"
        self.run_at(at(10, 14, 20))
        before = self.ledger().login_hold
        for when in (at(10, 14, 35), at(11, 0, 5)):
            self.run_at(when, self.settings())
        self.assertEqual(len(self.bridge.posts), 1)
        self.assertEqual(self.result()["status"], "DRY_RUN")
        self.assertEqual(self.ledger().login_hold, before)

    def test_ledger_replay_gives_the_same_hold_and_rows(self):
        self.posted("consign-ex000004", 4)
        self.put_three()
        self.undo(row_id="consign-ex000004", at="2027-01-10T13:00:00+08:00")
        self.bridge.mode = "login_refused"
        self.bridge.cancel_mode = "login_refused"
        self.run_at(at(10, 14, 20))
        self.run_at(at(11, 0, 5))
        self.run_at(at(11, 0, 20))
        _, poster = self.run_at(at(11, 14, 20))
        replay = self.ledger()
        self.assertEqual(replay.login_hold, poster.ledger.login_hold)
        self.assertEqual(replay.rows, poster.ledger.rows)
        self.assertEqual(replay.undo_done, poster.ledger.undo_done)
        self.bridge.mode = self.bridge.cancel_mode = "ok"
        _, poster = self.run_at(at(12, 0, 5))
        self.assertIsNone(self.ledger().login_hold)
        self.assertEqual(self.ledger().rows, poster.ledger.rows)


class RunBudgetTests(PosterCase):
    def test_no_new_autocount_call_after_the_run_budget(self):
        for n, row_id in enumerate(ROWS, 1):
            self.put(approved(row_id=row_id, body=small(n)))
        self.put(approved(row_id="consign-ex000009", body=small(9)))
        real_post = self.bridge.post

        def slow_post(*args):
            self.now += timedelta(seconds=130)  # each post takes 130 s of the run
            return real_post(*args)

        self.bridge.post = slow_post
        self.run_poster(self.posting())
        # posts start at 0 s and 130 s; at 260 s the 240 s budget is spent
        self.assertEqual(len(self.bridge.posts), 2)
        deferred = [(e["row_id"], e["reason"]) for e in self.audit() if e["event"] == "post_deferred"]
        self.assertEqual(deferred, [("consign-ex000003", "run_budget"), ("consign-ex000009", "run_budget")])
        self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.posts), 4)
        self.assertEqual(self.result("consign-ex000003")["status"], "POSTED")

    def test_an_undo_past_the_budget_waits_for_the_next_run(self):
        self.put(approved(body=small(1)))
        self.run_poster(self.posting())
        self.undo()
        self.put(approved(row_id="consign-ex000002", body=small(2)))
        real_post = self.bridge.post

        def slow_post(*args):
            self.now += timedelta(seconds=300)
            return real_post(*args)

        self.bridge.post = slow_post
        self.run_poster(self.posting())
        self.assertEqual(len(self.bridge.cancels), 0)
        self.assertEqual([e.get("reason") for e in self.audit() if e["event"] == "undo_waiting"], ["run_budget"])
        self.assertNotIn("undo_processed", [e["event"] for e in self.audit()])
        self.run_poster(self.posting())
        self.assertEqual(self.result()["status"], "CANCELLED")

    def test_run_budget_setting(self):
        tmp = self.tmp
        self.assertEqual(ap.parse_settings(base_settings(tmp)).run_budget_seconds, 240)
        raw = base_settings(tmp)
        raw.pop("run_budget_seconds", None)
        self.assertEqual(ap.parse_settings(raw).run_budget_seconds, 240)
        for bad in (0, 59, 841, "240", True, 240.0):
            with self.subTest(bad=bad), self.assertRaises(ap.PosterError) as caught:
                ap.parse_settings(base_settings(tmp, run_budget_seconds=bad))
            self.assertEqual(caught.exception.code, "settings_run_budget_seconds_invalid")


class LoginHoldMatrixTests(PosterCase):
    """The closure matrix of the G0 plan (15 Dec, 4.2), one row per case: the hold at run start, the run's start
    time (SGT), whether work is waiting for AutoCount, and the login's answer."""

    DAY = "2027-01-10"
    NIGHT = "2027-01-11"
    CASES = [
        # name, hold at start, run start, work waiting, bridge answer, dry run -> AutoCount calls, hold after, exit, new events
        ("no hold, day, work, login ok", None, at(10, 14, 20), True, "ok", False, 1, None, 0, []),
        ("no hold, day, no work", None, at(10, 14, 20), False, "ok", False, 0, None, 0, []),
        ("no hold, day, refused", None, at(10, 14, 20), True, "login_refused", False, 1, (DAY, 0, None), 2, ["login_refused"]),
        ("no hold, night, refused", None, at(11, 0, 5), True, "login_refused", False, 1, (NIGHT, 1, NIGHT), 2, ["login_refused"]),
        ("hold, day, work", "day", at(10, 14, 20), True, "ok", False, 0, (DAY, 0, None), 2, []),
        ("hold, day, no work", "day", at(10, 14, 20), False, "ok", False, 0, None, 0, ["login_hold_cleared"]),
        ("hold, 00:59 is still the night", "day", at(11, 0, 59), True, "ok", False, 1, None, 0, ["night_try", "login_ok"]),
        ("hold, 01:00 is day again", "day", at(11, 1, 0), True, "ok", False, 0, (DAY, 0, None), 2, []),
        ("hold, 23:59 is day", "day", at(10, 23, 59), True, "ok", False, 0, (DAY, 0, None), 2, []),
        ("hold, night, no try yet, login ok", "day", at(11, 0, 5), True, "ok", False, 1, None, 0, ["night_try", "login_ok"]),
        ("hold, night, no try yet, refused", "day", at(11, 0, 5), True, "login_refused", False, 1, (DAY, 1, NIGHT), 2,
         ["night_try", "login_refused"]),
        ("hold, night, no try yet, no work", "day", at(11, 0, 5), False, "ok", False, 0, None, 0, ["login_hold_cleared"]),
        ("hold, night, tried tonight, work", "tried", at(11, 0, 20), True, "ok", False, 0, (DAY, 1, NIGHT), 2, []),
        ("hold, night, tried tonight, no work", "tried", at(11, 0, 20), False, "ok", False, 0, None, 0, ["login_hold_cleared"]),
        ("hold, tried last night, next night", "tried", at(12, 0, 5), True, "ok", False, 1, None, 0, ["night_try", "login_ok"]),
        ("hold, dry run, work", "day", at(11, 0, 5), True, "ok", True, 0, (DAY, 0, None), 0, []),
        ("hold, dry run, no work", "day", at(11, 0, 5), False, "ok", True, 0, (DAY, 0, None), 0, []),
    ]
    LOGIN_EVENTS = {"login_refused", "night_try", "login_ok", "login_hold_cleared"}

    def seed(self, hold: str | None):
        ledger = ap.Ledger(self.tmp / "state" / "audit.jsonl", lambda: at(10, 14, 0))
        if hold is not None:
            ledger.append("login_refused", date=self.DAY, night=False, op="post")
        if hold == "tried":
            ledger.append("login_refused", date=self.NIGHT, night=True, op="post")

    def test_closure_matrix(self):
        for name, hold, when, work, mode, dry_run, calls, after, code, new_events in self.CASES:
            with self.subTest(name=name):
                self.setUp()
                self.seed(hold)
                if work:
                    self.put(approved())
                self.bridge.mode = mode
                self.now = when
                settings = self.settings(supplier={"enabled": True}, dry_run=dry_run)
                got_code, poster = self.run_poster(settings)
                self.assertEqual(len(self.bridge.posts), calls)
                state = poster.ledger.login_hold
                self.assertEqual(None if state is None else (state.since, state.night_failures, state.night_try), after)
                self.assertEqual(got_code, code)
                run = self.audit()[max(i for i, e in enumerate(self.audit()) if e["event"] == "run_start"):]
                self.assertEqual([e["event"] for e in run if e["event"] in self.LOGIN_EVENTS], new_events)
                if after is not None and work and not dry_run:
                    self.assertEqual((self.result()["reason"], self.result()["retry"]), ("ac2_login_refused", "auto"))

    def test_the_stop_file_and_the_lock_come_before_the_hold(self):
        self.seed("day")
        self.put(approved())
        (self.tmp / "state" / "STOP").write_text("", encoding="utf-8")
        self.now = at(11, 0, 5)
        code, poster = self.run_poster(self.posting())
        self.assertEqual((code, len(self.bridge.posts), poster.ledger.login_hold.night_try), (ap.EXIT_STOPPED, 0, None))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-ap-settings-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def code(self, **over) -> str | None:
        try:
            ap.parse_settings(base_settings(self.tmp, **over))
            return None
        except ap.PosterError as exc:
            return exc.code

    def test_example_is_valid_and_safe_by_default(self):
        s = ap.parse_settings(json.loads((ROOT / "autocount-ap-poster" / "settings.example.json").read_text(encoding="utf-8")))
        self.assertEqual((s.book, s.dry_run, s.live_ok, s.from_date, s.suppliers["brimag"].enabled), ("AED_TESTINGAPI", True, False, date(2027, 1, 1), False))

    def test_book_rules(self):
        self.assertEqual(self.code(book="AED_XBOUNDARIES"), "settings_live_book_needs_live_ok")
        self.assertIsNone(self.code(book="AED_XBOUNDARIES", live_ok=True))
        self.assertEqual(self.code(live_ok=True), "settings_live_ok_only_for_live_book")
        for book in ("AED_STAGINGAPI", "aed_testingapi", "AED_TESTINGAPI ", "AED_XBOUNDARIES­"):
            self.assertEqual(self.code(book=book), "settings_book_not_allowed", book)

    def test_defaults_and_refusals(self):
        raw = base_settings(self.tmp)
        for key in ("dry_run", "from_date", "live_ok"):
            raw.pop(key)
        s = ap.parse_settings(raw)
        self.assertEqual((s.dry_run, s.from_date, s.live_ok), (True, date(2027, 1, 1), False))
        self.assertEqual(self.code(extra=1), "settings_keys_invalid")
        self.assertEqual(self.code(dry_run="false"), "settings_dry_run_invalid")
        self.assertEqual(self.code(from_date="2027-13-01"), "settings_from_date_invalid")

    def test_writes_need_assembly_pins(self):
        raw = base_settings(self.tmp, dry_run=False, supplier={"enabled": True})
        raw["ac2"]["assembly_pins"] = {}
        with self.assertRaises(ap.PosterError) as caught:
            ap.parse_settings(raw)
        self.assertEqual(caught.exception.code, "settings_ac2_assembly_pins_required")


class CredentialAndBridgeClientTests(unittest.TestCase):
    def test_credential_refuses_sa_and_bad_values(self):
        self.assertEqual(ap.load_credential("t", lambda _t: ("AUTOPOST", "example-secret")).user_id, "AUTOPOST")
        for value, code in ((None, "ac2_credential_missing"), (("SA", "x"), "ac2_credential_sa_refused"), (("AUTO POST", "x"), "ac2_credential_user_invalid"),
                            (("AUTOPOST", ""), "ac2_credential_secret_invalid")):
            with self.assertRaises(ap.PosterError) as caught:
                ap.load_credential("t", lambda _t, v=value: v)
            self.assertEqual(caught.exception.code, code)
        self.assertNotIn("example-secret", repr(ap.Ac2Credential("AUTOPOST", "example-secret")))

    def test_bridge_client_keeps_secrets_off_the_command_line_and_drops_inherited_ac2_env(self):
        tmp = Path(tempfile.mkdtemp(prefix="xb-ap-bridge-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        settings = ap.parse_settings(base_settings(tmp, dry_run=False, supplier={"enabled": True}))
        seen = {}

        class Proc:
            stdout = b'{"ok": true, "doc_no": "PI-EX1", "doc_key": 1}\n'

        def runner(args, **kw):
            seen.update(args=args, **kw)
            return Proc()

        bridge = ap.Bridge(settings, ap.Ac2Credential("AUTOPOST", "example-secret"), runner=runner, environ={"AC2_PROBE_PASSWORD": "old", "PATH": "x"})
        out = bridge.post("fence-" + "1" * 32, NOW + timedelta(minutes=5), {"lines": []}, tmp / "claims")
        self.assertEqual(out["doc_no"], "PI-EX1")
        self.assertNotIn("example-secret", " ".join(seen["args"]))
        self.assertNotIn("-LiveOk", seen["args"])
        self.assertEqual(seen["env"][ap.AC2_PASSWORD_ENV], "example-secret")
        self.assertNotIn("AC2_PROBE_PASSWORD", seen["env"])
        self.assertEqual(seen["env"]["XB_AC2_DATABASE_NAME"], "AED_TESTINGAPI")
        request = json.loads(seen["input"])
        self.assertEqual(request["payload_digest"], "sha256:" + ap.sha256_hex((request["digest_salt"] + ":" + request["payload_canonical"]).encode()))

    def test_unreadable_bridge_output_is_outcome_unknown(self):
        tmp = Path(tempfile.mkdtemp(prefix="xb-ap-bridge-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        settings = ap.parse_settings(base_settings(tmp, dry_run=False, supplier={"enabled": True}))

        class Proc:
            stdout = b"not json\n"

        bridge = ap.Bridge(settings, ap.Ac2Credential("AUTOPOST", "x"), runner=lambda *a, **k: Proc(), environ={})
        with self.assertRaises(ap.BridgeOutcomeUnknown) as caught:
            bridge.post("fence-" + "1" * 32, NOW + timedelta(minutes=5), {}, tmp / "claims")
        self.assertEqual(caught.exception.detail, {"stage": "bridge_output_unreadable"})

    def test_crashed_bridge_gives_its_exit_code_and_last_named_step(self):
        # VM proof r5: Windows logged 0xC00000FD and the poster kept nothing.
        tmp = Path(tempfile.mkdtemp(prefix="xb-ap-bridge-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        settings = ap.parse_settings(base_settings(tmp))

        class Proc:
            returncode = 3221225725
            stdout = b""
            stderr = (b"XBSTEP Bridge.Login\r\nXBSTEP PurchaseInvoice.PartialTransfer\r\n"
                      b"Process is terminated due to StackOverflowException.\r\nXBSTEP C:\\Users\\someone\\x\r\n")

        bridge = ap.Bridge(settings, ap.Ac2Credential("AUTOPOST", "x"), runner=lambda *a, **k: Proc(), environ={})
        with self.assertRaises(ap.BridgeOutcomeUnknown) as caught:
            bridge.post("fence-" + "1" * 32, NOW + timedelta(minutes=5), {}, tmp / "claims")
        self.assertEqual(str(caught.exception), "bridge_output_unreadable")
        self.assertEqual(caught.exception.detail, {"stage": "bridge_crashed", "exit_code": "0xC00000FD", "last_step": "PurchaseInvoice.PartialTransfer"})
        self.assertEqual(ap.no_answer_detail("bridge_timeout", None, None), {"stage": "bridge_timeout"})

    def test_bridge_error_detail_keeps_only_names_and_numbers(self):
        # VM proof r4: a FileLoadException before Save, with no way to tell which call or assembly.
        tmp = Path(tempfile.mkdtemp(prefix="xb-ap-bridge-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        settings = ap.parse_settings(base_settings(tmp))
        answer = {"error": "ac2_call_failed", "stage": "before_save", "exception_type": "System.IO.FileLoadException",
                  "call": "PurchaseInvoice.PartialTransfer", "load_exception_type": "System.IO.FileLoadException",
                  "assembly": "Example.Dependency, Version=1.2.3.4", "hresult": "0x80131040",
                  "inner_exception_type": "C:\\Users\\someone\\private", "message": "vendor text"}

        class Proc:
            stdout = (json.dumps(answer) + "\n").encode()

        bridge = ap.Bridge(settings, ap.Ac2Credential("AUTOPOST", "x"), runner=lambda *a, **k: Proc(), environ={})
        out = bridge.post("fence-" + "1" * 32, NOW + timedelta(minutes=5), {}, tmp / "claims")
        self.assertEqual(out, {"error": "ac2_call_failed", "stage": "before_save", "exception_type": "System.IO.FileLoadException",
                               "call": "PurchaseInvoice.PartialTransfer", "load_exception_type": "System.IO.FileLoadException",
                               "assembly": "Example.Dependency, Version=1.2.3.4", "hresult": "0x80131040"})
        for bad in ("C:\\Program Files\\x.dll", "../x.dll", "x;y", ""):
            self.assertNotIn("assembly", ap.bridge_detail({"assembly": bad}), bad)
        self.assertEqual(ap.bridge_detail({"step": "Bridge.CheckTransfer", "at": "ac2_ap_poster_bridge.ps1:512"}),
                         {"step": "Bridge.CheckTransfer", "at": "ac2_ap_poster_bridge.ps1:512"})
        for bad in ("C:\\x\\bridge.ps1:5", "bridge.ps1", "bridge.ps1:12a", "a b:1"):
            self.assertNotIn("at", ap.bridge_detail({"at": bad}), bad)

    def settings(self):
        tmp = Path(tempfile.mkdtemp(prefix="xb-ap-bridge-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp, ap.parse_settings(base_settings(tmp))

    def test_an_answer_that_is_not_a_code_takes_the_last_step_from_stderr(self):
        # VM proof r6: the bridge answered with a message that is not a code and named no step.
        tmp, settings = self.settings()

        class Proc:
            returncode = 1
            stdout = b'{"error": "Exception calling \\"x\\" with vendor text", "stage": "before_save"}\n'
            stderr = b"XBSTEP Bridge.Login\r\nXBSTEP Bridge.CommandType\r\nother text\r\n"

        bridge = ap.Bridge(settings, ap.Ac2Credential("AUTOPOST", "x"), runner=lambda *a, **k: Proc(), environ={})
        out = bridge.post("fence-" + "1" * 32, NOW + timedelta(minutes=5), {}, tmp / "claims")
        self.assertEqual(out, {"error": "bridge_failed", "stage": "before_save", "step": "Bridge.CommandType"})
        # the bridge's own step wins over stderr
        Proc.stdout = b'{"error": "bridge_failed", "stage": "before_save", "step": "Bridge.BookCheck"}\n'
        self.assertEqual(bridge.post("fence-" + "1" * 32, NOW + timedelta(minutes=5), {}, tmp / "claims")["step"], "Bridge.BookCheck")

    def test_session_smoke_is_read_only_and_reports_the_steps_reached(self):
        tmp, settings = self.settings()
        seen = {}

        class Proc:
            returncode = 0
            stdout = b'{"ok": true, "command": true, "transfer": true, "save": true}\n'
            stderr = b"XBSTEP Bridge.Pins\r\nXBSTEP Bridge.Login\r\nXBSTEP PurchaseInvoiceCommand.Create\r\nXBSTEP Bridge.SmokeShapes\r\n"

        def runner(args, **kw):
            seen.update(args=args, **kw)
            return Proc()

        bridge = ap.Bridge(settings, ap.Ac2Credential("AUTOPOST", "example-secret"), runner=runner, environ={})
        out = bridge.session_smoke()
        self.assertEqual(out, {"ok": True, "command": True, "transfer": True, "save": True,
                               "steps": ["Bridge.Pins", "Bridge.Login", "PurchaseInvoiceCommand.Create", "Bridge.SmokeShapes"]})
        args = seen["args"]
        self.assertEqual(args[args.index("-Operation") + 1], "smoke")
        for write_switch in ("-EnableProductionAdapter", "-FenceId", "-ClaimDirectory", "-WriteDeadlineUtc"):
            self.assertNotIn(write_switch, args)
        self.assertNotIn("example-secret", " ".join(args))
        self.assertEqual(json.loads(seen["input"]), {"assembly_pins": settings.ac2["assembly_pins"]})
        # a refusal names its step; a crash keeps its exit code
        Proc.returncode, Proc.stdout = 1, b'{"error": "bridge_failed", "stage": "before_save", "step": "Bridge.BookCheck", "exception_type": "System.InvalidCastException", "at": "ac2_ap_poster_bridge.ps1:600"}\n'
        self.assertEqual(bridge.session_smoke(), {"ok": False, "error": "bridge_failed", "steps": out["steps"], "detail": {
            "stage": "before_save", "step": "Bridge.BookCheck", "exception_type": "System.InvalidCastException", "at": "ac2_ap_poster_bridge.ps1:600"}})
        Proc.returncode, Proc.stdout = 3221225725, b""
        crashed = bridge.session_smoke()
        self.assertEqual((crashed["ok"], crashed["error"], crashed["detail"]["exit_code"], crashed["detail"]["last_step"]),
                         (False, "bridge_no_answer", "0xC00000FD", "Bridge.SmokeShapes"))

    def test_transfer_preview_saves_nothing_and_keeps_only_masked_row_facts(self):
        tmp, settings = self.settings()
        seen = {}
        answer = {"ok": False, "header_ok": True, "rows_expected": 2, "rows_found": 3,
                  "problem": {"check_field": "row_count", "check_problem": "differs", "rows_found": "3", "rows_expected": "2", "value": "10.00"},
                  "source_columns": ["FromDocType", "FromDocDtlKey", "C:\\Users\\x"],
                  "rows": [{"row": 1, "item_last3": "A01", "qty": "2", "unit_price": "10", "from_doc_type": "PG", "from_doc_dtl_key": "11",
                            "plan_line": 1, "empty": [], "filled": ["FromDocType", "FromDocDtlKey"],
                            "numbers": {"FromDocDtlKey": "11", "FromDocType": "PG", "Other": "5"}},
                           {"row": 2, "item_last3": "", "qty": None, "unit_price": None, "from_doc_type": None, "from_doc_dtl_key": None,
                            "plan_line": None, "empty": ["Qty", "UnitPrice", "FromDocType", "FromDocDtlKey", "Description"], "filled": ["C:\\Users\\x"]},
                           {"row": 3, "item_last3": "ITEMB02", "qty": "5 PCS", "unit_price": "4.5", "from_doc_type": "PurchaseConsignment",
                            "from_doc_dtl_key": "12", "plan_line": 2, "empty": [], "filled": [], "extra": "vendor text"}]}

        class Proc:
            returncode = 0
            stdout = (json.dumps(answer) + "\n").encode()
            stderr = b"XBSTEP PurchaseInvoiceCommand.AddNew\r\nXBSTEP Bridge.CheckTransfer\r\nXBSTEP Bridge.PreviewDone\r\n"

        def runner(args, **kw):
            seen.update(args=args, **kw)
            return Proc()

        bridge = ap.Bridge(settings, ap.Ac2Credential("AUTOPOST", "example-secret"), runner=runner, environ={})
        out = bridge.transfer_preview({"lines": []})
        self.assertEqual(out, {"ok": False, "header_ok": True, "rows_expected": 2, "rows_found": 3,
                               "problem": {"check_field": "row_count", "check_problem": "differs", "rows_found": "3", "rows_expected": "2"},
                               "source_columns": ["FromDocType", "FromDocDtlKey"],
                               "rows": [{"row": 1, "plan_line": 1, "item_last3": "A01", "qty": "2", "unit_price": "10", "from_doc_type": "PG",
                                         "from_doc_dtl_key": "11", "empty": [], "filled": ["FromDocType", "FromDocDtlKey"],
                                         "numbers": {"FromDocDtlKey": "11"}},
                                        {"row": 2, "plan_line": None, "item_last3": "", "qty": None, "unit_price": None, "from_doc_type": None,
                                         "from_doc_dtl_key": None, "empty": ["Qty", "UnitPrice", "FromDocType", "FromDocDtlKey"], "filled": [], "numbers": {}},
                                        {"row": 3, "plan_line": 2, "item_last3": None, "qty": None, "unit_price": "4.5", "from_doc_type": None,
                                         "from_doc_dtl_key": "12", "empty": [], "filled": [], "numbers": {}}],
                               "steps": ["PurchaseInvoiceCommand.AddNew", "Bridge.CheckTransfer", "Bridge.PreviewDone"]})
        args = seen["args"]
        self.assertEqual(args[args.index("-Operation") + 1], "preview")
        for write_switch in ("-EnableProductionAdapter", "-FenceId", "-ClaimDirectory", "-WriteDeadlineUtc", "-LiveOk"):
            self.assertNotIn(write_switch, args)
        self.assertEqual(json.loads(seen["input"]), {"assembly_pins": settings.ac2["assembly_pins"], "payload": {"lines": []}})
        # an error answer keeps its named check
        Proc.returncode, Proc.stdout = 1, b'{"error": "post_request_invalid", "stage": "before_save", "step": "Bridge.Pins"}\n'
        self.assertEqual(bridge.transfer_preview({"lines": []})["error"], "post_request_invalid")
        # never the live book
        live = ap.parse_settings(base_settings(tmp, book="AED_XBOUNDARIES", live_ok=True))
        with self.assertRaises(ap.PosterError) as caught:
            ap.Bridge(live, ap.Ac2Credential("AUTOPOST", "x"), runner=runner, environ={}).transfer_preview({"lines": []})
        self.assertEqual(str(caught.exception), "preview_test_book_only")


class ContractTests(unittest.TestCase):
    def test_every_pinned_sql_text_is_read_only(self):
        for name, sql in ap.SQL.items():
            with self.subTest(name=name):
                ap.assert_read_only(sql)
        for bad in ("UPDATE PI SET RefNo2 = 'x'", "SELECT 1; DROP TABLE PI", "SELECT * INTO x FROM PI", "EXEC sp_who"):
            with self.assertRaises(ap.PosterError):
                ap.assert_read_only(bad)

    def test_canonical_form_is_stable(self):
        self.assertEqual(ap.canonical_bytes({"b": "1", "a": {"d": "é", "c": [1, 2]}}), '{"a":{"c":[1,2],"d":"é"},"b":"1"}'.encode("utf-8"))

    def test_marker_shape_matches_the_bridge(self):
        self.assertRegex(ap.marker_for("consign-ex000001"), r"\AAUTO-[0-9A-F]{12}\Z")

    def test_bridge_payload_keys_match(self):
        source = (ROOT / "autocount-ap-poster" / "ac2_ap_poster_bridge.ps1").read_text(encoding="utf-8")
        poster = ap.Poster.__new__(ap.Poster)
        poster.settings = ap.parse_settings(base_settings(Path(tempfile.gettempdir())))
        body = payload()
        approval = ap.parse_approved(approved(body=body), "consign-ex000001")
        sent = poster.post_payload(approval, poster.settings.suppliers["brimag"], [ap.Allocation(1, "PC", 11, "ITEMA01", "UNIT", Decimal(1), Decimal(1))])
        post_line = source.split("$script:XbApPostKeys", 1)[1].split("\n", 1)[0]
        line_line = source.split("$script:XbApLineKeys", 1)[1].split("\n", 1)[0]
        self.assertEqual(sorted(sent), sorted(re.findall(r'"([a-z0-9_]+)"', post_line)))
        self.assertEqual(sorted(sent["lines"][0]), sorted(re.findall(r'"([a-z0-9_]+)"', line_line)))
        # The fake bridge's line checks are the real bridge's, and they match the poster's limits.
        self.assertEqual(set(BRIDGE_LINE_RULES), {"qty", "unit_price"})
        self.assertTrue(BRIDGE_LINE_RULES["qty"].match("1.2345") and not BRIDGE_LINE_RULES["qty"].match("1.23456"))
        self.assertTrue(BRIDGE_LINE_RULES["unit_price"].match("1.234567") and not BRIDGE_LINE_RULES["unit_price"].match("1.2345678"))
        self.assertEqual((ap.QTY_PLACES, ap.PRICE_PLACES), (4, 6))


class SqliteAsOdbc:
    """Lets SqlReader's pyodbc-style calls run its pinned SQL texts against an
    in-memory SQLite copy of AutoCount 2.2 tables (the transport, not the unit
    under test: the SQL texts and column names are)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def cursor(self):
        outer = self

        class Cursor:
            description = None

            def execute(self, sql, *params):
                self._cur = outer.conn.execute(sql, params)
                self.description = self._cur.description

            def fetchall(self):
                return self._cur.fetchall()

        return Cursor()

    def close(self):
        self.conn.close()


# Columns of the AutoCount 2.2 user tables, as INFORMATION_SCHEMA showed them
# on the test book (VM report, 9 Dec 2026). There is no UsersGroup.GroupID.
AC22_USER_TABLES = {"UsersGroup": ("UserID", "UserGroupID", "AutoKey"), "UserGroup": ("UserGroupID", "Description"),
                    "AccessRight": ("CmdID", "UserID")}


def ac22_book(*, memberships=(), rights=(), login="EXAMPLE\\xb-task", database="AED_TESTINGAPI", sysadmin=0, db_owner=0) -> SqliteAsOdbc:
    """The connection's identity (login, book, sysadmin and db_owner flags) as SQL Server reports it; None for
    a flag SQL Server could not determine (it returns NULL)."""
    conn = sqlite3.connect(":memory:")
    conn.create_function("DB_NAME", 0, lambda: database)
    conn.create_function("SUSER_SNAME", 0, lambda: login)
    conn.create_function("IS_SRVROLEMEMBER", 1, lambda role: sysadmin if role == "sysadmin" else 0)
    conn.create_function("IS_MEMBER", 1, lambda role: db_owner if role == "db_owner" else 0)
    for table, cols in AC22_USER_TABLES.items():
        conn.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
    conn.executemany("INSERT INTO UsersGroup (UserID, UserGroupID) VALUES (?, ?)", memberships)
    conn.executemany("INSERT INTO AccessRight (CmdID, UserID) VALUES (?, ?)", rights)
    # INFORMATION_SCHEMA.COLUMNS: the real user-table columns above; the document tables'
    # columns are the ones the r2 VM check-schema found present (only GroupID was missing).
    conn.execute("ATTACH DATABASE ':memory:' AS INFORMATION_SCHEMA")
    conn.execute("CREATE TABLE INFORMATION_SCHEMA.COLUMNS (TABLE_NAME, COLUMN_NAME)")
    columns = {t: c for t, c in ap.REQUIRED_COLUMNS.items() if t not in AC22_USER_TABLES}
    columns.update(AC22_USER_TABLES)
    conn.executemany("INSERT INTO INFORMATION_SCHEMA.COLUMNS VALUES (?, ?)", [(t, c) for t, cols in columns.items() for c in cols])
    return SqliteAsOdbc(conn)


class StockSqlTests(unittest.TestCase):
    """The pinned SELECT texts of stock bills, run on made-up rows of AutoCount's tables (columns as the poster requires them)."""

    ROWS = {
        "GR": [(501, "GR-EX01", STOCK_CREDITOR, "F", "USD", "1.35", "F"), (502, "GR-EX02", STOCK_CREDITOR, "F", "USD", "1.35", "F")],
        "GRDTL": [(501, 5011, "ITEMS01", "UNIT", 4, None, 12.5, None, None, None, 3), (501, 5012, "ITEMS02", "UNIT", 10, 1, 3.25, 2, "TX", 2.93, None),
                  (502, 5021, "ITEMS01", "UNIT", 2, 0, 12.5, 0, None, 0, 0)],
        # a live and a cancelled invoice of the supplier, one of another supplier, one in another currency
        "PI": [(1, "PI-1", "2027-01-04", STOCK_CREDITOR, "EX-1", None, "F", "USD", 82.5, 1.35, "F", 0), (2, "PI-2", "2027-01-05", STOCK_CREDITOR, "EX-2", None, "T", "USD", 99, 1.35, "F", 0),
               (3, "PI-3", "2027-01-05", "400-S002", "EX-3", None, "F", "USD", 82.5, 1.35, "F", 0), (4, "PI-4", "2027-01-05", STOCK_CREDITOR, None, None, "F", "EUR", 82.5, 1.5, "T", 7),
               (5, "PI-5", "2026-10-01", STOCK_CREDITOR, "EX-5", None, "F", "USD", 82.5, 1.35, "F", 0)],
        "DocTransfer": [("GR", 501, 5011, "PI", 1, 11, 3), ("GR", 501, 5011, "PI", 2, 21, 4), ("GR", 501, 5011, "PR", 1, 11, 9)],
        "APInvoice": [(STOCK_CREDITOR, "EX-1", "F", "PI", 1, "USD", 1.35, 82.5), (STOCK_CREDITOR, "EX-77", "T", "AP", 1, "SGD", 1, 5)],
        "StockDTL": [("GR", 1), ("PI", 4), ("PI", 4)],
        "Item": [("X-FREIGHT", "T", "F", "UNIT")],
    }

    def setUp(self):
        conn = sqlite3.connect(":memory:")
        for table, rows in self.ROWS.items():
            columns = ap.REQUIRED_COLUMNS[table]
            conn.execute("CREATE TABLE %s (%s)" % (table, ", ".join(columns)))
            conn.executemany("INSERT INTO %s VALUES (%s)" % (table, ", ".join("?" * len(columns))), rows)
        self.book = SqliteAsOdbc(conn)
        self.addCleanup(self.book.close)
        self.reader = ap.SqlReader(None)
        self.reader._conn = self.book

    def test_a_receipt_with_what_live_invoices_took_of_each_line(self):
        first, second = self.reader.receipt_lines(501)
        self.assertEqual({k: first[k] for k in ("doc_no", "creditor_code", "currency_code", "currency_rate", "dtl_key", "foc_qty", "discount_amt", "tax_code", "tax",
                                                "transfered_qty", "pi_qty")},
                         {"doc_no": "GR-EX01", "creditor_code": STOCK_CREDITOR, "currency_code": "USD", "currency_rate": "1.35", "dtl_key": 5011, "foc_qty": 0,
                          "discount_amt": 0, "tax_code": None, "tax": 0, "transfered_qty": 3, "pi_qty": 3})  # not the cancelled one, not another kind
        self.assertEqual((second["dtl_key"], second["foc_qty"], second["discount_amt"], second["tax_code"], second["tax"], second["pi_qty"]), (5012, 1, 2, "TX", 2.93, 0))
        self.assertEqual(self.reader.receipt_lines(999), [])

    def test_the_suppliers_numbers_live_and_cancelled(self):
        self.assertEqual(sorted(self.reader.supplier_numbers(STOCK_CREDITOR)),
                         [("", True), ("EX-1", True), ("EX-1", True), ("EX-2", False), ("EX-5", True), ("EX-77", False)])

    def test_live_totals_of_one_supplier_and_currency_between_two_dates(self):
        self.assertEqual(self.reader.live_totals(STOCK_CREDITOR, "USD", "2026-11-06", "2027-03-06"), [Decimal("82.5")])

    def test_the_figures_the_stock_rows_and_the_ap_invoice_of_an_invoice(self):
        self.assertEqual(self.reader.pi_figures(4), {"currency_code": "EUR", "currency_rate": 1.5, "inclusive_tax": "T", "tax": 7, "total": 82.5, "stock_rows": 2})
        self.assertEqual(self.reader.pi_figures(1)["stock_rows"], 0)
        self.assertEqual(self.reader.pi_ap_invoices(1), [{"currency_code": "USD", "currency_rate": 1.35, "total": 82.5, "cancelled": "F"}])

    def test_an_item(self):
        self.assertEqual((self.reader.item("X-FREIGHT"), self.reader.item("NONE")), ({"active": "T", "stock_control": "F", "uom": "UNIT"}, None))


H1_RIGHTS = ["INV_PURCHASE_PI_NEW", "INV_PURCHASE_PI_EDIT", "INV_PURCHASE_PI_CANCEL", "INV_PURCHASE_PI_VIEW"]


class AutoCountUserTableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-ap-sql-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def reader(self, book: SqliteAsOdbc, **over) -> ap.SqlReader:
        settings = ap.parse_settings(base_settings(self.tmp, **over))
        reader = ap.SqlReader(settings, connect=lambda _conn_str: book)
        self.addCleanup(reader.close)
        return reader

    def test_schema_check_passes_on_the_autocount_22_user_tables(self):
        self.assertEqual(self.reader(ac22_book()).missing_columns(), [])

    def test_admins_check_reads_usersgroup_usergroupid(self):
        reader = self.reader(ac22_book(memberships=[("ADMIN1", "ADMINS"), ("AUTOPOST", "AUTOPOST-GROUP")]))
        self.assertTrue(reader.user_is_admin("admin1"))
        self.assertFalse(reader.user_is_admin("AUTOPOST"))

    def test_rights_are_the_users_own_and_its_groups(self):
        reader = self.reader(ac22_book(memberships=[("AUTOPOST", "AUTOPOST-GROUP")],
                                       rights=[("INV_PURCHASE_PI_NEW", "AUTOPOST-GROUP"), ("INV_PURCHASE_PI_VIEW", "autopost"),
                                               ("INV_SALES_IV_NEW", "SALES")]))
        self.assertEqual(reader.user_groups("AUTOPOST"), ["AUTOPOST-GROUP"])
        self.assertEqual(reader.user_rights("AUTOPOST"), ["INV_PURCHASE_PI_NEW", "INV_PURCHASE_PI_VIEW"])

    def run_check_rights(self, book: SqliteAsOdbc, expected: list[str], *args: str) -> tuple[int, dict]:
        settings = base_settings(self.tmp)
        settings["ac2"]["expected_rights"] = expected
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(settings), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = ap.main(["check-rights", "--settings", str(path), *args], reader_factory=lambda s: ap.SqlReader(s, connect=lambda _c: book))
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_check_rights_exact_list_passes(self):
        book = ac22_book(memberships=[("AUTOPOST", "AUTOPOST-GROUP")], rights=[(r, "AUTOPOST-GROUP") for r in H1_RIGHTS])
        code, out = self.run_check_rights(book, H1_RIGHTS, "--user", "AUTOPOST")
        self.assertEqual((code, out["ok"], out["missing"], out["extra"], out["in_admins"]), (ap.EXIT_OK, True, [], [], False))

    def test_check_rights_flags_missing_extra_and_admins(self):
        cases = {
            "missing": (ac22_book(memberships=[("AUTOPOST", "AUTOPOST-GROUP")], rights=[(r, "AUTOPOST-GROUP") for r in H1_RIGHTS[:3]]),
                        lambda o: o["missing"] == ["INV_PURCHASE_PI_VIEW"]),
            "extra": (ac22_book(memberships=[("AUTOPOST", "AUTOPOST-GROUP")],
                                rights=[(r, "AUTOPOST-GROUP") for r in H1_RIGHTS] + [("INV_STOCK_ITEM_EDIT", "AUTOPOST")]),
                      lambda o: o["extra"] == ["INV_STOCK_ITEM_EDIT"]),
            "admins": (ac22_book(memberships=[("AUTOPOST", "AUTOPOST-GROUP"), ("AUTOPOST", "ADMINS")], rights=[(r, "AUTOPOST-GROUP") for r in H1_RIGHTS]),
                       lambda o: o["in_admins"] is True),
            "no group": (ac22_book(rights=[(r, "AUTOPOST") for r in H1_RIGHTS]), lambda o: o["groups"] == []),
        }
        for name, (book, check) in cases.items():
            with self.subTest(name=name):
                code, out = self.run_check_rights(book, H1_RIGHTS, "--user", "AUTOPOST")
                self.assertEqual((code, out["ok"]), (ap.EXIT_ATTENTION, False), out)
                self.assertTrue(check(out), out)

    def test_check_rights_refuses_bad_input(self):
        self.assertEqual(self.run_check_rights(ac22_book(), H1_RIGHTS, "--user", "sa")[1]["error"], "user_invalid")
        self.assertEqual(self.run_check_rights(ac22_book(), H1_RIGHTS)[1]["error"], "user_invalid")
        self.assertEqual(self.run_check_rights(ac22_book(), [], "--user", "AUTOPOST")[1]["error"], "expected_rights_not_set")
        with self.assertRaises(ap.PosterError):
            ap.parse_settings({**base_settings(self.tmp), "ac2": {**base_settings(self.tmp)["ac2"], "expected_rights": ["A", "a"]}})


class RecordingBook(SqliteAsOdbc):
    """Records every SQL text run, to prove the identity check comes before any business query."""

    def __init__(self, book: SqliteAsOdbc):
        super().__init__(book.conn)
        self.texts: list[str] = []

    def cursor(self):
        cursor, texts = super().cursor(), self.texts
        execute = cursor.execute

        def recorded(sql, *params):
            texts.append(sql)
            return execute(sql, *params)

        cursor.execute = recorded
        return cursor


class SqlIdentityTests(unittest.TestCase):
    """The poster's SQL reads refuse a privileged identity, as the extracts' readers do (security G0 15 Dec, S1.3):
    sa always; sysadmin or db_owner unless sql.identity.allow_privileged_identity is true; another book always."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-ap-identity-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for sub in ("approved", "undo", "results"):
            (self.tmp / "queue" / sub).mkdir(parents=True)
        (self.tmp / "queue" / "approved" / "consign-ex000001.json").write_text(json.dumps(approved()), encoding="utf-8")

    def settings(self, **identity) -> dict:
        raw = base_settings(self.tmp, dry_run=False, supplier={"enabled": True})
        raw["sql"]["identity"] = {"auth_mode": "windows_integrated", "allow_privileged_identity": False, **identity}
        raw["ac2"]["expected_rights"] = H1_RIGHTS
        return raw

    def main(self, command: str, book: SqliteAsOdbc, raw: dict, *args: str, cred_read=None, connected: list | None = None) -> tuple[int, dict, str]:
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.addCleanup(book.conn.close)  # a command that never connects leaves it open

        def connect(conn_str):
            if connected is not None:
                connected.append(conn_str)
            return book

        out = io.StringIO()
        with redirect_stdout(out):
            code = ap.main([command, "--settings", str(path), *args], clock=lambda: NOW,
                           reader_factory=lambda s: ap.SqlReader(s, connect=connect, cred_read=cred_read),
                           bridge_factory=lambda s: FakeBridge(FakeBook()))
        text = out.getvalue()
        return code, json.loads(text.strip().splitlines()[-1]), text

    def test_a_privileged_identity_stops_every_sql_command_before_any_business_query(self):
        cases = {"sysadmin": dict(sysadmin=1), "db_owner": dict(db_owner=1), "sysadmin unknown (NULL)": dict(sysadmin=None),
                 "db_owner unknown (NULL)": dict(db_owner=None)}
        for name, flags in cases.items():
            for command, args in (("check-schema", ()), ("counts", ()), ("check-rights", ("--user", "AUTOPOST")), ("run", ())):
                with self.subTest(identity=name, command=command):
                    book = RecordingBook(ac22_book(**flags))
                    code, out, _ = self.main(command, book, self.settings(), *args)
                    self.assertEqual(code, ap.EXIT_ATTENTION)
                    if command == "run":
                        self.assertIn("sql_identity_privileged", out["attention"])
                    else:
                        self.assertEqual(out["error"], "sql_identity_privileged")
                    self.assertEqual(book.texts, [ap.SQL["identity"]], "nothing but the identity query ran")

    def test_a_refused_connection_is_never_kept_for_the_next_read(self):
        # G2 15 Dec F2: the connection was kept before its identity check passed; a refused one must be closed
        # and every later read must check a new connection again.
        connected = []

        def connect(conn_str):
            book = RecordingBook(ac22_book(sysadmin=1))
            self.addCleanup(book.conn.close)
            connected.append(book)
            return book

        reader = ap.SqlReader(ap.parse_settings(self.settings()), connect=connect)
        for _ in range(2):
            with self.assertRaises(ap.PosterError) as caught:
                reader.missing_columns()
            self.assertEqual(caught.exception.code, "sql_identity_privileged")
        self.assertEqual(len(connected), 2, "the refused connection was not reused")
        self.assertEqual([b.texts for b in connected], [[ap.SQL["identity"]]] * 2)

    def test_an_unreadable_identity_is_refused_and_its_connection_closed(self):
        class NoRows:
            closed = 0
            description = [("login_name",), ("db",), ("is_sysadmin",), ("is_db_owner",)]

            def cursor(self):
                return self

            def execute(self, sql, *params):
                if sql != ap.SQL["identity"]:
                    raise AssertionError("a business query ran on an unchecked connection")

            def fetchall(self):
                return []

            def close(self):
                NoRows.closed += 1

        reader = ap.SqlReader(ap.parse_settings(self.settings()), connect=lambda conn_str: NoRows())
        for _ in range(2):
            with self.assertRaises(ap.PosterError) as caught:
                reader.missing_columns()
            self.assertEqual(caught.exception.code, "sql_identity_unreadable")
        self.assertEqual(NoRows.closed, 2)

    def test_allow_privileged_identity_keeps_the_windows_login_working(self):
        book = RecordingBook(ac22_book(sysadmin=1, db_owner=1))
        code, out, _ = self.main("check-schema", book, self.settings(allow_privileged_identity=True))
        self.assertEqual((code, out["ok"], out["missing_columns"]), (ap.EXIT_OK, True, []))
        self.assertEqual(book.texts[0], ap.SQL["identity"])
        self.assertEqual(book.texts.count(ap.SQL["identity"]), 1, "one identity check per connection")

    def test_an_ordinary_login_reads(self):
        code, out, _ = self.main("check-rights", ac22_book(memberships=[("AUTOPOST", "AUTOPOST-GROUP")],
                                                          rights=[(r, "AUTOPOST-GROUP") for r in H1_RIGHTS]), self.settings(), "--user", "AUTOPOST")
        self.assertEqual((code, out["ok"]), (ap.EXIT_OK, True))

    def test_sa_is_refused_even_when_privileged_identities_are_allowed(self):
        for login in ("sa", "SA", " sa "):
            with self.subTest(login=login):
                code, out, _ = self.main("check-schema", ac22_book(login=login, sysadmin=1), self.settings(allow_privileged_identity=True))
                self.assertEqual((code, out["error"]), (ap.EXIT_ATTENTION, "sql_identity_sa_refused"))

    def test_another_book_is_refused(self):
        code, out, _ = self.main("counts", ac22_book(database="AED_XBOUNDARIES"), self.settings())
        self.assertEqual((code, out["error"]), (ap.EXIT_ATTENTION, "sql_book_identity_mismatch"))

    def sql_login(self, **over) -> dict:
        return self.settings(auth_mode="sql_login", sql_login="xb_ac2_readonly", credential_target="XB-AC2-SQLReader-Test", **over)

    def test_sql_login_builds_uid_and_pwd_from_credential_manager_and_never_shows_them(self):
        asked, connected = [], []
        secret = "example-only-pw;}x"

        def cred_read(target):
            asked.append(target)
            return "xb_ac2_readonly", secret

        code, out, text = self.main("check-schema", ac22_book(login="xb_ac2_readonly"), self.sql_login(), cred_read=cred_read, connected=connected)
        self.assertEqual((code, out["ok"]), (ap.EXIT_OK, True))
        self.assertEqual(asked, ["XB-AC2-SQLReader-Test"])
        self.assertEqual(len(connected), 1)
        self.assertIn("UID={xb_ac2_readonly};", connected[0])
        self.assertIn("PWD={example-only-pw;}}x};", connected[0])  # ODBC braces, a closing brace doubled
        self.assertNotIn("Trusted_Connection", connected[0])
        self.assertIn("ApplicationIntent=ReadOnly", connected[0])
        self.assertNotIn("example-only-pw", text)
        # a failed connection names no part of the connection string
        def refuse(conn_str):
            raise RuntimeError("driver text " + conn_str)

        out = io.StringIO()
        path = self.tmp / "settings.json"
        with redirect_stdout(out):
            ap.main(["counts", "--settings", str(path)], reader_factory=lambda s: ap.SqlReader(s, connect=refuse, cred_read=cred_read))
        self.assertEqual(json.loads(out.getvalue())["error"], "sql_connect_failed")
        self.assertNotIn("example-only-pw", out.getvalue())

    def test_sql_login_refusals(self):
        def cred(value):
            return lambda target: value

        cases = {
            "another login answered": (ac22_book(login="EXAMPLE\\xb-task"), cred(("xb_ac2_readonly", "example-only")), "sql_identity_login_mismatch"),
            "credential missing": (ac22_book(login="xb_ac2_readonly"), cred(None), "sql_credential_missing"),
            "credential empty": (ac22_book(login="xb_ac2_readonly"), cred(("xb_ac2_readonly", "")), "sql_credential_secret_invalid"),
        }
        for name, (book, cred_read, error) in cases.items():
            with self.subTest(name=name):
                code, out, _ = self.main("counts", book, self.sql_login(), cred_read=cred_read)
                self.assertEqual((code, out["error"]), (ap.EXIT_ATTENTION, error))

        def broken(target):
            raise OSError("vendor text that names example-only")

        code, out, text = self.main("counts", ac22_book(login="xb_ac2_readonly"), self.sql_login(), cred_read=broken)
        self.assertEqual(out["error"], "sql_credential_unreadable")
        self.assertNotIn("vendor text", text)

    def test_windows_login_reads_no_credential(self):
        connected = []

        def cred_read(target):
            raise AssertionError("no credential is read for the Windows login")

        self.main("counts", ac22_book(), self.settings(), cred_read=cred_read, connected=connected)
        self.assertIn("Trusted_Connection=yes", connected[0])
        self.assertNotIn("UID=", connected[0])

    def test_identity_settings(self):
        def code(**identity):
            raw = base_settings(self.tmp)
            raw["sql"]["identity"] = identity
            try:
                ap.parse_settings(raw)
                return None
            except ap.PosterError as exc:
                return exc.code

        raw = base_settings(self.tmp)
        raw["sql"].pop("identity", None)
        self.assertEqual(ap.parse_settings(raw).sql["identity"],
                         {"auth_mode": "windows_integrated", "sql_login": None, "credential_target": None, "allow_privileged_identity": False})
        self.assertIsNone(code(auth_mode="sql_login", sql_login="xb_ac2_readonly", credential_target="XB-AC2-SQLReader"))
        for login in ("sa", "SA", "Sa"):
            self.assertEqual(code(auth_mode="sql_login", sql_login=login, credential_target="XB-AC2-SQLReader"), "settings_sql_login_sa_refused")
        self.assertEqual(code(auth_mode="sql_login", credential_target="XB-AC2-SQLReader"), "settings_sql_login_invalid")
        self.assertEqual(code(auth_mode="sql_login", sql_login="xb reader;x", credential_target="T"), "settings_sql_login_invalid")
        self.assertEqual(code(auth_mode="sql_login", sql_login="xb_ac2_readonly"), "settings_sql_credential_target_invalid")
        self.assertEqual(code(sql_login="xb_ac2_readonly"), "settings_sql_identity_invalid")
        self.assertEqual(code(credential_target="XB-AC2-SQLReader"), "settings_sql_identity_invalid")
        self.assertEqual(code(auth_mode="kerberos"), "settings_sql_auth_mode_invalid")
        self.assertEqual(code(allow_privileged_identity="true"), "settings_sql_allow_privileged_identity_invalid")
        self.assertEqual(code(other=1), "settings_sql_identity_keys_invalid")

    def test_check_config_refuses_sa_before_any_connection(self):
        raw = self.settings(auth_mode="sql_login", sql_login="sa", credential_target="XB-AC2-SQLReader")
        code, out, _ = self.main("check-config", ac22_book(), raw)
        self.assertEqual((code, out["error"]), (ap.EXIT_USAGE, "settings_sql_login_sa_refused"))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-ap-cli-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for sub in ("approved", "undo", "results"):
            (self.tmp / "queue" / sub).mkdir(parents=True)

    def main(self, *args, settings=None):
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(settings or base_settings(self.tmp)), encoding="utf-8")
        out = io.StringIO()
        book = FakeBook()
        with redirect_stdout(out):
            code = ap.main([*args, "--settings", str(path)], reader_factory=lambda s: book, bridge_factory=lambda s: FakeBridge(book), clock=lambda: NOW)
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_check_config_and_run(self):
        code, out = self.main("check-config")
        self.assertEqual((code, out["settings"]["dry_run"], out["settings"]["suppliers"]["brimag"]["creditor_code"]), (0, True, "*****001"))
        code, out = self.main("run")
        self.assertEqual((code, out["ok"]), (0, True))

    def test_check_config_fails_when_the_queue_folder_cannot_be_seen(self):
        # The approvals queue moved in Drive (Dec 2026): a stale queue_root must fail at check-config, not at the first run.
        shutil.rmtree(self.tmp / "queue" / "undo")
        code, out = self.main("check-config")
        self.assertEqual((code, out["ok"], out["error"]), (ap.EXIT_USAGE, False, "queue_undo_folder_missing"))
        shutil.rmtree(self.tmp / "queue")
        code, out = self.main("check-config")
        self.assertEqual((code, out["ok"], out["error"]), (ap.EXIT_USAGE, False, "queue_root_missing"))

    def test_session_smoke_runs_with_dry_run_on_and_exits_2_when_not_ok(self):
        smoke = {"ok": True, "command": True, "transfer": True, "save": True, "steps": ["Bridge.SmokeShapes"]}

        class SmokeBridge:
            def session_smoke(self):
                return dict(smoke)

        path = self.tmp / "settings.json"
        path.write_text(json.dumps(base_settings(self.tmp)), encoding="utf-8")
        for answer, want in ((smoke, ap.EXIT_OK), ({"ok": False, "error": "bridge_failed", "steps": []}, ap.EXIT_ATTENTION)):
            smoke = answer
            out = io.StringIO()
            with redirect_stdout(out):
                code = ap.main(["session-smoke", "--settings", str(path)], reader_factory=lambda s: FakeBook(), bridge_factory=lambda s: SmokeBridge())
            self.assertEqual((code, json.loads(out.getvalue())), (want, answer))
        self.assertFalse((self.tmp / "state" / "audit.jsonl").exists())

    def test_transfer_preview_runs_with_dry_run_on_only_for_a_row_that_would_post(self):
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(base_settings(self.tmp)), encoding="utf-8")
        book = FakeBook()
        bridge = FakeBridge(book)

        def main(*args):
            out = io.StringIO()
            with redirect_stdout(out):
                code = ap.main([*args, "--settings", str(path)], reader_factory=lambda s: book, bridge_factory=lambda s: bridge, clock=lambda: NOW)
            return code, json.loads(out.getvalue().strip().splitlines()[-1])

        (self.tmp / "queue" / "approved" / "consign-ex000001.json").write_text(json.dumps(approved()), encoding="utf-8")
        code, out = main("transfer-preview", "--row-id", "consign-ex000001")
        self.assertEqual((code, out["ok"], out["steps"]), (ap.EXIT_OK, True, ["Bridge.PreviewDone"]))
        self.assertEqual([(l["pc_dtl_key"], l["qty"]) for l in bridge.previews[0]["lines"]], [(11, "2"), (12, "5")])
        self.assertEqual((bridge.posts, book.counts()["pi_rows"]), ([], 0))
        audit = self.tmp / "state" / "audit.jsonl"
        self.assertFalse(audit.exists() and audit.read_text(encoding="utf-8").strip())
        self.assertFalse(any((self.tmp / "queue" / "results").iterdir()))
        # a row a post would hold never reaches the bridge
        (self.tmp / "queue" / "approved" / "consign-ex000002.json").write_text(
            json.dumps(approved(row_id="consign-ex000002", body=payload(check_result="MISMATCH"))), encoding="utf-8")
        code, out = main("transfer-preview", "--row-id", "consign-ex000002")
        self.assertEqual((code, out), (ap.EXIT_ATTENTION, {"ok": False, "error": "row_would_hold", "reasons": ["check_result_not_match"]}))
        self.assertEqual(len(bridge.previews), 1)
        self.assertEqual(main("transfer-preview", "--row-id", "consign-ex000009")[1]["error"], "preview_approval_missing")
        self.assertEqual(main("transfer-preview")[1]["error"], "row_id_invalid")
        # never the live book
        path.write_text(json.dumps(base_settings(self.tmp, book="AED_XBOUNDARIES", live_ok=True)), encoding="utf-8")
        self.assertEqual(main("transfer-preview", "--row-id", "consign-ex000001")[1]["error"], "preview_test_book_only")
        self.assertEqual(len(bridge.previews), 1)

    def test_bad_settings_exit_1(self):
        code, out = self.main("run", settings={"schema": "x"})
        self.assertEqual((code, out["error"]), (ap.EXIT_USAGE, "settings_schema_invalid"))

    def test_second_run_is_locked_out(self):
        settings = ap.parse_settings(base_settings(self.tmp))
        with ap.run_lock(settings.state_root):
            code, out = self.main("run")
        self.assertEqual((code, out["error"]), (ap.EXIT_LOCKED, "poster_already_running"))


STATUS_FIXTURE = ROOT / "tests" / "fixtures" / "ap_poster_status.fake.fixture"


class NoRenameSpy:
    """os.replace and os.rename, recorded and refused: Drive for desktop keeps every file a rename replaces as a
    parentless numbered copy in the My Drive root (#117, #416), so no writer may rename into a Drive folder."""

    def __init__(self, case: unittest.TestCase):
        self.calls: list[tuple[str, str]] = []
        for name in ("replace", "rename"):
            patcher = mock.patch.object(os, name, side_effect=self._record(name))
            patcher.start()
            case.addCleanup(patcher.stop)

    def _record(self, name):
        def call(src, dst, *args, **kwargs):
            self.calls.append((name, str(dst)))
            raise AssertionError("rename into a Drive folder")
        return call


class DriveWriteTests(PosterCase):
    """The queue's results/ and the status folder are Drive for desktop folders: each file is written in place
    through the exporters' Drive-safe writer (a verified temp, then the same bytes into the same file), never by
    a rename (G2 F1 and P1, PR #489)."""

    def test_results_are_written_in_place_never_renamed(self):
        self.put(approved())
        self.run_poster(self.settings())  # DRY_RUN result
        target = self.tmp / "queue" / "results" / "consign-ex000001.json"
        identity = os.stat(target).st_ino
        spy = NoRenameSpy(self)
        code, _ = self.run_poster(self.posting())  # the result changes to POSTED
        self.assertEqual((code, spy.calls), (ap.EXIT_OK, []))
        self.assertEqual(self.result()["status"], "POSTED")
        self.assertEqual(os.stat(target).st_ino, identity)
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["consign-ex000001.json"])
        # a temp left by a run stopped mid-write is cleared by the next write of that file
        (target.parent / ".consign-ex000001.json.write.tmp").write_text("left over", encoding="utf-8")
        self.undo()
        self.run_poster(self.posting())
        self.assertEqual((self.result()["status"], spy.calls), ("CANCELLED", []))
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["consign-ex000001.json"])

    def test_a_result_that_cannot_be_written_fails_the_run_and_keeps_the_old_file(self):
        self.put(approved())
        self.run_poster(self.settings())
        target = self.tmp / "queue" / "results" / "consign-ex000001.json"
        before = target.read_bytes()
        os.chmod(target, stat.S_IREAD)
        self.addCleanup(os.chmod, target, stat.S_IREAD | stat.S_IWRITE)
        with mock.patch("time.sleep"):  # the writer retries a file a sync client holds
            code, poster = self.run_poster(self.posting())
        self.assertEqual((code, poster.summary.failed), (ap.EXIT_ATTENTION, "result_write_failed"))
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["consign-ex000001.json"])

    def test_the_status_file_is_written_in_place_never_renamed(self):
        status_dir = self.tmp / "drive" / "ap_poster_status"
        status_dir.mkdir(parents=True)
        settings = self.settings()
        ledger = ap.Ledger(self.tmp / "state" / "audit.jsonl", lambda: self.now)
        ap.RunStatus(status_dir, settings, lambda: self.now, stderr=io.StringIO()).write(ap.EXIT_OK, failed=False, attention=[], ledger=ledger)
        target = status_dir / ap.STATUS_NAME
        identity = os.stat(target).st_ino
        spy = NoRenameSpy(self)
        err = io.StringIO()
        ap.RunStatus(status_dir, settings, lambda: self.now, stderr=err).write(ap.EXIT_STOPPED, failed=False, attention=[], ledger=ledger)
        self.assertEqual((json.loads(err.getvalue())["ap_poster_status"], spy.calls), ("written", []))
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["result"], "stopped")
        self.assertEqual(os.stat(target).st_ino, identity)
        self.assertEqual(sorted(p.name for p in status_dir.iterdir()), [ap.STATUS_NAME])


class StatusFileTests(unittest.TestCase):
    """`run --status-dir <folder>` (G0 plan 15 Dec 2026, 4.4): after every run the poster leaves a codes-only
    last_run_status.json for the daily health check. A status write never changes the run or its exit code."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-ap-status-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for sub in ("approved", "undo", "results"):
            (self.tmp / "queue" / sub).mkdir(parents=True)
        self.status_dir = self.tmp / "drive" / "ap_poster_status"
        self.status_dir.mkdir(parents=True)
        self.book = FakeBook()
        self.bridge = FakeBridge(self.book)
        self.now = NOW
        self.raw = base_settings(self.tmp)

    def posting(self, **supplier) -> None:
        self.raw = base_settings(self.tmp, book="AED_XBOUNDARIES", live_ok=True, dry_run=False, supplier={"enabled": True, **supplier})

    def put(self, record: dict, sub="approved"):
        (self.tmp / "queue" / sub / f"{record['row_id']}.json").write_text(json.dumps(record), encoding="utf-8")

    def run_main(self, *args: str, status_dir=None, command="run") -> tuple[int, dict, str | None]:
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(self.raw), encoding="utf-8")
        extra = [] if status_dir is False else ["--status-dir", str(self.status_dir if status_dir is None else status_dir)]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ap.main([command, "--settings", str(path), *extra, *args], reader_factory=lambda s: self.book,
                           bridge_factory=lambda s: self.bridge, clock=lambda: self.now)
        lines = [json.loads(l) for l in err.getvalue().splitlines() if l.strip()]
        self.assertLessEqual(len(lines), 1, err.getvalue())
        return code, json.loads(out.getvalue().strip().splitlines()[-1]), lines[0]["ap_poster_status"] if lines else None

    def status(self) -> dict:
        return json.loads((self.status_dir / ap.STATUS_NAME).read_text(encoding="utf-8"))

    def zero_attention(self, **counts) -> dict:
        value = {code: 0 for code in (*ap.STATUS_ATTENTION_CODES, "unknown")}
        value.update(counts)
        return value

    def test_a_refused_login_shows_as_a_login_hold_with_closed_keys_and_no_row_data(self):
        self.posting()
        for n, row_id in enumerate(ROWS, 1):
            self.put(approved(row_id=row_id, body=small(n)))
        self.bridge.mode = "login_refused"
        self.now = at(10, 14, 20)
        code, out, line = self.run_main()
        self.assertEqual((code, line), (ap.EXIT_ATTENTION, "written"))
        status = self.status()
        self.assertEqual(list(status), list(ap.STATUS_KEYS))
        self.assertEqual(status, {
            "schema": "xb.ap_poster.status.v1", "finished_at": "2027-01-10T14:20:00+08:00", "book_live": True, "dry_run": False,
            "exit": 2, "result": "attention", "attention": self.zero_attention(ac2_login_refused=1),  # runs, not rows
            "login_hold": {"since": "2027-01-10", "night_failures": 0},
            "rows": {"held_auto": 0, "held_new_tick": 0, "waiting_login": 3, "posted_24h": 0, "dry_run": 0}})
        # No row id, supplier, creditor, invoice number, amount or path in the file.
        text = (self.status_dir / ap.STATUS_NAME).read_text(encoding="utf-8")
        for secret in (*ROWS, "consign", "brimag", CREDITOR, "X001", "INV-EX", "10.00", str(self.tmp), "AED_", "\\", "/"):
            self.assertNotIn(secret, text)
        self.assertEqual(sorted(p.name for p in self.status_dir.iterdir()), [ap.STATUS_NAME])
        # the night retry is refused again: one night failure
        self.now = at(11, 0, 5)
        code, _out, line = self.run_main()
        self.assertEqual((code, line, self.status()["login_hold"]), (ap.EXIT_ATTENTION, "written", {"since": "2027-01-10", "night_failures": 1}))
        self.assertEqual(self.status()["attention"]["ac2_login_refused"], 2, "both refused runs of the last 24 hours")
        # and works the night after: the hold clears and the rows post
        self.bridge.mode = "ok"
        self.now = at(12, 0, 5)
        code, _out, _line = self.run_main()
        status = self.status()
        self.assertEqual((code, status["result"], status["login_hold"]), (ap.EXIT_OK, "ok", None))
        self.assertEqual(status["rows"], {"held_auto": 0, "held_new_tick": 0, "waiting_login": 0, "posted_24h": 3, "dry_run": 0})
        self.assertEqual(status["attention"], self.zero_attention())
        self.now = at(13, 0, 6)
        self.run_main()
        self.assertEqual(self.status()["rows"]["posted_24h"], 0, "posts older than 24 hours are not counted")

    def test_attention_covers_every_run_of_the_last_24_hours(self):
        """The task runs every 15 minutes: a problem at 10:05 must still show in the status a clean 13:05 run
        leaves, so the 07:30 health check of the next day sees it (Controller ruling for S2, option A)."""
        self.posting()
        self.put(approved())
        self.bridge.mode = "error_but_saved"  # posted_after_bridge_error
        self.now = at(10, 10, 5)
        self.assertEqual(self.run_main()[0], ap.EXIT_ATTENTION)
        self.book.creditor_active = lambda code: (_ for _ in ()).throw(ap.PosterError("sql_query_failed"))
        self.put(approved(row_id="consign-ex000002", body=small(2)))
        self.now = at(10, 10, 20)
        self.assertEqual(self.run_main()[0], ap.EXIT_ATTENTION)  # run_failed
        del self.book.creditor_active
        (self.tmp / "queue" / "approved" / "consign-ex000002.json").unlink()
        self.now = at(10, 13, 5)
        code, out, line = self.run_main()
        self.assertEqual((code, out["attention"], line), (ap.EXIT_OK, [], "written"))
        status = self.status()
        self.assertEqual((status["result"], status["exit"]), ("ok", 0))
        self.assertEqual(status["attention"], self.zero_attention(posted_after_bridge_error=1, run_failed=1, unknown=1))
        ap.check_status(status)
        # each code counts the runs that raised it, and only runs of the last 24 hours
        self.now = at(11, 10, 10)
        self.run_main()
        self.assertEqual(self.status()["attention"], self.zero_attention(run_failed=1, unknown=1))
        self.now = at(11, 10, 21)
        self.run_main()
        self.assertEqual(self.status()["attention"], self.zero_attention())

    def test_attention_codes_outside_the_closed_list_count_under_unknown(self):
        self.posting()
        self.put(approved())
        self.bridge.mode = "unnamed"  # bridge_failed: not one of the status file's codes
        code, out, line = self.run_main()
        self.assertEqual((code, out["attention"], line), (ap.EXIT_ATTENTION, ["bridge_failed"], "written"))
        status = self.status()
        self.assertEqual(status["attention"], self.zero_attention(unknown=1))
        self.assertEqual(status["rows"]["held_new_tick"], 1)
        self.assertNotIn("bridge_failed", json.dumps(status))
        self.assertEqual(ap.status_attention(["readback_mismatch", "x", "y", "readback_mismatch"]),
                         self.zero_attention(readback_mismatch=2, unknown=2))

    def test_dry_run_guard_holds_and_test_book(self):
        self.put(approved())
        self.put(approved(row_id="consign-ex000002", body=payload(check_result="MISMATCH")))
        code, _out, line = self.run_main()
        status = self.status()
        self.assertEqual((code, line, status["result"], status["book_live"], status["dry_run"]), (ap.EXIT_OK, "written", "ok", False, True))
        self.assertEqual(status["rows"], {"held_auto": 0, "held_new_tick": 0, "waiting_login": 0, "posted_24h": 0, "dry_run": 2})
        self.posting(creditor_code="400-X999")  # creditor not found: a guard hold
        self.run_main()
        self.assertEqual(self.status()["rows"]["held_auto"], 2)

    def test_stopped_locked_and_failed_runs_still_leave_a_status(self):
        state = self.tmp / "state"
        state.mkdir()
        (state / "STOP").write_text("", encoding="utf-8")
        code, _out, line = self.run_main()
        status = self.status()
        self.assertEqual((code, line, status["result"], status["exit"]), (ap.EXIT_STOPPED, "written", "stopped", 3))
        self.assertIsNotNone(status["rows"])
        (state / "STOP").unlink()
        with ap.run_lock(state):
            code, _out, line = self.run_main()
        status = self.status()
        self.assertEqual((code, line, status["result"], status["exit"], status["rows"], status["login_hold"]),
                         (ap.EXIT_LOCKED, "written", "locked", 4, None, None))
        self.assertEqual(status["attention"], self.zero_attention())
        # a run that fails inside (an SQL read refused): the ledger is read, so the rows are there
        self.book.creditor_active = lambda code: (_ for _ in ()).throw(ap.PosterError("sql_query_failed"))
        self.posting()
        self.put(approved())
        code, out, line = self.run_main()
        status = self.status()
        self.assertEqual((code, line, status["result"], status["exit"]), (ap.EXIT_ATTENTION, "written", "failed", 2))
        self.assertEqual(status["attention"], self.zero_attention(run_failed=1, unknown=1))
        self.assertIsNotNone(status["rows"])
        # an audit with a partial last line: the run stops before reading the ledger
        with open(state / "audit.jsonl", "ab") as handle:
            handle.write(b'{"partial"')
        code, out, line = self.run_main()
        status = self.status()
        self.assertEqual((code, out["error"], line, status["result"], status["rows"]), (ap.EXIT_ATTENTION, "audit_tail_invalid", "written", "failed", None))
        self.assertEqual(status["attention"], self.zero_attention(run_failed=1, unknown=1))

    def test_an_unexpected_error_leaves_a_failed_status_and_is_raised_as_before(self):
        self.posting()
        self.put(approved())
        self.book.creditor_active = lambda code: (_ for _ in ()).throw(RuntimeError("example driver error"))
        with self.assertRaises(RuntimeError):
            self.run_main()
        status = self.status()
        # The run had read the ledger, so its rows are there; the error's own text never is.
        self.assertEqual((status["result"], status["exit"]), ("failed", 1))
        self.assertEqual(status["rows"], {"held_auto": 0, "held_new_tick": 0, "waiting_login": 0, "posted_24h": 0, "dry_run": 0})
        self.assertEqual(status["attention"], self.zero_attention(run_failed=1, unknown=1))
        self.assertNotIn("example driver error", json.dumps(status))

    def test_a_status_folder_that_cannot_be_used_never_changes_the_run(self):
        self.posting()
        self.put(approved())
        state = self.tmp / "state"
        (state / "health").mkdir(parents=True)
        a_file = self.tmp / "a-file.txt"
        a_file.write_text("x", encoding="utf-8")
        cases = {
            "missing": self.tmp / "missing",
            "relative": Path("relative-status-folder"),
            "a file": a_file,
            "the state folder": state,
            "inside the state folder": state / "health",
            "the queue folder": self.tmp / "queue",
            "inside the queue folder": self.tmp / "queue" / "results",
        }
        for name, folder in cases.items():
            with self.subTest(name=name):
                code, out, line = self.run_main(status_dir=folder)
                self.assertEqual((code, out["ok"], line), (ap.EXIT_OK, True, "status_dir_invalid"))
                self.assertFalse(any(p.name.startswith(ap.STATUS_NAME) for p in self.tmp.rglob("*")))
        # a write that fails (the writer's temp name is taken by a folder)
        (self.status_dir / (".%s.%s.tmp" % (ap.STATUS_NAME, ap.WRITE_TAG))).mkdir()
        code, out, line = self.run_main()
        self.assertEqual((code, out["ok"], line), (ap.EXIT_OK, True, "write_failed"))
        self.assertFalse((self.status_dir / ap.STATUS_NAME).exists())
        # without --status-dir nothing is written and no status line is printed
        code, _out, line = self.run_main(status_dir=False)
        self.assertEqual((code, line), (ap.EXIT_OK, None))

    def test_an_unexpected_error_still_counts_in_the_next_runs_24h_attention(self):
        # G2 F2: a run that crashed leaves a run_failed and a run_end, so the clean runs after it keep showing it.
        self.posting()
        self.put(approved())
        self.book.creditor_active = lambda code: (_ for _ in ()).throw(RuntimeError("example driver error"))
        self.now = at(10, 10, 5)
        with self.assertRaises(RuntimeError):
            self.run_main()
        self.assertEqual(self.status()["attention"]["run_failed"], 1)
        del self.book.creditor_active
        self.now = at(10, 10, 20)
        code, _out, line = self.run_main()
        status = self.status()
        self.assertEqual((code, line, status["result"]), (ap.EXIT_OK, "written", "ok"))
        self.assertEqual(status["attention"], self.zero_attention(run_failed=1, unknown=1))
        failed = [e for e in map(json.loads, (self.tmp / "state" / "audit.jsonl").read_text(encoding="utf-8").splitlines())
                  if e["event"] in ("run_failed", "run_end")][:2]
        self.assertEqual([(e["event"], e.get("reason")) for e in failed], [("run_failed", "unexpected_error"), ("run_end", None)])

    def test_a_writer_that_cannot_load_gives_internal_error_and_never_changes_the_run(self):
        # G2 F3: the status file's last catch. No approvals, so only the status file needs the writer.
        with mock.patch.object(ap, "drive_writer", side_effect=ImportError("writer")):
            code, out, line = self.run_main()
        self.assertEqual((code, out["ok"], line), (ap.EXIT_OK, True, "internal_error"))
        self.assertFalse((self.status_dir / ap.STATUS_NAME).exists())

    def test_status_dir_goes_with_run_only(self):
        for command in ("status", "check-config", "counts"):
            with self.subTest(command=command):
                code, out, line = self.run_main(command=command)
                self.assertEqual((code, out, line), (ap.EXIT_USAGE, {"ok": False, "error": "status_dir_run_only"}, None))

    def test_fixture_and_contract(self):
        fixture = json.loads(STATUS_FIXTURE.read_text(encoding="utf-8"))
        ap.check_status(fixture)
        self.assertEqual(list(fixture), list(ap.STATUS_KEYS))
        bad = {
            "extra key": dict(fixture, extra=1),
            "result does not match exit": dict(fixture, result="ok"),
            "ok without rows": dict(fixture, result="ok", exit=0, rows=None),
            "hold without rows": dict(fixture, result="failed", attention=dict(fixture["attention"], run_failed=1), rows=None),
            "failed without run_failed": dict(fixture, result="failed"),
            "a code missing": dict(fixture, attention={k: v for k, v in fixture["attention"].items() if k != "unknown"}),
            "a negative count": dict(fixture, rows=dict(fixture["rows"], posted_24h=-1)),
            "a bool count": dict(fixture, rows=dict(fixture["rows"], dry_run=True)),
            "not SGT": dict(fixture, finished_at="2027-01-10T06:21:07+00:00"),
            "a row id in the hold": dict(fixture, login_hold={"since": "consign-ex000001", "night_failures": 0}),
        }
        for name, value in bad.items():
            with self.subTest(name=name):
                with self.assertRaises(ap.PosterError):
                    ap.check_status(value)


if __name__ == "__main__":
    unittest.main()
