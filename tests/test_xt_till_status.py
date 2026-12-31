"""#355 slice S1: the XT till status tool ``xb_xt_till_status``.

No AutoCount, Shopify, PowerShell or network. The engine runs against
``FakeShopify`` (XT codes as the tool parses them; the real Shopify client is
also run over ``FakeTransport`` with Shopify's documented 2026-10 shapes) and
``FakeBook`` (rows in the shape the pinned SQL returns). The link ledgers are
injected as plain lists here; the tags tool's tests cover the real readers,
which this tool calls unchanged. Fake data only: example.com, a synthetic
store, MemberNos and code numbers built in code (``XT-INV0000xx``).

Plan test numbers (G0 plan section 6, addendum r1 section 7) are named in
each test's docstring.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))

import xb_directlocal as dl  # noqa: E402
import xb_member_sync  # noqa: E402
import xb_member_type_move as tm  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402
import xb_write_proof_status  # noqa: E402
import xb_xt_till_status as xt  # noqa: E402

STORE_GID = "gid://shopify/Shop/1"
SHOP = "fake-store.synthetic.invalid"
# Tue 1 Dec 2026, 12:00 Singapore.
NOW = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 1)
SERVER_NOW = datetime(2026, 12, 1, 12, 0)  # AutoCount server local time (Singapore)
FRESH_SYNC = datetime(2026, 12, 1, 11, 50)
EXAMPLE_CONFIG = ROOT / "config" / "xt_till_status.example.json"
LIVE_EXAMPLE_CONFIG = ROOT / "config" / "xt_till_status.live.example.json"


def local(n: int) -> str:
    """Eight fake Singapore digits, built in code."""
    return "9" + f"{n:07d}"


def sg(n: int) -> str:
    return "65" + local(n)


def customer_gid(n: int) -> str:
    return f"gid://shopify/Customer/{10 ** 15 + n}"


def code_gid(n: int) -> str:
    return f"gid://shopify/DiscountCodeNode/{10 ** 12 + n}"


def code_name(n: int, suffix: str = "") -> str:
    return f"XT-INV{n:06d}{suffix}"


def make_code(n: int, *, phone_n: int | None = None, created=date(2026, 11, 1), ends=date(2027, 11, 1), limit=3, online=0,
              status="ACTIVE", problem=None, customer_n: int | None = None, name: str | None = None,
              code_phone: str | None = None, code_phone_invalid: bool = False) -> xt.XtCode:
    """``code_phone``: #355 no-phone slice S2, the traveller phone the XT
    codes workflow stores on the code (metafield ``xb_xt.traveller_phone``)."""
    code = xt.XtCode(code_gid(n), name or code_name(n), status, created, ends, limit, online, customer_gid(customer_n or n),
                     None if phone_n is None else "+" + sg(phone_n), problem)
    if code_phone is not None or code_phone_invalid:
        code = dataclasses.replace(code, code_phone=code_phone, code_phone_invalid=code_phone_invalid)
    return code


def raw_config(root: Path, sync_root: Path, core_root: Path, **overrides) -> dict:
    value = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    value.pop("_comment", None)
    value.update({"state_root": str(root), "member_sync_state_root": str(sync_root), "member_core_state_root": str(core_root)})
    value.update(overrides)
    return value


class FakeShopify:
    """The client surface the engine uses, over in-memory codes. ``write``
    applies a DONE write to the stored code, as Shopify would."""

    def __init__(self):
        self.store: dict[str, xt.XtCode] = {}
        self.writes: list[tuple[str, str, int | None]] = []
        self.fail_read: str | None = None
        self.answer: tuple[str, str | None] | None = None
        self.raise_on_write: Exception | None = None
        self.complete = True
        self.scope = "customer_write"

    def add(self, code: xt.XtCode) -> xt.XtCode:
        self.store[code.gid] = code
        return code

    def verify_session(self, *, store_gid):
        assert store_gid == STORE_GID
        if self.fail_read:
            raise direct.ShopifyDirectError(self.fail_read)
        return self.scope

    def codes(self, max_pages):
        if self.fail_read:
            raise direct.ShopifyDirectError(self.fail_read)
        return dict(self.store), self.complete

    def write(self, op, gid, value=None):
        xt.check_write(op, gid, value)
        self.writes.append((op, gid, value))
        if self.raise_on_write is not None:
            raise self.raise_on_write
        state, code = self.answer or (xt.DONE, None)
        if state == xt.DONE:
            old = self.store[gid]
            # As read again: the customer's tags are not carried (S1 shape); every other field is.
            self.store[gid] = dataclasses.replace(old, status="EXPIRED" if op == "close" else old.status,
                                                  usage_limit=value if op == "limit" else old.usage_limit, customer_tags=None)
        return state, code


def ring(day: date, rung: datetime | None | bool) -> datetime | None:
    """A receipt's ``CreatedTime``: noon on its ring day unless given (None: missing)."""
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=12) if rung is True else rung


def in_read_window(row: dict, start_at: datetime, end_at: datetime) -> bool:
    """The pinned receipt WHERE: the ring time in the window, or no ring time
    and the POS day in the window (read so it is counted as missing)."""
    if row["CreatedTime"] is not None:
        return start_at <= row["CreatedTime"] < end_at
    return start_at <= row["DocDate"] < end_at


class FakeBook:
    """Rows in the pinned SQL's shapes; ``calls`` records each read. A
    receipt's ``day`` is the day it was rung at the till (``CreatedTime``);
    ``doc_day`` is the till's POS day (``DocDate``), the same unless given
    (#355: a counter left open keeps an older POS day). #508: each receipt
    has a receipt number (``DocNo``, fake ``R`` + 6 digits unless given);
    ``extra`` records the reads by receipt key and by receipt number, made
    only when the engine asks for them."""

    def __init__(self):
        self.members: dict[str, str] = {}
        self.receipts: list[dict] = []
        self.remarks: list[dict] = []
        self.sync = [{"Location": "OUT01", "LastSyncTime": FRESH_SYNC}, {"Location": "OUT02", "LastSyncTime": FRESH_SYNC}]
        self.clock = SERVER_NOW
        self.calls: list[tuple] = []
        self.extra: list[dict] = []
        self.fail: Exception | None = None
        self.doc = 0

    def __call__(self, numbers, start, end, **extra):
        self.calls.append((tuple(numbers), start, end))
        if extra:
            self.extra.append(extra)
        if self.fail is not None:
            raise self.fail
        keys = {n.strip().casefold() for n in numbers}
        members = [{"MemberNo": no, "MemberType": t} for no, t in self.members.items() if no.strip().casefold() in keys]
        found = {m["MemberNo"].strip().casefold() for m in members}
        start_at, end_at = datetime.combine(start, datetime.min.time()), datetime.combine(end, datetime.min.time())
        receipts = [r for r in self.receipts if r["MemberNo"] is not None and r["MemberNo"].strip().casefold() in found
                    and in_read_window(r, start_at, end_at)]
        remarks = [r for r in self.remarks if in_read_window(r, start_at, end_at)]
        doc_keys, doc_no = set(extra.get("doc_keys") or ()), extra.get("doc_no")
        added = [self._row(r) for r in self.receipts if r["DocKey"] in doc_keys]
        named = [self._row(r) for r in self.receipts if doc_no is not None and r["DocNo"].strip().casefold() == doc_no.strip().casefold()]
        return {"clock": self.clock, "sync": self.sync, "members": members, "receipts": [self._row(r) for r in receipts], "remarks": remarks,
                "added": added, "named": named}

    @staticmethod
    def _row(row: dict) -> dict:
        """As the pinned receipt reads return it: no ``DocNo`` column."""
        return {k: v for k, v in row.items() if k != "DocNo"}

    def receipt(self, member_no, day: date, *, discount="15.00%", cancelled="F", positive=1, lines=1, doc_day=None, rung=True,
                doc_no: str | None = None) -> int:
        self.doc += 1
        for _ in range(lines):
            self.receipts.append({"DocKey": self.doc, "DocNo": doc_no or self.doc_no(self.doc),
                                  "DocDate": datetime.combine(doc_day or day, datetime.min.time()),
                                  "CreatedTime": ring(day, rung), "Cancelled": cancelled,
                                  "IsPositive": positive, "MemberNo": member_no, "Discount": discount})
        return self.doc

    @staticmethod
    def doc_no(doc_key: int) -> str:
        return f"R{doc_key:06d}"

    def void(self, doc_key: int) -> None:
        for row in self.receipts:
            if row["DocKey"] == doc_key:
                row["Cancelled"] = "T"

    def remark(self, text, day: date, *, doc_key=None, cancelled="F", positive=1, doc_day=None, rung=True) -> int:
        if doc_key is None:
            self.doc += 1
            doc_key = self.doc
        self.remarks.append({"DocKey": doc_key, "DocDate": datetime.combine(doc_day or day, datetime.min.time()),
                             "CreatedTime": ring(day, rung), "Cancelled": cancelled, "IsPositive": positive, "RemarkCode": text})
        return doc_key


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-xt-till-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.root = self.temp / "state"
        self.sync_root = self.temp / "sync"
        self.core_root = self.temp / "core"
        for path in (self.root, self.sync_root, self.core_root):
            path.mkdir()
        self.now = NOW
        self.shopify = FakeShopify()
        self.book = FakeBook()
        self.sync_links: list[tuple[str, str]] = []
        self.claims: list[tuple[str, str]] = []
        self.voided: list[tuple[str, str]] = []
        self.ledgers: list[xt.XtLedger] = []

    def tearDown(self):
        for ledger in self.ledgers:
            try:
                ledger.close()
            except Exception:  # noqa: BLE001
                pass

    def cfg(self, **overrides) -> xt.XtConfig:
        return xt.parse_config(raw_config(self.root, self.sync_root, self.core_root, **overrides))

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def ledger(self, config=None) -> xt.XtLedger:
        ledger = xt.XtLedger(self.root, clock=lambda: self.now)
        self.ledgers.append(ledger)
        ledger.init_meta(config or self.cfg())
        return ledger

    def engine(self, config=None, ledger=None) -> xt.XtEngine:
        config = config or self.cfg()
        ledger = ledger or (self.ledgers[0] if self.ledgers else self.ledger(config))
        return xt.XtEngine(config, ledger, shopify=self.shopify, book=self.book,
                           inputs=lambda: (list(self.sync_links), list(self.claims), list(self.voided)))

    def run_engine(self, *, apply=False, **overrides) -> dict:
        config = self.cfg(shopify_write_enabled=True, **overrides) if apply else self.cfg(**overrides)
        result = self.engine(config).run(apply=apply)
        self.assert_private(result)
        return result

    def guest_code(self, n=1, *, member_type="GUEST", link=True, **kw) -> tuple[xt.XtCode, str]:
        member_no = sg(n)
        self.book.members[member_no] = member_type
        if link:
            self.sync_links.append((customer_gid(n), member_no))
        return self.shopify.add(make_code(n, **kw)), member_no

    def assert_private(self, result: dict) -> None:
        """Outputs carry codes, counts, code names and masked MemberNos only."""
        text = json.dumps(result, default=str)
        for member_no in self.book.members:
            self.assertNotIn(member_no.strip(), text)
        for code in self.shopify.store.values():
            self.assertNotIn(code.customer_gid or "-", text)
            if code.phone:
                self.assertNotIn(code.phone, text)
            if getattr(code, "code_phone", None):
                self.assertNotIn(code.code_phone, text)
                self.assertNotIn(code.code_phone[2:], text)


# --------------------------------------------------------------------------
# Configuration and the names-as-settings rule (r2 section 2)
# --------------------------------------------------------------------------

class ConfigTests(Base):
    def test_example_configs_parse_with_every_switch_off(self):
        for path in (EXAMPLE_CONFIG, LIVE_EXAMPLE_CONFIG):
            value = json.loads(path.read_text(encoding="utf-8"))
            value.pop("_comment", None)
            config = xt.parse_config(value)
            self.assertFalse(config.shopify_write_enabled, path.name)
            for key in xt.S2_SWITCHES:
                self.assertIs(value[key], False, (path.name, key))
            self.assertFalse(config.alert["webhook_enabled"], path.name)
        live = json.loads(LIVE_EXAMPLE_CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(live["autocount_book"], "AED_XBOUNDARIES")

    def test_g2_m3_live_example_state_roots_are_plain_ascii_paths(self):
        """G2 round 1 M3: the three roots once held a superscript where a
        backslash-x belonged, so a copied config failed every run."""
        live = json.loads(LIVE_EXAMPLE_CONFIG.read_text(encoding="utf-8"))
        expected = {"state_root": r"C:\XB\xb355-xt-till-status-live", "member_sync_state_root": r"C:\XB\xb155-member-sync-live",
                    "member_core_state_root": r"C:\XB\xb268-member-benefits-live"}
        self.assertEqual({key: live[key] for key in expected}, expected)
        for path in (EXAMPLE_CONFIG, LIVE_EXAMPLE_CONFIG):
            self.assertTrue(path.read_bytes().isascii(), path.name)
            for key in expected:
                value = json.loads(path.read_text(encoding="utf-8"))[key]
                self.assertRegex(value, r"\AC:\\XB\\xb[0-9]{3}-[a-z-]+\Z", (path.name, key))

    def test_s2_switch_rules(self):
        """r2 5: creates need the moves; the tag switch stands alone. Both
        dependency flags are gone: S3's member core readiness row holds each
        move instead (tests.test_xt_till_moves), and S4's sign-up sync link
        is a live step before create_enabled (runbook S2-L6)."""
        self.assertFalse(hasattr(xt, "AC2_WRITES_NEED_S3") or hasattr(xt, "CREATES_NEED_S4"))
        self.assertTrue(self.cfg(ac2_write_enabled=True).ac2_write_enabled)
        self.assertEqual(self.code(lambda: self.cfg(create_enabled=True)), "xt_config_create_needs_ac2_write")
        self.assertTrue(self.cfg(tag_write_enabled=True).tag_write_enabled)
        for key in xt.S2_SWITCHES:
            self.assertEqual(self.code(lambda: self.cfg(**{key: "yes"})), f"xt_config_{key}_invalid")
        self.assertTrue(self.cfg(ac2_write_enabled=True, create_enabled=True).create_enabled)

    def test_live_book_ac2_writes_need_lock_credential_and_login_mode(self):
        """As the removals tool: the shared lock root, the live Credential
        Manager target and a login mode, before any AutoCount write."""
        live = {"autocount_book": "AED_XBOUNDARIES"}
        self.assertEqual(self.code(lambda: self.cfg(ac2_write_enabled=True, **live)), "xt_config_type_move_state_root_required")
        move = {"type_move_state_root": str(self.temp / "move")}
        self.assertEqual(self.code(lambda: self.cfg(ac2_write_enabled=True, **live, **move)), "xt_config_ac2_credential_target_live_required")
        cred = {"ac2_credential_target": "XB-AC2-MemberSync"}
        self.assertEqual(self.code(lambda: self.cfg(ac2_write_enabled=True, **live, **move, **cred)), "xt_config_ac2_login_mode_live_required")
        self.assertEqual(self.code(lambda: self.cfg(ac2_write_enabled=True, ac2_login_mode="dedicated", **live, **move, **cred)),
                         "xt_config_ac2_refused_user_ids_live_required")
        config = self.cfg(ac2_write_enabled=True, ac2_login_mode="owner_shared", **live, **move, **cred)
        self.assertEqual(config.summary()["s2_switches"], {"ac2_write_enabled": True, "create_enabled": False, "tag_write_enabled": False})
        self.assertEqual(self.code(lambda: self.cfg(ac2_credential_target="XB-AC2-MemberSync")), "xt_config_ac2_credential_target_live_only")
        self.assertEqual(self.code(lambda: self.cfg(ac2_login_mode="shared")), "xt_config_ac2_login_mode_invalid")
        self.assertEqual(self.code(lambda: self.cfg(ac2_login_mode="owner_shared", ac2_refused_user_ids=["OWNER1"])),
                         "xt_config_ac2_refused_user_ids_owner_shared_refused")
        for key, bad in (("write_deadline_seconds", 10), ("max_creates_per_run", 0), ("max_moves_per_day", 500), ("surge_stop_count", True)):
            self.assertEqual(self.code(lambda: self.cfg(**{key: bad})), f"xt_config_{key}_invalid")
        # The type-move lock root is never this tool's own root.
        with mock.patch.object(xt.dl, "verify_private_state", lambda root: None),                 mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.temp / "elsewhere")}):
            self.assertEqual(xt.state_root(self.cfg(type_move_state_root=str(self.temp / "move"))), self.root.resolve())
            self.assertEqual(self.code(lambda: xt.state_root(self.cfg(type_move_state_root=str(self.root)))), "xt_state_root_shared")

    def test_type_name_rules(self):
        for bad in ("MEMBER", "member", "Guest", "DEFAULT", "", "has space", "x" * 21, "-lead", 7):
            self.assertEqual(self.code(lambda: self.cfg(xt_member_type=bad)), "xt_config_xt_member_type_invalid", bad)
        self.assertEqual(self.cfg(xt_member_type="TRAVEL1").xt_member_type, "TRAVEL1")

    def test_tag_name_rules(self):
        for bad in ("member-qualified", "Member-Qualified", "member_bday_month", "member-mg", "x-trekkers", "xtrekkers", "UPPER", "a b", ""):
            self.assertEqual(self.code(lambda: self.cfg(shopify_customer_tag=bad)), "xt_config_shopify_customer_tag_invalid", bad)

    def test_names_have_no_default_and_live_only_in_configs(self):
        """r2 2: the type and tag placeholders appear in no Python, PowerShell
        or SQL text: only the example configs, their docs and the tests."""
        value = raw_config(self.root, self.sync_root, self.core_root)
        for key in ("xt_member_type", "shopify_customer_tag"):
            missing = dict(value)
            del missing[key]
            self.assertEqual(self.code(lambda: xt.parse_config(missing)), "xt_config_keys_invalid")
        example = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
        placeholders = (example["xt_member_type"], example["shopify_customer_tag"])
        self.assertEqual(placeholders, ("TREKKERS", "trekkers-trip"))  # owner inputs (1 Dec 2026)
        # A whole-name match: the code's own "X-Trekkers" discount tag is not the type name.
        patterns = [re.compile(r"(?<![A-Za-z0-9-])%s(?![A-Za-z0-9-])" % re.escape(name), re.IGNORECASE) for name in placeholders]
        texts = {path.name: path.read_text(encoding="utf-8")
                 for path in (ROOT / "directlocal" / "xb_xt_till_status.py", ROOT / "directlocal" / "xb_xt_till_moves.py",
                              ROOT / "scripts" / "install_xt_till_status_task.ps1", ROOT / "scripts" / "ac2_xt_till_status.ps1",
                              ROOT / "scripts" / "ac2_xt_till_status_bridge.ps1")}
        texts.update(xt.all_query_texts("Remark"))
        for where, text in texts.items():
            for pattern in patterns:
                self.assertIsNone(pattern.search(text), (where, pattern.pattern))

    def test_type_name_no_longer_than_the_membertype_column(self):
        self.assertEqual(self.code(lambda: self.cfg(xt_member_type="TREKKERS", xt_member_type_max_length=7)), "xt_config_xt_member_type_too_long")
        self.assertEqual(self.cfg(xt_member_type="TREKKERS", xt_member_type_max_length=8).xt_member_type, "TREKKERS")
        for bad in (0, 21, True, "10", None):
            self.assertEqual(self.code(lambda: self.cfg(xt_member_type_max_length=bad)), "xt_config_xt_member_type_max_length_invalid", bad)

    def test_no_token_cache_on_disk(self):
        shopify = dict(raw_config(self.root, self.sync_root, self.core_root)["shopify"], token_cache="dpapi_current_user")
        self.assertEqual(self.code(lambda: self.cfg(shopify=shopify)), "xt_config_shopify_token_cache_not_used")
        source = (ROOT / "directlocal" / "xb_xt_till_status.py").read_text(encoding="utf-8")
        for word in ("TokenCache", "self.cache", "DpapiProtector", "cache_path"):
            self.assertNotIn(word, source)

    def test_sql_block(self):
        base = raw_config(self.root, self.sync_root, self.core_root)["sql"]
        self.assertEqual(self.code(lambda: self.cfg(sql={**base, "sql_login": "SA "})), "xt_config_sql_login_sa_refused")
        self.assertEqual(self.code(lambda: self.cfg(sql={**base, "remark_column": "Remark;DROP"})), "xt_config_sql_remark_column_invalid")
        self.assertEqual(self.code(lambda: self.cfg(sql={**base, "extra": 1})), "xt_config_sql_keys_invalid")
        self.assertEqual(self.code(lambda: self.cfg(sql={**base, "allowed_databases": ["OTHER"]})), "xt_config_sql_allowed_databases_invalid")
        windows = {**base, "auth_mode": "windows_integrated", "sql_login": None, "credential_target": None}
        self.assertEqual(self.cfg(sql=windows).sql["auth_mode"], "windows_integrated")

    def test_other_bounds_and_keys(self):
        self.assertEqual(self.code(lambda: self.cfg(max_code_writes_per_run=0)), "xt_config_max_code_writes_per_run_invalid")
        self.assertEqual(self.code(lambda: self.cfg(member_rates=[0])), "xt_config_member_rates_invalid")
        self.assertEqual(self.code(lambda: self.cfg(outlets=[])), "xt_config_outlets_invalid")
        self.assertEqual(self.code(lambda: self.cfg(shopify_write_enabled="yes")), "xt_config_shopify_write_enabled_invalid")
        self.assertEqual(self.code(lambda: self.cfg(unknown=1)), "xt_config_keys_invalid")
        self.assertEqual(self.code(lambda: self.cfg(schema="xb.directlocal.member_tags.config.v1")), "xt_config_is_other_tool")
        alert = dict(raw_config(self.root, self.sync_root, self.core_root)["alert"], webhook_enabled=True)
        self.assertEqual(self.code(lambda: self.cfg(alert=alert)), "xt_config_alert_invalid")

    def test_summary_names_no_server_login_or_url(self):
        summary = self.cfg().summary()
        text = json.dumps(summary)
        sql = self.cfg().sql
        for value in (sql["server"], sql["sql_login"], sql["credential_target"], sql["expected_database"]):
            self.assertNotIn(value, text)
        self.assertEqual(summary["shopify_write_enabled"], False)


# --------------------------------------------------------------------------
# Pinned texts (T21) and the no-customer-write rule
# --------------------------------------------------------------------------

class PinnedTextTests(unittest.TestCase):
    PINNED = {
        "identity": "5429df38941a267a8ece8d3c8e3a6b4b9543974ee4e11d13d0386b1d17ba36f6",
        "clock": "a314ef8734a87477c596f0042636e5b70d9eab5562c8baa331eb061280bce6af",
        "sync": "b0b93832f16f5fd1c3bb1e08c3068a628ca37f3170501a2e2d150526951c7440",
        "members": "8e3b67c7c6d02fab6ee43a51c41c95d0521a8754e3a1f2b26386ff6054ec2e6d",
        "receipts": "b79fa3450d5d6bcdbdb6fb455317443d986279dbe133bdc31c133d5aebe64d7b",
        "remark": "2bbd68c93b1d1ed56ef6c415f41022cb65865ae99429f9fa512f0168f4b159b1",
        # #508: the receipts added by hand (by key) and a receipt being added (by number).
        "added_receipts": "10e9c422544a931cc44ec9ce921ef57d751b9204fca420113b012b118d056c0b",
        "named_receipt": "93cf1847f08febddfb9352c014e42c19034ba1a102a1a76092d5db5c83be2f3f",
    }
    # Before #355 slice B (DocDate window and day); never again.
    DOCDATE_PINNED = {
        "receipts": "d8053ae16990b0fed46039e6a55b3b57450b673899df2706646a038f8fa1c2ed",
        "remark": "c9528bb19d3ee2fda61d3f346eb18956183c1939df78e0ec674ef39c8387f0a2",
    }

    def test_b3_receipt_reads_filter_and_date_on_the_ring_time(self):
        hashes = xt.queries_sha256("Remarks")
        for name, old in self.DOCDATE_PINNED.items():
            self.assertNotEqual(hashes[name], old, name)
        window = "(p.CreatedTime >= ? AND p.CreatedTime < ?) OR (p.CreatedTime IS NULL AND p.DocDate >= ? AND p.DocDate < ?)"
        for text in (xt.RECEIPTS_QUERY, xt.remark_query("Remarks")):
            self.assertIn("SELECT p.DocKey, p.CreatedTime, p.Cancelled", text)
            self.assertIn("WHERE (%s) AND " % window, text)
            self.assertNotIn("DocDate", text.split(" FROM ")[0])  # the POS day is never the receipt's day
        self.assertEqual(xt.RECEIPTS_QUERY.count("?"), 4 + xt.MEMBER_BATCH)
        self.assertEqual(xt.remark_query("Remarks").count("?"), 4)

    def test_b3_reader_sends_the_window_twice_then_the_batch(self):
        """The real SQL session, over a recording connection: each text gets
        exactly as many parameters as it has ``?``, window first."""

        class Cursor:
            description = [("DocKey",), ("CreatedTime",)]

            def __init__(self, sent):
                self.sent = sent

            def execute(self, sql, *params):
                self.sent.append((sql, params))

            def fetchall(self):
                return []

        class Connection:
            timeout = None

            def __init__(self):
                self.sent = []

            def cursor(self):
                return Cursor(self.sent)

        root = Path(tempfile.mkdtemp(prefix="xb-xt-sql-"))
        self.addCleanup(shutil.rmtree, root, True)
        sql = dict(raw_config(root, root, root)["sql"], remark_column="Remarks")
        config = xt.parse_config(raw_config(root, root, root, sql=sql))
        connection = Connection()
        session = xt.SqlSession(connection, config, RuntimeError)
        start, end = datetime(2026, 11, 1), datetime(2026, 12, 2)
        session.read_receipts(start, end, [sg(1)])
        session.read_remarks(start, end)
        (receipts_sql, receipts_params), (remark_sql, remark_params) = connection.sent[-2:]
        self.assertEqual((receipts_sql, remark_sql), (xt.RECEIPTS_QUERY, xt.remark_query("Remarks")))
        self.assertEqual(receipts_params[:5], (start, end, start, end, sg(1)))
        self.assertEqual(len(receipts_params), receipts_sql.count("?"))
        self.assertEqual(remark_params, (start, end, start, end))

    def test_sql_texts_are_pinned_single_read_only_selects(self):
        """T21: every text is one read-only SELECT (the POS check's guard) and hash-pinned."""
        self.assertEqual(xt.queries_sha256("Remarks"), self.PINNED)
        for column in (None,) + xt.REMARK_COLUMNS:
            for text in xt.all_query_texts(column).values():
                xt.pos.assert_read_only(text)
        with self.assertRaises(dl.DirectLocalError):
            xt.remark_query("Remark] FROM dbo.Member --")

    def test_member_and_receipt_reads_take_no_personal_column(self):
        for text in (xt.MEMBERS_QUERY, xt.RECEIPTS_QUERY, xt.remark_query("Remark")):
            for column in ("Name", "Phone", "Mobile", "Email", "Address", "FinalTotal >", "Amount"):
                if column == "FinalTotal >":
                    continue
                self.assertNotRegex(text, rf"\b{column}\b")
        self.assertIn("CASE WHEN p.Total > 0 THEN 1 ELSE 0 END", xt.RECEIPTS_QUERY)  # V-XT0: Pos.Total
        self.assertIn("SUBSTRING(p.[Remarks], PATINDEX", xt.remark_query("Remarks"))  # V-XT0: Pos.Remarks
        self.assertEqual(xt.MEMBERS_QUERY.count("?"), xt.MEMBER_BATCH)

    def test_only_two_code_and_two_tag_mutations_and_no_other_customer_write(self):
        """r2 4 and 5: the code mutations, and (S2) tagsAdd / tagsRemove with
        one tag; no customer create, update or delete, no metafield."""
        import xb_xt_till_moves as mv
        self.assertEqual(set(xt.MUTATIONS), {"limit", "close"})
        texts = " ".join(xt.MUTATION_TEXTS)
        for word in ("customer", "tagsAdd", "tagsRemove", "metafieldsSet", "Delete", "Create", "discountCodeActivate", "endsAt"):
            self.assertNotIn(word.casefold(), texts.casefold(), word)
        self.assertEqual(set(mv.TAG_MUTATIONS), {"add", "remove"})
        sources = {name: (ROOT / "directlocal" / name).read_text(encoding="utf-8") for name in ("xb_xt_till_status.py", "xb_xt_till_moves.py")}
        self.assertEqual(re.findall(r'"""mutation\s+(\w+)', sources["xb_xt_till_status.py"]), ["XbXtTillLimit", "XbXtTillClose"])
        self.assertEqual(re.findall(r'"""mutation\s+(\w+)', sources["xb_xt_till_moves.py"]), ["XbXtTillTagAdd", "XbXtTillTagRemove"])
        for text in sources.values():
            for word in ("customerUpdate", "customerCreate", "customerDelete", "metafieldsSet", "discountCodeActivate"):
                self.assertNotIn(word, text)
            self.assertNotRegex(text, r"\.SaveMember\(")  # the AutoCount write is only in the PowerShell child
        # #355 no-phone S2 adds one read: the codes query with the code phone metafield (switch on only).
        self.assertEqual(xt.READ_QUERIES, frozenset({direct.SESSION_QUERY, xt.CODES_QUERY, xt.CODES_QUERY_WITH_PHONE, mv.CUSTOMER_QUERY}))
        self.assertIn("customers { id tags defaultPhoneNumber", xt.CODES_QUERY)

    def test_write_variables_checked_before_anything(self):
        for op, gid, value in (("limit", code_gid(1), 0), ("limit", code_gid(1), 4), ("limit", code_gid(1), True), ("limit", "gid://shopify/Customer/1", 2),
                               ("close", code_gid(1), 2), ("delete", code_gid(1), None)):
            with self.assertRaises(dl.DirectLocalError):
                xt.check_write(op, gid, value)
        xt.check_write("limit", code_gid(1), 1)
        xt.check_write("close", code_gid(1), None)


# --------------------------------------------------------------------------
# Counting (pure): T1-T6, T19, T25
# --------------------------------------------------------------------------

class CountingTests(unittest.TestCase):
    RATES = (Decimal("15"),)

    def setUp(self):
        self.book = FakeBook()
        self.code = make_code(1)
        self.person = xt.Traveller(sg(1), "GUEST", xt.MemberDays(), "matched")

    def count(self, codes=None, people=None):
        codes = codes or [self.code]
        people = people or {self.code.gid: self.person}
        return xt.count_uses(codes, people, xt.group_receipts(self.book.receipts, self.book.remarks), self.RATES)

    def test_t1_member_no_and_15_percent_is_one_use_however_many_lines(self):
        self.book.receipt(sg(1), date(2026, 11, 20), lines=3)
        self.book.receipt(sg(1), date(2026, 11, 21), discount="15%")
        self.assertEqual(self.count(), {self.code.gid: 2})

    def test_t2_cancelled_zero_and_return_receipts_are_not_uses(self):
        self.book.receipt(sg(1), date(2026, 11, 20), cancelled="T")
        self.book.receipt(sg(1), date(2026, 11, 20), positive=0)
        self.book.receipt(sg(1), date(2026, 11, 20), cancelled=None)
        self.assertEqual(self.count(), {self.code.gid: 0})

    def test_no_member_rate_line_or_another_rate_is_not_a_use(self):
        self.book.receipt(sg(1), date(2026, 11, 20), discount=None)
        self.book.receipt(sg(1), date(2026, 11, 20), discount="10%")
        self.book.receipt(sg(1), date(2026, 11, 20), discount="15 off")
        self.assertEqual(self.count(), {self.code.gid: 0})

    def test_t3_remark_code_counts_without_member_no(self):
        self.book.remark(code_name(1) + " paid", date(2026, 11, 20))
        self.book.remark(code_name(1).lower(), date(2026, 11, 21))
        self.assertEqual(self.count(people={self.code.gid: xt.Traveller(None, None, xt.MemberDays(), "no_till_record")}), {self.code.gid: 2})

    def test_remark_token_must_be_the_whole_code(self):
        for text in (code_name(1) + "5", code_name(1) + "-0", code_name(1) + "x", "XT-INV", code_name(11)):
            self.book.remark(text, date(2026, 11, 20))
        self.assertEqual(self.count(), {self.code.gid: 0})

    def test_t4_remark_and_member_on_one_receipt_is_one_use(self):
        doc = self.book.receipt(sg(1), date(2026, 11, 20))
        self.book.remark(code_name(1), date(2026, 11, 20), doc_key=doc)
        self.assertEqual(self.count(), {self.code.gid: 1})

    def test_t5_before_creation_or_after_end_is_not_a_use(self):
        self.book.receipt(sg(1), date(2026, 10, 31))
        self.book.receipt(sg(1), date(2027, 11, 2))
        self.book.remark(code_name(1), date(2026, 10, 31))
        self.book.receipt(sg(1), date(2026, 11, 1))  # first day and last day both count
        self.book.receipt(sg(1), date(2027, 11, 1))
        self.assertEqual(self.count(), {self.code.gid: 2})

    def test_t6_member_record_receipts_are_never_xt_uses(self):
        self.book.receipt(sg(1), date(2026, 11, 20))
        member = xt.Traveller(sg(1), "MEMBER", xt.MemberDays(((date(2026, 11, 1), None),)), "member")
        self.assertEqual(self.count(people={self.code.gid: member}), {self.code.gid: 0})

    def test_became_member_counts_receipts_before_that_day_only(self):
        """T11 (S1 form): the day the tool first saw MEMBER ends (b) counting."""
        self.book.receipt(sg(1), date(2026, 11, 20))
        self.book.receipt(sg(1), date(2026, 11, 28))
        member = xt.Traveller(sg(1), "MEMBER", xt.MemberDays(((date(2026, 11, 28), None),)), "member")
        self.assertEqual(self.count(people={self.code.gid: member}), {self.code.gid: 1})

    # #355 slice B: the receipt day is the day it was rung at the till
    # (CreatedTime). DocDate is the day the till's POS counter was opened and
    # lags by up to 7 days when a counter stays open (VM read, 15 Dec 2026).
    def test_b1_use_rung_on_the_codes_first_day_with_an_older_pos_day_counts_once(self):
        self.book.receipt(sg(1), date(2026, 11, 1), doc_day=date(2026, 10, 29))
        self.assertEqual(self.count(), {self.code.gid: 1})

    def test_b1_ring_day_decides_the_codes_last_day_too(self):
        """Rung the day after the code ended on a counter opened before: not a use."""
        self.book.receipt(sg(1), date(2027, 11, 2), doc_day=date(2027, 10, 31))
        self.assertEqual(self.count(), {self.code.gid: 0})

    def test_b2_member_rate_rung_on_a_member_day_but_dated_before_is_not_a_use(self):
        """The over-count the G0 plan found: a traveller who became MEMBER on
        28 Nov and bought at the member rate on 30 Nov, on a counter opened
        25 Nov, is a member sale, never an XT use. A sale rung on 27 Nov is."""
        self.book.receipt(sg(1), date(2026, 11, 30), doc_day=date(2026, 11, 25))
        self.book.receipt(sg(1), date(2026, 11, 27), doc_day=date(2026, 11, 25))
        member = xt.Traveller(sg(1), "MEMBER", xt.MemberDays(((date(2026, 11, 28), None),)), "member")
        self.assertEqual(self.count(people={self.code.gid: member}), {self.code.gid: 1})

    def test_ring_time_is_taken_in_singapore_time(self):
        """A ring time with a time zone is read in Singapore time: 23:30 SGT
        on 31 Oct is 15:30 UTC, still before the code's first day; 00:30 SGT
        on 1 Nov (16:30 UTC on 31 Oct, POS day 31 Oct) is its first day."""
        self.book.receipt(sg(1), date(2026, 10, 31), rung=datetime(2026, 10, 31, 15, 30, tzinfo=timezone.utc))
        self.book.receipt(sg(1), date(2026, 10, 31), rung=datetime(2026, 10, 31, 16, 30, tzinfo=timezone.utc))
        self.assertEqual(self.count(), {self.code.gid: 1})

    def test_receipt_with_no_ring_time_is_never_a_use(self):
        self.book.receipt(sg(1), date(2026, 11, 20), rung=None)
        self.book.remark(code_name(1), date(2026, 11, 20), rung=None)
        receipts = xt.group_receipts(self.book.receipts, self.book.remarks)
        self.assertEqual([r["day"] for r in receipts], [None, None])
        self.assertEqual(self.count(), {self.code.gid: 0})

    def test_unknown_type_is_never_counted_by_member_no(self):
        self.book.receipt(sg(1), date(2026, 11, 20))
        other = xt.Traveller(sg(1), "OTHER", xt.MemberDays(), "type_other")
        self.assertEqual(self.count(people={self.code.gid: other}), {self.code.gid: 0})

    def test_t19_two_codes_one_person(self):
        """T19: a member-no receipt goes to the code that ends first and has uses left."""
        first = make_code(1, ends=date(2027, 1, 31), online=2)
        second = make_code(2, ends=date(2027, 6, 30), customer_n=1)
        people = {first.gid: self.person, second.gid: self.person}
        self.book.receipt(sg(1), date(2026, 11, 20))  # first has 2 online + this = 3
        self.book.receipt(sg(1), date(2026, 11, 21))  # first is full: goes to second
        self.book.remark(code_name(2), date(2026, 11, 22))  # named: always the named code
        self.assertEqual(self.count([first, second], people), {first.gid: 1, second.gid: 2})

    def test_a_remark_use_counts_before_a_member_receipt_picks_a_code(self):
        """The rule of PR 511 G2 L3 for the other fixed use: a remark names
        its code, so it counts first even when rung later, and the earlier
        member receipt goes to the second code instead of taking the first
        code's last use (before: first 2, over 3; second 0)."""
        first = make_code(1, ends=date(2027, 1, 31), online=2)
        second = make_code(2, ends=date(2027, 6, 30), customer_n=1)
        people = {first.gid: self.person, second.gid: self.person}
        self.book.receipt(sg(1), date(2026, 11, 20))
        self.book.remark(code_name(1), date(2026, 11, 21))
        self.assertEqual(self.count([first, second], people), {first.gid: 1, second.gid: 1})

    def test_a_voided_or_returned_remark_receipt_is_never_a_use(self):
        self.book.remark(code_name(1), date(2026, 11, 20), cancelled="T")
        self.book.remark(code_name(1), date(2026, 11, 21), positive=0)
        self.assertEqual(self.count(), {self.code.gid: 0})

    def test_t25_voided_receipt_drops_out_of_the_recount(self):
        self.book.receipt(sg(1), date(2026, 11, 20))
        self.assertEqual(self.count(), {self.code.gid: 1})
        self.book.receipts[-1]["Cancelled"] = "T"
        self.assertEqual(self.count(), {self.code.gid: 0})

    def test_member_no_compared_like_autocount(self):
        self.book.receipt(" " + sg(1) + " ", date(2026, 11, 20))
        self.assertEqual(self.count(), {self.code.gid: 1})


# --------------------------------------------------------------------------
# Decisions (pure): T7, T8, T27, r1 6.3
# --------------------------------------------------------------------------

class DecideTests(unittest.TestCase):
    def test_t7_online_two_in_store_one_closes(self):
        plan, problem = xt.decide(make_code(1, online=2), 1, {"original": None, "last_limit": None})
        self.assertEqual((plan.op, plan.value_after, problem), ("close", None, None))

    def test_t8_online_one_in_store_one_sets_limit_two(self):
        plan, _ = xt.decide(make_code(1, online=1), 1, {"original": None, "last_limit": None})
        self.assertEqual((plan.op, plan.value_before, plan.value_after, plan.word), ("limit", 3, 2, "lower"))

    def test_over_three_closes_and_says_so(self):
        plan, problem = xt.decide(make_code(1, online=2), 2, {"original": None, "last_limit": None})
        self.assertEqual((plan.op, problem), ("close", "over_three_uses"))

    def test_nothing_to_do(self):
        self.assertEqual(xt.decide(make_code(1, online=2), 0, {"original": None, "last_limit": None}), (None, None))

    def test_t27_limit_never_at_or_below_online(self):
        for online in range(3):
            for in_store in range(4):
                plan, _ = xt.decide(make_code(1, online=online), in_store, {"original": None, "last_limit": None})
                if plan is not None and plan.op == "limit":
                    self.assertGreater(plan.value_after, online)
                    self.assertLessEqual(plan.value_after, 3)
                if online + in_store >= 3:
                    self.assertEqual(plan.op, "close")

    def test_raise_back_only_up_to_what_the_tool_lowered_from(self):
        """r1 6.3: a voided receipt lets the limit go back up, never above 3
        and never above the value this tool started from."""
        plan, _ = xt.decide(make_code(1, limit=2), 0, {"original": 3, "last_limit": 2})
        self.assertEqual((plan.value_after, plan.word), (3, "raise"))

    def test_limit_changed_by_hand_is_left_alone(self):
        self.assertEqual(xt.decide(make_code(1, limit=5), 1, {"original": 3, "last_limit": 2}), (None, "limit_changed_outside"))
        self.assertEqual(xt.decide(make_code(1, limit=2), 1, {"original": None, "last_limit": None}), (None, "limit_changed_outside"))
        self.assertEqual(xt.decide(make_code(1, limit=None), 1, {"original": None, "last_limit": None}), (None, "limit_changed_outside"))


# --------------------------------------------------------------------------
# The engine: T9-type matching, T15-T18, T20, T26, T34
# --------------------------------------------------------------------------

class EngineTests(Base):
    def test_observe_counts_and_writes_nothing(self):
        code, member_no = self.guest_code(1, online=1)
        self.book.receipt(member_no, date(2026, 11, 20))
        result = self.run_engine()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["counts"]["would_lower"], 1)
        self.assertEqual(result["counts"]["in_store_uses"], 1)
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual(self.shopify.store[code.gid].usage_limit, 3)
        ref = [r for r in result["refs"] if r["code"] == "would_lower"][0]
        self.assertEqual((ref["xt_code"], ref["limit_after"], ref["in_store"], ref["online"]), (code.name, 2, 1, 1))

    def test_apply_lowers_then_closes_and_never_writes_again(self):
        code, member_no = self.guest_code(1, online=1)
        self.book.receipt(member_no, date(2026, 11, 20))
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["lowered"], 1)
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2)])
        self.assertEqual(self.run_engine(apply=True)["counts"].get("would_lower"), None)
        self.book.receipt(member_no, date(2026, 11, 25))
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["closed"], 1)
        self.assertEqual(self.shopify.writes[-1], ("close", code.gid, None))
        self.assertEqual(self.shopify.store[code.gid].status, "EXPIRED")
        writes = len(self.shopify.writes)
        self.run_engine(apply=True)
        self.assertEqual(len(self.shopify.writes), writes)

    def test_apply_needs_the_switch(self):
        self.guest_code(1)
        engine = self.engine(self.cfg())
        self.assertEqual(self.code(lambda: engine.run(apply=True)), "xt_writes_disabled")

    def test_phone_match_both_forms_and_conflict(self):
        """T20: both MemberNo forms present is memberno_conflict: no match."""
        self.shopify.add(make_code(1, phone_n=1))
        self.book.members[sg(1)] = "GUEST"
        self.book.receipt(sg(1), date(2026, 11, 20))
        result = self.run_engine()
        self.assertEqual(result["counts"]["till_status:matched"], 1)
        self.assertEqual(result["counts"]["in_store_uses"], 1)
        self.book.members[local(1)] = "GUEST"
        result = self.run_engine()
        self.assertEqual(result["counts"]["till_status:memberno_conflict"], 1)
        self.assertEqual(result["counts"]["in_store_uses"], 0)
        self.assertIn("memberno_conflict", result["alerts"])
        self.assertNotIn("memberno_conflict", self.run_engine()["alerts"])  # alerted once

    def test_no_phone_and_no_record_count_by_remark_only(self):
        self.shopify.add(make_code(1))
        self.shopify.add(make_code(2, phone_n=2))
        self.book.remark(code_name(1), date(2026, 11, 20))
        self.book.receipt(sg(2), date(2026, 11, 20))  # no record for this number: never read
        result = self.run_engine()
        self.assertEqual((result["counts"]["till_status:no_phone"], result["counts"]["till_status:no_till_record"]), (1, 1))
        self.assertEqual(result["counts"]["in_store_uses"], 1)

    def test_t6_member_record_gets_no_write(self):
        code, member_no = self.guest_code(1, member_type="MEMBER")
        self.book.receipt(member_no, date(2026, 11, 20))
        self.book.receipt(member_no, date(2026, 11, 21))
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["till_status:member"], 1)
        self.assertEqual(self.shopify.writes, [])

    def test_t11_a_day_seen_as_member_stays_a_member_day_and_the_next_day_counts(self):
        code, member_no = self.guest_code(1)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.assertEqual(self.run_engine()["counts"]["in_store_uses"], 1)
        self.book.members[member_no] = "MEMBER"
        self.now = NOW + timedelta(days=1)
        self.book.clock = SERVER_NOW + timedelta(days=1)
        self.book.sync = [{"Location": o, "LastSyncTime": FRESH_SYNC + timedelta(days=1)} for o in ("OUT01", "OUT02")]
        self.book.receipt(member_no, date(2026, 12, 2))  # a member-rate sale on the day it was first seen as MEMBER
        self.assertEqual(self.run_engine()["counts"]["in_store_uses"], 1)
        self.book.members[member_no] = "GUEST"  # the membership ended: that day stays a member day
        self.book.receipt(member_no, date(2026, 12, 2))
        self.assertEqual(self.run_engine()["counts"]["in_store_uses"], 1)
        self.now += timedelta(days=1)
        self.book.receipt(member_no, date(2026, 12, 3))
        self.assertEqual(self.run_engine()["counts"]["in_store_uses"], 2)

    def test_link_conflict_is_never_matched(self):
        self.guest_code(1)
        self.claims.append((customer_gid(1), sg(9)))
        self.book.members[sg(9)] = "GUEST"
        result = self.run_engine()
        self.assertEqual(result["counts"]["till_status:link_conflict"], 1)
        self.assertIn("link_conflict", result["alerts"])

    def test_a_member_staff_took_the_customer_apart_from_is_not_found_by_mobile(self):
        """#268 row 162: neither by the Shopify mobile nor by the phone on the code, in either form of the number. Only
        that customer and that member: the same mobile still finds the member for somebody else, and the customer the
        other record that has the mobile."""

        self.voided.append((customer_gid(1), sg(1)))
        self.voided.append((customer_gid(3), " " + local(3)))
        for n in (1, 2, 3):
            self.book.members[local(n) if n == 3 else sg(n)] = "GUEST"
            self.book.receipt(local(n) if n == 3 else sg(n), date(2026, 11, 20))
        for by_code, phone in ((False, "phone_n"), (True, "code_phone")):
            for customer, number, status in ((1, 1, "pair_taken_apart"), (2, 1, "matched"), (1, 2, "matched"), (3, 3, "pair_taken_apart")):
                with self.subTest(phone, customer=customer, number=number):
                    self.shopify.store.clear()
                    code = self.shopify.add(make_code(1, customer_n=customer, **{phone: sg(number) if by_code else number}))
                    result = self.run_engine(code_phone_enabled=by_code)
                    counts = result["counts"]
                    self.assertEqual(([key for key in counts if key.startswith("till_status:")], counts["in_store_uses"], result["alerts"]),
                                     (["till_status:" + status], int(status == "matched"), []))
                    self.assertEqual([r["xt_code"] for r in result["refs"] if r["code"] == "pair_taken_apart"],
                                     [code.name] if status == "pair_taken_apart" else [])
        with self.subTest("the mobile is on a second record, which staff left"):
            self.shopify.store.clear()
            self.shopify.add(make_code(1, phone_n=1))
            self.book.members[local(1)] = "GUEST"
            self.book.receipt(local(1), date(2026, 11, 21))
            counts = self.run_engine()["counts"]
            self.assertEqual((counts.get("till_status:matched"), counts["in_store_uses"]), (1, 1))

    def test_b4_lagged_receipts_count_once_across_runs_and_close_on_time(self):
        """A code made 1 Dec with one online use. Two in-store sales rung on
        1 Dec and 2 Dec on a counter opened 28 Nov (DocDate 28 Nov): both are
        uses (the DocDate rule missed both for good). Recounted the next run,
        each still counts once: total 3, closed once, never written again."""
        code, member_no = self.guest_code(1, online=1, created=date(2026, 12, 1))
        self.book.receipt(member_no, date(2026, 12, 1), doc_day=date(2026, 11, 28))
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["in_store_uses"], 1)
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2)])
        self.now = datetime(2026, 12, 2, 4, 0, tzinfo=timezone.utc)
        self.book.clock = datetime(2026, 12, 2, 12, 0)
        self.book.sync = [{"Location": o, "LastSyncTime": datetime(2026, 12, 2, 11, 50)} for o in ("OUT01", "OUT02")]
        self.book.receipt(member_no, date(2026, 12, 2), doc_day=date(2026, 11, 28))
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["in_store_uses"], 2)
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2), ("close", code.gid, None)])
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["in_store_uses"], 2)
        self.assertEqual(len(self.shopify.writes), 2)
        self.assertNotIn("receipt_time_missing", result["counts"])

    def test_receipt_with_no_ring_time_is_counted_as_missing_never_as_a_use(self):
        """Never a silent fall back to DocDate: a receipt with no ring time is
        read (by its POS day), shown in ``receipt_time_missing`` and not counted."""
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20), rung=None, lines=2)
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["receipt_time_missing"], 1)
        self.assertEqual(result["counts"]["in_store_uses"], 0)
        self.assertEqual(self.shopify.writes, [])

    def test_t15_stale_till_sync_blocks_every_write_but_counts(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.book.sync = [{"Location": "OUT01", "LastSyncTime": FRESH_SYNC}, {"Location": "OUT02", "LastSyncTime": datetime(2026, 12, 1, 7, 59)}]
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["would_close"], 1)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [])
        self.book.sync[1]["LastSyncTime"] = datetime(2026, 12, 1, 8, 1)  # 239 minutes: V-XT0 saw 138 on a shop day
        self.assertNotIn("pos_sync_stale", self.run_engine()["alerts"])
        self.book.sync = self.book.sync[:1]  # an outlet with no sync row at all
        self.assertIn("pos_sync_stale", self.run_engine(apply=True)["alerts"])
        self.assertEqual(self.shopify.writes, [])

    # Shop hours (owner choice A, 9 Dec 2026): the tills sync only while their
    # shop is open, so closed hours never count towards a stale sync. Fake
    # hours: OUT01 10:00-21:00, OUT02 closes early at 17:00.
    HOURS = {"OUT01": ["10:00", "21:00"], "OUT02": ["10:00", "17:00"]}

    def at(self, when: datetime, sync01: datetime, sync02: datetime) -> None:
        """Run time ``when`` (Singapore wall time) with each outlet's last sync."""
        self.now = when.replace(tzinfo=xt.SGT).astimezone(timezone.utc)
        self.book.clock = when
        self.book.sync = [{"Location": "OUT01", "LastSyncTime": sync01}, {"Location": "OUT02", "LastSyncTime": sync02}]

    def test_overnight_lag_outside_shop_hours_is_not_stale(self):
        """The 9 Dec false alarm: last syncs 20:54 and 16:59 the evening before,
        a 07:51 run and a 21:20 run. Nothing was sold while the shops were
        shut, so no alert and writes stay allowed."""
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 2, 7, 51), datetime(2026, 12, 1, 20, 54), datetime(2026, 12, 1, 16, 59))
        result = self.run_engine(apply=True, outlet_hours=self.HOURS)
        self.assertNotIn("pos_sync_stale", result["alerts"])
        self.assertNotIn("stale_outlets", result["counts"])
        self.assertTrue(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [("close", code.gid, None)])
        self.at(datetime(2026, 12, 1, 21, 20), datetime(2026, 12, 1, 20, 54), datetime(2026, 12, 1, 16, 59))
        self.assertNotIn("pos_sync_stale", self.run_engine(outlet_hours=self.HOURS)["alerts"])
        # Without shop hours every hour counts, as before: the same morning run is stale.
        self.at(datetime(2026, 12, 2, 7, 51), datetime(2026, 12, 1, 20, 54), datetime(2026, 12, 1, 16, 59))
        self.assertIn("pos_sync_stale", self.run_engine()["alerts"])

    def test_real_lag_in_shop_hours_still_alerts_and_holds_writes(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        # OUT02 opened at 10:00 and has not synced since 16:59 the day before:
        # 1 + 239 open minutes at 13:59 (not over 240), 1 + 240 at 14:00.
        self.at(datetime(2026, 12, 2, 13, 59), datetime(2026, 12, 2, 13, 55), datetime(2026, 12, 1, 16, 59))
        self.assertNotIn("pos_sync_stale", self.run_engine(outlet_hours=self.HOURS)["alerts"])
        self.at(datetime(2026, 12, 2, 14, 0), datetime(2026, 12, 2, 13, 55), datetime(2026, 12, 1, 16, 59))
        result = self.run_engine(apply=True, outlet_hours=self.HOURS)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [])
        # A till that stopped syncing at 11:00 with the shop open to 21:00 is
        # still stale overnight (600 open minutes) and the next morning.
        self.at(datetime(2026, 12, 3, 7, 51), datetime(2026, 12, 2, 11, 0), datetime(2026, 12, 2, 16, 59))
        result = self.run_engine(apply=True, outlet_hours=self.HOURS)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [])

    def test_lag_exactly_at_limit_by_closing_keeps_counting_next_day(self):
        """OUT01 last synced at 17:00: 240 open minutes by its 21:00 close,
        exactly the limit. The count must go on the next morning: 10:00 is
        quiet and 10:01 is stale (a sum that stopped at the limit would read
        the till as fresh until it synced again)."""
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 2, 10, 0), datetime(2026, 12, 1, 17, 0), datetime(2026, 12, 2, 9, 59))
        self.assertNotIn("pos_sync_stale", self.run_engine(outlet_hours=self.HOURS)["alerts"])
        self.at(datetime(2026, 12, 2, 10, 1), datetime(2026, 12, 1, 17, 0), datetime(2026, 12, 2, 9, 59))
        result = self.run_engine(apply=True, outlet_hours=self.HOURS)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [])

    def test_sync_after_closing_adds_no_negative_time(self):
        """OUT02 (closes 17:00) last synced at 17:30: that evening adds
        nothing, never minus 30 minutes. Next day 14:00 is quiet (240 open
        minutes) and 14:01 is stale."""
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 2, 14, 0), datetime(2026, 12, 2, 13, 59), datetime(2026, 12, 1, 17, 30))
        self.assertNotIn("pos_sync_stale", self.run_engine(outlet_hours=self.HOURS)["alerts"])
        self.at(datetime(2026, 12, 2, 14, 1), datetime(2026, 12, 2, 14, 0), datetime(2026, 12, 1, 17, 30))
        result = self.run_engine(apply=True, outlet_hours=self.HOURS)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [])

    def test_unknown_sync_with_shop_hours_still_alerts_and_holds_writes(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 2, 7, 51), datetime(2026, 12, 1, 20, 54), datetime(2026, 12, 1, 16, 59))
        self.book.sync = self.book.sync[:1]  # no sync row for OUT02
        result = self.run_engine(apply=True, outlet_hours=self.HOURS)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertFalse(result["writes_allowed"])
        self.book.sync.append({"Location": "OUT02", "LastSyncTime": "2026-12-01"})  # not a time
        self.assertIn("pos_sync_stale", self.run_engine(apply=True, outlet_hours=self.HOURS)["alerts"])
        self.assertEqual(self.shopify.writes, [])

    def test_outlet_without_hours_counts_every_hour(self):
        self.at(datetime(2026, 12, 2, 7, 51), datetime(2026, 12, 1, 20, 54), datetime(2026, 12, 1, 16, 59))
        result = self.run_engine(outlet_hours={"OUT01": ["10:00", "21:00"]})
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)  # OUT02 only

    def test_outlet_hours_are_checked(self):
        for bad in ([], {"OUT03": ["10:00", "21:00"]}, {"OUT01": ["10:00"]}, {"OUT01": ["10:00", "21:00", "22:00"]},
                    {"OUT01": ["21:00", "10:00"]}, {"OUT01": ["10:00", "10:00"]}, {"OUT01": ["9:00", "21:00"]},
                    {"OUT01": ["10:00", "24:00"]}, {"OUT01": ["10:60", "21:00"]}, {"OUT01": [1000, 2100]},
                    {"OUT01": "10:00-21:00"}, {"OUT01": ["10:00 ", "21:00"]}):
            with self.subTest(bad=bad):
                self.assertEqual(self.code(lambda: self.cfg(outlet_hours=bad)), "xt_config_outlet_hours_invalid")
        config = self.cfg(outlet_hours=self.HOURS)
        self.assertEqual(config.summary()["outlet_hours"], 2)
        self.assertEqual(self.cfg().summary()["outlet_hours"], 0)

    # #355 slice A (G0 15 Dec 2026, decisions D1 and D2): a quiet outlet open
    # Mon-Sat 10:00-17:00 and shut on Sunday, whose till is often off on an
    # open day with no sales. Fake values: OUT02 is the quiet outlet with an
    # allowance of 1260 open minutes (3 whole open days); OUT01 stays busy on
    # the list form and the global 240. December 2026: Mon 7 to Mon 14.
    QUIET_DAY = ["10:00", "17:00"]
    WEEK_HOURS = {"OUT01": ["10:00", "21:00"],
                  "OUT02": dict.fromkeys(("mon", "tue", "wed", "thu", "fri", "sat"), QUIET_DAY)}
    QUIET = {"OUT02": 1260}

    def test_a2_closed_sunday_adds_no_lag(self):
        """Last sync Sat 16:51, run Mon 11:00: 9 + 0 (Sunday shut) + 60 = 69
        open minutes, under 240 even without an allowance. The same hours on
        the list form count Sunday's 420 too (489, stale)."""
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 14, 11, 0), datetime(2026, 12, 14, 10, 55), datetime(2026, 12, 12, 16, 51))
        result = self.run_engine(apply=True, outlet_hours=self.WEEK_HOURS)
        self.assertNotIn("pos_sync_stale", result["alerts"])
        self.assertNotIn("stale_outlets", result["counts"])
        self.assertTrue(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [("close", code.gid, None)])
        every_day = {"OUT01": ["10:00", "21:00"], "OUT02": self.QUIET_DAY}
        self.assertIn("pos_sync_stale", self.run_engine(outlet_hours=every_day)["alerts"])
        # Sunday itself, however long, adds nothing: Sun 16:00 is still 9.
        self.at(datetime(2026, 12, 13, 16, 0), datetime(2026, 12, 13, 15, 55), datetime(2026, 12, 12, 16, 51))
        self.assertNotIn("pos_sync_stale", self.run_engine(outlet_hours=self.WEEK_HOURS)["alerts"])

    def test_a2_weekday_lag_counts_each_days_own_window(self):
        """Per weekday windows can differ: OUT02 open only Sat 12:00-14:00 and
        Mon 10:00-17:00. Last sync Sat 13:00, run Mon 12:59: 60 + 0 + 179 =
        239 open minutes (quiet); Mon 13:01 is 241 (stale)."""
        hours = {"OUT01": ["10:00", "21:00"], "OUT02": {"sat": ["12:00", "14:00"], "mon": ["10:00", "17:00"]}}
        self.at(datetime(2026, 12, 14, 12, 59), datetime(2026, 12, 14, 12, 55), datetime(2026, 12, 12, 13, 0))
        self.assertNotIn("pos_sync_stale", self.run_engine(outlet_hours=hours)["alerts"])
        self.at(datetime(2026, 12, 14, 13, 1), datetime(2026, 12, 14, 12, 55), datetime(2026, 12, 12, 13, 0))
        result = self.run_engine(outlet_hours=hours)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)

    def test_a3_quiet_outlet_within_its_allowance_writes(self):
        """The G0 worked example: OUT02 last synced Mon 16:51. Thu 16:00 is
        9 + 420 + 420 + 360 = 1209 open minutes, within 1260: no alert, no
        stale count, writes go on. Thu 17:20 is 1269: stale, every write held."""
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 10, 16, 0), datetime(2026, 12, 10, 15, 55), datetime(2026, 12, 7, 16, 51))
        result = self.run_engine(apply=True, outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET)
        self.assertNotIn("pos_sync_stale", result["alerts"])
        self.assertNotIn("stale_outlets", result["counts"])
        self.assertTrue(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [("close", code.gid, None)])
        # Without the allowance the same run is stale (the global 240): the rule today.
        self.assertIn("pos_sync_stale", self.run_engine(outlet_hours=self.WEEK_HOURS)["alerts"])

    def test_a3_quiet_outlet_over_its_allowance_alerts_and_holds_writes(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 10, 17, 20), datetime(2026, 12, 10, 17, 15), datetime(2026, 12, 7, 16, 51))
        result = self.run_engine(apply=True, outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(result["counts"]["would_close"], 1)
        self.assertEqual(self.shopify.writes, [])
        # A till off from Sat 16:51 to Wed: Sat 9, Sun 0, Mon 420, Tue 420 =
        # 849 by Tue close and Wed 10:00, within the allowance.
        self.at(datetime(2026, 12, 16, 10, 0), datetime(2026, 12, 16, 9, 55), datetime(2026, 12, 12, 16, 51))
        result = self.run_engine(apply=True, outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET)
        self.assertNotIn("pos_sync_stale", result["alerts"])
        self.assertEqual(self.shopify.writes, [("close", code.gid, None)])

    def test_a4_busy_outlet_stale_while_quiet_one_is_fine_holds_writes(self):
        """The allowance is per outlet: OUT01 keeps the global 240."""
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 12, 9))
        # OUT01 last synced Thu 11:00: 300 open minutes at 16:00. OUT02 at 1209.
        self.at(datetime(2026, 12, 10, 16, 0), datetime(2026, 12, 10, 11, 0), datetime(2026, 12, 7, 16, 51))
        result = self.run_engine(apply=True, outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(self.shopify.writes, [])

    def test_a5_unknown_sync_is_stale_whatever_the_allowance(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.at(datetime(2026, 12, 10, 16, 0), datetime(2026, 12, 10, 15, 55), datetime(2026, 12, 10, 15, 55))
        self.book.sync = self.book.sync[:1]  # no sync row for OUT02
        result = self.run_engine(apply=True, outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(result["counts"]["stale_outlets"], 1)
        self.assertFalse(result["writes_allowed"])
        self.book.sync.append({"Location": "OUT02", "LastSyncTime": "2026-12-10"})  # not a time
        result = self.run_engine(apply=True, outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET)
        self.assertIn("pos_sync_stale", result["alerts"])
        self.assertEqual(self.shopify.writes, [])
        # A sync time ahead of the run is no lag, as on the list form.
        self.book.sync[1]["LastSyncTime"] = datetime(2026, 12, 10, 16, 30)
        self.assertNotIn("pos_sync_stale", self.run_engine(outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET)["alerts"])

    def test_a6_weekday_hours_and_allowance_are_checked(self):
        for bad in ({"OUT02": {}}, {"OUT02": {"monday": self.QUIET_DAY}}, {"OUT02": {"Mon": self.QUIET_DAY}},
                    {"OUT02": {"mon": ["17:00", "10:00"]}}, {"OUT02": {"mon": ["10:00", "10:00"]}},
                    {"OUT02": {"mon": "10:00-17:00"}}, {"OUT02": {"mon": ["10:00"]}}, {"OUT02": {"mon": None}},
                    {"OUT02": {"mon": {"open": "10:00", "close": "17:00"}}}, {"OUT02": {"mon": ["10:00", "24:00"]}},
                    {"OUT03": {"mon": self.QUIET_DAY}}, {"OUT02": None}, {"OUT02": 7}):
            with self.subTest(hours=bad):
                self.assertEqual(self.code(lambda: self.cfg(outlet_hours=bad)), "xt_config_outlet_hours_invalid")
        for bad in ([], {"OUT03": 1260}, {"OUT01": 1260}, {"OUT02": "1260"}, {"OUT02": 1260.0}, {"OUT02": True},
                    {"OUT02": 29}, {"OUT02": 5041}, {"OUT02": None}):
            with self.subTest(allowance=bad):
                # OUT01 has no outlet_hours here: an allowance on clock time is refused.
                hours = {"OUT02": self.WEEK_HOURS["OUT02"]}
                self.assertEqual(self.code(lambda: self.cfg(outlet_hours=hours, outlet_stale_minutes=bad)),
                                 "xt_config_outlet_stale_minutes_invalid")
        # An allowance with no shop hours at all is refused too.
        self.assertEqual(self.code(lambda: self.cfg(outlet_stale_minutes=self.QUIET)), "xt_config_outlet_stale_minutes_invalid")
        for good in ({"OUT02": 30}, {"OUT02": 5040}, {}):
            with self.subTest(allowance=good):
                self.cfg(outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=good)
        # Every weekday may be set, each with its own window.
        self.cfg(outlet_hours={"OUT02": {"mon": ["09:00", "18:00"], "sun": ["11:00", "15:00"]}})

    def test_a7_check_config_shows_counts_not_values(self):
        summary = self.cfg(outlet_hours=self.WEEK_HOURS, outlet_stale_minutes=self.QUIET).summary()
        self.assertEqual(summary["outlet_hours"], 2)
        self.assertEqual(summary["outlet_stale_minutes"], 1)
        self.assertNotIn("1260", json.dumps(summary))
        self.assertEqual(self.cfg().summary()["outlet_stale_minutes"], 0)

    def test_a8_list_form_means_every_day(self):
        """The old list form still loads and means the same window every day,
        Sunday included: Sat 16:51 to Mon 11:00 on 10:00-17:00 is 489."""
        config = self.cfg(outlet_hours={"OUT02": self.QUIET_DAY})
        self.assertEqual(xt.sync_lag(datetime(2026, 12, 12, 16, 51, tzinfo=xt.SGT), datetime(2026, 12, 14, 11, 0, tzinfo=xt.SGT),
                                     config.outlet_hours["OUT02"], timedelta(minutes=600)), timedelta(minutes=489))
        week = self.cfg(outlet_hours=self.WEEK_HOURS)
        self.assertEqual(xt.sync_lag(datetime(2026, 12, 12, 16, 51, tzinfo=xt.SGT), datetime(2026, 12, 14, 11, 0, tzinfo=xt.SGT),
                                     week.outlet_hours["OUT02"], timedelta(minutes=600)), timedelta(minutes=69))

    def test_t18_clock_mismatch_blocks_writes(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.book.clock = SERVER_NOW + timedelta(minutes=11)
        result = self.run_engine(apply=True)
        self.assertIn("clock_mismatch", result["alerts"])
        self.assertEqual(self.shopify.writes, [])
        self.book.clock = SERVER_NOW + timedelta(minutes=9)
        self.run_engine(apply=True)
        self.assertEqual(self.shopify.writes, [("close", code.gid, None)])

    def test_t16_shopify_read_failure_writes_nothing_and_reads_no_book(self):
        self.guest_code(1, online=2)
        self.shopify.fail_read = "shopify_graphql_error"
        result = self.run_engine(apply=True)
        self.assertEqual((result["status"], result["failure_code"]), ("failed", "shopify_read_failed"))
        self.assertEqual((self.shopify.writes, self.book.calls), ([], []))

    def test_incomplete_code_search_is_a_failed_read(self):
        self.guest_code(1, online=2)
        self.shopify.complete = False
        self.assertEqual(self.run_engine(apply=True)["failure_code"], "shopify_read_failed")
        self.assertEqual(self.shopify.writes, [])

    def test_sql_failures_write_nothing(self):
        self.guest_code(1, online=2)
        for error, code in ((xt.ReadFailure("identity_refused"), "identity_refused"), (RuntimeError("boom"), "sql_read_failed")):
            self.book.fail = error
            result = self.run_engine(apply=True)
            self.assertEqual(result["failure_code"], code)
        self.assertEqual(self.shopify.writes, [])

    def test_links_unreadable_is_a_failure(self):
        self.guest_code(1)
        engine = xt.XtEngine(self.cfg(), self.ledger(), shopify=self.shopify, book=self.book,
                             inputs=lambda: (_ for _ in ()).throw(dl.DirectLocalError("sync_ledger_missing")))
        self.assertEqual(engine.run(apply=False)["failure_code"], "links_unreadable")

    def test_t18_cap_and_stop_file(self):
        for n in range(1, 4):
            code, member_no = self.guest_code(n, online=2)
            self.book.receipt(member_no, date(2026, 11, 20))
        result = self.run_engine(apply=True, max_code_writes_per_run=2)
        self.assertEqual(len(self.shopify.writes), 2)
        self.assertIn("writes_capped", result["alerts"])
        (self.root / xt.STOP_FILE).write_text("stop", encoding="utf-8")
        result = self.run_engine(apply=True)
        self.assertEqual(result["stopped"], "stop_file_present")
        self.assertEqual(len(self.shopify.writes), 2)

    def test_t34_uncertain_write_stops_and_is_settled_by_the_next_read(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.shopify.raise_on_write = OSError("reset")
        result = self.run_engine(apply=True)
        self.assertEqual(result["stopped"], "write_uncertain")
        self.assertIn("write_uncertain", result["alerts"])
        self.shopify.raise_on_write = None
        old = self.shopify.store[code.gid]
        self.shopify.store[code.gid] = xt.XtCode(old.gid, old.name, "EXPIRED", old.created_day, old.ends_day, old.usage_limit, old.online,
                                                 old.customer_gid, old.phone)  # it had landed
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["write_settled_done"], 1)
        self.assertEqual(len(self.shopify.writes), 1)  # never sent again
        rows = self.ledgers[0].conn.execute("SELECT op, state FROM code_writes").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("close", "DONE")])

    def test_uncertain_write_that_did_not_land_is_settled_not_written_and_planned_again(self):
        code, member_no = self.guest_code(1, online=1)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.shopify.raise_on_write = OSError("reset")
        self.run_engine(apply=True)
        self.shopify.raise_on_write = None
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["write_settled_not_written"], 1)
        self.assertEqual(result["counts"]["lowered"], 1)
        rows = self.ledgers[0].conn.execute("SELECT state, code FROM code_writes ORDER BY rowid").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("NOT_WRITTEN", "resolved_by_read"), ("DONE", None)])

    def test_an_uncertain_write_stops_the_run_before_the_next_write(self):
        for n in (1, 2):
            code, member_no = self.guest_code(n, online=2)
            self.book.receipt(member_no, date(2026, 11, 20))
        self.shopify.raise_on_write = OSError("reset")
        self.run_engine(apply=True)
        self.assertEqual(len(self.shopify.writes), 1)

    def test_g2_m1_uncertain_close_still_active_settles_not_written_and_is_planned_again(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.shopify.raise_on_write = OSError("reset")
        self.run_engine(apply=True)
        self.assertEqual(self.shopify.store[code.gid].status, "ACTIVE")  # it had not landed
        self.shopify.raise_on_write = None
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["write_settled_not_written"], 1)
        self.assertEqual(result["counts"]["closed"], 1)
        rows = self.ledgers[0].conn.execute("SELECT op, state, code FROM code_writes ORDER BY rowid").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("close", "NOT_WRITTEN", "resolved_by_read"), ("close", "DONE", None)])

    def test_unresolved_open_write_leaves_the_code_alone(self):
        code, member_no = self.guest_code(1, online=1)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.shopify.raise_on_write = OSError("reset")
        self.run_engine(apply=True)
        self.shopify.raise_on_write = None
        del self.shopify.store[code.gid]  # not listed this run
        result = self.run_engine(apply=True)
        self.assertIn("write_unresolved", result["alerts"])
        self.assertEqual(len(self.shopify.writes), 1)

    def test_rejected_write_is_alerted(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.shopify.answer = (xt.REJECTED, "shopify_user_error")
        result = self.run_engine(apply=True)
        self.assertIn("write_rejected", result["alerts"])
        self.assertEqual(self.shopify.store[code.gid].status, "ACTIVE")

    def test_t25_voided_receipt_raises_the_limit_back_while_open(self):
        code, member_no = self.guest_code(1)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.run_engine(apply=True)
        self.assertEqual(self.shopify.store[code.gid].usage_limit, 2)
        self.book.receipts[-1]["Cancelled"] = "T"
        result = self.run_engine(apply=True)
        self.assertEqual(result["counts"]["raised"], 1)
        self.assertEqual(self.shopify.store[code.gid].usage_limit, 3)

    def test_t26_closed_then_voided_alerts_and_never_reopens(self):
        code, member_no = self.guest_code(1, online=2)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.run_engine(apply=True)
        self.book.receipts[-1]["Cancelled"] = "T"
        result = self.run_engine(apply=True)
        self.assertIn("closed_then_voided", result["alerts"])
        self.assertEqual(self.shopify.writes, [("close", code.gid, None)])

    def test_unexpected_code_shape_is_left_alone_and_alerted_once(self):
        self.shopify.add(make_code(1, problem="combines"))
        result = self.run_engine(apply=True)
        self.assertIn("xt_code_unexpected", result["alerts"])
        self.assertNotIn("xt_code_unexpected", self.run_engine()["alerts"])
        self.assertEqual(self.shopify.writes, [])

    def test_old_codes_are_out_of_scope(self):
        self.guest_code(1, created=TODAY - timedelta(days=500), online=2)
        self.assertEqual(self.run_engine()["counts"]["codes_read"], 0)

    def test_undo_skips_a_limit_changed_by_hand_and_needs_settled_writes(self):
        code, member_no = self.guest_code(1)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.run_engine(apply=True)
        old = self.shopify.store[code.gid]
        self.shopify.store[code.gid] = xt.XtCode(old.gid, old.name, old.status, old.created_day, old.ends_day, 1, old.online,
                                                 old.customer_gid, old.phone)  # changed by hand after the tool set 2
        writes = len(self.shopify.writes)
        result = self.engine(self.cfg(shopify_write_enabled=True)).undo_shopify(limit=5)
        self.assertEqual(result["counts"], {"undo_skipped_changed": 1})
        self.assertEqual(len(self.shopify.writes), writes)
        self.shopify.store[code.gid] = old
        self.book.receipt(member_no, date(2026, 11, 21))
        self.shopify.raise_on_write = OSError("reset")
        self.run_engine(apply=True)  # leaves an UNCERTAIN write
        self.shopify.raise_on_write = None
        engine = self.engine(self.cfg(shopify_write_enabled=True))
        self.assertEqual(self.code(lambda: engine.undo_shopify(limit=5)), "xt_open_writes_settle_first")

    def test_undo_puts_back_limits_and_never_reopens(self):
        lowered, a = self.guest_code(1)
        closed, b = self.guest_code(2, online=2)
        self.book.receipt(a, date(2026, 11, 20))
        self.book.receipt(b, date(2026, 11, 20))
        self.run_engine(apply=True)
        engine = self.engine(self.cfg(shopify_write_enabled=True))
        result = engine.undo_shopify(limit=5)
        self.assertEqual(result["counts"], {"closed_by_tool_left_closed": 1, "undo:done": 1})
        self.assertEqual(self.shopify.store[lowered.gid].usage_limit, 3)
        self.assertEqual(self.shopify.store[closed.gid].status, "EXPIRED")
        self.assertEqual(self.engine(self.cfg(shopify_write_enabled=True)).undo_shopify(limit=5)["counts"], {"closed_by_tool_left_closed": 1})


# --------------------------------------------------------------------------
# Ledger CHECKs: the safety floor in the database too
# --------------------------------------------------------------------------

class LedgerTests(Base):
    def insert(self, ledger, **values):
        row = {"write_id": "w1", "run_id": "r", "code_gid": code_gid(1), "code_name": code_name(1), "op": "limit", "value_before": 3,
               "value_after": 2, "in_store": 1, "online": 0, "state": "INTENT", "created_at": "t", "updated_at": "t"}
        row.update(values)
        with ledger.tx() as conn:
            conn.execute("INSERT INTO code_writes(%s) VALUES (%s)" % (", ".join(row), ", ".join("?" for _ in row)), tuple(row.values()))

    def test_checks_refuse_what_python_refuses(self):
        ledger = self.ledger()
        for bad in ({"value_after": 0}, {"value_after": 4}, {"op": "customer_tag"}, {"op": "close"}, {"code_gid": customer_gid(1)},
                    {"code_name": "MG-1"}, {"state": "DONE"}):
            with self.assertRaises(sqlite3.DatabaseError, msg=bad):
                self.insert(ledger, **bad)
        self.insert(ledger, op="close", value_after=None)
        with self.assertRaises(sqlite3.DatabaseError):
            with ledger.tx() as conn:
                conn.execute("DELETE FROM code_writes")

    def test_binding_and_member_since_once(self):
        ledger = self.ledger()
        other = raw_config(self.root, self.sync_root, self.core_root)
        other["shopify"] = dict(other["shopify"], store_gid="gid://shopify/Shop/2")
        self.assertEqual(self.code(lambda: ledger.check_binding(xt.parse_config(other))), "xt_ledger_binding_mismatch")
        self.assertEqual(ledger.traveller(code_gid(1), sg(1), "MEMBER", TODAY, date(2026, 11, 1), xt_type="TREKKERS"),
                         (xt.MemberDays(((None, None),)), False))
        self.assertEqual(ledger.traveller(code_gid(1), sg(1), "GUEST", TODAY + timedelta(days=1), date(2026, 11, 1), xt_type="TREKKERS"),
                         (xt.MemberDays(((None, TODAY + timedelta(days=1)),)), True))
        self.assertEqual(ledger.conn.execute("SELECT member_since FROM travellers").fetchone()[0], "2026-11-01")  # for older code
        with self.assertRaises(sqlite3.DatabaseError):
            with ledger.tx() as conn:
                conn.execute("UPDATE travellers SET member_since = NULL")


# --------------------------------------------------------------------------
# The real Shopify client over a fake transport (2026-10 shapes)
# --------------------------------------------------------------------------

class FakeTransport:
    def __init__(self, answers):
        self.answers = list(answers)
        self.bodies = []

    def __call__(self, url, body, headers, timeout):
        self.bodies.append(json.loads(body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):  # a bare HTTP status, no body
            return direct.HttpResponse(answer, {}, b"")
        if isinstance(answer, tuple) and answer[0] == "raw":  # a whole GraphQL answer (errors)
            return direct.HttpResponse(200, {}, json.dumps(answer[1]).encode("utf-8"))
        return direct.HttpResponse(200, {}, json.dumps({"data": answer}).encode("utf-8"))


class FailingTokens:
    """A token provider whose sign-in fails before any GraphQL request."""

    def token(self):
        raise direct.ShopifyDirectError("shopify_token_request_failed")

    def invalidate(self):
        return False


def node(n=1, *, title=None, percentage=0.15, customers=1, combines=False, phone=None, typename="DiscountCodeBasic", tags=()):
    title = title or code_name(n)
    return {"id": code_gid(n), "codeDiscount": {
        "__typename": typename, "title": title, "status": "ACTIVE", "createdAt": "2026-11-01T02:00:00Z", "endsAt": "2027-11-01T15:59:59Z",
        "usageLimit": 3, "asyncUsageCount": 1, "appliesOncePerCustomer": False, "codes": {"nodes": [{"code": title}]},
        "combinesWith": {"orderDiscounts": combines, "productDiscounts": False, "shippingDiscounts": False},
        "customerGets": {"value": {"__typename": "DiscountPercentage", "percentage": percentage}},
        "context": {"__typename": "DiscountCustomers", "customers": [{"id": customer_gid(i), "tags": list(tags),
                                                                      "defaultPhoneNumber": {"phoneNumber": phone or "+" + sg(1)}}
                                                                    for i in range(1, customers + 1)]}}}


class ClientTests(unittest.TestCase):
    def client(self, answers, *, mutations=True):
        transport = FakeTransport(answers)
        client = xt.XtShopifyClient(mutations_enabled=mutations, shop_domain=SHOP, api_version="2026-10",
                                    token_provider=direct.StaticTokenProvider("x" * 32), transport=transport, sleep=lambda s: None)
        return client, transport

    def test_parse_code_shapes(self):
        code = xt.parse_code(node())
        self.assertEqual((code.name, code.created_day, code.ends_day, code.online, code.problem), (code_name(1), date(2026, 11, 1), date(2027, 11, 1), 1, None))
        self.assertEqual(xt.parse_code(node(percentage=0.2)).problem, "not_15_percent")
        self.assertEqual(xt.parse_code(node(customers=2)).problem, "not_one_customer")
        self.assertEqual(xt.parse_code(node(combines=True)).problem, "combines")
        once = node()
        once["codeDiscount"]["appliesOncePerCustomer"] = True
        self.assertEqual(xt.parse_code(once).problem, "once_per_customer")
        self.assertIsNone(xt.parse_code(node(title="SUMMER10")))
        self.assertIsNone(xt.parse_code(node(typename="DiscountCodeBxgy")))
        with self.assertRaises(direct.ShopifyDirectError):
            xt.parse_code({"id": "gid://shopify/Customer/1", "codeDiscount": {}})

    def test_codes_reads_both_searches_and_dedupes(self):
        page = {"codeDiscountNodes": {"nodes": [node(1), node(2, title="OTHER")], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        client, transport = self.client([page, page])
        codes, complete = client.codes(5)
        self.assertEqual((list(codes), complete), ([code_gid(1)], True))
        self.assertEqual([b["variables"]["search"] for b in transport.bodies], list(xt.CODE_SEARCHES))

    def test_codes_page_cap_is_incomplete(self):
        page = {"codeDiscountNodes": {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "c"}}}
        client, _ = self.client([page] * 4)
        self.assertFalse(client.codes(2)[1])

    def test_limit_and_close_answers(self):
        ok = {"discountCodeBasicUpdate": {"codeDiscountNode": {"id": code_gid(1), "codeDiscount": {"__typename": "DiscountCodeBasic",
              "usageLimit": 2, "status": "ACTIVE"}}, "userErrors": []}}
        client, transport = self.client([ok])
        self.assertEqual(client.write("limit", code_gid(1), 2), (xt.DONE, None))
        self.assertEqual(transport.bodies[0]["variables"], {"id": code_gid(1), "basicCodeDiscount": {"usageLimit": 2}})
        wrong = {"discountCodeBasicUpdate": {"codeDiscountNode": {"id": code_gid(1), "codeDiscount": {"usageLimit": 3}}, "userErrors": []}}
        client, _ = self.client([wrong])
        self.assertEqual(client.write("limit", code_gid(1), 2), (xt.UNCERTAIN, "code_response_unproven"))
        closed = {"discountCodeDeactivate": {"codeDiscountNode": {"id": code_gid(1), "codeDiscount": {"status": "EXPIRED"}}, "userErrors": []}}
        client, transport = self.client([closed])
        self.assertEqual(client.write("close", code_gid(1)), (xt.DONE, None))
        self.assertEqual(transport.bodies[0]["variables"], {"id": code_gid(1)})
        rejected = {"discountCodeDeactivate": {"codeDiscountNode": None, "userErrors": [{"field": ["id"], "message": "x"}]}}
        client, _ = self.client([rejected])
        self.assertEqual(client.write("close", code_gid(1)), (xt.REJECTED, "shopify_user_error"))
        client, _ = self.client([OSError("reset")])
        with self.assertRaises(OSError):  # the engine records it as UNCERTAIN (test_t34)
            client.write("close", code_gid(1))

    def test_g2_m1_a_failure_after_the_send_is_uncertain_never_not_written(self):
        """G2 round 1 M1: once the request was sent, any failure is UNCERTAIN
        (the next run settles it by reading); only a failure before any send
        is NOT_WRITTEN."""
        for answer in (direct.ShopifyDirectError("shopify_transport_failed", retryable=True), 500, 502):
            client, transport = self.client([answer])
            self.assertEqual(client.write("limit", code_gid(1), 2)[0], xt.UNCERTAIN, answer)
            self.assertEqual(len(transport.bodies), 1)  # a mutation is never sent twice
        client, transport = self.client([])
        client._tokens = FailingTokens()
        self.assertEqual(client.write("close", code_gid(1)), (xt.NOT_WRITTEN, "shopify_token_request_failed"))
        self.assertEqual(transport.bodies, [])

    def test_g2_m1_always_throttled_is_not_written_after_four_sends(self):
        throttled = ("raw", {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]})
        client, transport = self.client([throttled] * 4)
        self.assertEqual(client.write("close", code_gid(1)), (xt.NOT_WRITTEN, "shopify_retry_budget_exhausted"))
        self.assertEqual(len(transport.bodies), 4)

    def test_g2_m1_close_read_back_must_say_expired(self):
        """Plan T34, the failing side: a close answered ACTIVE is unproven."""
        still_active = {"discountCodeDeactivate": {"codeDiscountNode": {"id": code_gid(1), "codeDiscount": {"status": "ACTIVE"}},
                                                   "userErrors": []}}
        client, _ = self.client([still_active])
        self.assertEqual(client.write("close", code_gid(1)), (xt.UNCERTAIN, "code_response_unproven"))

    def test_mutations_off_never_sends(self):
        client, transport = self.client([], mutations=False)
        with self.assertRaises(direct.ShopifyDirectError):
            client.write("close", code_gid(1))
        self.assertEqual(transport.bodies, [])

    def test_scope_sets(self):
        for scopes in (["read_customers", "read_discounts", "write_discounts"], ["write_customers", "write_discounts"]):
            client, _ = self.client([{"shop": {"id": STORE_GID, "myshopifyDomain": SHOP},
                                      "currentAppInstallation": {"accessScopes": [{"handle": s} for s in scopes]}}])
            client.verify_session(store_gid=STORE_GID)
        client, _ = self.client([{"shop": {"id": STORE_GID, "myshopifyDomain": SHOP},
                                  "currentAppInstallation": {"accessScopes": [{"handle": "read_discounts"}, {"handle": "write_orders"}]}}])
        with self.assertRaises(direct.ShopifyDirectError):
            client.verify_session(store_gid=STORE_GID)


# --------------------------------------------------------------------------
# #355 no-phone slice S2: the traveller phone stored on the code
# (metafield xb_xt.traveller_phone, written by the XT codes workflow, slice S1)
# --------------------------------------------------------------------------

# CODES_QUERY as merged before this slice: with the switch off the tool sends
# exactly this text, so nothing it reads changes.
CODES_QUERY_SHA256_BEFORE_CODE_PHONE = "2f65df6d944a40551eb9c9aca766a2a1d84141124195e836a204669818f96e23"
METAFIELD_SELECTION = 'metafield(namespace: "xb_xt", key: "traveller_phone") { value }'


def phone_node(n=1, metafield="absent", **kw):
    """A code node whose customer has no Shopify phone, carrying ``metafield``
    (the metafield object, None, or "absent" for no key at all)."""
    value = node(n, **kw)
    value["codeDiscount"]["context"]["customers"][0]["defaultPhoneNumber"] = None
    if metafield != "absent":
        value["metafield"] = metafield
    return value


class CodePhoneClientTests(unittest.TestCase):
    def client(self, answers, *, code_phone):
        transport = FakeTransport(answers)
        client = xt.XtShopifyClient(mutations_enabled=False, code_phone_enabled=code_phone, shop_domain=SHOP, api_version="2026-10",
                                    token_provider=direct.StaticTokenProvider("x" * 32), transport=transport, sleep=lambda s: None)
        return client, transport

    def page(self, *nodes):
        return {"codeDiscountNodes": {"nodes": list(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}}}

    def test_switch_off_sends_todays_query_and_ignores_any_metafield(self):
        self.assertEqual(hashlib.sha256(xt.CODES_QUERY.encode("utf-8")).hexdigest(), CODES_QUERY_SHA256_BEFORE_CODE_PHONE)
        page = self.page(phone_node(1, {"value": sg(5)}))
        client, transport = self.client([page, page], code_phone=False)
        codes, _ = client.codes(1)
        self.assertEqual({b["query"] for b in transport.bodies}, {xt.CODES_QUERY})
        code = codes[code_gid(1)]
        self.assertEqual((code.phone, code.code_phone, code.code_phone_invalid), (None, None, False))

    def test_switch_on_reads_the_code_metafield_only(self):
        """The one added selection is the metafield on the code node; the
        rest of the query is today's text."""
        self.assertIn(METAFIELD_SELECTION, xt.CODES_QUERY_WITH_PHONE)
        self.assertEqual(xt.CODES_QUERY_WITH_PHONE.replace(" " + METAFIELD_SELECTION, "", 1), xt.CODES_QUERY)
        self.assertLess(xt.CODES_QUERY_WITH_PHONE.index(METAFIELD_SELECTION), xt.CODES_QUERY_WITH_PHONE.index("codeDiscount {"))
        self.assertIn(xt.CODES_QUERY_WITH_PHONE, xt.READ_QUERIES)
        self.assertNotIn("metafieldsSet", xt.CODES_QUERY_WITH_PHONE)
        page = self.page(phone_node(1, {"value": sg(5)}))
        client, transport = self.client([page, page], code_phone=True)
        codes, _ = client.codes(1)
        self.assertEqual({b["query"] for b in transport.bodies}, {xt.CODES_QUERY_WITH_PHONE})
        self.assertEqual((codes[code_gid(1)].code_phone, codes[code_gid(1)].code_phone_invalid), (sg(5), False))
        self.assertNotIn(sg(5), repr(codes[code_gid(1)]))

    def test_metafield_value_uses_the_shopify_phone_normaliser(self):
        """Controller 15 Dec: the code phone goes through the same
        ``phone_member_no`` as the Shopify phone, so ``+65`` and 8 digits,
        8 digits alone, ``65`` and 8 digits and spaced forms all give 65 + 8
        digits. A blank value is absent; what the normaliser refuses is
        treated as absent and marked invalid; nothing stops the read."""
        for metafield, expected in (("absent", (None, False)), (None, (None, False)), ({"value": ""}, (None, False)),
                                    ({"value": " "}, (None, False))):
            code = xt.parse_code(phone_node(1, metafield), read_code_phone=True)
            self.assertEqual((code.code_phone, code.code_phone_invalid), expected, metafield)
        spaced = "+65 " + local(5)[:4] + " " + local(5)[4:]
        for value in (sg(5), "+" + sg(5), local(5), " " + sg(5), sg(5) + " ", spaced, "(65) " + local(5)):
            code = xt.parse_code(phone_node(1, {"value": value}), read_code_phone=True)
            self.assertEqual((code.code_phone, code.code_phone_invalid), (sg(5), False), value)
            self.assertEqual(code.code_phone, xb_member_sync.phone_member_no(value)[0])  # one normaliser, not a copy
        bad_values = ("abc", "65" + "1" * 8, "6591234", "+65" + "1" * 8, "0" + local(5), local(5) + "x",
                      int(sg(5)), None, True, ["x"], {"v": 1})
        for value in bad_values:
            code = xt.parse_code(phone_node(1, {"value": value}), read_code_phone=True)
            self.assertEqual((code.code_phone, code.code_phone_invalid), (None, True), value)
        for metafield in ("text", ["x"], 7, {"other": sg(5)}):
            code = xt.parse_code(phone_node(1, metafield), read_code_phone=True)
            self.assertEqual((code.code_phone, code.code_phone_invalid), (None, True), metafield)
        # Read only when asked: today's parse never looks at the key.
        code = xt.parse_code(phone_node(1, {"value": sg(5)}))
        self.assertEqual((code.code_phone, code.code_phone_invalid), (None, False))
        # A code that is not the XT shape keeps no code phone.
        code = xt.parse_code(phone_node(1, {"value": sg(5)}, percentage=0.2), read_code_phone=True)
        self.assertEqual((code.problem, code.code_phone), ("not_15_percent", None))


class CodePhoneEngineTests(Base):
    def test_switch_is_off_by_default_shown_and_checked(self):
        self.assertIs(self.cfg().code_phone_enabled, False)
        self.assertIs(self.cfg().summary()["code_phone_enabled"], False)
        self.assertIs(self.cfg(code_phone_enabled=True).summary()["code_phone_enabled"], True)
        for bad in ("yes", 1, None):
            self.assertEqual(self.code(lambda: self.cfg(code_phone_enabled=bad)), "xt_config_code_phone_enabled_invalid", bad)
        for path in (EXAMPLE_CONFIG, LIVE_EXAMPLE_CONFIG):
            self.assertIs(json.loads(path.read_text(encoding="utf-8"))["code_phone_enabled"], False, path.name)

    def test_no_phone_traveller_matched_by_the_code_phone_only_with_the_switch_on(self):
        """G0 acceptance S2 row 1."""
        code = self.shopify.add(make_code(1, code_phone=sg(1)))
        self.book.members[sg(1)] = "GUEST"
        self.book.receipt(sg(1), date(2026, 11, 20))
        result = self.run_engine()
        self.assertEqual((result["counts"]["till_status:no_phone"], result["counts"]["in_store_uses"]), (1, 0))
        self.assertFalse([key for key in result["counts"] if key.startswith(("match_source:", "code_phone", "phone_"))])
        result = self.run_engine(code_phone_enabled=True)
        counts = result["counts"]
        self.assertEqual((counts["till_status:matched"], counts["match_source:code_phone"], counts["in_store_uses"], counts["would_lower"]),
                         (1, 1, 1, 1))
        self.assertNotIn("till_status:no_phone", counts)
        self.run_engine(apply=True, code_phone_enabled=True)
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2)])

    def test_switch_off_counts_exactly_as_without_any_code_phone(self):
        """Off, a code phone changes nothing at all: same counts, refs and alerts."""
        self.guest_code(1, online=1)
        self.book.receipt(sg(1), date(2026, 11, 20))
        self.shopify.add(make_code(2))
        self.shopify.add(make_code(3, phone_n=3))
        self.book.members[sg(2)] = "GUEST"
        self.book.receipt(sg(2), date(2026, 11, 21))
        self.run_engine()
        before = self.run_engine()  # the second run: once-a-day alerts already spent
        for n, phone in ((1, sg(9)), (2, sg(2)), (3, sg(2))):
            self.shopify.store[code_gid(n)] = dataclasses.replace(self.shopify.store[code_gid(n)], code_phone=phone)
        self.shopify.add(make_code(4, code_phone_invalid=True))
        after = self.run_engine()
        # G2 r1 F4: a run with link and Shopify phone matches, off, adds none of the slice's counts or refs.
        self.assertEqual((before["counts"]["till_status:matched"], after["counts"]["till_status:matched"]), (1, 1))
        self.assertEqual(after["counts"]["till_status:no_till_record"], 1)
        new_keys = [key for key in after["counts"] if key.startswith(("match_source:", "code_phone", "phone_"))
                    or key in ("till_status:phone_shared", "till_status:code_phone_conflict")]
        self.assertEqual(new_keys, [])
        self.assertFalse([r for r in after["refs"] if r["code"] in ("phone_shared", "code_phone_conflict")])
        self.assertEqual(after["counts"]["till_status:no_phone"], before["counts"]["till_status:no_phone"] + 1)
        after["counts"]["till_status:no_phone"] -= 1
        after["counts"]["codes_read"] -= 1
        after["counts"]["codes_open"] -= 1
        self.assertEqual((after["counts"], after["alerts"], after["refs"]), (before["counts"], before["alerts"], before["refs"]))

    def test_matched_traveller_member_no_works_as_today(self):
        """A code-phone match is an ordinary match: a MEMBER record's
        receipts are never XT uses."""
        self.shopify.add(make_code(1, code_phone=sg(1)))
        self.book.members[sg(1)] = "MEMBER"
        self.book.receipt(sg(1), date(2026, 11, 20))
        result = self.run_engine(code_phone_enabled=True)
        self.assertEqual((result["counts"]["till_status:member"], result["counts"]["in_store_uses"]), (1, 0))

    def test_one_code_phone_on_two_customers_is_no_match(self):
        """G0 acceptance S2 row 2: both codes ``phone_shared``, no use. The
        alert workflow takes no new code yet, so it is a count and a ref."""
        self.shopify.add(make_code(1, code_phone=sg(7)))
        self.shopify.add(make_code(2, code_phone=sg(7)))
        self.book.members[sg(7)] = "GUEST"
        self.book.receipt(sg(7), date(2026, 11, 20))
        result = self.run_engine(code_phone_enabled=True)
        self.assertEqual((result["counts"]["till_status:phone_shared"], result["counts"]["in_store_uses"]), (2, 0))
        self.assertNotIn("match_source:code_phone", result["counts"])
        self.assertEqual(sorted(r["xt_code"] for r in result["refs"] if r["code"] == "phone_shared"), [code_name(1), code_name(2)])
        self.assertNotIn("phone_shared", result["alerts"])
        self.assertNotIn("phone_shared", xt.ALERT_CODES)
        self.assertEqual([c for c in self.book.calls[-1][0] if c in (sg(7), local(7))], [])  # the shared number is not even read

    def test_two_codes_of_one_customer_with_one_code_phone_match(self):
        self.shopify.add(make_code(1, customer_n=5, code_phone=sg(5)))
        self.shopify.add(make_code(2, customer_n=5, code_phone=sg(5), created=date(2026, 11, 10)))
        self.book.members[sg(5)] = "GUEST"
        result = self.run_engine(code_phone_enabled=True)
        self.assertEqual((result["counts"]["till_status:matched"], result["counts"]["match_source:code_phone"]), (2, 2))
        self.assertNotIn("till_status:phone_shared", result["counts"])

    def test_code_phone_of_another_customers_phone_or_link_is_no_match(self):
        """The other customer's own phone or link wins; the code phone is
        refused."""
        self.shopify.add(make_code(1, phone_n=1))
        self.shopify.add(make_code(2, code_phone=sg(1)))
        self.guest_code(3)
        self.shopify.add(make_code(4, code_phone=sg(3)))
        self.book.members[sg(1)] = "GUEST"
        self.book.receipt(sg(1), date(2026, 11, 20))
        result = self.run_engine(code_phone_enabled=True)
        counts = result["counts"]
        self.assertEqual((counts["till_status:matched"], counts["till_status:phone_shared"]), (2, 2))
        self.assertEqual((counts["match_source:customer_phone"], counts["match_source:link"]), (1, 1))
        self.assertEqual((counts["in_store_uses"], counts["would_lower"]), (1, 1))
        lowered = [r["xt_code"] for r in result["refs"] if r["code"] == "would_lower"]
        self.assertEqual(lowered, [code_name(1)])

    def test_customer_phone_wins_over_a_different_code_phone(self):
        """G0 acceptance S2 row 3."""
        self.shopify.add(make_code(1, phone_n=1, code_phone=sg(2)))
        self.book.members[sg(1)] = "GUEST"
        self.book.members[sg(2)] = "GUEST"
        self.book.receipt(sg(2), date(2026, 11, 20))  # the code phone's record: never read for this code
        self.book.receipt(sg(1), date(2026, 11, 21))
        result = self.run_engine(code_phone_enabled=True)
        counts = result["counts"]
        self.assertEqual((counts["match_source:customer_phone"], counts["phone_sources_differ"], counts["in_store_uses"]), (1, 1, 1))
        self.assertNotIn(sg(2), self.book.calls[-1][0])
        self.shopify.store[code_gid(1)] = dataclasses.replace(self.shopify.store[code_gid(1)], code_phone=sg(1))
        self.assertNotIn("phone_sources_differ", self.run_engine(code_phone_enabled=True)["counts"])

    def test_link_still_wins(self):
        self.guest_code(1, code_phone=sg(9))
        self.book.members[sg(9)] = "GUEST"
        result = self.run_engine(code_phone_enabled=True)
        self.assertEqual((result["counts"]["match_source:link"], result["counts"]["till_status:matched"]), (1, 1))
        self.assertNotIn(sg(9), self.book.calls[-1][0])

    def test_plus65_and_bare_8_digit_code_phones_match_either_till_member_no_shape(self):
        """Controller 15 Dec (VM read: till MemberNos are 65 + 8 digits or 8
        digits): a code phone written ``+65`` + 8 digits or as 8 digits alone
        finds the record in either shape, as the Shopify phone does."""
        for n, written, till_no in ((1, "+65" + local(1), local(1)), (2, local(2), sg(2)), (3, "+65" + local(3), sg(3)),
                                    (4, local(4), local(4))):
            phone, invalid = xt.parse_code_phone({"metafield": {"value": written}})
            self.assertFalse(invalid, written)
            self.shopify.add(make_code(n, code_phone=phone))
            self.book.members[till_no] = "GUEST"
            self.book.receipt(till_no, date(2026, 11, 20))
        result = self.run_engine(code_phone_enabled=True)
        counts = result["counts"]
        self.assertEqual((counts["till_status:matched"], counts["match_source:code_phone"], counts["in_store_uses"], counts["would_lower"]),
                         (4, 4, 4, 4))

    def test_bad_code_phone_is_absent_and_counted(self):
        """G0 acceptance S2 row 5."""
        self.shopify.add(make_code(1, code_phone_invalid=True))
        result = self.run_engine(code_phone_enabled=True)
        self.assertEqual((result["counts"]["till_status:no_phone"], result["counts"]["code_phone_invalid"]), (1, 1))
        self.assertEqual(result["status"], "ok")


class CodePhoneG2Round1Tests(Base):
    """G2 round 1 (PR 496, head a0f1942): the reviewer's probes P1-P5, kept
    as permanent tests, with the Controller's F3 ruling."""

    def test_p1_code_phone_also_on_a_shopify_phone_customers_code_is_no_match(self):
        """F1 (High): X matched by its Shopify phone still holds its code phone."""
        self.shopify.add(make_code(1, phone_n=1, code_phone=sg(7)))  # X
        self.shopify.add(make_code(2, code_phone=sg(7)))  # Y
        self.book.members[sg(1)] = "GUEST"
        self.book.members[sg(7)] = "GUEST"
        self.book.receipt(sg(7), date(2026, 11, 20))
        result = self.run_engine(code_phone_enabled=True)
        counts = result["counts"]
        self.assertEqual(counts.get("till_status:phone_shared"), 1)
        self.assertEqual(counts.get("in_store_uses"), 0)
        self.assertEqual((counts.get("till_status:matched"), counts.get("match_source:customer_phone")), (1, 1))
        self.assertNotIn("match_source:code_phone", counts)
        self.assertEqual([r["xt_code"] for r in result["refs"] if r["code"] == "phone_shared"], [code_name(2)])

    def test_p2_code_phone_also_on_a_linked_customers_code_is_no_match(self):
        """F1 (High): the same when X is matched by its link."""
        self.guest_code(3, code_phone=sg(7))
        self.shopify.add(make_code(2, code_phone=sg(7)))
        self.book.members[sg(7)] = "GUEST"
        self.book.receipt(sg(7), date(2026, 11, 20))
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual(counts.get("till_status:phone_shared"), 1)
        self.assertEqual(counts.get("in_store_uses"), 0)
        self.assertEqual(counts.get("match_source:link"), 1)

    def test_p2b_shared_phone_blocks_type_moves_and_creates_for_the_second_customer(self):
        """F1 effect: no TREKKERS move or create for Y on the shared number."""
        self.shopify.add(make_code(1, phone_n=1, code_phone=sg(7)))
        self.shopify.add(make_code(2, code_phone=sg(7)))
        self.book.members[sg(1)] = "GUEST"
        self.book.members[sg(7)] = "GUEST"
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual((counts.get("would_type_on"), counts.get("would_create")), (1, None))  # X only

    def test_p3_link_in_8_digit_form_blocks_code_phone(self):
        self.book.members[local(3)] = "GUEST"
        self.sync_links.append((customer_gid(3), local(3)))
        self.shopify.add(make_code(3))
        self.shopify.add(make_code(4, code_phone=sg(3)))
        self.book.receipt(local(3), date(2026, 11, 20))
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual(counts.get("till_status:phone_shared"), 1)
        self.assertEqual(counts.get("in_store_uses"), 1)

    def test_p4_reader_accepts_any_member_number_the_normaliser_gives(self):
        """INT-AUT355-005 (owner, 18 Dec 2026; supersedes the Singapore-only
        part of INT-AUT355-003): a foreign mobile counts, as for the Shopify
        phone. Every value ``phone_member_no`` takes with state ok is used as
        it gives it; what it refuses stays absent and invalid."""
        foreign = ("60" + "1" * 9, "+60" + "1" * 9, "1" * 9, "44" + "1" * 11, "+86" + "1" * 11, "+44" + "7" * 10)  # fake, built in code
        for value in foreign:
            digits, state = xb_member_sync.phone_member_no(value)
            self.assertEqual(state, "ok", value)
            self.assertEqual(xt.parse_code_phone({"metafield": {"value": value}}), (digits, False), value)
        for value in (sg(5), "+" + sg(5), local(5)):
            self.assertEqual(xt.parse_code_phone({"metafield": {"value": value}}), (sg(5), False), value)
        for value in ("1234567", "+1234567", "traveller phone", "0" + "1" * 9, "+0" + "1" * 9, "1" * 16, "+65" + "1" * 8):
            self.assertEqual(xt.parse_code_phone({"metafield": {"value": value}}), (None, True), value)

    def test_p4b_foreign_code_phone_matches_the_member_with_those_digits(self):
        """INT-AUT355-005: a ``+44`` code phone finds the AutoCount member
        whose MemberNo is 44 and the 10 digits (one form: no Singapore 8-digit
        alternative), and counts its use like any phone match."""
        foreign = "44" + "7" * 10  # fake, built in code
        phone, invalid = xt.parse_code_phone({"metafield": {"value": "+" + foreign}})
        self.assertEqual((phone, invalid), (foreign, False))
        self.shopify.add(make_code(1, code_phone=phone))
        self.book.members[foreign] = "GUEST"
        self.book.receipt(foreign, date(2026, 11, 20))
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual((counts.get("till_status:matched"), counts.get("match_source:code_phone"), counts.get("in_store_uses"),
                          counts.get("would_lower")), (1, 1, 1, 1))
        self.assertNotIn("code_phone_invalid", counts)
        self.assertIn(foreign, self.book.calls[-1][0])

    def test_p4c_foreign_code_phone_held_by_another_customer_is_shared(self):
        """The shared-number rule holds for a foreign number: another
        customer's Shopify phone with the same digits blocks the code-phone
        match (``phone_shared``); that customer keeps its own match."""
        foreign = "44" + "7" * 10  # fake, built in code
        self.shopify.add(dataclasses.replace(make_code(1), phone="+" + foreign))
        self.shopify.add(make_code(2, code_phone=foreign))
        self.book.members[foreign] = "GUEST"
        self.book.receipt(foreign, date(2026, 11, 20))
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual((counts.get("till_status:phone_shared"), counts.get("match_source:customer_phone"), counts.get("in_store_uses")),
                         (1, 1, 1))
        self.assertNotIn("match_source:code_phone", counts)

    def test_p4e_foreign_code_phone_is_looked_up_in_its_one_form_only(self):
        """#355 row 11 (PR 525 G2 L3): a foreign code phone is read from
        AutoCount in its one member-number form only. No Singapore form is
        made from it, even when its last 8 digits look like a Singapore
        mobile: the Singapore members holding those digits (8-digit or 65
        form) are never read, so their receipts never count for this code."""
        foreign = "852" + local(1)  # fake, built in code; its last 8 digits are local(1)
        self.shopify.add(make_code(1, code_phone=foreign))
        for member_no in (foreign, local(1), sg(1)):
            self.book.members[member_no] = "GUEST"
        self.book.receipt(foreign, date(2026, 11, 20))
        self.book.receipt(local(1), date(2026, 11, 21))
        self.book.receipt(sg(1), date(2026, 11, 22))
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual({numbers for numbers, _start, _end in self.book.calls}, {(foreign,)})
        self.assertEqual((counts.get("till_status:matched"), counts.get("match_source:code_phone"), counts.get("in_store_uses")),
                         (1, 1, 1))

    def test_p4f_8_digit_foreign_code_phone_keeps_its_plus_and_one_form(self):
        """#355 row 13 (PR 525 G2 L7), the till side: the codes workflow
        writes a foreign number of 8 digits in all with its ``+`` (its 8
        digits alone would read as Singapore). The reader takes it as that
        foreign number, looked up in its one form, never as 65 + the digits."""
        written = "+" + local(3)
        self.assertEqual(xt.parse_code_phone({"metafield": {"value": written}}), (local(3), False))
        self.assertEqual(xt.parse_code_phone({"metafield": {"value": local(3)}}), (sg(3), False), "8 digits alone are Singapore")
        self.shopify.add(make_code(1, code_phone=xt.parse_code_phone({"metafield": {"value": written}})[0]))
        self.book.members[sg(3)] = "GUEST"
        self.book.receipt(sg(3), date(2026, 11, 20))
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual({numbers for numbers, _start, _end in self.book.calls}, {(local(3),)})
        self.assertEqual((counts.get("match_source:code_phone"), counts.get("in_store_uses", 0)), (1, 0), "65 + the digits is not read")

    def test_p4d_two_different_foreign_code_phones_on_one_customer_conflict(self):
        """The conflict rule holds for foreign numbers too."""
        self.shopify.add(make_code(1, customer_n=5, code_phone="44" + "7" * 10))
        self.shopify.add(make_code(2, customer_n=5, code_phone="60" + "1" * 9, created=date(2026, 11, 10)))
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual(counts.get("till_status:code_phone_conflict"), 2)
        self.assertNotIn("match_source:code_phone", counts)

    def test_p5_one_customer_with_two_different_code_phones_gets_no_code_phone_match(self):
        """F3 (Controller ruling): two or more different code phones on one
        customer's codes: no code-phone match for that customer, counted, a
        ref per code; neither number is read, nothing moved or created."""
        self.shopify.add(make_code(1, customer_n=5, code_phone=sg(1)))
        self.shopify.add(make_code(2, customer_n=5, code_phone=sg(2), created=date(2026, 11, 10)))
        self.book.members[sg(1)] = "GUEST"
        self.book.receipt(sg(1), date(2026, 11, 20))
        result = self.run_engine(code_phone_enabled=True)
        counts = result["counts"]
        self.assertEqual(counts.get("till_status:code_phone_conflict"), 2)
        for key in ("till_status:matched", "till_status:no_till_record", "match_source:code_phone", "would_type_on", "would_create"):
            self.assertNotIn(key, counts)
        self.assertEqual(counts.get("in_store_uses"), 0)
        self.assertEqual(sorted(r["xt_code"] for r in result["refs"] if r["code"] == "code_phone_conflict"), [code_name(1), code_name(2)])
        self.assertFalse({sg(1), local(1), sg(2), local(2)} & set(self.book.calls[-1][0]))
        self.assertNotIn("code_phone_conflict", result["alerts"])

    def test_p5b_one_code_phone_is_the_customers_phone_for_all_their_codes(self):
        """Like the Shopify phone, the code phone belongs to the customer:
        their other code (here with an invalid value) matches by it too."""
        self.shopify.add(make_code(1, customer_n=5, code_phone=sg(1)))
        self.shopify.add(make_code(2, customer_n=5, code_phone_invalid=True, created=date(2026, 11, 10)))
        self.book.members[sg(1)] = "GUEST"
        counts = self.run_engine(code_phone_enabled=True)["counts"]
        self.assertEqual((counts.get("match_source:code_phone"), counts.get("code_phone_invalid"), counts.get("till_status:matched")),
                         (2, 1, 2))
        self.assertNotIn("till_status:code_phone_conflict", counts)


# --------------------------------------------------------------------------
# Alerts and the CLI
# --------------------------------------------------------------------------

class AlertTests(Base):
    def alert_cfg(self):
        alert = dict(raw_config(self.root, self.sync_root, self.core_root)["alert"], webhook_enabled=True,
                     webhook_url="https://n8n.example.com/webhook/xt-till", secret_env_var="XB_XT_ALERT_SECRET")
        return self.cfg(alert=alert)

    def test_payload_is_closed(self):
        payload = xt.build_alert_payload("a" * 32, None, ["pos_sync_stale", "made_up", "pos_sync_stale"], {"codes_read": 2, "x": 5, "closed": -1})
        self.assertEqual(tuple(payload), xt.ALERT_PAYLOAD_KEYS)
        self.assertEqual(payload["alerts"], ["pos_sync_stale"])
        self.assertEqual(payload["counts"], dict.fromkeys(xt.EMAIL_COUNT_KEYS, 0) | {"codes_read": 2})
        failed = xt.build_alert_payload("bad id", "made_up", [], {})
        self.assertEqual((failed["run_id"], failed["status"], failed["failure_code"]), ("unknown", "failed", "internal_error"))

    def test_once_a_day_per_problem(self):
        config = self.alert_cfg()
        sent = []

        def transport(url, headers, body, timeout):
            sent.append(json.loads(body))
            return 200

        env = {"XB_XT_ALERT_SECRET": "fake-secret-not-real"}
        call = lambda now, **kw: xt.send_alert(config, self.root, run_id="b" * 32, now=now, environ=env, transport=transport, **kw)
        self.assertEqual(call(NOW, failure_code=None, alerts=["pos_sync_stale"], counts={}), "sent")
        self.assertEqual(call(NOW + timedelta(hours=1), failure_code=None, alerts=["pos_sync_stale"], counts={}), "suppressed")
        self.assertEqual(call(NOW + timedelta(hours=2), failure_code=None, alerts=["pos_sync_stale", "write_uncertain"], counts={}), "sent")
        self.assertEqual(sent[-1]["alerts"], ["write_uncertain"])
        self.assertEqual(call(NOW + timedelta(days=1), failure_code=None, alerts=["pos_sync_stale"], counts={}), "sent")
        self.assertEqual(call(NOW, failure_code="sql_read_failed", alerts=[], counts={}), "sent")
        self.assertEqual(call(NOW, failure_code=None, alerts=[], counts={}), "no_alert")
        for body in sent:
            self.assertNotIn("fake-secret", json.dumps(body))

    def test_failed_send_retries_next_run(self):
        config = self.alert_cfg()
        env = {"XB_XT_ALERT_SECRET": "fake-secret-not-real"}
        self.assertEqual(xt.send_alert(config, self.root, run_id="c" * 32, now=NOW, failure_code=None, alerts=["clock_mismatch"], counts={},
                                       environ=env, transport=lambda *a: 500), "send_failed")
        self.assertEqual(xt.send_alert(config, self.root, run_id="c" * 32, now=NOW, failure_code=None, alerts=["clock_mismatch"], counts={},
                                       environ=env, transport=lambda *a: 204), "sent")


class CliTests(Base):
    def write_config(self, **overrides) -> Path:
        path = self.temp / "xt.json"
        path.write_text(json.dumps(raw_config(self.root, self.sync_root, self.core_root, **overrides)), encoding="utf-8")
        return path

    def main(self, *argv, factory=None):
        from io import StringIO

        out = StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(xt.dl, "verify_private_state", lambda root: None), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.temp / "elsewhere")}):
            code = xt.main(list(argv), engine_factory=factory, clock=lambda: self.now, environ={})
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def factory(self, config, ledger, apply):
        return xt.XtEngine(config, ledger, shopify=self.shopify, book=self.book, inputs=lambda: (self.sync_links, self.claims, self.voided))

    def test_check_config_init_observe_status_digest(self):
        path = str(self.write_config())
        code, out = self.main("check-config", "--config", path)
        self.assertEqual((code, out["status"]), (0, "ok"))
        self.assertEqual(self.main("init", "--config", path)[1], {"status": "initialised"})
        code, member_no = self.guest_code(1, online=1)
        self.book.receipt(member_no, date(2026, 11, 20))
        code, out = self.main("observe", "--config", path, factory=self.factory)
        self.assertEqual((code, out["counts"]["would_lower"], out["alert_status"]), (0, 1, "disabled"))
        self.assert_private(out)
        status = self.main("status", "--config", path)[1]
        # Slice S3 (G2 L1): status shows whether the member core is ready
        # for AutoCount moves (here no member core ledger: not ready).
        self.assertEqual((status["runs"], status["member_core_ready"]), (1, False))
        ready = (json.loads(Path(path).read_text(encoding="utf-8"))["xt_member_type"], dl.ts(self.now), dl.ts(self.now))
        with mock.patch.object(xt.tags, "read_member_core_traveller_type", lambda config: ready):
            self.assertIs(self.main("status", "--config", path)[1]["member_core_ready"], True)
        code, digest = self.main("digest", "--config", path)
        self.assertEqual((digest["runs"]["completed"], digest["latest"]["would_lower"]), (1, 1))

    def test_check_config_refuses_ac2_writes_without_an_initialised_type_move_ledger(self):
        """#268 S1: with the AutoCount switch on, check-config refuses a
        type-move root that holds no initialised ledger (before: ok, and the
        first AutoCount move raised inside the run)."""
        move_root = self.temp / "type move"  # a space in the root
        move_root.mkdir()
        path = str(self.write_config(ac2_write_enabled=True, type_move_state_root=str(move_root)))
        self.assertEqual(self.main("check-config", "--config", path), (2, {"status": "refused", "code": "type_move_ledger_missing"}))
        self.assertEqual(list(move_root.iterdir()), [])  # the check creates nothing
        tm.MoveLedger(move_root).close()  # the schema without ``init``
        self.assertEqual(self.main("check-config", "--config", path), (2, {"status": "refused", "code": "type_move_ledger_not_initialised"}))
        ledger = tm.MoveLedger(move_root)
        try:
            ledger.init_meta("AED_TESTINGAPI")
        finally:
            ledger.close()
        code, out = self.main("check-config", "--config", path)
        self.assertEqual((code, out["status"], out["s2_switches"]["ac2_write_enabled"]), (0, "ok", True))

    def test_check_config_refuses_a_type_move_ledger_for_the_other_book(self):
        """PR 516 G2 L2: the live book's type-move ledger under a test-book
        config is refused (before: ok), and the check leaves no -wal or -shm
        file (L3)."""
        move_root = self.temp / "type move"
        move_root.mkdir()
        ledger = tm.MoveLedger(move_root)
        try:
            ledger.init_meta("AED_XBOUNDARIES")
        finally:
            ledger.close()
        path = str(self.write_config(ac2_write_enabled=True, type_move_state_root=str(move_root)))
        self.assertEqual(self.main("check-config", "--config", path), (2, {"status": "refused", "code": "type_move_ledger_binding_mismatch"}))
        self.assertEqual([p.name for p in move_root.iterdir() if p.name.endswith(("-wal", "-shm"))], [])

    def test_live_book_check_config_refuses_a_test_book_type_move_ledger(self):
        """PR 519 G2 L1: the other direction, through the tool. A live-book
        config with the AutoCount switch on whose type-move root holds the
        test book's ledger is refused. This fails if check-config checks the
        ledger against a fixed book instead of ``config.autocount_book``.
        Positive control: the live book's ledger there, the same config is
        ok."""
        move_root = self.temp / "type move"
        move_root.mkdir()

        def init_move_ledger(book: str) -> None:
            for item in move_root.iterdir():
                item.unlink()
            ledger = tm.MoveLedger(move_root)
            try:
                ledger.init_meta(book)
            finally:
                ledger.close()

        init_move_ledger(xb_member_sync.TEST_BOOK)
        path = str(self.write_config(ac2_write_enabled=True, type_move_state_root=str(move_root), autocount_book=xb_member_sync.LIVE_BOOK,
                                     ac2_credential_target=xb_member_sync.LIVE_CREDENTIAL_TARGET, ac2_login_mode="owner_shared"))
        self.assertEqual(self.main("check-config", "--config", path), (2, {"status": "refused", "code": "type_move_ledger_binding_mismatch"}))
        init_move_ledger(xb_member_sync.LIVE_BOOK)
        code, out = self.main("check-config", "--config", path)
        self.assertEqual((code, out["status"], out["autocount_book"], out["s2_switches"]["ac2_write_enabled"]), (0, "ok", xb_member_sync.LIVE_BOOK, True))

    def test_check_config_without_the_ac2_switch_is_unchanged(self):
        absent = self.temp / "absent"
        path = str(self.write_config(shopify_write_enabled=True, tag_write_enabled=True, type_move_state_root=str(absent)))
        code, out = self.main("check-config", "--config", path)
        self.assertEqual((code, out["status"]), (0, "ok"))
        self.assertFalse(absent.exists())

    def test_apply_and_undo_refused_with_switch_off_before_any_read(self):
        path = str(self.write_config())
        self.main("init", "--config", path)
        for command, refusal in ((("apply",), "xt_writes_disabled"), (("undo-shopify", "--max", "1"), "xt_shopify_write_disabled"),
                                 (("undo", "--max", "1"), "xt_ac2_write_disabled")):
            code, out = self.main(*command, "--config", path, factory=self.factory)
            self.assertEqual((code, out["code"]), (2, refusal))
        self.assertEqual(self.book.calls, [])

    def test_uninitialised_ledger_is_refused(self):
        path = str(self.write_config())
        code, out = self.main("observe", "--config", path, factory=self.factory)
        self.assertEqual((code, out["code"]), (2, "xt_ledger_not_initialised"))

    def test_failed_run_exits_1(self):
        path = str(self.write_config())
        self.main("init", "--config", path)
        self.shopify.fail_read = "shopify_graphql_error"
        code, out = self.main("observe", "--config", path, factory=self.factory)
        self.assertEqual((code, out["failure_code"]), (1, "shopify_read_failed"))


# --------------------------------------------------------------------------
# #508: add-use and remove-use, a missed in-store use added by receipt
# (15 Dec no-phone G0, slice 3, with its state model)
# --------------------------------------------------------------------------

RECEIPT_DAY = date(2026, 11, 20)
JOB = "job-xt-add-1"


class AddUseTests(Base):
    """A till sale rung with no member on the receipt (the 15 Dec 18:07
    kind) cannot be matched to a traveller. ``add-use`` records it against
    a named code after the receipt passes read-only checks; every run then
    counts it like a matched receipt. Fake data only."""

    def no_phone_code(self, n=1, **kw) -> xt.XtCode:
        """A traveller the till cannot match: no link and no Shopify phone."""
        return self.shopify.add(make_code(n, **kw))

    def walk_in(self, day=RECEIPT_DAY, **kw) -> str:
        """A completed 15% receipt with no member on it; returns its DocNo."""
        return self.book.doc_no(self.book.receipt(None, day, **kw))

    def use(self, command, code, receipt, *, apply=True, by=JOB, config=None) -> dict:
        engine = self.engine(config)
        call = engine.add_use if command == "add-use" else engine.remove_use
        result = call(code_name=code, receipt=receipt, by=by, apply=apply)
        self.assert_private(result)
        self.assertNotIn(receipt, json.dumps(result))  # the receipt number is masked to its last 3
        return result

    def refused(self, command, code, receipt, *, by=JOB, config=None) -> str:
        return self.code(lambda: self.use(command, code, receipt, by=by, config=config))

    def table(self, name: str) -> int:
        ledger = self.ledgers[0] if self.ledgers else self.ledger()
        return ledger.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]

    def tables(self) -> dict[str, int]:
        return {name: self.table(name) for name in ("added_uses", "runs", "travellers", "reviews", "code_writes")}

    def limit(self, code: xt.XtCode) -> int:
        return self.shopify.store[code.gid].usage_limit

    def test_accepted_add_counts_like_a_matched_receipt_and_remove_use_takes_it_back(self):
        code = self.no_phone_code(1)
        receipt = self.walk_in()
        self.assertEqual(self.run_engine()["counts"]["in_store_uses"], 0)  # nothing on the receipt links it to the code
        dry = self.use("add-use", code.name, receipt, apply=False)
        self.assertEqual((dry["status"], dry["command"], dry["in_store_uses"], dry["in_store_uses_after"]), ("ok", "add-use-dry-run", 0, 1))
        self.assertEqual(dry["receipt_masked"], xt.mask(receipt))
        self.assertTrue(dry["receipt_masked"].endswith(receipt[-3:]) and receipt[:-3] not in dry["receipt_masked"])
        self.assertEqual(set(dry["checks"]), set(xt.ADD_USE_CHECKS))
        self.assertEqual(self.table("added_uses"), 0)
        done = self.use("add-use", code.name.lower(), receipt)  # the code name in any case
        self.assertEqual((done["status"], done["command"]), ("ok", "add-use"))
        self.assertEqual(self.table("added_uses"), 1)
        observe = self.run_engine()
        self.assertEqual((observe["counts"]["in_store_uses"], observe["counts"]["added_uses"], observe["counts"]["would_lower"]), (1, 1, 1))
        applied = self.run_engine(apply=True)
        self.assertEqual(self.limit(code), 2)
        self.assertNotIn("limit_changed_outside", applied["alerts"])
        removed = self.use("remove-use", code.name, receipt)
        self.assertEqual((removed["status"], removed["command"]), ("ok", "remove-use"))
        again = self.run_engine(apply=True)
        self.assertEqual((again["counts"]["raised"], again["counts"]["in_store_uses"], self.limit(code)), (1, 0, 3))
        self.assertNotIn("added_uses", again["counts"])
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2), ("limit", code.gid, 3)])

    def test_each_refusal_reason_writes_nothing(self):
        """The receipt and code checks, each refused with its plain reason
        and no ledger row or run row."""

        def code_setup(**kw):
            def setup():
                return self.no_phone_code(1, **kw).name, self.walk_in()
            return setup

        def receipt_setup(**kw):
            def setup():
                return self.no_phone_code(1, ends=date(2026, 11, 25)).name, self.walk_in(**kw)
            return setup

        def counted_by_member():
            code, member_no = self.guest_code(1)
            return code.name, self.book.doc_no(self.book.receipt(member_no, RECEIPT_DAY))

        def traveller_is_member():
            code, _member_no = self.guest_code(1, member_type="MEMBER")
            return code.name, self.walk_in()

        def traveller_type_unknown():
            code, _member_no = self.guest_code(1, member_type="OTHER")
            return code.name, self.walk_in()

        def another_persons_member_no():
            self.book.members[sg(9)] = "MEMBER"
            return self.no_phone_code(1).name, self.book.doc_no(self.book.receipt(sg(9), RECEIPT_DAY))

        def member_travellers_own_receipt():
            # A MEMBER traveller's own sale, which no run counts, given to another traveller's code.
            self.guest_code(2, member_type="MEMBER")
            return self.no_phone_code(1).name, self.book.doc_no(self.book.receipt(sg(2), RECEIPT_DAY))

        def ambiguous():
            self.book.receipt(None, RECEIPT_DAY, doc_no="R777777")
            self.book.receipt(None, RECEIPT_DAY, doc_no="R777777")
            return self.no_phone_code(1).name, "R777777"

        cases = [
            ("receipt_not_found", lambda: (self.no_phone_code(1).name, "R999999")),
            ("receipt_ambiguous", ambiguous),
            ("receipt_cancelled", receipt_setup(cancelled="T")),
            ("receipt_not_above_zero", receipt_setup(positive=0)),
            ("receipt_no_member_rate_line", receipt_setup(discount="20.00%")),
            ("receipt_no_member_rate_line", receipt_setup(discount=None)),
            ("receipt_time_missing", receipt_setup(rung=None)),
            ("receipt_outside_code_days", receipt_setup(day=date(2026, 10, 31))),  # before the code was made
            ("receipt_outside_code_days", receipt_setup(day=date(2026, 11, 26))),  # after its end day
            ("receipt_already_counted", counted_by_member),
            ("traveller_member", traveller_is_member),
            ("traveller_type_other", traveller_type_unknown),
            ("receipt_has_member_no", another_persons_member_no),
            ("receipt_has_member_no", member_travellers_own_receipt),
            ("code_not_found", lambda: ("XT-INV999999", self.walk_in())),
            ("code_not_active", code_setup(status="EXPIRED")),
            ("code_not_xt_shape", code_setup(problem="combines")),
            ("code_out_of_scope", code_setup(created=TODAY - timedelta(days=500))),
            ("code_uses_full", code_setup(online=3)),
        ]
        for expected, setup in cases:
            with self.subTest(expected=expected):
                self.shopify.store.clear()
                doc, self.book = self.book.doc, FakeBook()
                self.book.doc = doc
                self.sync_links.clear()
                code, receipt = setup()
                before = self.tables()
                self.assertEqual(self.refused("add-use", code, receipt), expected)
                self.assertEqual(self.tables(), before)

    def test_counted_by_the_remark_or_by_another_code_is_already_counted(self):
        remark_config = self.cfg(sql=dict(raw_config(self.root, self.sync_root, self.core_root)["sql"], remark_column="Remarks"))
        first, second = self.no_phone_code(1), self.no_phone_code(2)
        named = self.book.receipt(None, RECEIPT_DAY)
        self.book.remark(first.name, RECEIPT_DAY, doc_key=named)
        self.assertEqual(self.refused("add-use", second.name, self.book.doc_no(named), config=remark_config), "receipt_already_counted")
        receipt = self.walk_in()
        self.use("add-use", first.name, receipt)
        self.assertEqual(self.refused("add-use", second.name, receipt), "receipt_already_counted")
        self.assertEqual(self.refused("add-use", first.name, receipt), "already_added")

    def two_codes(self) -> tuple[xt.XtCode, xt.XtCode, str]:
        """One traveller with two codes: the first ends first and has 2 online uses."""
        first, member_no = self.guest_code(1, ends=date(2027, 1, 31), online=2)
        second = self.shopify.add(make_code(2, ends=date(2027, 6, 30), customer_n=1))
        return first, second, member_no

    def test_two_codes_a_member_receipt_never_lands_on_a_code_an_added_use_filled(self):
        """PR 511 G2 L3: an added use is fixed to its code, so it counts
        first; the traveller's member receipt then goes to their code that
        ends first and still has a use left, the second one. Before, the
        member receipt took the first code's last use, the added use made it
        4 (``over_three_uses``) and the second code was not lowered."""
        first, second, member_no = self.two_codes()
        self.use("add-use", first.name, self.walk_in())
        self.book.receipt(member_no, RECEIPT_DAY + timedelta(days=1))
        result = self.run_engine(apply=True)
        self.assertNotIn("over_three_uses", result["alerts"])
        self.assertEqual((result["counts"]["in_store_uses"], result["counts"]["added_uses"]), (2, 1))
        self.assertEqual((self.shopify.store[first.gid].status, self.limit(second)), ("EXPIRED", 2))
        self.assertEqual(sorted(self.shopify.writes), [("close", first.gid, None), ("limit", second.gid, 2)])

    def test_two_codes_add_use_counts_with_the_member_receipt_moved_to_the_other_code(self):
        """L3 in ``add-use``: the first code is full only because the
        traveller's member receipt sits on it. Adding the use moves that
        receipt to the second code, so the use is accepted (before:
        ``code_uses_full``) and the next run closes the first code at 3 and
        lowers the second, with no ``over_three_uses``."""
        first, second, member_no = self.two_codes()
        self.book.receipt(member_no, RECEIPT_DAY)
        receipt = self.walk_in(day=RECEIPT_DAY + timedelta(days=1))
        dry = self.use("add-use", first.name, receipt, apply=False)
        self.assertEqual((dry["online"], dry["in_store_uses"], dry["in_store_uses_after"]), (2, 1, 1))
        self.use("add-use", first.name, receipt)
        result = self.run_engine(apply=True)
        self.assertNotIn("over_three_uses", result["alerts"])
        self.assertEqual((self.shopify.store[first.gid].status, self.limit(second)), ("EXPIRED", 2))
        self.assertEqual(sorted(self.shopify.writes), [("close", first.gid, None), ("limit", second.gid, 2)])

    def test_two_codes_add_use_still_refuses_a_code_its_own_uses_fill(self):
        """The member receipt moves only to a code with a use left: with the
        second code full too, the first stays full and the add is refused."""
        first, second, member_no = self.two_codes()
        self.shopify.store[second.gid] = dataclasses.replace(second, online=3)
        self.book.receipt(member_no, RECEIPT_DAY)
        self.assertEqual(self.refused("add-use", first.name, self.walk_in(day=RECEIPT_DAY + timedelta(days=1))), "code_uses_full")

    def two_open_codes_with_member_receipts(self, receipts: int) -> tuple[xt.XtCode, xt.XtCode]:
        """``two_codes`` with no online use on either, and ``receipts`` of
        the traveller's member receipts on different days in both codes' days."""
        first, second, member_no = self.two_codes()
        self.shopify.store[first.gid] = dataclasses.replace(first, online=0)
        for day in range(receipts):
            self.book.receipt(member_no, RECEIPT_DAY + timedelta(days=day))
        return first, second

    def test_two_codes_add_use_on_the_later_code_refuses_when_the_moved_receipt_has_no_code_left(self):
        """PR 521 G2 M1: both codes are full from six member receipts. An
        add to the code that ends later pushes one member receipt off it;
        with no code left it lands on the first code, which would go to 4
        (``over_three_uses``). So the add is refused like before L3, and
        nothing is written."""
        first, second = self.two_open_codes_with_member_receipts(6)
        receipt = self.walk_in(day=RECEIPT_DAY + timedelta(days=7))
        before = self.tables()
        self.assertEqual(self.refused("add-use", second.name, receipt), "code_uses_full")
        self.assertEqual(self.tables(), before)
        result = self.run_engine()
        self.assertNotIn("over_three_uses", result["alerts"])
        self.assertEqual(result["counts"]["in_store_uses"], 6)

    def test_two_codes_add_use_on_the_later_code_moves_a_receipt_to_the_first_code_with_a_use_left(self):
        """The control for M1: with five member receipts the first code has
        a use left, so the receipt pushed off the second code lands there;
        the add is accepted and the next run counts both codes at 3."""
        first, second = self.two_open_codes_with_member_receipts(5)
        receipt = self.walk_in(day=RECEIPT_DAY + timedelta(days=7))
        dry = self.use("add-use", second.name, receipt, apply=False)
        self.assertEqual((dry["in_store_uses"], dry["in_store_uses_after"]), (2, 3))
        self.use("add-use", second.name, receipt)
        result = self.run_engine()
        self.assertNotIn("over_three_uses", result["alerts"])
        self.assertEqual((result["counts"]["in_store_uses"], result["counts"]["added_uses"]), (6, 1))

    def test_another_travellers_code_already_over_its_uses_does_not_refuse_the_add(self):
        """M1's check refuses only a code this add raises: another
        traveller's code already at 4 is the run's ``over_three_uses``
        alert, not a reason to refuse this code's use."""
        other, member_no = self.guest_code(2, online=3)
        self.book.receipt(member_no, RECEIPT_DAY)
        self.assertIn("over_three_uses", self.run_engine()["alerts"])
        dry = self.use("add-use", self.no_phone_code(1).name, self.walk_in(day=RECEIPT_DAY + timedelta(days=1)), apply=False)
        self.assertEqual((dry["status"], dry["in_store_uses"], dry["in_store_uses_after"]), ("ok", 0, 1))

    def test_add_use_counts_the_codes_own_earlier_added_uses(self):
        """PR 521 G2 L1: uses already added to the code count towards its
        use left (before any run closes it), so a 4th add is refused and the
        dry run shows the added uses in ``in_store_uses``."""
        code = self.no_phone_code(1)
        for day in range(2):
            self.use("add-use", code.name, self.walk_in(day=RECEIPT_DAY + timedelta(days=day)))
        third = self.walk_in(day=RECEIPT_DAY + timedelta(days=2))
        dry = self.use("add-use", code.name, third, apply=False)
        self.assertEqual((dry["in_store_uses"], dry["in_store_uses_after"]), (2, 3))
        self.use("add-use", code.name, third)
        before = self.tables()
        self.assertEqual(self.refused("add-use", code.name, self.walk_in(day=RECEIPT_DAY + timedelta(days=3))), "code_uses_full")
        self.assertEqual(self.tables(), before)
        self.assertEqual(self.shopify.store[code.gid].status, "ACTIVE")  # no run closed it: the ledger's added uses refuse it

    def test_a_repeated_receipt_number_takes_the_one_receipt_in_the_codes_days(self):
        """PR 511 G2 L4: a receipt number can name more than one receipt
        (another outlet's till, or a till counter that started again). Only
        a receipt rung in the code's days can be a use, so ``add-use`` takes
        that one and the dry run says how many receipts the number named.
        Two that could be in the code's days (one with no ring time counts
        as could) are still refused, never guessed."""
        code = self.no_phone_code(1)
        self.book.receipt(None, date(2025, 11, 20), doc_no="R777777")  # a year before the code was made
        wanted = self.book.receipt(None, RECEIPT_DAY, doc_no="R777777")
        dry = self.use("add-use", code.name, "R777777", apply=False)
        self.assertEqual((dry["receipts_named"], dry["in_store_uses_after"]), (2, 1))
        self.use("add-use", code.name, "R777777")
        self.assertEqual(self.ledgers[0].find_added_use(code.name, "R777777")["doc_key"], wanted)
        result = self.run_engine()
        self.assertEqual((result["counts"]["in_store_uses"], result["counts"]["added_uses"]), (1, 1))
        for other_day, rung in ((RECEIPT_DAY + timedelta(days=1), True), (RECEIPT_DAY, None)):
            with self.subTest(other_day=other_day, rung=rung):
                self.book.receipt(None, RECEIPT_DAY, doc_no="R888888")
                self.book.receipt(None, other_day, doc_no="R888888", rung=rung)
                self.assertEqual(self.refused("add-use", self.no_phone_code(2).name, "R888888"), "receipt_ambiguous")
                self.book.receipts = [row for row in self.book.receipts if row["DocNo"] != "R888888"]

    def test_a_single_receipt_number_says_it_named_one(self):
        dry = self.use("add-use", self.no_phone_code(1).name, self.walk_in(), apply=False)
        self.assertEqual(dry["receipts_named"], 1)

    def test_a_receipt_active_on_a_code_no_longer_read_is_refused_not_crashed(self):
        gone, other = self.no_phone_code(1), self.no_phone_code(2)
        receipt = self.walk_in()
        self.use("add-use", gone.name, receipt)
        del self.shopify.store[gone.gid]  # deleted in Shopify: its added use is left uncounted, still active
        self.assertEqual(self.run_engine()["counts"]["added_use_not_counted:code_not_read"], 1)
        self.assertEqual(self.refused("add-use", other.name, receipt), "receipt_already_counted")

    def test_arguments_and_read_failures_are_refused(self):
        code = self.no_phone_code(1)
        receipt = self.walk_in()
        for bad in (("MG-1", receipt, JOB), (code.name, "", JOB), (code.name, "R1; DROP", JOB), (code.name, "R" * 31, JOB),
                    (code.name, receipt, "A Person"), (code.name, receipt, ""), (code.name, receipt, None), (None, receipt, JOB)):
            with self.subTest(bad=bad):
                self.assertEqual(self.refused("add-use", bad[0], bad[1], by=bad[2]), "xt_arguments_invalid")
                self.assertEqual(self.refused("remove-use", bad[0], bad[1], by=bad[2]), "xt_arguments_invalid")
        self.shopify.fail_read = "shopify_graphql_error"
        self.assertEqual(self.refused("add-use", code.name, receipt), "shopify_read_failed")
        self.shopify.fail_read = None
        self.shopify.complete = False
        self.assertEqual(self.refused("add-use", code.name, receipt), "shopify_read_failed")
        self.shopify.complete = True
        self.book.fail = RuntimeError("down")
        self.assertEqual(self.refused("add-use", code.name, receipt), "sql_read_failed")
        self.assertEqual(self.table("added_uses"), 0)

    def test_void_after_add_drops_the_use_and_raises_the_limit_back(self):
        code = self.no_phone_code(1)
        receipt = self.walk_in()
        self.use("add-use", code.name, receipt)
        self.run_engine(apply=True)
        self.assertEqual(self.limit(code), 2)
        self.book.void(self.book.doc)
        result = self.run_engine(apply=True)
        self.assertEqual((result["counts"]["raised"], self.limit(code)), (1, 3))
        self.assertEqual(result["counts"]["added_use_not_counted:receipt_cancelled"], 1)
        self.assertEqual(result["refs"][0], {"code": "added_use_not_counted", "xt_code": code.name, "reason": "receipt_cancelled",
                                             "receipt_masked": xt.mask(receipt)})

    def test_void_after_a_close_never_reopens_the_code(self):
        code = self.no_phone_code(1, online=2)
        self.use("add-use", code.name, self.walk_in())
        self.run_engine(apply=True)
        self.assertEqual(self.shopify.store[code.gid].status, "EXPIRED")
        self.book.void(self.book.doc)
        result = self.run_engine(apply=True)
        self.assertIn("closed_then_voided", result["alerts"])
        self.assertEqual(self.shopify.writes, [("close", code.gid, None)])

    def test_limit_floor_and_cap(self):
        """Added uses lower the limit 2, 1, then close (never 0); taken back,
        the limit goes up to 3 and never above; a closed code stays closed."""
        code = self.no_phone_code(1)
        receipts = [self.walk_in(day=RECEIPT_DAY + timedelta(days=i)) for i in range(3)]
        for receipt in receipts:
            self.use("add-use", code.name, receipt)
            self.run_engine(apply=True)
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2), ("limit", code.gid, 1), ("close", code.gid, None)])
        self.use("remove-use", code.name, receipts[2])
        self.assertIn("closed_then_voided", self.run_engine(apply=True)["alerts"])
        self.assertEqual(len(self.shopify.writes), 3)
        other = self.no_phone_code(2)
        receipt = self.walk_in()
        self.use("add-use", other.name, receipt)
        self.run_engine(apply=True)
        self.use("remove-use", other.name, receipt)
        self.run_engine(apply=True)
        self.run_engine(apply=True)
        self.assertEqual([w for w in self.shopify.writes if w[1] == other.gid], [("limit", other.gid, 2), ("limit", other.gid, 3)])

    def test_state_model(self):
        """G0 state model for slice 3: command x state of (code, receipt)."""
        matrix = [
            # (state, command, expected result, active rows after, run counts the use)
            ("none", "add-use", "ok", 1, True),
            ("none", "remove-use", "not_found", 0, False),
            ("active", "add-use", "already_added", 1, True),
            ("active", "remove-use", "ok", 0, False),
            ("removed", "add-use", "ok", 1, True),
            ("removed", "remove-use", "not_found", 0, False),
        ]
        for state, command, expected, active_after, counted in matrix:
            with self.subTest(state=state, command=command):
                # A fresh code and receipt per row; receipt keys stay unique across rows, as in AutoCount.
                self.shopify.store.clear()
                doc, self.book = self.book.doc, FakeBook()
                self.book.doc = doc
                code = self.no_phone_code(100 + len(self.book.receipts) + doc)
                receipt = self.walk_in()
                if state in ("active", "removed"):
                    self.use("add-use", code.name, receipt)
                if state == "removed":
                    self.use("remove-use", code.name, receipt)
                if expected == "ok":
                    self.assertEqual(self.use(command, code.name, receipt)["status"], "ok")
                else:
                    self.assertEqual(self.refused(command, code.name, receipt), expected)
                active = self.ledgers[0].conn.execute("SELECT COUNT(*) FROM added_uses WHERE code_gid = ? AND removed_at IS NULL",
                                                      (code.gid,)).fetchone()[0]
                self.assertEqual(active, active_after)
                self.assertEqual(self.run_engine()["counts"]["in_store_uses"], 1 if counted else 0)

    def test_dry_runs_write_nothing_and_add_use_writes_only_its_row(self):
        self.guest_code(5)  # a matched traveller: a run would record it
        self.sync_links.append((customer_gid(6), sg(6)))
        self.sync_links.append((customer_gid(6), sg(7)))  # a link conflict: a run would record a review
        self.shopify.add(make_code(6))
        code = self.no_phone_code(1)
        receipt = self.walk_in()
        self.ledger()
        before = self.tables()
        self.use("add-use", code.name, receipt, apply=False)
        self.assertEqual(self.tables(), before)
        self.use("add-use", code.name, receipt)
        self.assertEqual(self.tables(), dict(before, added_uses=1, runs=before["runs"] + 1))
        after_add = self.tables()
        self.use("remove-use", code.name, receipt, apply=False)
        self.assertEqual(self.tables(), after_add)
        self.assertEqual(self.ledgers[0].conn.execute("SELECT COUNT(*) FROM added_uses WHERE removed_at IS NULL").fetchone()[0], 1)

    def test_empty_ledger_reads_and_counts_exactly_as_before(self):
        code, member_no = self.guest_code(1)
        self.book.receipt(member_no, RECEIPT_DAY)
        result = self.run_engine()
        self.assertEqual(self.book.extra, [])  # the book is read as before #508, with no receipt-key read
        self.assertEqual(result["counts"]["in_store_uses"], 1)
        self.assertFalse([key for key in result["counts"] if key.startswith("added_use")])
        self.use("add-use", code.name, self.walk_in(day=RECEIPT_DAY + timedelta(days=1)))
        self.book.extra.clear()
        self.assertEqual(self.run_engine()["counts"]["in_store_uses"], 2)
        self.assertEqual(self.book.extra, [{"doc_keys": [2]}])

    def test_a_use_counted_later_by_the_remark_is_never_counted_twice(self):
        remark_config = dict(raw_config(self.root, self.sync_root, self.core_root)["sql"], remark_column="Remarks")
        code = self.no_phone_code(1)
        receipt = self.walk_in()
        self.use("add-use", code.name, receipt)
        self.book.remark(code.name, RECEIPT_DAY, doc_key=self.book.doc)
        result = self.run_engine(sql=remark_config)
        self.assertEqual((result["counts"]["in_store_uses"], result["counts"]["added_use_not_counted:receipt_already_counted"]), (1, 1))

    def test_a_member_number_put_on_the_receipt_later_drops_the_use(self):
        """Recounted like add-use checks: another person's member number put
        on the receipt after the add leaves the use uncounted; the traveller's
        own number counts it once, by that number."""
        self.book.members[sg(9)] = "MEMBER"
        for whose, counts in (("own", {"in_store_uses": 1, "added_use_not_counted:receipt_already_counted": 1}),
                              ("other", {"in_store_uses": 0, "added_use_not_counted:receipt_has_member_no": 1})):
            with self.subTest(whose=whose):
                self.shopify.store.clear()
                self.sync_links.clear()
                code, member_no = self.guest_code(1 if whose == "own" else 2)
                receipt = self.walk_in()
                self.use("add-use", code.name, receipt)
                for row in self.book.receipts:
                    if row["DocKey"] == self.book.doc:
                        row["MemberNo"] = member_no if whose == "own" else sg(9)
                result = self.run_engine()
                self.assertEqual({key: result["counts"].get(key, 0) for key in counts}, counts)

    def test_ledger_checks_for_added_uses(self):
        ledger = self.ledger()
        row = {"use_id": "xa-" + "0" * 32, "code_gid": code_gid(1), "code_name": code_name(1), "doc_key": 5, "doc_no": "R000005",
               "added_by": JOB, "added_run_id": "r", "added_at": "t"}

        def insert(**values):
            data = dict(row, **values)
            with ledger.tx() as conn:
                conn.execute("INSERT INTO added_uses(%s) VALUES (%s)" % (", ".join(data), ", ".join("?" for _ in data)), tuple(data.values()))

        for bad in ({"removed_by": JOB, "removed_run_id": "r", "removed_at": "t"}, {"code_gid": customer_gid(1)}, {"code_name": "MG-1"},
                    {"doc_key": "R5"}, {"doc_key": 0}, {"doc_no": ""}, {"use_id": "x"}, {"added_by": ""}):
            with self.subTest(bad=bad), self.assertRaises(sqlite3.DatabaseError):
                insert(**bad)
        insert()
        with self.assertRaises(sqlite3.DatabaseError):
            insert(use_id="xa-" + "1" * 32, code_gid=code_gid(2), code_name=code_name(2))  # one active use per receipt
        for statement in ("DELETE FROM added_uses", "UPDATE added_uses SET doc_key = 6", "UPDATE added_uses SET code_gid = '%s'" % code_gid(2)):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.DatabaseError):
                with ledger.tx() as conn:
                    conn.execute(statement)
        with ledger.tx() as conn:
            conn.execute("UPDATE added_uses SET removed_by = ?, removed_run_id = 'r2', removed_at = 't2'", (JOB,))
        with self.assertRaises(sqlite3.DatabaseError):
            with ledger.tx() as conn:
                conn.execute("UPDATE added_uses SET removed_by = NULL, removed_run_id = NULL, removed_at = NULL")  # never active again
        insert(use_id="xa-" + "2" * 32)  # added again: a new row

    def test_ledger_stays_version_2_for_the_member_sync_reader(self):
        """The member sign-up sync reads this ledger and accepts only version
        2, and older XT code accepts a version 2 ledger with the extra table:
        the table is added in place, with no version change."""
        old = xt.XtLedger(self.root, clock=lambda: self.now)
        with old.tx() as conn:
            conn.execute("DROP TABLE added_uses")  # a ledger made before #508
            conn.execute("DROP TABLE type_spans")  # and before the type history (#355 row 21)
        old.init_meta(self.cfg())
        old.close()
        code = self.no_phone_code(1)
        self.use("add-use", code.name, self.walk_in())
        self.guest_code(2, member_type="MEMBER")
        self.run_engine()
        conn = self.ledgers[0].conn
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual((self.table("added_uses"), self.table("type_spans")), (1, 1))
        self.assertEqual(xb_member_sync.XT_LEDGER_VERSION, xt.SCHEMA_VERSION)
        config = self.cfg()
        binding = mock.Mock(autocount_book=config.autocount_book, shopify=mock.Mock(store_gid=config.shopify.store_gid,
                                                                                    shop_domain=config.shopify.shop_domain))
        self.assertEqual(xb_member_sync.read_xt_created(self.root, binding), frozenset())
        self.assertEqual(xt.ledger_digest(self.root, hours=24, now=self.now, config=config)["status"], "ok")
        spec = xb_write_proof_status.TOOLS["xt_till"]  # the write proof reads the same ledger
        self.assertIn(xt.SCHEMA_VERSION, spec.versions)
        self.assertEqual(conn.execute(spec.query).fetchall(), [])

    def test_status_shows_added_uses(self):
        code = self.no_phone_code(1)
        receipt = self.walk_in()
        self.use("add-use", code.name, receipt)
        self.use("remove-use", code.name, receipt)
        self.use("add-use", code.name, receipt)
        self.assertEqual(self.ledgers[0].status(self.cfg())["added_uses"], {"active": 1, "removed": 1})


# --------------------------------------------------------------------------
# Uses after a membership ended (#355 row 21, owner rule INT-AUT355-007)
# --------------------------------------------------------------------------

def day(n: int) -> date:
    """Day ``n`` of the fake calendar: day 0 is ``TODAY``."""
    return TODAY + timedelta(days=n)


class MemberDaysTests(Base):
    """A sale on a day the traveller was seen as MEMBER never counts; a sale
    after the membership ended (the record's type is GUEST, Default or the
    trip type again) counts. The end is a type change only."""

    def on(self, n: int, member_type: str | None = None, *, person: int = 1, hour: int = 12, apply: bool = False) -> dict:
        """One run on day ``n`` at ``hour`` Singapore time, after the
        person's AutoCount record was set to ``member_type`` (None: as is)."""
        if member_type is not None:
            self.book.members[sg(person)] = member_type
        self.book.clock = datetime.combine(day(n), datetime.min.time()) + timedelta(hours=hour)
        self.now = (self.book.clock - timedelta(hours=8)).replace(tzinfo=timezone.utc)
        self.book.sync = [{"Location": o, "LastSyncTime": self.book.clock - timedelta(minutes=10)} for o in ("OUT01", "OUT02")]
        return self.run_engine(apply=apply)

    def uses(self, result: dict) -> int:
        return result["counts"]["in_store_uses"]

    def uses_by_code(self, result: dict) -> dict[str, int]:
        """In-store uses per code name, from the plans of a run on codes whose limit is still 3."""
        return {ref["xt_code"]: ref["in_store"] for ref in result["refs"] if ref["code"].startswith("would_") and "in_store" in ref}

    def sale(self, n: int, person: int = 1) -> int:
        return self.book.receipt(sg(person), day(n))

    def spans(self) -> list[tuple]:
        return [tuple(row) for row in self.ledgers[0].conn.execute(
            "SELECT code_gid, member_no, kind, first_day, last_day FROM type_spans ORDER BY span_id")]

    def test_sales_after_the_membership_ended_count_again(self):
        code, member_no = self.guest_code(1)
        self.on(0)
        self.on(1, "MEMBER")
        self.sale(3)
        self.assertEqual(self.uses(self.on(5)), 0)
        self.sale(6)
        ended = self.on(6, "GUEST")
        self.assertEqual(self.uses(ended), 1)
        self.assertEqual(ended["counts"]["membership_ended"], 1)
        self.assertIn({"code": "membership_ended", "xt_code": code.name, "member_no_masked": xt.mask(member_no)}, ended["refs"])
        self.assertEqual(ended["alerts"], [])  # shown in the run, nothing to do: no email
        self.sale(7)
        later = self.on(7, "TREKKERS")  # the trip type is not a membership either
        self.assertEqual(self.uses(later), 2)
        self.assertNotIn("membership_ended", later["counts"])  # said once, by the run that saw it

    def test_a_sale_on_the_end_day_never_counts_and_the_next_day_does(self):
        self.guest_code(1, member_type="MEMBER")
        self.on(0)
        self.on(5)
        self.sale(5)  # the last day of the membership
        self.assertEqual(self.uses(self.on(6, "GUEST")), 0)
        self.sale(6)
        self.assertEqual(self.uses(self.on(6, hour=14)), 1)

    def test_a_lapse_then_renewal_counts_only_the_days_between(self):
        self.guest_code(1, member_type="MEMBER")
        self.on(0)
        self.on(5)
        self.on(6, "GUEST")
        self.sale(7)
        self.on(8)
        for n in (2, 9, 10):
            self.sale(n)
        self.assertEqual(self.uses(self.on(9, "MEMBER")), 1)
        self.assertEqual(self.uses(self.on(10)), 1)

    def test_a_second_lapse_counts_again(self):
        self.guest_code(1, member_type="MEMBER")
        for n, member_type in ((0, "MEMBER"), (1, "GUEST"), (2, "MEMBER"), (3, "MEMBER")):
            self.on(n, member_type)
        self.sale(3)
        self.sale(4)
        result = self.on(4, "GUEST")
        self.assertEqual((self.uses(result), result["counts"].get("membership_ended")), (1, 1))

    def test_tool_off_over_the_end_counts_from_the_first_run_that_sees_it(self):
        self.guest_code(1, member_type="MEMBER")
        self.on(5)
        self.sale(6)  # may be a member sale: nobody saw the record on day 6 or 7
        self.sale(7)
        self.sale(8)
        self.assertEqual(self.uses(self.on(8, "GUEST")), 1)

    def test_a_type_changed_mid_day_keeps_that_day_a_member_day(self):
        self.guest_code(1, member_type="MEMBER")
        self.on(5, hour=11)
        self.sale(5)
        self.assertEqual(self.uses(self.on(5, "GUEST", hour=20)), 0)
        self.sale(6)
        self.assertEqual(self.uses(self.on(6)), 1)

    def test_one_hour_typed_member_by_mistake_loses_only_that_day(self):
        self.guest_code(1)
        self.sale(0)
        self.on(0)
        self.sale(3)
        self.on(3, hour=11)
        self.on(3, "MEMBER", hour=12)
        self.assertEqual(self.uses(self.on(3, "GUEST", hour=13)), 1)
        self.sale(4)
        self.assertEqual(self.uses(self.on(4)), 2)

    def test_tool_off_then_member_leaves_the_unseen_days_uncounted(self):
        """Nobody saw the record on days 1 to 3, so a 15% line there may be the
        member rate: only an under-count is accepted."""
        self.guest_code(1)
        self.on(0)
        self.sale(2)
        self.sale(3)
        self.assertEqual(self.uses(self.on(4, "MEMBER")), 0)

    def test_two_codes_keep_their_own_member_days(self):
        first, _ = self.guest_code(1, ends=date(2027, 1, 31))
        self.on(0)
        self.on(1, "MEMBER")
        self.on(5)
        self.on(6, "GUEST")
        second = self.shopify.add(make_code(2, created=day(7), customer_n=1))
        for n in (3, 7, 8, 9, 10):
            self.sale(n)
        result = self.on(10)
        self.assertEqual(self.uses_by_code(result), {first.name: 3, second.name: 1})
        self.assertNotIn("over_three_uses", result["alerts"])

    def test_add_use_takes_a_receipt_from_after_the_end_and_refuses_a_member_day(self):
        code, _ = self.guest_code(1, member_type="MEMBER")
        self.on(0)
        self.on(5)
        member_day, after = (self.book.doc_no(self.book.receipt(None, day(n))) for n in (3, 6))

        def add(receipt, apply=True):
            return self.engine().add_use(code_name=code.name, receipt=receipt, by=JOB, apply=apply)

        self.on(6, "GUEST")
        self.assertEqual(self.code(lambda: add(member_day)), "traveller_member")
        self.assertEqual(add(after)["in_store_uses_after"], 1)
        self.assertEqual(self.uses(self.on(7)), 1)

    def test_a_void_after_the_end_gives_the_use_back(self):
        code, _ = self.guest_code(1, member_type="MEMBER")
        self.on(0)
        self.on(5)
        sold = self.sale(6)
        self.on(6, "GUEST", apply=True)
        self.assertEqual(self.shopify.store[code.gid].usage_limit, 2)
        self.book.void(sold)
        self.on(7, apply=True)
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2), ("limit", code.gid, 3)])

    def test_member_days_table(self):
        """The G0 closure matrix (event x state) on the pure rule. A state is
        what runs saw up to day 10; an event is what the run on ``today`` saw
        (kind None: an unknown type, or no record). Expected: the member days
        among days 0 to 20; one still open reaches day 20."""
        me, other = sg(1), sg(2)
        states = {  # (kind, first day, last day) per row
            "never a member": [("other", 0, 10)],
            "member now": [("other", 0, 3), ("member", 4, 10)],
            "membership ended": [("other", 0, 3), ("member", 4, 6), ("other", 7, 10)],
            "member again": [("other", 0, 3), ("member", 4, 6), ("other", 7, 8), ("member", 9, 10)],
            "never seen": [],
        }
        d = lambda *ranges: {n for low, high in ranges for n in range(low, high + 1)}  # noqa: E731
        ended, again = (4, 6), (9, 20)
        cases = [
            # (event, member number, kind, today, {state: member days})
            ("run sees MEMBER", me, "member", 11, {"never a member": d((11, 20)), "member now": d((4, 20)),
                                                   "membership ended": d(ended, (11, 20)), "member again": d(ended, again),
                                                   "never seen": d((0, 20))}),
            ("run sees a type that is no membership", me, "other", 11,
             {"never a member": d(), "member now": d((4, 10)), "membership ended": d(ended), "member again": d(ended, (9, 10)),
              "never seen": d()}),
            ("unknown type or no record", me, None, 11, {"never a member": d(), "member now": d((4, 20)), "membership ended": d(ended),
                                                         "member again": d(ended, again), "never seen": d()}),
            ("another member number, not MEMBER", other, "other", 11,
             {"never a member": d(), "member now": d((4, 20)), "membership ended": d(ended), "member again": d(ended, again)}),
            ("another member number, MEMBER", other, "member", 11,
             {"never a member": d((11, 20)), "member now": d((4, 20)), "membership ended": d(ended, (11, 20)),
              "member again": d(ended, again)}),
            ("tool off days 11 to 14, then MEMBER", me, "member", 15,
             {"never a member": d((11, 20)), "member now": d((4, 20)), "membership ended": d(ended, (11, 20)),
              "member again": d(ended, again)}),
            ("tool off days 11 to 14, then no membership", me, "other", 15,
             {"never a member": d(), "member now": d((4, 14)), "membership ended": d(ended), "member again": d(ended, (9, 14))}),
            ("later the same day, MEMBER", me, "member", 10,
             {"never a member": d((10, 20)), "member now": d((4, 20)), "membership ended": d(ended, (10, 20)),
              "member again": d(ended, again)}),
            ("later the same day, no membership", me, "other", 10,
             {"never a member": d(), "member now": d((4, 10)), "membership ended": d(ended), "member again": d(ended, (9, 10))}),
        ]
        for event, member_no, kind, today, expected in cases:
            for state, want in expected.items():
                with self.subTest(event=event, state=state):
                    before = tuple(xt.TypeSpan(k, me, day(first), day(last)) for k, first, last in states[state])
                    after = xt.see_type(before, member_no, kind, day(today))
                    member_days = xt.member_days(after)
                    self.assertEqual({n for n in range(21) if member_days.covers(day(n))}, want)
                    # History only grows: only the newest row's last day may move, and only later.
                    self.assertGreaterEqual(len(after), len(before))
                    self.assertEqual(after[:len(before)][:-1], before[:-1])
                    if before:
                        kept = after[len(before) - 1]
                        self.assertEqual(dataclasses.replace(kept, last_day=before[-1].last_day), before[-1])
                        self.assertGreaterEqual(kept.last_day, before[-1].last_day)

    def old_ledger(self, rows) -> None:
        """A version 2 ledger as made before the type history: the ``travellers`` rows only."""
        conn = sqlite3.connect(self.root / xt.LEDGER_FILE)
        for schema in (xt.LEDGER_SCHEMA, xt.LEDGER_SCHEMA_S2, xt.LEDGER_SCHEMA_ADDED):
            for statement in dl._split_sql(schema):
                conn.execute(statement)
        conn.executemany("INSERT INTO travellers(code_gid, member_no, first_type, first_seen_at, member_since) VALUES (?, ?, ?, ?, ?)", rows)
        conn.execute("PRAGMA user_version=2")
        conn.commit()
        conn.close()

    def test_an_old_ledger_gets_its_history_and_the_same_count_on_the_first_run(self):
        """The first run counts each code as the old code did (receipts before
        ``member_since``), whatever the record's type is by then; from the
        next day an ended membership counts again."""
        seen = "2026-11-10T04:00:00Z"
        people = {  # person: (first type seen, member_since, type today, uses on the first run, uses the next day)
            1: ("MEMBER", "2026-11-01", "MEMBER", 0, 0),  # a member from the start
            2: ("GUEST", "2026-11-20", "MEMBER", 1, 1),  # became one on 20 Nov
            3: ("GUEST", None, "GUEST", 2, 3),  # never one
            4: ("GUEST", "2026-11-20", "GUEST", 1, 2),  # became one, and it ended before the update
            5: ("Default", None, "MEMBER", 2, 2),  # first seen as MEMBER by the first run after the update
            6: ("OTHER", None, "MEMBER", 0, 0),  # the one exception: first seen with an unknown type, so its 2 uses go
            7: ("TREKKERS", None, "MEMBER", 2, 2),  # first seen on the trip type, which is a known type: its 2 uses stay
        }
        self.old_ledger([(code_gid(n), sg(n), first, seen, since) for n, (first, since, _t, _a, _b) in people.items()])
        for n, (_first, _since, member_type, _a, _b) in people.items():
            self.guest_code(n, member_type=member_type)
            for sold in (date(2026, 11, 12), date(2026, 11, 25)):
                self.book.receipt(sg(n), sold)
        result = self.on(0)
        self.assertEqual(self.uses_by_code(result), {code_name(n): p[3] for n, p in people.items() if p[3]})
        self.assertEqual(result["alerts"], [])
        self.assertEqual(self.uses_by_code(self.on(0, hour=18)), {code_name(n): p[3] for n, p in people.items() if p[3]})
        for n in people:
            self.sale(1, person=n)
        self.assertEqual(self.uses_by_code(self.on(1)), {code_name(n): p[4] for n, p in people.items() if p[4]})
        conn = self.ledgers[0].conn
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual([row[0] for row in conn.execute("SELECT member_since FROM travellers ORDER BY rowid")],
                         ["2026-11-01", "2026-11-20", None, "2026-11-20", *[TODAY.isoformat()] * 3])  # as the old code writes it

    def test_a_member_whose_number_changed_can_still_end(self):
        """The code's link moves to another record that is a MEMBER too; that
        record's end is then the membership's end."""
        self.guest_code(1, member_type="MEMBER")
        self.on(0)
        self.sync_links[:] = [(customer_gid(1), sg(9))]
        self.on(1, "MEMBER", person=9)
        self.sale(2, person=9)
        self.assertEqual(self.uses(self.on(2)), 0)
        self.sale(3, person=9)
        ended = self.on(3, "GUEST", person=9)
        self.assertEqual((self.uses(ended), ended["counts"].get("membership_ended")), (1, 1))

    def test_an_older_record_keeps_its_own_member_number(self):
        """The older code saw record 1 as MEMBER. The first run finds the code
        on record 9, a GUEST: that is another record, so it ends nothing."""
        self.old_ledger([(code_gid(1), sg(1), "MEMBER", "2026-11-10T04:00:00Z", "2026-11-01")])
        self.guest_code(1, member_type="MEMBER")
        self.sync_links[:] = [(customer_gid(1), sg(9))]
        for n in (0, 1):
            self.sale(n, person=9)
            result = self.on(n, "GUEST", person=9)
            self.assertEqual((self.uses(result), result["counts"].get("membership_ended")), (0, None))
        self.assertEqual({row[1] for row in self.spans()}, {sg(1)})

    # -- guards: true before the type history too, and must stay so ----------
    def test_only_a_known_type_on_the_same_record_ends_a_membership(self):
        """An unknown type, a missing record or another member number changes
        nothing: sales in that time and after stay member sales."""
        for case in ("unknown type", "no record", "another record"):
            with self.subTest(case=case):
                self.tearDown()
                self.setUp()
                self.guest_code(1, member_type="MEMBER")
                self.on(0)
                if case == "unknown type":
                    self.on(1, "OTHER")
                elif case == "no record":
                    del self.book.members[sg(1)]
                    self.on(1)
                else:
                    self.sync_links[:] = [(customer_gid(1), sg(9))]
                    self.on(1, "GUEST", person=9)
                    self.sale(1, person=9)
                    self.assertEqual(self.uses(self.on(1)), 0)
                    self.sync_links[:] = [(customer_gid(1), sg(1))]
                self.sale(1)
                self.sale(2)
                result = self.on(2, "MEMBER")
                self.assertEqual(self.uses(result), 0)
                self.assertNotIn("membership_ended", result["counts"])

    def test_a_closed_or_ended_code_is_never_reopened_by_a_membership_end(self):
        closed, _ = self.guest_code(1, online=2)
        ended, _ = self.guest_code(2, ends=day(3))
        self.sale(0)
        self.on(0, apply=True)
        self.assertEqual(self.shopify.writes, [("close", closed.gid, None)])
        for person in (1, 2):
            self.book.members[sg(person)] = "MEMBER"
        self.on(1, apply=True)
        self.shopify.store[ended.gid] = dataclasses.replace(ended, status="EXPIRED")
        self.sale(6)
        self.sale(6, person=2)
        for person in (1, 2):
            self.book.members[sg(person)] = "GUEST"
        result = self.on(6, apply=True)
        self.assertEqual(self.shopify.writes, [("close", closed.gid, None)])
        self.assertEqual((result["alerts"], result["counts"].get("codes_open")), ([], None))

    def test_voids_in_every_member_state(self):
        """Closure matrix, "Receipt voided": a sale that counted gives its use
        back; a member day's sale never counted, so nothing changes."""
        timeline = ((0, "GUEST"), (1, "MEMBER"), (2, "MEMBER"), (3, "GUEST"), (4, "GUEST"), (5, "MEMBER"))
        for state, last, sold, before in (("never a member", 0, 0, 1), ("member now", 2, 2, 0), ("membership ended", 4, 4, 1),
                                          ("member again", 5, 4, 1), ("member again, member day", 5, 5, 0)):
            with self.subTest(state=state):
                self.tearDown()
                self.setUp()
                self.guest_code(1)
                receipt = self.sale(sold)
                for n, member_type in timeline[:last + 1]:
                    result = self.on(n, member_type)
                self.assertEqual(self.uses(result), before)
                self.book.void(receipt)
                self.assertEqual(self.uses(self.on(last, hour=15)), 0)

    def test_add_use_reads_the_history_and_never_writes_it(self):
        code, _ = self.guest_code(1, member_type="MEMBER")
        self.on(0)
        member_day, after = (self.book.doc_no(self.book.receipt(None, day(n))) for n in (0, 2))
        self.on(1)
        before = self.spans()
        self.assertEqual([row[2:] for row in before], [("member", day(0).isoformat(), day(1).isoformat())])
        self.book.members[sg(1)] = "GUEST"
        self.now += timedelta(days=1)  # day 2: no run has seen the end yet
        add = self.engine().add_use
        self.assertEqual(self.code(lambda: add(code_name=code.name, receipt=member_day, by=JOB, apply=True)), "traveller_member")
        self.assertEqual(add(code_name=code.name, receipt=after, by=JOB, apply=False)["in_store_uses_after"], 1)
        self.assertEqual(add(code_name=code.name, receipt=after, by=JOB, apply=True)["in_store_uses_after"], 1)
        self.assertEqual(self.spans(), before)

    def test_add_use_takes_a_receipt_of_a_traveller_on_the_trip_type(self):
        """The trip type is no membership for ``add-use`` either. Here it is
        also what ends one: no run has seen the record on it yet."""
        code, _ = self.guest_code(1, member_type="MEMBER")
        self.on(0)
        self.book.members[sg(1)] = "TREKKERS"
        self.now += timedelta(days=1)
        self.sale(1)  # counts by its member number
        receipt = self.book.doc_no(self.book.receipt(None, day(1)))
        for apply in (False, True):
            result = self.engine().add_use(code_name=code.name, receipt=receipt, by=JOB, apply=apply)
            self.assertEqual((result["in_store_uses"], result["in_store_uses_after"]), (1, 2))
        self.assertEqual(self.uses(self.on(1)), 2)

    def test_the_history_only_grows(self):
        self.guest_code(1)
        for n, member_type in ((0, "GUEST"), (1, "GUEST"), (2, "MEMBER"), (3, "MEMBER")):
            self.on(n, member_type)
        rows = self.spans()
        self.assertEqual([row[2:] for row in rows], [("other", day(0).isoformat(), day(1).isoformat()),
                                                     ("member", day(2).isoformat(), day(3).isoformat())])
        self.on(3, hour=15)
        self.assertEqual(self.spans(), rows)  # nothing new that day: nothing written
        for statement in ("DELETE FROM type_spans",
                          "DELETE FROM type_spans WHERE kind = 'member'",
                          f"UPDATE type_spans SET last_day = '{day(2).isoformat()}' WHERE kind = 'member'",  # earlier
                          f"UPDATE type_spans SET last_day = '{day(9).isoformat()}' WHERE kind = 'other'",  # not the newest row
                          "UPDATE type_spans SET kind = 'other' WHERE kind = 'member'",
                          f"UPDATE type_spans SET first_day = '{day(0).isoformat()}' WHERE kind = 'member'",
                          f"UPDATE type_spans SET member_no = '{sg(2)}'",
                          f"UPDATE type_spans SET code_gid = '{code_gid(2)}'",
                          f"INSERT INTO type_spans(code_gid, member_no, kind, first_day, last_day) VALUES ('{code_gid(1)}', '{sg(1)}', "
                          f"'lapsed', '{day(3).isoformat()}', '{day(3).isoformat()}')",
                          f"INSERT INTO type_spans(code_gid, member_no, kind, first_day, last_day) VALUES ('{code_gid(1)}', '{sg(1)}', "
                          f"'other', '{day(4).isoformat()}', '{day(3).isoformat()}')",
                          f"INSERT INTO type_spans(code_gid, member_no, kind, first_day, last_day) VALUES ('{code_gid(1)}', '{sg(1)}', "
                          "'other', 'today', 'today')"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                with self.ledgers[0].tx() as conn:
                    conn.execute(statement)
        self.assertEqual(self.spans(), rows)

    def test_a_membership_only_the_older_code_saw_is_taken_over(self):
        """After a rollback the older code keeps only ``member_since``. Back on
        this code, that day and the days after it to the first run are member
        days; before it, sales count as the older code counted them."""
        code, _ = self.guest_code(1)
        self.on(0)
        for n in (1, 3, 5, 6):
            self.sale(n)
        with self.ledgers[0].tx() as conn:  # what the older code writes on day 3; the type is GUEST again by day 5
            conn.execute("UPDATE travellers SET member_since = ? WHERE code_gid = ?", (day(3).isoformat(), code.gid))
        self.assertEqual(self.uses(self.on(5, "GUEST")), 1)
        self.assertEqual(self.uses(self.on(6)), 2)


class AddUseReadTests(unittest.TestCase):
    """#508's two pinned reads through the real SQL session and ``read_book``."""

    class Session:
        def __init__(self, sent):
            self.sent = sent

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def read_identity(self):
            return {}

        def read_clock(self):
            return SERVER_NOW

        def read_sync(self):
            return []

        def read_members(self, batch):
            self.sent.append(("members", tuple(batch)))
            return [{"MemberNo": batch[0], "MemberType": "GUEST"}]

        def read_receipts(self, start, end, batch):
            self.sent.append(("receipts", tuple(batch)))
            return []

        def read_remarks(self, start, end):
            return []

        def read_receipts_by_key(self, batch):
            self.sent.append(("added", tuple(batch)))
            return []

        def read_receipt_by_no(self, doc_no):
            self.sent.append(("named", doc_no))
            return []

    def read(self, **extra):
        root = Path(tempfile.mkdtemp(prefix="xb-xt-sql-"))
        self.addCleanup(shutil.rmtree, root, True)
        config = xt.parse_config(raw_config(root, root, root))
        sent: list = []
        source = mock.Mock(open_session=lambda: self.Session(sent))
        with mock.patch.object(xt.stock, "check_identity", lambda *a: None):
            snapshot = xt.read_book(source, config, numbers=[sg(1)], start=date(2026, 11, 1), end=date(2026, 12, 2), environ={}, **extra)
        return sent, snapshot

    def test_no_added_use_sends_exactly_the_reads_before_508(self):
        sent, snapshot = self.read()
        self.assertEqual(sent, [("members", (sg(1),)), ("receipts", (sg(1),))])
        self.assertEqual((snapshot["added"], snapshot["named"]), ([], []))

    def test_added_uses_and_a_named_receipt_are_read_in_the_same_session(self):
        keys = list(range(1, xt.MEMBER_BATCH + 3))
        sent, _snapshot = self.read(doc_keys=keys, doc_no="R000123")
        self.assertEqual(sent[2:], [("added", tuple(keys[:xt.MEMBER_BATCH])), ("added", tuple(keys[xt.MEMBER_BATCH:])), ("named", "R000123")])

    def test_the_real_engine_passes_the_508_reads_to_read_book(self):
        """The engine the CLI builds asks ``read_book`` for the added
        receipts and the named one (a run with an added use, and add-use)."""
        root = Path(tempfile.mkdtemp(prefix="xb-xt-engine-"))
        self.addCleanup(shutil.rmtree, root, True)
        config = xt.parse_config(raw_config(root, root, root))
        ledger = xt.XtLedger(root)
        self.addCleanup(ledger.close)
        environ = {name: "fake-" + str(i) * 32 for i, name in enumerate(sorted(config.shopify.auth_env.values()))}
        engine = xt.build_real_engine(config, ledger, environ=environ, apply=False)
        book = {"receipts": [], "remarks": [], "members": [], "added": [], "named": []}
        with mock.patch.object(xt, "read_book", return_value=book) as read:
            self.assertIs(engine._read_book([sg(1)], date(2026, 11, 1), date(2026, 12, 1), [5], "R000005"), book)
            self.assertIs(engine._read_book([sg(1)], date(2026, 11, 1), date(2026, 12, 1), []), book)
        first, second = read.call_args_list
        self.assertEqual((first.kwargs["doc_keys"], first.kwargs["doc_no"]), ([5], "R000005"))
        self.assertNotIn("doc_keys", second.kwargs)
        self.assertNotIn("doc_no", second.kwargs)

    def test_the_session_sends_the_pinned_texts_with_their_parameters(self):
        class Cursor:
            description = [("DocKey",)]

            def __init__(self, sent):
                self.sent = sent

            def execute(self, sql, *params):
                self.sent.append((sql, params))

            def fetchall(self):
                return []

        class Connection:
            timeout = None

            def __init__(self):
                self.sent = []

            def cursor(self):
                return Cursor(self.sent)

        root = Path(tempfile.mkdtemp(prefix="xb-xt-sql-"))
        self.addCleanup(shutil.rmtree, root, True)
        connection = Connection()
        session = xt.SqlSession(connection, xt.parse_config(raw_config(root, root, root)), RuntimeError)
        session.read_receipts_by_key([7, 9])
        session.read_receipt_by_no("R000123")
        (added_sql, added_params), (named_sql, named_params) = connection.sent[-2:]
        self.assertEqual((added_sql, named_sql), (xt.ADDED_RECEIPTS_QUERY, xt.NAMED_RECEIPT_QUERY))
        self.assertEqual(added_params, (7, 9) + (None,) * (xt.MEMBER_BATCH - 2))
        self.assertEqual(named_params, ("R000123",))
        for text in (xt.ADDED_RECEIPTS_QUERY, xt.NAMED_RECEIPT_QUERY):
            xt.pos.assert_read_only(text)
            for column in ("Name", "Phone", "Mobile", "Email", "Address", "Amount", "Remarks"):
                self.assertNotRegex(text, rf"\b{column}\b")
            self.assertIn("CASE WHEN p.Total > 0 THEN 1 ELSE 0 END AS IsPositive", text)
        self.assertTrue(named_sql.endswith("WHERE p.DocNo = ?"))


class AddUseCliTests(CliTests):
    def test_add_use_dry_run_apply_remove_and_refusal_exit_codes(self):
        path = str(self.write_config())
        self.main("init", "--config", path)
        code = self.shopify.add(make_code(1))
        receipt = self.book.doc_no(self.book.receipt(None, RECEIPT_DAY))
        exit_code, out = self.main("add-use", "--config", path, "--code", code.name, "--receipt", receipt, "--by", JOB, factory=self.factory)
        self.assertEqual((exit_code, out["command"]), (0, "add-use-dry-run"))
        exit_code, out = self.main("add-use", "--config", path, "--code", code.name, "--receipt", receipt, "--by", JOB, "--apply",
                                   factory=self.factory)
        self.assertEqual((exit_code, out["command"]), (0, "add-use"))
        self.assertNotIn(receipt, json.dumps(out))
        exit_code, out = self.main("add-use", "--config", path, "--code", code.name, "--receipt", receipt, "--by", JOB, "--apply",
                                   factory=self.factory)
        self.assertEqual((exit_code, out), (2, {"status": "refused", "code": "already_added"}))
        exit_code, out = self.main("observe", "--config", path, factory=self.factory)
        self.assertEqual(out["counts"]["in_store_uses"], 1)
        exit_code, out = self.main("remove-use", "--config", path, "--code", code.name, "--receipt", receipt, "--by", JOB, "--apply",
                                   factory=self.factory)
        self.assertEqual((exit_code, out["command"]), (0, "remove-use"))
        self.assertEqual(self.main("status", "--config", path)[1]["added_uses"], {"active": 0, "removed": 1})

    def test_add_use_counts_the_receipt_of_a_traveller_whose_link_to_a_wrong_record_was_taken_apart(self):
        """#268 row 167: the code finds no record any more, so staff add the use by hand and the next run counts it. Also
        when the wrong record is a MEMBER, whose own sales never use the traveller's code, before or after."""

        path = str(self.write_config())
        self.main("init", "--config", path)
        for n, wrong in enumerate(("GUEST", "MEMBER"), 1):
            for phone in (None, n):  # on no other way to the record, and still found by the mobile
                with self.subTest(wrong, phone=phone):
                    self.shopify.store.clear()
                    code = self.shopify.add(make_code(n + 10 * (phone or 0), customer_n=n, phone_n=phone))
                    self.book.members[sg(n)] = wrong
                    self.sync_links[:], self.voided[:] = [], [(customer_gid(n), sg(n))]
                    self.book.receipt(sg(n), RECEIPT_DAY)  # the wrong person's own sale
                    use = ("--config", path, "--code", code.name, "--receipt", self.book.doc_no(self.book.receipt(None, RECEIPT_DAY)), "--by", JOB)
                    observe = lambda: self.main("observe", "--config", path, factory=self.factory)[1]
                    before = observe()
                    self.assertEqual(before["counts"].get("in_store_uses", 0), 0)
                    for apply, command in ((), "add-use-dry-run"), (("--apply",), "add-use"):
                        exit_code, out = self.main("add-use", *use, *apply, factory=self.factory)
                        self.assertEqual((exit_code, out.get("command"), out.get("in_store_uses"), out.get("in_store_uses_after")), (0, command, 0, 1))
                        self.assert_private(out)
                    after = observe()
                    self.assertEqual((after["counts"]["in_store_uses"], after["alerts"]), (1, before["alerts"]))

    def test_add_use_refuses_a_receipt_with_a_member_number_on_it(self):
        """A mistyped receipt number most likely lands on a member's 15% sale:
        any member number on the receipt is refused, dry run or not."""
        path = str(self.write_config())
        self.main("init", "--config", path)
        code = self.shopify.add(make_code(1))
        receipt = self.book.doc_no(self.book.receipt(sg(9), RECEIPT_DAY))  # someone else's member number
        for apply in ((), ("--apply",)):
            exit_code, out = self.main("add-use", "--config", path, "--code", code.name, "--receipt", receipt, "--by", JOB, *apply,
                                       factory=self.factory)
            self.assertEqual((exit_code, out), (2, {"status": "refused", "code": "receipt_has_member_no"}))
        self.assertEqual(self.main("status", "--config", path)[1]["added_uses"], {"active": 0, "removed": 0})

    def test_add_use_while_a_run_holds_the_ledger_is_a_hold_not_ok(self):
        path = str(self.write_config())
        self.main("init", "--config", path)
        holder = xt.XtLedger(self.root, clock=lambda: self.now)
        self.addCleanup(holder.close)
        exit_code, out = self.main("add-use", "--config", path, "--code", code_name(1), "--receipt", "R000001", "--by", JOB, "--apply",
                                   factory=self.factory)
        self.assertEqual((exit_code, out["status"]), (3, "busy"))


if __name__ == "__main__":
    unittest.main()
