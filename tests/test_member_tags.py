"""#268 slice C1: the Shopify tagging tool ``xb_member_tags`` (tag
``member-qualified``).

No PowerShell, AutoCount, Shopify or network: the engine runs against
``FakeShopify`` (customer nodes in Shopify's documented 2026-10 shapes, and the
real Shopify client over ``FakeTransport`` where the HTTP layer matters) and
``FakeBook`` (the type move bridge's two reads). The two input ledgers are the
real tools' own ledgers: the #155 sync ledger made by ``sync.SyncLedger`` and
the member core v2 ledger made by ``bm.BenefitsLedger``, with links voided
through the member core's own ``unlink``. Fake data only: example.com, a
synthetic store, numbers built in code.

Every test ends with the privacy base check (``assert_outputs_private``, as the
member core's): every CLI output and every stored run summary carries codes,
counts, keyed refs and masked MemberNos only, with exactly the keys its command
allows.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import hashlib
import hmac
import http.client
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))

import xb_directlocal as dl  # noqa: E402
import xb_member_benefits as bm  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_tags as mt  # noqa: E402
import xb_xt_till_moves as mv  # noqa: E402
import xb_xt_till_status as xt  # noqa: E402
import xb_member_type_move as tm  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402

STORE_GID = "gid://shopify/Shop/1"
SHOP = "fake-store.synthetic.invalid"
TAG = "member-qualified"
# Thu 19 Nov 2026, 12:00 Singapore.
NOW = datetime(2026, 11, 19, 4, 0, tzinfo=timezone.utc)
FUTURE = "2027-07-08T00:00:00"
PAST = "2026-11-18T00:00:00"
TODAY = "2026-11-19T00:00:00"
LM = "2026-10-01T09:00:00.000"


def local(n: int) -> str:
    """Eight fake Singapore digits, built in code (never a literal number)."""
    return "9" + f"{n:07d}"


def sg(n: int) -> str:
    return "65" + local(n)


def customer_number(n: int) -> int:
    """A fake customer ID of 16 digits, built in code (as the member core's tests)."""
    return 10 ** 15 + n


def customer_gid(n: int) -> str:
    return f"gid://shopify/Customer/{customer_number(n)}"


BDAY = "member-bday-month"


def month(value: str, kind: str = "single_line_text_field") -> dict:
    """A ``membership.birthday_month`` metafield node as Shopify returns it."""
    return {"value": value, "type": kind}


class FakeBook:
    """The type move bridge's two reads on a fake book: ``type-move-scan``
    (MemberNo, IsActive, ExpiryDate, LastModified; TOP 500 by MemberNo) and
    ``type-move-member`` (found, member_type). ``hidden`` members are missed
    by every scan (a member saved between the scans)."""

    def __init__(self):
        self.members: dict[str, dict] = {}
        self.hidden: set[str] = set()
        self.scans: list[tuple[str, str]] = []
        self.single_reads: list[str] = []
        self.fail_scan: str | None = None
        self.fail_member: str | None = None
        # type-move-counts (slice D): the book's own counts by type and active
        # flag (hidden members included) and the server's local time.
        self.clock = lambda: NOW
        self.skew = timedelta(0)
        self.fail_counts: str | None = None
        self.count_extra: dict[str, int] = {}
        self.counts_calls = 0

    def counts(self):
        self.counts_calls += 1
        if self.fail_counts:
            raise dl.BridgeError(self.fail_counts)
        groups: dict[tuple, int] = {}
        for m in self.members.values():
            groups[(m["type"], m["active"])] = groups.get((m["type"], m["active"]), 0) + 1
        for member_type, extra in self.count_extra.items():
            groups[(member_type, "T")] = groups.get((member_type, "T"), 0) + extra
        server = (self.clock() + self.skew).astimezone(mt.SGT).replace(tzinfo=None)
        return {"counts": [{"member_type": t, "is_active": a, "members": n} for (t, a), n in groups.items()],
                "types_exist": {t: True for t in tm.SCAN_TYPES}, "server_now_local": server.strftime("%Y-%m-%dT%H:%M:%S"), "outlets": []}

    def add(self, member_no: str, member_type: str = "MEMBER", active="T", expiry=FUTURE) -> str:
        self.members[member_no] = {"type": member_type, "active": active, "expiry": expiry}
        return member_no

    def scan(self, member_type, after):
        assert member_type in tm.SCAN_TYPES
        self.scans.append((member_type, after))
        if self.fail_scan:
            raise dl.BridgeError(self.fail_scan)
        rows = sorted((no, m) for no, m in self.members.items() if m["type"] == member_type and no > after and no not in self.hidden)
        return [{"member_no": no, "is_active": m["active"], "expiry_local": m["expiry"], "last_modified_local": LM}
                for no, m in rows[:tm.SCAN_PAGE_SIZE]]

    def member(self, member_no, salt):
        self.single_reads.append(member_no)
        if self.fail_member:
            raise dl.BridgeError(self.fail_member)
        m = self.members.get(member_no)
        if m is None:
            return {"found": False}
        return {"found": True, "member_type": m["type"], "fields_digest": "sha256:" + "0" * 64}


class FakeShopify:
    """The tagging app over customer fixtures: session, by-ID reads, the tag
    search and the two mutations. ``answers[gid]`` scripts a mutation answer:
    ``done`` (default), ``rejected``, ``budget`` (throttled, not executed),
    ``uncertain_applied``, ``uncertain_unapplied`` or ``crash_applied`` (the
    process dies after Shopify applied it)."""

    def __init__(self):
        self.customers_by_gid: dict[str, dict] = {}
        self.scopes = ["write_customers"]
        self.calls: list[tuple] = []
        self.writes: list[tuple[str, str, list]] = []
        self.answers: dict[str, list[str]] = {}
        self.fail_customers: list[str | None] = []
        self.carrier_cap = False
        self.bday_carrier_cap = False
        self.search_lag: set[str] = set()
        self.after_write = None
        self.query_costs = {"XbMemberTagsCustomers": 200, "XbMemberTagsCarriers": 102}

    def add(self, n: int, tags=(), registration: bool = True, birthday=None) -> str:
        """``birthday``: the raw ``membership.birthday_month`` node (``month(...)``) or None."""
        self.customers_by_gid[customer_gid(n)] = {"tags": list(tags), "registration": registration, "birthday": birthday}
        return customer_gid(n)

    def tags(self, n: int) -> list:
        return self.customers_by_gid[customer_gid(n)]["tags"]

    def verify_session(self, *, store_gid):
        self.calls.append(("session",))
        if frozenset(self.scopes) not in mt.SCOPE_SETS:
            raise direct.ShopifyDirectError("shopify_token_scope_not_expected")
        return mt.SCOPE_SETS[frozenset(self.scopes)]

    def customers(self, gids):
        self.calls.append(("customers", tuple(sorted(gids))))
        if self.fail_customers:
            code = self.fail_customers.pop(0)
            if code:
                raise direct.ShopifyDirectError(code)
        found = {}
        for gid in gids:
            c = self.customers_by_gid.get(gid)
            found[gid] = None if c is None else mt.CustomerState(gid, tuple(c["tags"]), c["registration"],
                                                                 *mt.birthday_reading(c.get("birthday")))
        return found

    def carriers(self, tag, max_pages):
        self.calls.append(("carriers", tag))
        complete = not (self.carrier_cap if tag == TAG else self.bday_carrier_cap)
        return {g for g, c in self.customers_by_gid.items() if tag in c["tags"] and g not in self.search_lag}, complete

    def set_tag(self, op, gid, tags):
        mt.check_tag_variables(gid, tags)  # as the real client, before any HTTP call
        self.writes.append((op, gid, list(tags)))
        answer = (self.answers.get(gid) or ["done"]).pop(0) if self.answers.get(gid) else "done"
        customer = self.customers_by_gid.get(gid)

        def effect():
            if op == "add" and tags[0] not in customer["tags"]:
                customer["tags"].append(tags[0])
            if op == "remove" and tags[0] in customer["tags"]:
                customer["tags"].remove(tags[0])
        if self.after_write is not None:
            self.after_write()
        if answer == "done":
            effect()
            return "DONE", None
        if answer == "rejected":
            return "REJECTED", "shopify_user_error"
        if answer == "budget":
            return "NOT_WRITTEN", "shopify_retry_budget_exhausted"
        if answer == "uncertain_applied":
            effect()
            return "UNCERTAIN", "shopify_transport_failed"
        if answer == "uncertain_unapplied":
            return "UNCERTAIN", "shopify_http_server_error"
        if answer == "crash_applied":
            effect()
            raise KeyboardInterrupt  # the process dies after INTENT, before the answer is recorded
        raise AssertionError(answer)


class FakeProcess:
    def __init__(self, stdout: bytes, returncode: int = 0):
        self.stdout_bytes = stdout
        self.returncode = returncode
        self.pid = 4242

    def communicate(self, data=None, timeout=None):
        return self.stdout_bytes, b""

    def kill(self):
        pass


def raw_config(root: Path, sync_root: Path, core_root: Path, **overrides) -> dict:
    value = {
        "schema": mt.CONFIG_SCHEMA, "state_root": str(root), "autocount_book": "AED_TESTINGAPI",
        "member_sync_state_root": str(sync_root), "member_core_state_root": str(core_root),
        "shopify": {"store_gid": STORE_GID, "shop_domain": SHOP, "api_version": "2026-10",
                    "auth": {"method": "client_credentials", "client_id_env": "XB_SHOPIFY_TAGS_CLIENT_ID",
                             "client_secret_env": "XB_SHOPIFY_TAGS_CLIENT_SECRET"}},
        "tags_write_enabled": True,
    }
    value.update(overrides)
    return value


@contextlib.contextmanager
def private_root_allowed(elsewhere: Path):
    """state_root() refuses %LOCALAPPDATA% (where temp dirs live on Windows)
    and needs a protected ACL; both are proven in the #155 tests."""
    with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(elsewhere)}), mock.patch.object(dl, "verify_private_state", lambda root: None):
        yield


class Base(unittest.TestCase):
    """Temp roots for this tool and the two input tools, the fakes, and the
    privacy base check after every test."""

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-tags-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.root = self.temp / "state"
        self.root.mkdir()
        self.sync_root = self.temp / "sync"
        self.sync_root.mkdir()
        self.core_root = self.temp / "core"
        self.core_root.mkdir()
        self.now = NOW
        self.private: set[str] = set()
        self.emitted: list[dict] = []
        real_emit = mt._emit

        def tee(value):
            self.emitted.append(json.loads(json.dumps(value)))
            real_emit(value)
        patcher = mock.patch.object(mt, "_emit", tee)
        patcher.start()
        self.addCleanup(patcher.stop)

    # The privacy base check of tests/test_member_benefits.py (G2 B7, slice B1
    # T2-T5), copied for this tool: every pattern ends with \Z.
    PRIVATE_REF_RE = re.compile(r"^[cm]-[0-9a-f]{20}\Z")
    # #268 row 149: a whole text that is a keyed reference or a run id. It is random, so it can hold any digits.
    RANDOM_TEXT_RE = re.compile(r'"(?:[cm]-[0-9a-f]{20}|run-[0-9a-f]{32})"')
    PRIVATE_MASK_RE = re.compile(r"^\*{3,}[^*]{1,3}\Z")
    PRIVATE_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}\Z")
    PRIVATE_WORD_RE = re.compile(r"^[a-z0-9_:]{1,64}\Z")
    PRIVATE_DIGITS_RE = re.compile(r"[0-9]{4}")
    BRIDGE_PREFIX = "bridge_read_failed:"
    BRIDGE_TAIL_RE = re.compile(r":x(?:[0-9a-f]{8}|none):l[0-9]\Z")
    # The allowed top-level keys of every output, per command (required,
    # optional). Written out here, never taken from the tool.
    CONFIG_KEYS = frozenset({
        "status", "autocount_book", "api_version", "scope_sets", "tag", "tags_write_enabled", "max_tag_adds_per_run",
        "max_tag_removes_per_run", "max_member_reads_per_run", "shopify_max_carrier_pages", "ac2_credential", "ac2_login_mode",
        # slice D
        "bday_tag", "bday_tag_enabled", "max_bday_adds_per_run", "max_bday_removes_per_run", "bday_only_customers",
        "remove_unbased_tags_enabled",
        # #355 slice S3
        "traveller_type_known"})
    RUN_KEYS = frozenset({"status", "command", "run_id", "counts", "alerts", "refs", "stopped", "scope_set", "query_costs",
                          "tagged_now", "carriers_total",
                          # slice D
                          "bday_tagged_now", "bday_month_now", "bday_carriers_total", "bday_tagged_other_month"})
    OUTPUT_KEYS = {
        "observe": RUN_KEYS,
        "apply": RUN_KEYS,
        "status": frozenset({"status", "command", "tag_writes", "open_writes", "reviews", "runs", "stop_file_present", "tag_set"}),
        "digest": frozenset({"status", "command", "hours", "runs", "counts", "alerts", "alert_refs", "open", "shadow",
                             "tagged_now", "carriers_total",
                             # slice D
                             "bday_tagged_now", "bday_carriers_total", "stale_month", "email"}),
    }
    DIGEST_PART_KEYS = {"runs": frozenset({"completed", "unfinished"}), "open": frozenset({"uncertain_writes", "intent_writes"}),
                        "shadow": frozenset({"would_tag", "would_untag", "would_bday_tag", "would_bday_untag"})}
    # Slice D design 2.8: the #288 email block, keys and types pinned.
    EMAIL_KEYS = {"runs_completed": int, "runs_unfinished": int, "tagged_now": int, "bday_tagged_now": int, "would_tag": int,
                  "would_untag": int, "would_bday_tag": int, "would_bday_untag": int, "alerts": list, "stale_month": bool,
                  "open_writes": int}
    # No word boundary (G2 F2): a month inside a code word such as bday_off_march must be caught too.
    MONTH_WORD_RE = re.compile(r"(?i)(january|february|march|april|may|june|july|august|september|october|november|december)")
    QUERY_NAMES = frozenset({"XbMemberTagsCustomers", "XbMemberTagsCarriers"})
    SCOPE_SET_NAMES = ("write_only", "read_write")
    WRITE_STATES = ("INTENT", "DONE", "REJECTED", "NOT_WRITTEN", "UNCERTAIN")

    def tearDown(self):
        self.assert_outputs_private()

    def assert_no_tail(self, text: str, secret: str, kind: str = "") -> None:
        """No member number or customer id in this JSON text, and no tail of one longer than 3."""

        text = self.RANDOM_TEXT_RE.sub('"-"', text)
        self.assertNotIn(secret, text, kind)
        self.assertNotIn(secret[-7:], text, kind)

    def assert_outputs_private(self) -> None:
        """After every test: every CLI output and every stored run summary
        carries keyed refs and masked MemberNos only; no customer GID, no full
        MemberNo; every count key, alert code, ref code and ``stopped`` text is
        a code word with no run of four digits; the keys are exactly the ones
        the command allows."""

        outputs = [("cli", value) for value in self.emitted]
        private = set(self.private)
        path = self.root / mt.LEDGER_FILE
        if path.is_file():
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                if "runs" in tables:
                    outputs += [("run", json.loads(r[0])) for r in conn.execute("SELECT summary FROM runs WHERE summary IS NOT NULL")]
                if "tag_writes" in tables:
                    for sql in ("SELECT customer_gid FROM tag_writes", "SELECT member_no FROM tag_writes"):
                        private |= {r[0] for r in conn.execute(sql) if r[0]}
            finally:
                conn.close()
        private = {value for value in private if len(value) >= 6}
        for kind, value in outputs:
            text = json.dumps(value)
            self.assertNotIn("gid://", text, kind)
            # Slice D: a month name only as today's month in bday_month_now (never a customer's month).
            if isinstance(value, dict) and "bday_month_now" in value:
                self.assertTrue(value["bday_month_now"] is None or value["bday_month_now"] in mt.MONTH_NAMES, kind)
            rest = json.dumps({k: v for k, v in value.items() if k != "bday_month_now"} if isinstance(value, dict) else value)
            self.assertNotRegex(rest, self.MONTH_WORD_RE, kind)
            for secret in private:
                self.assert_no_tail(text, secret, kind)
            self.assertIsInstance(value, dict, kind)
            entries = [e for key in ("refs", "alert_refs") for e in (value.get(key) or [])]
            for entry in entries:
                self.assertLessEqual(set(entry), {"ref", "code", "member_no_masked"}, kind)
                self.assertRegex(entry["ref"], self.PRIVATE_REF_RE, kind)
                if "member_no_masked" in entry:
                    self.assertRegex(entry["member_no_masked"], self.PRIVATE_MASK_RE, kind)
            words = self.output_shape_words(value, kind)
            words += list(value.get("counts") or []) + list(value.get("alerts") or []) + [entry.get("code") for entry in entries]
            if value.get("stopped") is not None:
                words.append(value["stopped"])
            for word in words:
                self.assertIsInstance(word, str, kind)
                self.assertRegex(word, self.PRIVATE_WORD_RE, kind)
                rest = self.BRIDGE_TAIL_RE.sub("", word) if word.startswith(self.BRIDGE_PREFIX) else word
                self.assertNotRegex(rest, self.PRIVATE_DIGITS_RE, kind)

    def output_shape_words(self, value: dict, kind: str) -> list:
        def whole(number) -> bool:
            return type(number) is int

        keys = set(value)
        words: list = []
        if value.get("status") == "refused":
            self.assertEqual(keys, {"status", "code"}, kind)
            words.append(value["code"])
        elif "command" in value:
            self.assertIn(value["command"], self.OUTPUT_KEYS, kind)
            self.assertEqual(keys, set(self.OUTPUT_KEYS[value["command"]]), kind)
            if value["command"] in ("observe", "apply"):
                self.assertIsInstance(value["alerts"], list, kind)
                self.assertTrue(value["scope_set"] is None or value["scope_set"] in self.SCOPE_SET_NAMES, kind)
                self.assertIsInstance(value["query_costs"], dict, kind)
                self.assertLessEqual(set(value["query_costs"]), self.QUERY_NAMES, kind)
                for cost in value["query_costs"].values():
                    self.assertTrue(cost is None or (whole(cost) and 0 <= cost <= 1_000_000), kind)
            if value["command"] in ("observe", "apply", "digest"):
                for key in ("tagged_now", "carriers_total", "bday_tagged_now", "bday_carriers_total"):
                    self.assertTrue(whole(value[key]) or value[key] is None, kind)
            if value["command"] in ("observe", "apply"):
                self.assertTrue(whole(value["bday_tagged_other_month"]) or value["bday_tagged_other_month"] is None, kind)
            if value["command"] == "digest":
                for part, allowed in self.DIGEST_PART_KEYS.items():
                    self.assertEqual(set(value[part]), set(allowed), kind)
                    self.assertTrue(all(whole(n) for n in value[part].values()), kind)
                self.assertIs(type(value["stale_month"]), bool, kind)
                email = value["email"]
                self.assertEqual(set(email), set(self.EMAIL_KEYS), kind)
                for key, kind_of in self.EMAIL_KEYS.items():
                    self.assertIs(type(email[key]), kind_of, (kind, key))
                self.assertLessEqual(len(email["alerts"]), 20, kind)
                self.assertEqual(email["stale_month"], value["stale_month"], kind)
                words += list(email["alerts"])
                self.assertIsInstance(value["alerts"], dict, kind)
                self.assertTrue(all(whole(n) for n in value["alerts"].values()), kind)
                words += list(value["alerts"])
                self.assertTrue(whole(value["hours"]), kind)
            if value["command"] == "status":
                self.assertEqual(value["tag_set"], ",".join(mt.TAG_SET), kind)
                for key, number in value["tag_writes"].items():
                    # Slice D: birthday rows carry a "bday:" prefix; member-qualified keys are as in C1.
                    self.assertRegex(key, r"^(bday:)?(add|remove):(" + "|".join(self.WRITE_STATES) + r")\Z", kind)
                    self.assertTrue(whole(number), kind)
                for key in ("open_writes", "reviews", "runs"):
                    self.assertTrue(whole(value[key]), kind)
                self.assertIs(type(value["stop_file_present"]), bool, kind)
        elif keys == {"status"}:
            self.assertIn(value["status"], ("initialised", "existing"), kind)
        else:
            self.assertEqual(keys, set(self.CONFIG_KEYS), kind)
            self.assertEqual(value["status"], "ok", kind)
        if "counts" in value:
            self.assertIsInstance(value["counts"], dict, kind)
            self.assertTrue(all(whole(n) for n in value["counts"].values()), kind)
        return words

    # -- helpers -------------------------------------------------------------
    def cfg(self, **overrides) -> mt.TagsConfig:
        return mt.parse_config(raw_config(self.root, self.sync_root, self.core_root, **overrides))

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def write_config(self, **overrides) -> Path:
        path = self.temp / "member_tags.json"
        path.write_text(json.dumps(raw_config(self.root, self.sync_root, self.core_root, **overrides)), encoding="utf-8")
        return path

    # -- the two input ledgers, made by the tools' own code (fake data) -----
    def make_sync(self, links=(), *, book="AED_TESTINGAPI", store=STORE_GID, shop=SHOP) -> Path:
        """The #155 sync ledger (sync.SyncLedger, schema v3) with ``links``
        of ``(n, member_no)``."""
        ledger = sync.SyncLedger(self.sync_root, check_custody=False)
        try:
            if ledger.conn.execute("SELECT 1 FROM meta").fetchone() is None:
                ledger.init_meta(autocount_book=book, store_gid=store, shop_domain=shop)
            with ledger.tx() as conn:
                for n, member_no in links:
                    ledger.add_link(conn, customer_gid(n), member_no, "matched", "test")
                    self.private |= {customer_gid(n), member_no}
        finally:
            ledger.close()
        return self.sync_root / sync.LEDGER_FILE

    def core_config(self, store=STORE_GID, *, book="AED_TESTINGAPI", shop=SHOP) -> bm.BenefitsConfig:
        config = bm.parse_config({
            "schema": bm.CONFIG_SCHEMA, "state_root": str(self.core_root), "autocount_book": "AED_TESTINGAPI",
            "orders_start_utc": "2026-11-15T00:00:00Z", "member_sync_state_root": str(self.sync_root),
            "shopify": {"store_gid": store, "shop_domain": shop, "api_version": "2026-10",
                        "auth": {"method": "client_credentials", "client_id_env": "XB_SHOPIFY_BENEFITS_CLIENT_ID",
                                 "client_secret_env": "XB_SHOPIFY_BENEFITS_CLIENT_SECRET"}}})
        # The other book's config needs the live credential; only its meta row matters here.
        return config if book == "AED_TESTINGAPI" else dataclasses.replace(config, autocount_book=book)

    def make_core(self, claims=(), unlinks=(), *, store=STORE_GID, book="AED_TESTINGAPI", shop=SHOP) -> Path:
        """The member core ledger v2 (bm.BenefitsLedger) with active claim
        links ``(n, member_no)``, then the claim links of customers ``unlinks``
        voided through the member core's own unlink (reason wrong_person)."""
        ledger = bm.BenefitsLedger(self.core_root, clock=lambda: self.now)
        try:
            config = self.core_config(store, book=book, shop=shop)
            ledger.init_meta(config)
            for n, member_no in claims:
                ledger.add_claim(customer_gid(n), member_no, "index", "test")
                self.private |= {customer_gid(n), member_no}
            engine = bm.BenefitsEngine(config, ledger, shopify=None, ac2=None)
            for n in unlinks:
                link = ledger.claim_for_gid(customer_gid(n))
                result = engine.unlink(customer_ref=ledger.ref("c", customer_gid(n)), member_last3=link["member_no"][-3:],
                                       reason="wrong_person", accept_applied=False, apply=True)
                self.assertEqual(result["counts"], {"claim_unlinked": 1})
        finally:
            ledger.close()
        return self.core_root / bm.LEDGER_FILE

    def sync_pairs(self) -> list[tuple[str, str]]:
        return sorted((link.customer_gid, link.member_no) for link in mt.read_sync_links(self.cfg()).links)

    def links(self) -> mt.LinkSet:
        config = self.cfg()
        return mt.build_links(*mt.read_inputs(config))


# --------------------------------------------------------------------------
# Constants, pinned literals, config
# --------------------------------------------------------------------------

class ConstantTests(Base):
    def test_tag_set_and_active_tags_are_pinned_exactly(self):
        self.assertEqual(mt.TAG_SET, ("member-qualified", "member-bday-month"))
        self.assertEqual(mt.ACTIVE_TAGS, ("member-qualified", "member-bday-month"))  # slice D (was the first only)
        self.assertEqual(mt.TAG, "member-qualified")
        self.assertLessEqual(set(mt.ACTIVE_TAGS), set(mt.TAG_SET))

    def test_input_ledger_literals_equal_the_tools_own_constants(self):
        # A version bump in either tool fails here (the merge-with-main test) instead of being misread.
        self.assertEqual(mt.MEMBER_CORE_LEDGER_FILE, bm.LEDGER_FILE)
        self.assertEqual(mt.MEMBER_CORE_TOOL, bm.TOOL)
        self.assertEqual(mt.MEMBER_CORE_LEDGER_VERSIONS, (bm.SCHEMA_VERSION,))
        self.assertEqual(mt.MEMBER_CORE_CONFIG_SCHEMA, bm.CONFIG_SCHEMA)
        self.assertEqual(mt.SYNC_LEDGER_FILE, sync.LEDGER_FILE)
        self.assertEqual(mt.SYNC_LEDGER_VERSIONS, (sync.SCHEMA_VERSION,))
        self.assertEqual(mt.TYPE_MOVE_LEDGER_FILE, tm.LEDGER_FILE)
        self.assertEqual(mt.SCAN_TYPES, ("Default", "MEMBER", "GUEST"))
        self.assertEqual(mt.SCOPE_SETS, {frozenset({"write_customers"}): "write_only",
                                         frozenset({"read_customers", "write_customers"}): "read_write"})

    def test_the_module_does_not_import_the_member_core(self):
        source = (ROOT / "directlocal" / "xb_member_tags.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^\s*(import|from)\s+xb_member_benefits\b")
        self.assertNotIn("import xb_member_benefits", source)


class ConfigTests(Base):
    def test_defaults_are_observe_and_the_pilot_caps(self):
        value = raw_config(self.root, self.sync_root, self.core_root)
        del value["tags_write_enabled"]
        config = mt.parse_config(value)
        self.assertFalse(config.tags_write_enabled)
        self.assertEqual((config.max_tag_adds_per_run, config.max_tag_removes_per_run, config.max_member_reads_per_run,
                          config.shopify_max_carrier_pages, config.http_timeout_seconds), (10, 5, 20, 60, 30))

    def test_bounds_and_types_are_refused(self):
        cases = {
            "max_tag_adds_per_run": (0, 251, True, "10"), "max_tag_removes_per_run": (0, 51), "max_member_reads_per_run": (0, 101),
            "shopify_max_carrier_pages": (0, 101), "http_timeout_seconds": (4, 61),
        }
        for key, values in cases.items():
            for bad in values:
                with self.subTest(key=key, value=bad):
                    self.assertEqual(self.code(lambda: self.cfg(**{key: bad})), f"tags_config_{key}_invalid")
        for key, good in (("max_tag_adds_per_run", 250), ("max_tag_removes_per_run", 50), ("max_member_reads_per_run", 100)):
            self.assertEqual(getattr(self.cfg(**{key: good}), key), good)
        self.assertEqual(self.code(lambda: self.cfg(tags_write_enabled="yes")), "tags_config_tags_write_enabled_invalid")
        self.assertEqual(self.code(lambda: self.cfg(member_core_state_root="")), "tags_config_member_core_state_root_invalid")
        self.assertEqual(self.code(lambda: self.cfg(extra=1)), "tags_config_keys_invalid")
        value = raw_config(self.root, self.sync_root, self.core_root)
        del value["member_core_state_root"]
        self.assertEqual(self.code(lambda: mt.parse_config(value)), "tags_config_keys_invalid")
        self.assertEqual(self.code(lambda: self.cfg(schema="xb.directlocal.member_tags.config.v2")), "tags_config_schema_invalid")

    def test_the_birthday_settings(self):
        # Slice D design 2.4: defaults, bounds and the pilot list (0 to 5 customer GIDs, no duplicates).
        config = self.cfg()
        self.assertEqual((config.bday_tag_enabled, config.max_bday_adds_per_run, config.max_bday_removes_per_run, config.bday_only_customers),
                         (False, 10, 10, ()))
        for key in ("max_bday_adds_per_run", "max_bday_removes_per_run"):
            for bad in (0, 251, True, "10", 1.5, None):
                with self.subTest(key=key, value=bad):
                    self.assertEqual(self.code(lambda: self.cfg(**{key: bad})), f"tags_config_{key}_invalid")
            self.assertEqual((getattr(self.cfg(**{key: 1}), key), getattr(self.cfg(**{key: 250}), key)), (1, 250))
        for bad in ("yes", 1, None):
            self.assertEqual(self.code(lambda: self.cfg(bday_tag_enabled=bad)), "tags_config_bday_tag_enabled_invalid")
        pilot = [customer_gid(n) for n in range(1, 6)]
        self.assertEqual(self.cfg(bday_only_customers=pilot).bday_only_customers, tuple(pilot))
        for bad in (pilot + [customer_gid(6)], [customer_gid(1), customer_gid(1)], ["gid://shopify/Customer/0"], ["gid://shopify/Order/1"],
                    [customer_gid(1) + " "], [str(customer_number(1))], [None], customer_gid(1), {customer_gid(1): 1}):
            with self.subTest(pilot=bad):
                self.assertEqual(self.code(lambda: self.cfg(bday_only_customers=bad)), "tags_config_bday_only_customers_invalid")
        self.assertEqual(repr(self.cfg(bday_only_customers=pilot)), "TagsConfig()")

    def test_another_tools_config_is_refused(self):
        for schema in (sync.CONFIG_SCHEMA, tm.CONFIG_SCHEMA, bm.CONFIG_SCHEMA):
            with self.subTest(schema=schema):
                self.assertEqual(self.code(lambda: self.cfg(schema=schema)), "tags_config_is_other_tool")

    def test_live_book_needs_the_live_credential_and_a_login_mode(self):
        self.assertEqual(self.code(lambda: self.cfg(autocount_book="AED_XBOUNDARIES")), "tags_config_ac2_credential_target_live_required")
        self.assertEqual(self.code(lambda: self.cfg(autocount_book="AED_XBOUNDARIES", ac2_credential_target=sync.LIVE_CREDENTIAL_TARGET)),
                         "tags_config_ac2_login_mode_live_required")
        live = self.cfg(autocount_book="AED_XBOUNDARIES", ac2_credential_target=sync.LIVE_CREDENTIAL_TARGET, ac2_login_mode="owner_shared")
        self.assertEqual(live.autocount_book, "AED_XBOUNDARIES")
        self.assertEqual(self.code(lambda: self.cfg(ac2_credential_target=sync.LIVE_CREDENTIAL_TARGET)), "tags_config_ac2_credential_target_live_only")
        self.assertEqual(self.code(lambda: self.cfg(autocount_book="AED_XBOUNDARIES", ac2_credential_target=sync.LIVE_CREDENTIAL_TARGET,
                                                    ac2_login_mode="dedicated")), "tags_config_ac2_refused_user_ids_live_required")
        self.assertEqual(self.code(lambda: self.cfg(ac2_login_mode="owner_shared", ac2_refused_user_ids=["ADMIN"])),
                         "tags_config_ac2_refused_user_ids_owner_shared_refused")
        self.assertEqual(self.code(lambda: self.cfg(autocount_book="AED_OTHER")), self.code(lambda: sync.check_book("AED_OTHER")))

    def test_an_unqualified_store_is_refused(self):
        shopify = raw_config(self.root, self.sync_root, self.core_root)["shopify"]
        self.assertEqual(self.code(lambda: self.cfg(shopify={**shopify, "shop_domain": "example.myshopify.com"})), "tags_config_store_not_qualified")

    def test_example_configs(self):
        example = json.loads((ROOT / "config" / "member_tags.example.json").read_text(encoding="utf-8"))
        config = mt.parse_config(example)
        self.assertEqual(config.autocount_book, "AED_TESTINGAPI")
        self.assertFalse(config.tags_write_enabled)
        self.assertEqual(config.shopify.auth_env, {"client_id_env": "XB_SHOPIFY_TAGS_CLIENT_ID", "client_secret_env": "XB_SHOPIFY_TAGS_CLIENT_SECRET"})
        live = json.loads((ROOT / "config" / "member_tags.live.example.json").read_text(encoding="utf-8"))
        # Placeholders, never the real store (Controller answer 5): refused as they stand.
        self.assertEqual((live["shopify"]["store_gid"], live["shopify"]["shop_domain"]), ("gid://shopify/Shop/1", "example.myshopify.com"))
        self.assertEqual(self.code(lambda: mt.parse_config(live)), "tags_config_store_not_qualified")
        self.assertFalse(live["tags_write_enabled"])
        self.assertEqual(live["shopify"]["token_cache"], "dpapi_current_user")
        # With the store's two values copied in (as the VM does from the member core's live config) it parses.
        ((gid, domain),) = dl.QUALIFIED_CONNECTOR_STORES.items()
        live["shopify"].update(store_gid=gid, shop_domain=domain)
        config = mt.parse_config(live)
        self.assertEqual((config.autocount_book, config.ac2_credential_target), ("AED_XBOUNDARIES", sync.LIVE_CREDENTIAL_TARGET))
        self.assertEqual(config.max_tag_adds_per_run, 10)
        # Slice D: both examples carry the new keys at their defaults (no GID in the pilot list).
        for value in (example, live):
            self.assertEqual({k: value[k] for k in ("bday_tag_enabled", "max_bday_adds_per_run", "max_bday_removes_per_run",
                                                    "bday_only_customers", "remove_unbased_tags_enabled")},
                             {"bday_tag_enabled": False, "max_bday_adds_per_run": 10, "max_bday_removes_per_run": 10,
                              "bday_only_customers": [], "remove_unbased_tags_enabled": False})

    def test_check_config_prints_the_summary_only(self):
        self.assertEqual(mt.main(["check-config", "--config", str(self.write_config())]), 0)
        self.assertEqual(self.emitted[-1]["status"], "ok")
        self.assertEqual(self.emitted[-1]["scope_sets"], ["read_write", "write_only"])
        self.assertEqual(mt.main(["check-config", "--config", str(self.temp / "missing.json")]), 2)
        self.assertEqual(self.emitted[-1], {"status": "refused", "code": "tags_config_unreadable"})
        self.assertFalse((self.root / mt.LEDGER_FILE).exists())


# --------------------------------------------------------------------------
# Own ledger (design 1.8)
# --------------------------------------------------------------------------

LEDGER_SCHEMA_SHA256 = "62eb3c7fc0c6005169db32ad658a18a3507f13a6f999ef9da4889221ca1628b6"


class LedgerTests(Base):
    def ledger(self) -> mt.TagsLedger:
        ledger = mt.TagsLedger(self.root, clock=lambda: self.now)
        self.addCleanup(ledger.close)
        ledger.init_meta(self.cfg())
        return ledger

    def intent(self, ledger, n=1, op="add") -> str:
        return ledger.add_intent(run_id="run-x", customer_gid=customer_gid(n), tag=TAG, op=op, reason="member_active",
                                 member_no=sg(n), basis="sync155")

    def test_v1_schema_text_is_pinned(self):
        import hashlib
        self.assertEqual(mt.SCHEMA_VERSION, 1)
        self.assertEqual(hashlib.sha256(mt.LEDGER_SCHEMA.encode("utf-8")).hexdigest(), LEDGER_SCHEMA_SHA256)
        ledger = self.ledger()
        self.assertEqual(ledger.conn.execute("PRAGMA user_version").fetchone()[0], 1)
        tables = {r[0] for r in ledger.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(tables, {"meta", "tag_writes", "runs", "reviews"})
        self.assertEqual(ledger.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(ledger.conn.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(ledger.conn.execute("PRAGMA recursive_triggers").fetchone()[0], 1)
        self.assertEqual(ledger.conn.execute("PRAGMA trusted_schema").fetchone()[0], 0)
        meta = ledger.conn.execute("SELECT * FROM meta").fetchone()
        self.assertEqual((meta["tool"], meta["tag_set"], meta["autocount_book"]), ("xb268_member_tags", "member-qualified,member-bday-month", "AED_TESTINGAPI"))
        self.assertRegex(meta["ref_key"], r"^[0-9a-f]{64}\Z")

    def test_meta_and_tag_writes_refuse_update_delete_and_replace(self):
        ledger = self.ledger()
        write_id = self.intent(ledger)
        ledger.start_run("observe")
        attempts = [
            "UPDATE meta SET store_gid = 'gid://shopify/Shop/2'", "DELETE FROM meta",
            "INSERT OR REPLACE INTO meta SELECT * FROM meta",
            "DELETE FROM tag_writes",
            f"UPDATE tag_writes SET customer_gid = '{customer_gid(2)}'", "UPDATE tag_writes SET op = 'remove'",
            "UPDATE tag_writes SET tag = 'member-bday-month'", "UPDATE tag_writes SET member_no = 'x'", "UPDATE tag_writes SET basis = 'claim'",
            "UPDATE tag_writes SET reason = 'other'", "UPDATE tag_writes SET run_id = 'run-y'", "UPDATE tag_writes SET created_at = 'x'",
            "INSERT OR REPLACE INTO tag_writes SELECT * FROM tag_writes",
            "DELETE FROM runs", "UPDATE runs SET command = 'apply'",
            "INSERT OR REPLACE INTO runs SELECT * FROM runs",  # G2 L3
            "INSERT INTO reviews VALUES ('s', 'c', 't')",
        ]
        for sql in attempts[:-1]:
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.DatabaseError):
                    ledger.conn.execute(sql)
        ledger.conn.execute(attempts[-1])
        for sql in ("UPDATE reviews SET code = 'x'", "DELETE FROM reviews", "INSERT OR REPLACE INTO reviews SELECT * FROM reviews"):
            with self.assertRaises(sqlite3.DatabaseError):
                ledger.conn.execute(sql)
        self.assertEqual(ledger.conn.execute("SELECT state FROM tag_writes WHERE write_id = ?", (write_id,)).fetchone()[0], "INTENT")

    def test_checks_on_new_rows(self):
        ledger = self.ledger()
        bad = [
            ("customer_gid", "gid://shopify/Order/1"), ("tag", "member-mg"), ("op", "set"), ("basis", "other"), ("state", "DONE"),
        ]
        for column, value in bad:
            with self.subTest(column=column):
                row = {"write_id": "w", "run_id": "r", "customer_gid": customer_gid(1), "tag": TAG, "op": "add", "reason": "x",
                       "member_no": None, "basis": None, "state": "INTENT", "created_at": "t", "updated_at": "t", column: value}
                with self.assertRaises(sqlite3.DatabaseError):
                    ledger.conn.execute(f"INSERT INTO tag_writes({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
        self.assertEqual(ledger.conn.execute("SELECT COUNT(*) FROM tag_writes").fetchone()[0], 0)

    def test_transitions(self):
        ledger = self.ledger()
        allowed = {"INTENT": ("DONE", "REJECTED", "NOT_WRITTEN", "UNCERTAIN"), "UNCERTAIN": ("DONE", "NOT_WRITTEN")}
        for start in mt.WRITE_STATES:
            for end in mt.WRITE_STATES:
                with self.subTest(start=start, end=end):
                    write_id = self.intent(ledger)
                    path = {"INTENT": [], "UNCERTAIN": ["UNCERTAIN"], "DONE": ["DONE"], "REJECTED": ["REJECTED"], "NOT_WRITTEN": ["NOT_WRITTEN"]}[start]
                    for state in path:
                        ledger.set_outcome(write_id, state, None)
                    if end in allowed.get(start, ()):
                        ledger.set_outcome(write_id, end, "resolved_by_read")
                    else:
                        with self.assertRaises(sqlite3.DatabaseError):
                            ledger.set_outcome(write_id, end, "x")
        # A settled row stays as it is, code included.
        write_id = self.intent(ledger)
        ledger.set_outcome(write_id, "DONE", None)
        with self.assertRaises(sqlite3.DatabaseError):
            ledger.conn.execute("UPDATE tag_writes SET code = 'x' WHERE write_id = ?", (write_id,))

    def test_another_tools_or_versions_ledger_is_refused(self):
        conn = sqlite3.connect(self.root / mt.LEDGER_FILE)
        conn.execute("CREATE TABLE receipts(x)")
        conn.execute("PRAGMA user_version=2")
        conn.close()
        self.assertEqual(self.code(lambda: mt.TagsLedger(self.root)), "tags_ledger_not_recognised")
        (self.root / mt.LEDGER_FILE).write_bytes(b"not a database at all, just text" * 10)
        self.assertEqual(self.code(lambda: mt.TagsLedger(self.root)), "tags_ledger_not_recognised")
        # The lock was released after each refusal.
        (self.root / mt.LEDGER_FILE).unlink()
        ledger = mt.TagsLedger(self.root)
        ledger.close()
        # G2 L2 (G38): this tool's own tables at any other version are refused (versions written out here).
        for version in (0, 2, 3, 9):
            with self.subTest(version=version):
                set_user_version(self.root / mt.LEDGER_FILE, version)
                self.assertEqual(self.code(lambda: mt.TagsLedger(self.root)), "tags_ledger_not_recognised")
        set_user_version(self.root / mt.LEDGER_FILE, 1)
        mt.TagsLedger(self.root).close()

    def test_binding_is_checked_at_every_open(self):
        ledger = self.ledger()
        other = raw_config(self.root, self.sync_root, self.core_root)
        other["shopify"] = {**other["shopify"], "store_gid": "gid://shopify/Shop/2"}
        self.assertEqual(self.code(lambda: ledger.check_binding(mt.parse_config(other))), "tags_ledger_binding_mismatch")
        self.assertEqual(self.code(lambda: ledger.init_meta(mt.parse_config(other))), "tags_ledger_binding_mismatch")
        self.assertEqual(self.code(lambda: ledger.check_binding(self.cfg(autocount_book="AED_XBOUNDARIES", ac2_credential_target=sync.LIVE_CREDENTIAL_TARGET,
                                                                        ac2_login_mode="owner_shared"))), "tags_ledger_binding_mismatch")
        self.assertEqual(ledger.init_meta(self.cfg()), {"status": "existing"})

    def test_a_second_runner_is_refused(self):
        self.ledger()
        self.assertEqual(self.code(lambda: mt.TagsLedger(self.root)), "ledger_locked_by_another_owner")

    def test_refs_are_keyed_by_the_ledgers_own_key(self):
        # G2 F4: HMAC-SHA256 with the ledger's ref_key, written out here; two ledgers give two refs.
        gid = customer_gid(1)
        refs = []
        for name in ("a", "b"):
            root = self.temp / name
            root.mkdir()
            ledger = mt.TagsLedger(root, clock=lambda: self.now)
            try:
                ledger.init_meta(self.cfg())
                key = ledger.conn.execute("SELECT ref_key FROM meta").fetchone()[0]
                expected = "c-" + hmac.new(bytes.fromhex(key), f"c:{gid}".encode("utf-8"), hashlib.sha256).hexdigest()[:20]
                self.assertEqual(ledger.ref("c", gid), expected)
                refs.append(ledger.ref("c", gid))
            finally:
                ledger.close()
        self.assertNotEqual(refs[0], refs[1])
        self.assertNotEqual(refs[0], "c-" + hashlib.sha256(f"c:{gid}".encode("utf-8")).hexdigest()[:20])

    def test_review_once(self):
        ledger = self.ledger()
        self.assertTrue(ledger.review_once("s1", "flow_dates_guard"))
        self.assertFalse(ledger.review_once("s1", "flow_dates_guard"))


class StateRootTests(Base):
    def test_own_root_never_another_tools_or_an_input_root(self):
        with private_root_allowed(self.temp / "elsewhere"):
            self.assertEqual(mt.state_root(self.cfg()), self.root.resolve())
            for name in (sync.LEDGER_FILE, bm.LEDGER_FILE, tm.LEDGER_FILE, "ledger.sqlite3"):
                with self.subTest(name=name):
                    (self.root / name).write_bytes(b"")
                    self.assertEqual(self.code(lambda: mt.state_root(self.cfg())), "tags_state_root_shared")
                    (self.root / name).unlink()
            self.assertEqual(self.code(lambda: mt.state_root(self.cfg(member_sync_state_root=str(self.root)))), "tags_state_root_shared")
            self.assertEqual(self.code(lambda: mt.state_root(self.cfg(member_core_state_root=str(self.root)))), "tags_state_root_shared")
            self.assertEqual(self.code(lambda: mt.state_root(self.cfg(member_core_state_root=str(self.sync_root)))), "tags_state_root_shared")


# --------------------------------------------------------------------------
# Inputs (design 1.1) and the G2 M2 rule
# --------------------------------------------------------------------------

def set_user_version(path: Path, version: int) -> None:
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version={version}")
    conn.close()


def make_voided_sync_ledger(root: Path, store: str, shop: str) -> Path:
    """#268 PR-B: a sync ledger (made by the sync's own code) where customer 1
    was an import create for sg(1), deleted and voided, and the member then
    linked again to customer 3; customer 2 is an ordinary link."""

    ledger = sync.SyncLedger(root, check_custody=False)
    try:
        ledger.init_meta(autocount_book="AED_TESTINGAPI", store_gid=store, shop_domain=shop)
        with ledger.tx() as conn:
            ledger.add_link(conn, customer_gid(1), sg(1), "created_in_shopify", "bf2_created")
            ledger.add_link(conn, customer_gid(2), sg(2), "matched", "test")
        ledger.mark_readers_ready()
        ledger.record_void(ledger.ref("c", customer_gid(1)), customer_gid(1))
        with ledger.tx() as conn:
            ledger.add_link(conn, customer_gid(3), sg(1), "matched", "phone_and_name_match")
    finally:
        ledger.close()
    return root / sync.LINK_VOIDS_FILE


def make_undone_sync_ledger(root: Path, store: str, shop: str, code: str = sync.LINK_PAIR_CODE) -> Path:
    """#268 row 22 undo: a sync ledger (made by the sync's own code) where
    customer 1 was linked to sg(1) by link-pair (or, with ``code``, by the
    older-member rule) and the owner undid it; customer 2 is an ordinary link."""

    ledger = sync.SyncLedger(root, check_custody=False)
    try:
        ledger.init_meta(autocount_book="AED_TESTINGAPI", store_gid=store, shop_domain=shop)
        with ledger.tx() as conn:
            ledger.add_link(conn, customer_gid(1), sg(1), "matched", code)
            ledger.add_link(conn, customer_gid(2), sg(2), "matched", "test")
        ledger.mark_undo_readers_ready()
        sync.undo_link_pair(ledger, claims=sync.ClaimLinks({}, {}), customer_ref=ledger.ref("c", customer_gid(1)),
                            member_ref=ledger.ref("m", sync.member_no_key(sg(1))), apply=True)
    finally:
        ledger.close()
    return root / sync.LINK_UNDOS_FILE


class LinkVoidInputTests(Base):
    """#268 PR-B (design 5): a voided import link is no basis (its customer was deleted), the member's
    new link is; the void sidecar is read mode=ro; with no sidecar the read is the links table."""

    def test_a_voided_link_is_no_basis_and_a_relink_is(self):
        sidecar = make_voided_sync_ledger(self.sync_root, STORE_GID, SHOP)
        self.private |= {customer_gid(1), customer_gid(2), customer_gid(3), sg(1), sg(2)}
        self.make_core()
        before = hashlib.sha256(sidecar.read_bytes()).hexdigest()
        self.assertEqual(self.sync_pairs(), [(customer_gid(2), sg(2)), (customer_gid(3), sg(1))])
        links = self.links()
        self.assertEqual(sorted(links.basis), [customer_gid(2), customer_gid(3)])
        self.assertEqual(links.conflicts, {})
        self.assertEqual(hashlib.sha256(sidecar.read_bytes()).hexdigest(), before)

    def test_an_undone_hand_link_is_no_basis(self):
        sidecar = make_undone_sync_ledger(self.sync_root, STORE_GID, SHOP)
        self.private |= {customer_gid(1), customer_gid(2), sg(1), sg(2)}
        self.make_core()
        before = hashlib.sha256(sidecar.read_bytes()).hexdigest()
        self.assertEqual(self.sync_pairs(), [(customer_gid(2), sg(2))])
        self.assertEqual(sorted(self.links().basis), [customer_gid(2)])
        self.assertEqual(hashlib.sha256(sidecar.read_bytes()).hexdigest(), before)

    def test_an_undone_older_member_link_is_no_basis(self):  # #268 row 53
        make_undone_sync_ledger(self.sync_root, STORE_GID, SHOP, sync.OLDER_MEMBER_LINK_CODE)
        self.assertEqual(self.sync_pairs(), [(customer_gid(2), sg(2))])

    def test_no_sidecar_reads_the_links_table_as_before(self):
        self.make_sync([(1, sg(1)), (2, sg(2))])
        self.assertEqual(self.sync_pairs(), [(customer_gid(1), sg(1)), (customer_gid(2), sg(2))])
        self.assertFalse((self.sync_root / sync.LINK_VOIDS_FILE).exists())

    def test_a_broken_sidecar_is_a_refusal(self):
        sidecar = make_voided_sync_ledger(self.sync_root, STORE_GID, SHOP)
        sidecar.write_bytes(b"not a database" * 50)
        self.assertEqual(self.code(lambda: mt.read_sync_links(self.cfg())), "link_voids_unreadable")


class InputLedgerTests(Base):
    def test_the_eight_refusals(self):
        readers = {"sync_ledger": (lambda: mt.read_sync_links(self.cfg()), self.make_sync, self.sync_root / sync.LEDGER_FILE),
                   "member_core_ledger": (lambda: mt.read_member_core(self.cfg()), self.make_core, self.core_root / bm.LEDGER_FILE)}
        for prefix, (read, make, path) in readers.items():
            with self.subTest(prefix=prefix):
                self.assertEqual(self.code(read), f"{prefix}_missing")
                path.write_bytes(b"this is not an SQLite database file" * 20)
                self.assertEqual(self.code(read), f"{prefix}_unreadable")
                path.unlink()
                make(store="gid://shopify/Shop/2")
                self.assertEqual(self.code(read), f"{prefix}_binding_mismatch")
                # G2 F2: the book and the shop domain are each part of the binding
                # (the real store is valid with either book).
                for other in ({"book": "AED_XBOUNDARIES"}, {"shop": "other-store.synthetic.invalid"}):
                    for name in os.listdir(path.parent):
                        os.remove(path.parent / name)
                    make(**other)
                    self.assertEqual(self.code(read), f"{prefix}_binding_mismatch", other)
                for name in os.listdir(path.parent):
                    os.remove(path.parent / name)
                make()
                read()
                for version in (0, 1, 2, 3, 4):
                    expected = (version in mt.SYNC_LEDGER_VERSIONS) if prefix == "sync_ledger" else (version in mt.MEMBER_CORE_LEDGER_VERSIONS)
                    set_user_version(path, version)
                    if expected:
                        read()
                    else:
                        self.assertEqual(self.code(read), f"{prefix}_version_unknown", version)

    def test_member_core_ledger_of_another_tool_is_refused(self):
        # A sync ledger copied into the member core root under the member core's name.
        self.make_sync([(1, sg(1))])
        shutil.copyfile(self.sync_root / sync.LEDGER_FILE, self.core_root / bm.LEDGER_FILE)
        set_user_version(self.core_root / bm.LEDGER_FILE, 2)
        # Its meta has no tool column: the read fails closed.
        self.assertEqual(self.code(lambda: mt.read_member_core(self.cfg())), "member_core_ledger_unreadable")

    def test_both_ledgers_unchanged_after_a_read_and_writes_through_the_reader_fail(self):
        sync_path = self.make_sync([(1, sg(1))])
        core_path = self.make_core([(2, sg(2)), (3, sg(3))], unlinks=[3])
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (sync_path, core_path)}
        links = self.links()
        self.assertEqual(set(links.basis), {customer_gid(1), customer_gid(2)})
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (sync_path, core_path)}, before)
        for path, sql in ((sync_path, "DELETE FROM links"), (core_path, "INSERT INTO claim_unlinks VALUES (1, 'other', 'r', 't')")):
            conn = mt.open_read_only(path)
            try:
                with self.assertRaises(sqlite3.Error):
                    conn.execute(sql)
            finally:
                conn.close()
        self.assertEqual({p: p.read_bytes() for p in (sync_path, core_path)}, {p: v[0] for p, v in before.items()})

    def test_static_one_place_reads_who_is_linked(self):
        """#268 row 154: the shared reader of the sync module, and no tool that puts the two ledgers together by itself."""

        self.assertIn("FROM claim_links c JOIN claim_unlinks u ON u.link_id = c.link_id", sync.UNLINKED_PAIRS_SQL)
        self.assertIn("FROM active_claim_links", sync.ACTIVE_CLAIMS_SQL)
        raw = re.compile(r"(FROM|JOIN) (claim_links|active_claim_links|claim_unlinks)|read_effective_links|link_undos|pair_relinks|read_undone_pairs|read_answered_pairs")
        for name in ("member_email_fill", "member_tags", "member_birthday_fill", "xt_till_status", "xt_till_moves", "member_removals"):
            source = (ROOT / "directlocal" / f"xb_{name}.py").read_text(encoding="utf-8")
            self.assertEqual(raw.findall(source), [], name)

    def test_a_pair_in_both_sources_is_one_clean_link(self):
        self.make_sync([(1, sg(1)), (2, sg(2))])
        self.make_core([(1, " " + sg(1).upper()), (3, sg(3))])
        links = self.links()
        self.assertEqual(links.conflicts, {})
        self.assertEqual(links.basis, {customer_gid(1): (sg(1), "sync155"), customer_gid(2): (sg(2), "sync155"),
                                       customer_gid(3): (sg(3), "claim")})

    def test_the_three_conflict_codes(self):
        # 1 -> two members (sync and claim): customer conflict. 2 and 3 -> one member: member conflict, both left alone.
        self.make_sync([(1, sg(1)), (2, sg(20))])
        self.make_core([(1, sg(11)), (3, sg(20))])
        links = self.links()
        self.assertEqual(links.conflicts, {customer_gid(1): "link_conflict_customer", customer_gid(2): "link_conflict_member",
                                           customer_gid(3): "link_conflict_member"})
        self.assertEqual(links.basis, {})

    def test_m2_p1_a_customer_whose_only_claim_was_voided_has_no_basis(self):
        self.make_core([(1, sg(1))], unlinks=[1])
        self.make_sync()
        links = self.links()
        self.assertEqual(links.basis, {})
        self.assertEqual(links.voided, {customer_gid(1)})
        self.assertEqual(links.conflicts, {})

    def test_m2_p2_a_member_freed_by_an_unlink_is_a_clean_basis_for_its_sync_customer(self):
        self.make_core([(1, sg(5))], unlinks=[1])
        self.make_sync([(2, sg(5))])
        links = self.links()
        self.assertEqual(links.basis, {customer_gid(2): (sg(5), "sync155")})
        self.assertEqual(links.conflicts, {})

    def test_m2_p3_a_pair_staff_unlinked_is_voided_also_while_the_sync_still_links_it(self):
        """#268 row 154: no conflict, so the tags come off. Staff can undo the sync's link now; they could not before."""

        self.make_core([(1, sg(1))], unlinks=[1])
        self.make_sync([(1, sg(1))])
        links = self.links()
        self.assertEqual((links.basis, links.conflicts, links.voided), ({}, {}, {customer_gid(1)}))

    def test_a_link_that_does_not_count_makes_no_conflict_for_anybody(self):
        self.make_core([(1, sg(1)), (3, sg(3))], unlinks=[1])
        self.make_core([(1, sg(9))])  # the customer's right member
        self.make_sync([(1, sg(1)), (2, sg(2))])
        links = self.links()
        self.assertEqual(links.basis, {customer_gid(1): (sg(9), "claim"), customer_gid(2): (sg(2), "sync155"), customer_gid(3): (sg(3), "claim")})
        self.assertEqual(links.conflicts, {})

    def changing(self, times: int):
        """The sync links one more customer while the links are read, that many times: customers 2, 3, 4 ..."""

        real, seen = sync.read_voided_pairs, []

        def read(conn, root):
            if len(seen) < times:
                seen.append(1)
                self.make_sync([(1 + len(seen), sg(1 + len(seen)))])
            return real(conn, root)
        return mock.patch.object(sync, "read_voided_pairs", read)

    def test_links_that_change_while_they_are_read_are_read_again_and_refused_after_five_times(self):
        self.make_core()
        for times in (1, 4, 5):
            with self.subTest(times=times):
                (self.sync_root / sync.LEDGER_FILE).unlink(missing_ok=True)
                self.make_sync([(1, sg(1))])
                everybody = {customer_gid(n): (sg(n), "sync155") for n in range(1, times + 2)}
                with self.changing(times):
                    if times < 5:
                        self.assertEqual(self.links().basis, everybody)
                    else:
                        self.assertEqual(self.code(self.links), "sync_links_changing")
                self.assertEqual(self.links().basis, everybody)  # the next run

    def test_m2_p4_voided_then_a_newer_active_claim_the_active_one_is_the_basis(self):
        self.make_core([(1, sg(1))], unlinks=[1])
        self.make_core([(1, sg(2))])
        self.make_sync()
        links = self.links()
        self.assertEqual(links.basis, {customer_gid(1): (sg(2), "claim")})
        self.assertEqual(links.conflicts, {})

    def test_the_member_core_is_read_in_one_snapshot(self):
        # G2 L1: an unlink committed by another process between the two reads
        # is seen by neither, so a pair is never in both lists.
        self.make_core([(1, sg(1)), (2, sg(2))])
        real_open = mt.open_read_only
        seen: list[str] = []
        test = self

        class Interleaved:
            def __init__(self, conn):
                self.conn = conn

            def execute(self, sql, *args):
                seen.append(sql)
                cursor = self.conn.execute(sql, *args)
                if sql == sync.ACTIVE_CLAIMS_SQL:
                    rows = cursor.fetchall()
                    test.make_core(unlinks=[1])  # a second connection voids a pair and commits
                    return rows
                return cursor

            def close(self):
                self.conn.close()

        with mock.patch.object(mt, "open_read_only", lambda path: Interleaved(real_open(path))):
            active, voided = mt.read_member_core(self.cfg())
        self.assertEqual(sorted(claim.pair for claim in active), [(customer_gid(1), sg(1)), (customer_gid(2), sg(2))])
        self.assertEqual(voided, {})
        self.assertEqual(seen[-4:], ["BEGIN", sync.ACTIVE_CLAIMS_SQL, sync.UNLINKED_PAIRS_SQL, "ROLLBACK"])
        # The next read sees the unlink in both places.
        active, voided = mt.read_member_core(self.cfg())
        self.assertEqual(([claim.pair for claim in active], list(voided)), ([(customer_gid(2), sg(2))], [(customer_gid(1), sg(1))]))

    def test_only_sync_v3_and_member_core_v2_are_read(self):
        # G2 L2: the versions are written out here, never read from the tool.
        self.make_sync()
        self.make_core()
        for prefix, path, good, read in (("sync_ledger", self.sync_root / sync.LEDGER_FILE, 3, lambda: mt.read_sync_links(self.cfg())),
                                         ("member_core_ledger", self.core_root / bm.LEDGER_FILE, 2, lambda: mt.read_member_core(self.cfg()))):
            for version in range(0, 10):
                with self.subTest(prefix=prefix, version=version):
                    set_user_version(path, version)
                    if version == good:
                        read()
                    else:
                        self.assertEqual(self.code(read), f"{prefix}_version_unknown")
            set_user_version(path, good)

    def test_the_input_reader_is_read_only_in_both_layers(self):
        # G2 L3 (G14, G15): query_only is on, and the file is opened mode=ro,
        # each proven on its own.
        path = self.make_sync([(1, sg(1))])
        conn = mt.open_read_only(path)
        try:
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            conn.execute("PRAGMA query_only=OFF")  # only this connection; mode=ro still refuses
            with self.assertRaises(sqlite3.OperationalError) as caught:
                conn.execute("DELETE FROM links")
            self.assertIn("readonly", str(caught.exception))
        finally:
            conn.close()
        self.assertEqual(self.sync_pairs(), [(customer_gid(1), sg(1))])


# --------------------------------------------------------------------------
# AutoCount read (design 1.2)
# --------------------------------------------------------------------------

class ReadBridgeClientTests(unittest.TestCase):
    def client(self, outputs):
        self.started = []
        outputs = list(outputs)

        def popen(command, **kwargs):
            self.started.append(command)
            return FakeProcess(json.dumps(outputs.pop(0)).encode("utf-8"))
        return mt.TagsReadBridgeClient(["powershell.exe", "-File", "bridge.ps1"], autocount_book="AED_TESTINGAPI",
                                       claims=Path(tempfile.gettempdir()) / "xb-tags-unused-claims", popen=popen)

    def test_scan_and_member_are_the_only_reads(self):
        client = self.client([{"members": [{"member_no": "A1", "is_active": "T", "expiry_local": FUTURE}]},
                              {"found": True, "member_type": "GUEST", "fields_digest": "sha256:" + "a" * 64}])
        self.assertEqual(client.scan("MEMBER", "")[0]["member_no"], "A1")
        self.assertEqual(client.member("A1", "salt")["member_type"], "GUEST")
        self.assertEqual([c[3:6] for c in self.started], [["-Operation", "type-move-scan", "-EnableProductionAdapter"],
                                                          ["-Operation", "type-move-member", "-EnableProductionAdapter"]])
        self.assertEqual(self.started[0][-2:], ["-TargetBook", "AED_TESTINGAPI"])

    def test_every_write_and_every_other_operation_is_refused_before_a_child_starts(self):
        client = self.client([])
        refused = {
            "tags_autocount_write_refused": [
                lambda: client.save({"kind": "promote"}, move_id="move-1", deadline=NOW),
                lambda: client._write(["-Operation", "x"], {}, wait_seconds=1, on_started=lambda pid, created: None),
                lambda: client.write_once(fence_id="f", claim_directory=Path("."), deadline=NOW, stdin_value={}, wait_seconds=1,
                                          on_started=lambda pid, created: None),
                lambda: client._start(["-Operation", "type-move-scan", "-EnableProductionAdapter", "-FenceId", "f"]),
                # G2 L3 (G10): the third argument is pinned too.
                lambda: client._start(["-Operation", "type-move-scan", "-FenceId"]),
                lambda: client._start(["-Operation", "type-move-member", "-EnableProductionAdapterX"]),
                lambda: client._start(["-Operation", "type-move-counts", "-EnableProductionAdapter", "-FenceId", "f"]),
            ],
            "tags_operation_not_offered": [
                # Slice D: client.counts now reads (type-move-counts, the third read); see test_counts_is_the_third_read.
                lambda: client.precheck(("x",), None), client.next_member_no, lambda: client.probe("A1"),
                lambda: client.reconcile("A1", "{}"), client.book_check, client.pos_sync_status,
                lambda: client._read("benefit-member", {}),
            ],
        }
        for code, calls in refused.items():
            for call in calls:
                with self.subTest(code=code):
                    with self.assertRaises(dl.DirectLocalError) as caught:
                        call()
                    self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.started, [])

    def test_static_no_autocount_save_operation_text_in_the_module(self):
        source = (ROOT / "directlocal" / "xb_member_tags.py").read_text(encoding="utf-8")
        for text in ("type-move-save", "benefit-save", "write-once", "SaveMember"):
            self.assertNotIn(text, source)
        # Slice D (design 2.7): exactly the three reads.
        self.assertEqual(mt.READ_OPERATIONS, ("type-move-scan", "type-move-member", "type-move-counts"))

    def test_counts_is_the_third_read(self):
        answer = {"counts": [{"member_type": "MEMBER", "is_active": "T", "members": 2}],
                  "types_exist": {"Default": True, "MEMBER": True, "GUEST": True}, "server_now_local": "2026-11-19T12:00:00", "outlets": []}
        client = self.client([answer])
        self.assertEqual(client.counts()["server_now_local"], "2026-11-19T12:00:00")
        self.assertEqual([c[3:6] for c in self.started], [["-Operation", "type-move-counts", "-EnableProductionAdapter"]])
        self.assertEqual(self.started[0][-2:], ["-TargetBook", "AED_TESTINGAPI"])
        for op in ("type-move-save", "benefit-save", "benefit-member", "type-move-precheck", "x"):
            with self.subTest(op=op):
                with self.assertRaises(dl.DirectLocalError) as caught:
                    client._start(["-Operation", op, "-EnableProductionAdapter"])
                self.assertEqual(caught.exception.code, "tags_operation_not_offered")
        self.assertEqual(len(self.started), 1)


class ScanTests(unittest.TestCase):
    def test_each_scan_type_is_read_and_keys_are_normalised(self):
        book = FakeBook()
        book.add("M1"), book.add("G1", "GUEST"), book.add("D1", "Default"), book.add("V1", "VIP")
        found = mt.scan_members(book)
        self.assertEqual([t for t, _ in book.scans], ["Default", "MEMBER", "GUEST"])
        self.assertEqual({k: [t for t, _ in v] for k, v in found.items()}, {"m1": ["MEMBER"], "g1": ["GUEST"], "d1": ["Default"]})

    def test_paging_and_the_stops(self):
        book = FakeBook()
        for i in range(1001):
            book.add(f"M{i:05d}")
        self.assertEqual(len(mt.scan_type(book, "MEMBER")), 1001)
        self.assertEqual([after for _, after in book.scans], ["", "M00499", "M00999"])

        class Repeating(FakeBook):
            def scan(self, member_type, after):
                return [{"member_no": f"R{i:04d}"} for i in range(tm.SCAN_PAGE_SIZE)]
        with self.assertRaises(dl.DirectLocalError) as caught:
            mt.scan_type(Repeating(), "MEMBER")
        self.assertEqual(caught.exception.code, "tags_scan_order_invalid")

        class Endless(FakeBook):
            def __init__(self):
                super().__init__()
                self.page = 0

            def scan(self, member_type, after):
                self.page += 1
                return [{"member_no": f"E{self.page:04d}-{i:03d}"} for i in range(tm.SCAN_PAGE_SIZE)]
        with self.assertRaises(dl.DirectLocalError) as caught:
            mt.scan_type(Endless(), "MEMBER")
        self.assertEqual(caught.exception.code, "tags_scan_too_many_pages")

    def test_singapore_today_and_the_expiry_rule(self):
        day = datetime(2026, 11, 19).date()
        # 23:59:59 and 00:00:00 Singapore, given as UTC.
        self.assertEqual(mt.sg_today(datetime(2026, 11, 19, 15, 59, 59, tzinfo=timezone.utc)), day)
        self.assertEqual(mt.sg_today(datetime(2026, 11, 18, 16, 0, 0, tzinfo=timezone.utc)), day)
        self.assertEqual(mt.sg_today(datetime(2026, 11, 18, 15, 59, 59, tzinfo=timezone.utc)), day - timedelta(days=1))
        row = lambda active="T", expiry=FUTURE: [("MEMBER", {"is_active": active, "expiry_local": expiry})]  # noqa: E731
        self.assertEqual(mt.member_verdict(row(expiry=TODAY), day), ("on", "member_active"))
        self.assertEqual(mt.member_verdict(row(expiry="2026-11-19T23:59:59.000"), day), ("on", "member_active"))
        self.assertEqual(mt.member_verdict(row(expiry=PAST), day), ("off", "member_expired"))
        for unreadable in (None, "", "2000-01-01T00:00:00", "2019-12-31T00:00:00", "19/11/2026", 20271231):
            self.assertEqual(mt.member_verdict(row(expiry=unreadable), day), ("leave", "expiry_unreadable"), unreadable)
        self.assertEqual(mt.member_verdict(row(expiry="2020-01-01T00:00:00"), day), ("off", "member_expired"))
        self.assertEqual(mt.member_verdict(row(active="F", expiry=FUTURE), day), ("off", "member_inactive"))
        self.assertEqual(mt.member_verdict(row(active="F", expiry=None), day), ("off", "member_inactive"))
        for active in (None, "", "t", "Y", 1):
            self.assertEqual(mt.member_verdict(row(active=active), day), ("leave", "member_active_unreadable"), active)
        for member_type in ("GUEST", "Default"):
            self.assertEqual(mt.member_verdict([(member_type, {"is_active": "T", "expiry_local": FUTURE})], day), ("off", "member_not_member"))
        self.assertEqual(mt.member_verdict(row() + [("GUEST", {})], day), ("leave", "member_reads_conflict"))
        self.assertIsNone(mt.member_verdict([], day))
        self.assertEqual(mt.single_read_verdict({"found": False}), ("leave", "member_not_found"))
        self.assertEqual(mt.single_read_verdict({"found": True, "member_type": "MEMBER"}), ("leave", "member_scan_missed"))
        self.assertEqual(mt.single_read_verdict({"found": True, "member_type": "VIP"}), ("off", "member_not_member"))


# --------------------------------------------------------------------------
# Shopify client (design 1.3, 1.4 answers, 1.5 tag set)
# --------------------------------------------------------------------------

class FakeTransport:
    """``responses``: ``(status, value)`` pairs, or an exception to raise."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.bodies: list[dict] = []

    def __call__(self, url, body, headers, timeout):
        self.bodies.append(json.loads(body.decode("utf-8")) if url.endswith("graphql.json") else {"token": True})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        status, value = item
        return direct.HttpResponse(status, {}, json.dumps(value).encode("utf-8"))


def session(scopes, store=STORE_GID, shop=SHOP):
    return 200, {"data": {"shop": {"id": store, "myshopifyDomain": shop},
                          "currentAppInstallation": {"accessScopes": [{"handle": s} for s in scopes]}}}


def cost(requested, available=1990.0):
    return {"cost": {"requestedQueryCost": requested, "actualQueryCost": 4,
                     "throttleStatus": {"maximumAvailable": 2000.0, "currentlyAvailable": available, "restoreRate": 100.0}}}


def node(n, tags=(), registration=True, birthday=None):
    return {"id": customer_gid(n), "tags": list(tags), "registration": {"id": f"gid://shopify/Metafield/{n}"} if registration else None,
            "birthday": birthday}


def nodes_answer(nodes, requested=None):
    value = {"data": {"nodes": list(nodes)}}
    if requested is not None:
        value["extensions"] = cost(requested)
    return 200, value


def mutation_answer(field, n, tags, errors=()):
    return 200, {"data": {field: {"node": {"id": customer_gid(n), "tags": list(tags)}, "userErrors": list(errors)}}}


THROTTLED_ANSWER = (200, {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}],
                          "extensions": cost(10, available=0.0)})
FORBIDDEN_TAGS = [["member"], ["member-mg"], ["member-legacy"], ["ac2-member"], ["ac2-backfill"], ["shopify-forms-1178308"], ["newsletter"],
                  ["prospect"], ["Member-Qualified"], ["member-qualified "], ["member-qualified,member"], [TAG, "member"],
                  # Slice D: member-bday-month is now allowed alone (its own test); its look-alikes and two-tag lists are not.
                  ["Member-Bday-Month"], ["member-bday-month "], ["member-bday-month,member"], [" member-bday-month"], ["MEMBER-BDAY-MONTH"],
                  ["member-bday-months"], ["member_bday_month"], [TAG, BDAY], [BDAY, TAG], [BDAY, BDAY], [BDAY, "member"],
                  [], TAG, BDAY, (TAG,), (BDAY,), [None], [1]]


class ShopifyClientTests(unittest.TestCase):
    def client(self, responses, *, mutations=True) -> tuple[mt.TagsShopifyClient, FakeTransport]:
        transport = FakeTransport(responses)
        client = mt.TagsShopifyClient(mutations_enabled=mutations, shop_domain=SHOP, api_version="2026-10",
                                      token_provider=direct.StaticTokenProvider("t" * 32), transport=transport, sleep=lambda s: None)
        return client, transport

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def test_the_allowlist_is_exactly_the_five_texts(self):
        self.assertEqual(mt.READ_QUERIES | mt.MUTATION_TEXTS,
                         {direct.SESSION_QUERY, mt.CUSTOMERS_QUERY, mt.CARRIERS_QUERY, mt.TAGS_ADD_MUTATION, mt.TAGS_REMOVE_MUTATION})
        on, _ = self.client([], mutations=True)
        off, _ = self.client([], mutations=False)
        for text in mt.READ_QUERIES:
            self.assertTrue(on._query_allowed(text) and off._query_allowed(text))
        for text in mt.MUTATION_TEXTS:
            self.assertTrue(on._query_allowed(text))
            self.assertFalse(off._query_allowed(text))
        for other in (sync.CUSTOMER_CREATE_MUTATION, bm.CUSTOMER_QUERY, mt.TAGS_ADD_MUTATION + " ", ""):
            self.assertFalse(on._query_allowed(other))

    def test_static_exactly_two_mutation_texts_and_no_other_write(self):
        import ast
        source = (ROOT / "directlocal" / "xb_member_tags.py").read_text(encoding="utf-8")
        texts = [n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        mutations = [t for t in texts if t.lstrip().startswith("mutation")]
        self.assertEqual(mutations, [mt.TAGS_ADD_MUTATION, mt.TAGS_REMOVE_MUTATION])
        for word in ("customerCreate", "customerUpdate", "customerDelete", "metafieldsSet", "metafieldDelete", "customerSet",
                     "tagsAdd(id: $id, tags: $tags) { node { ... on Order"):
            self.assertNotIn(word, source)
        self.assertEqual(source.count("tagsAdd("), 1)
        self.assertEqual(source.count("tagsRemove("), 1)

    def test_mutations_refused_before_http_when_off(self):
        client, transport = self.client([], mutations=False)
        for op in ("add", "remove"):
            self.assertEqual(self.code(lambda: client.set_tag(op, customer_gid(1), [TAG])), "shopify_query_not_pinned")
        self.assertEqual(transport.bodies, [])

    def test_every_forbidden_tag_and_bad_id_is_refused_before_http(self):
        client, transport = self.client([])
        for tags in FORBIDDEN_TAGS:
            for op in ("add", "remove"):
                with self.subTest(tags=tags, op=op):
                    self.assertEqual(self.code(lambda: client.set_tag(op, customer_gid(1), tags)), "tags_tag_not_allowed")
        for gid in ("gid://shopify/Order/1", "gid://shopify/Customer/0", customer_gid(1) + " ", None):
            self.assertEqual(self.code(lambda: client.set_tag("add", gid, [TAG])), "tags_customer_gid_invalid")
        self.assertEqual(self.code(lambda: client.set_tag("replace", customer_gid(1), [TAG])), "tags_operation_not_offered")
        self.assertEqual(transport.bodies, [])

    def test_scope_sets(self):
        for scopes, name in ((["write_customers"], "write_only"), (["read_customers", "write_customers"], "read_write"),
                             (["write_customers", "read_customers"], "read_write")):
            client, _ = self.client([session(scopes)])
            self.assertEqual(client.verify_session(store_gid=STORE_GID), name)
        for scopes in ([], ["read_customers"], ["write_customers", "read_orders"], ["read_customers", "write_customers", "write_orders"],
                       ["write_customers", "write_customers"], ["read_customers", "read_orders"], ["write_customers", "read_customers", "read_customers"]):
            with self.subTest(scopes=scopes):
                client, _ = self.client([session(scopes)])
                self.assertEqual(self.code(lambda: client.verify_session(store_gid=STORE_GID)), "shopify_token_scope_not_expected")
        client, _ = self.client([session(["write_customers"], store="gid://shopify/Shop/2")])
        self.assertEqual(self.code(lambda: client.verify_session(store_gid=STORE_GID)), "shopify_store_identity_mismatch")

    def test_token_response_and_cache_scope_sets(self):
        class Protector:
            def protect(self, data, entropy):
                return b"P" + data

            def unprotect(self, blob, entropy):
                return blob[1:]

        temp = Path(tempfile.mkdtemp(prefix="xb-tags-token-"))
        self.addCleanup(shutil.rmtree, temp, True)

        def provider(scope, cache=None):
            transport = FakeTransport([(200, {"access_token": "a" * 32, "expires_in": 3600, "scope": scope})])
            return mt.TagsTokenProvider(SHOP, "c" * 20, "s" * 20, transport=transport, clock=lambda: NOW, cache_protector=cache,
                                        cache_path=temp / mt.TOKEN_CACHE_FILE), transport
        for scope in ("write_customers", "read_customers,write_customers"):
            self.assertEqual(provider(scope)[0].token(), "a" * 32)
        for scope in ("read_customers", "write_customers,read_orders", "read_customers,write_customers,write_orders"):
            with self.subTest(scope=scope):
                self.assertEqual(self.code(lambda: provider(scope)[0].token()), "shopify_token_scope_not_expected")
        # The cache: a token with a pinned set is reused; one with any other set is discarded.
        first, _ = provider("write_customers", Protector())
        first.token()
        again, transport = provider("write_customers", Protector())
        again.token()
        self.assertEqual((again.cache_hits, transport.bodies), (1, []))
        cache = mt.TagsTokenCache(temp / mt.TOKEN_CACHE_FILE, Protector(), shop_domain=SHOP, client_id="c" * 20)
        cache.save("b" * 32, NOW + timedelta(hours=1), frozenset({"write_customers", "read_orders"}))
        self.assertIsNone(cache.load(NOW))
        self.assertEqual(cache.note, "token_cache_unreadable")
        self.assertFalse((temp / mt.TOKEN_CACHE_FILE).exists())

    def test_customers_by_id(self):
        client, transport = self.client([nodes_answer([node(1, [TAG, "member-mg"]), None, {}, node(4, registration=False)], requested=200)])
        found = client.customers([customer_gid(4), customer_gid(1), customer_gid(2), customer_gid(3), customer_gid(1)])
        self.assertEqual(transport.bodies[0]["variables"], {"ids": [customer_gid(1), customer_gid(2), customer_gid(3), customer_gid(4)]})
        self.assertEqual((found[customer_gid(1)].tags, found[customer_gid(1)].has_registration), ((TAG, "member-mg"), True))
        self.assertIsNone(found[customer_gid(2)])
        self.assertIsNone(found[customer_gid(3)])
        self.assertFalse(found[customer_gid(4)].has_registration)
        self.assertEqual(client.query_costs, {"XbMemberTagsCustomers": 200, "XbMemberTagsCarriers": None})
        for bad in ([node(2)], [node(1), node(2)][:1] * 2, [{"id": customer_gid(1), "tags": "x"}], [{"id": customer_gid(1), "tags": [], "registration": "x"}]):
            client, _ = self.client([nodes_answer(bad if len(bad) == 1 else bad)])
            with self.subTest(bad=bad):
                self.assertEqual(self.code(lambda: client.customers([customer_gid(1)] if len(bad) == 1 else [customer_gid(1), customer_gid(2)])),
                                 "shopify_response_shape_invalid")

    def test_customers_are_read_in_pages_of_the_nodes_page(self):
        gids = [customer_gid(n) for n in range(1, mt.NODES_PAGE + 2)]
        client, transport = self.client([nodes_answer([node(n) for n in range(1, mt.NODES_PAGE + 1)]), nodes_answer([node(mt.NODES_PAGE + 1)])])
        self.assertEqual(len(client.customers(gids)), mt.NODES_PAGE + 1)
        self.assertEqual([len(b["variables"]["ids"]) for b in transport.bodies], [mt.NODES_PAGE, 1])

    def test_carriers_search_and_cap(self):
        page = lambda ns, more: (200, {"data": {"customers": {"nodes": [{"id": customer_gid(n), "tags": [TAG]} for n in ns],  # noqa: E731
                                                              "pageInfo": {"hasNextPage": more is not None, "endCursor": more}}},
                                       "extensions": cost(102)})
        client, transport = self.client([page([1, 2], "c1"), page([3], None)])
        self.assertEqual(client.carriers(TAG, 5), ({customer_gid(1), customer_gid(2), customer_gid(3)}, True))
        self.assertEqual(transport.bodies[0]["variables"], {"first": 100, "after": None, "search": "tag:'member-qualified'"})
        self.assertEqual(transport.bodies[1]["variables"]["after"], "c1")
        self.assertEqual(client.query_costs["XbMemberTagsCarriers"], 102)
        client, _ = self.client([page([1], "c1"), page([2], "c2")])
        self.assertEqual(client.carriers(TAG, 2), ({customer_gid(1), customer_gid(2)}, False))

    def test_the_birthday_search_and_its_refusals(self):
        # Slice D design 2.5: two pinned search strings, built from the pinned tags only.
        self.assertEqual(mt.CARRIER_SEARCHES, {"member-qualified": "tag:'member-qualified'", "member-bday-month": "tag:'member-bday-month'"})
        page = (200, {"data": {"customers": {"nodes": [{"id": customer_gid(4), "tags": [BDAY]}],
                                             "pageInfo": {"hasNextPage": False, "endCursor": None}}}})
        client, transport = self.client([page])
        self.assertEqual(client.carriers(BDAY, 5), ({customer_gid(4)}, True))
        self.assertEqual(transport.bodies[0]["variables"], {"first": 100, "after": None, "search": "tag:'member-bday-month'"})
        self.assertEqual(transport.bodies[0]["query"], mt.CARRIERS_QUERY)
        client, transport = self.client([])
        for bad in ("member", "Member-Bday-Month", "member-bday-month ", "tag:'x'", "member-bday-month' OR tag:'x", None, [BDAY]):
            with self.subTest(bad=bad):
                self.assertEqual(self.code(lambda: client.carriers(bad, 5)), "tags_tag_not_allowed")
        self.assertEqual(transport.bodies, [])

    def test_the_birthday_tag_alone_is_allowed_one_at_a_time(self):
        for op, field, tags in (("add", "tagsAdd", ["x", BDAY]), ("remove", "tagsRemove", ["x"])):
            client, transport = self.client([mutation_answer(field, 1, tags)])
            self.assertEqual(client.set_tag(op, customer_gid(1), [BDAY]), ("DONE", None))
            self.assertEqual(transport.bodies[0]["variables"], {"id": customer_gid(1), "tags": [BDAY]})
        client, _ = self.client([mutation_answer("tagsAdd", 1, ["x", TAG])])
        self.assertEqual(client.set_tag("add", customer_gid(1), [BDAY]), ("UNCERTAIN", "tag_response_unproven"))  # the other tag is no proof

    def test_answer_classes(self):
        cases = [
            ("add", [mutation_answer("tagsAdd", 1, ["x", TAG])], ("DONE", None), 1),
            ("remove", [mutation_answer("tagsRemove", 1, ["x"])], ("DONE", None), 1),
            ("add", [mutation_answer("tagsAdd", 1, [TAG], errors=[{"field": ["tags"], "message": "fake"}])], ("REJECTED", "shopify_user_error"), 1),
            ("add", [mutation_answer("tagsAdd", 1, ["x"])], ("UNCERTAIN", "tag_response_unproven"), 1),
            ("remove", [mutation_answer("tagsRemove", 1, [TAG])], ("UNCERTAIN", "tag_response_unproven"), 1),
            ("add", [mutation_answer("tagsAdd", 2, [TAG])], ("UNCERTAIN", "tag_response_unproven"), 1),
            ("add", [(200, {"data": {"tagsAdd": {"node": None, "userErrors": []}}})], ("UNCERTAIN", "tag_response_unproven"), 1),
            ("add", [(200, {"data": {"tagsAdd": {"userErrors": []}}})], ("UNCERTAIN", "tag_response_unproven"), 1),
            ("add", [(200, {"data": {"tagsRemove": {"node": None, "userErrors": []}}})], ("UNCERTAIN", "tag_response_unproven"), 1),
            ("add", [(503, {})], ("UNCERTAIN", "shopify_http_server_error"), 1),
            ("add", [(500, {})], ("UNCERTAIN", "shopify_http_server_error"), 1),
            ("add", [(429, {})], ("UNCERTAIN", "shopify_http_throttled"), 1),
            ("add", [direct.ShopifyDirectError("shopify_transport_failed", retryable=True)], ("UNCERTAIN", "shopify_transport_failed"), 1),
            ("add", [TimeoutError("timed out")], None, 1),
            ("add", [(200, {"errors": [{"message": "x"}]})], ("UNCERTAIN", "shopify_graphql_error"), 1),
            ("add", [THROTTLED_ANSWER, mutation_answer("tagsAdd", 1, [TAG])], ("DONE", None), 2),
            ("add", [THROTTLED_ANSWER] * 4, ("NOT_WRITTEN", "shopify_retry_budget_exhausted"), 4),
            ("add", [THROTTLED_ANSWER, (503, {})], ("UNCERTAIN", "shopify_http_server_error"), 2),
        ]
        for op, responses, expected, requests in cases:
            with self.subTest(op=op, responses=responses):
                client, transport = self.client(list(responses))
                if expected is None:  # a raw transport exception is not a ShopifyDirectError: never swallowed
                    with self.assertRaises(TimeoutError):
                        client.set_tag(op, customer_gid(1), [TAG])
                else:
                    self.assertEqual(client.set_tag(op, customer_gid(1), [TAG]), expected)
                self.assertEqual(len(transport.bodies), requests)
                self.assertEqual(transport.bodies[0]["variables"], {"id": customer_gid(1), "tags": [TAG]})

    def test_a_token_failure_before_sending_is_not_written(self):
        class Failing:
            def token(self):
                raise direct.ShopifyDirectError("shopify_token_request_failed")

            def invalidate(self):
                return False
        transport = FakeTransport([])
        client = mt.TagsShopifyClient(mutations_enabled=True, shop_domain=SHOP, api_version="2026-10", token_provider=Failing(),
                                      transport=transport, sleep=lambda s: None)
        self.assertEqual(client.set_tag("add", customer_gid(1), [TAG]), ("NOT_WRITTEN", "shopify_token_request_failed"))
        self.assertEqual(transport.bodies, [])

    def test_reads_retry_on_a_server_error(self):
        client, transport = self.client([(503, {}), nodes_answer([node(1)])])
        self.assertEqual(set(client.customers([customer_gid(1)])), {customer_gid(1)})
        self.assertEqual(len(transport.bodies), 2)


# --------------------------------------------------------------------------
# The calculated requested cost (design 1.3, shopify.dev rate limits)
# --------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"\.\.\.\s*on\s+[A-Za-z_]+|\(([^()]*)\)|([{}])|([A-Za-z_][A-Za-z0-9_]*)(:?)")


def selection(query: str) -> list:
    """The fields of one operation as ``(name, arguments, children)``; an
    inline fragment (``... on Customer``) is transparent; an alias names its field."""

    body = query[query.index("{"):]
    assert not _TOKEN_RE.sub("", body).strip(), "query text this parser does not read"
    tokens = [m.groups() for m in _TOKEN_RE.finditer(body) if not m.group(0).startswith("...")]
    position = 1

    def fields() -> list:
        nonlocal position
        found = []
        while position < len(tokens):
            arguments, brace, name, alias = tokens[position]
            position += 1
            if brace == "}":
                return found
            if brace == "{":  # the fragment's own selection: merge it in
                found += fields()
                continue
            if alias:
                continue
            arguments = ""
            if position < len(tokens) and tokens[position][0] is not None:
                arguments = tokens[position][0]
                position += 1
            children = None
            if position < len(tokens) and tokens[position][1] == "{":
                position += 1
                children = fields()
            found.append((name, arguments, children))
        raise AssertionError("a selection was not closed")

    top = fields()
    assert position == len(tokens)
    return top


def strict_cost(fields: list, sizes: dict) -> int:
    """The member core's strict reading: a scalar 0, an object 1, every
    selected object counted once per row of the list or connection above it;
    a connection is 1 + its other selections + ``first`` rows; a list of IDs
    has one row per ID (``sizes``: argument -> rows)."""

    total = 0
    for name, arguments, children in fields:
        if children is None:
            continue
        rows = None
        for argument, size in sizes.items():
            if re.search(rf"\b{argument}: \$", arguments):
                rows = size
        inner = [child for child in children if child[0] == "nodes"]
        if rows is not None and inner:
            ((_, _, row),) = inner
            total += 1 + strict_cost([c for c in children if c[0] != "nodes"], sizes) + rows * (1 + strict_cost(row, sizes))
        elif rows is not None:
            total += rows * strict_cost(children, sizes) + rows  # each listed node is an object
        else:
            total += 1 + strict_cost(children, sizes)
    return total


class CostTests(unittest.TestCase):
    def test_the_page_sizes_and_the_strict_cost_of_both_queries_are_pinned(self):
        self.assertEqual((mt.NODES_PAGE, mt.CARRIER_PAGE), (100, 100))
        customers = strict_cost(selection(mt.CUSTOMERS_QUERY), {"ids": mt.NODES_PAGE})
        carriers = strict_cost(selection(mt.CARRIERS_QUERY), {"first": mt.CARRIER_PAGE})
        self.assertEqual((customers, carriers), (300, 102))  # slice D: + the birthday metafield (was 200)
        self.assertEqual((mt.CUSTOMERS_QUERY_COST, mt.CARRIERS_QUERY_COST), (customers, carriers))
        self.assertLessEqual(max(customers, carriers), mt.COST_CEILING)
        self.assertEqual(mt.MUTATION_COST, 10)
        # 100 IDs is also under Shopify's array input limit of 250.
        self.assertLessEqual(mt.NODES_PAGE, 250)

    def test_the_parser_reads_the_pinned_texts(self):
        self.assertEqual(selection(mt.CUSTOMERS_QUERY),
                         [("nodes", "ids: $ids", [("id", "", None), ("tags", "", None),
                                                  ("metafield", 'namespace: "membership", key: "start_date"', [("id", "", None)]),
                                                  ("metafield", 'namespace: "membership", key: "birthday_month"',
                                                   [("value", "", None), ("type", "", None)])])])
        # Slice D: nothing else in the text changed (design 2.1).
        self.assertEqual(mt.CUSTOMERS_QUERY, 'query XbMemberTagsCustomers($ids: [ID!]!) {\n'
                         '  nodes(ids: $ids) { ... on Customer { id tags\n'
                         '    registration: metafield(namespace: "membership", key: "start_date") { id }\n'
                         '    birthday: metafield(namespace: "membership", key: "birthday_month") { value type } } }\n}')
        self.assertEqual([f[0] for f in selection(mt.CARRIERS_QUERY)[0][2]], ["nodes", "pageInfo"])

    def test_whole_points(self):
        self.assertEqual([mt.whole_points(v) for v in (0, 1.2, 200, 1_000_000)], [0, 2, 200, 1_000_000])
        for bad in (None, True, "200", -1, 1_000_001, float("nan")):
            self.assertIsNone(mt.whole_points(bad))


# --------------------------------------------------------------------------
# Slice D: the birthday month field and the current month (design 2.1, 2.2)
# --------------------------------------------------------------------------

BAD_MONTH_VALUES = ("march", "MARCH", " March", "March ", "Mar", "3", "03", "", "2000-03-01", '["March"]', "Marc h", "March\n",
                    "Ｍarch", "Novembre")


class BirthdayFieldTests(unittest.TestCase):
    def test_month_names_are_a_literal_tuple_and_no_locale_call(self):
        self.assertEqual(mt.MONTH_NAMES, ("January", "February", "March", "April", "May", "June", "July", "August", "September",
                                          "October", "November", "December"))
        self.assertIs(type(mt.MONTH_NAMES), tuple)
        source = (ROOT / "directlocal" / "xb_member_tags.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^\s*(import|from)\s+(calendar|locale)\b")
        self.assertNotRegex(source, r"\b(calendar|locale)\.[A-Za-z_]")
        for text in ("month_name[", "%B", "%b", "strftime", "setlocale", "getlocale"):
            self.assertNotIn(text, source)
        self.assertEqual(mt.BDAY_TAG, "member-bday-month")

    def test_every_reading_row(self):
        self.assertEqual(mt.birthday_reading(None), ("missing", None))
        for name in mt.MONTH_NAMES:
            self.assertEqual(mt.birthday_reading(month(name)), ("month", name))
        for bad in BAD_MONTH_VALUES:
            with self.subTest(value=bad):
                self.assertEqual(mt.birthday_reading(month(bad)), ("unreadable", None))
        for kind in ("list.single_line_text_field", "multi_line_text_field", "date", "number_integer", "Single_Line_Text_Field", ""):
            with self.subTest(kind=kind):
                self.assertEqual(mt.birthday_reading(month("March", kind)), ("unreadable", None))
        self.assertEqual(mt.birthday_reading(month('["March"]', "list.single_line_text_field")), ("unreadable", None))

    def test_a_wrong_shape_is_a_read_failure(self):
        for bad in ("March", 3, [], {}, {"value": "March"}, {"type": "single_line_text_field"}, {"value": 3, "type": "single_line_text_field"},
                    {"value": "March", "type": None}, {"value": None, "type": "single_line_text_field"}):
            with self.subTest(bad=bad):
                with self.assertRaises(direct.ShopifyDirectError) as caught:
                    mt.birthday_reading(bad)
                self.assertEqual(caught.exception.code, "shopify_response_shape_invalid")

    def test_the_by_id_read_carries_the_reading_and_never_renders_it(self):
        transport = FakeTransport([nodes_answer([node(1, birthday=month("March")), node(2), node(3, birthday=month("march")),
                                                 node(4, birthday=month("March", "list.single_line_text_field"))])])
        client = mt.TagsShopifyClient(mutations_enabled=False, shop_domain=SHOP, api_version="2026-10",
                                      token_provider=direct.StaticTokenProvider("t" * 32), transport=transport, sleep=lambda s: None)
        found = client.customers([customer_gid(n) for n in (1, 2, 3, 4)])
        self.assertEqual([(found[customer_gid(n)].bday_state, found[customer_gid(n)].bday_month) for n in (1, 2, 3, 4)],
                         [("month", "March"), ("missing", None), ("unreadable", None), ("unreadable", None)])
        self.assertEqual(repr(found[customer_gid(1)]), "CustomerState()")
        self.assertNotIn("March", repr(found))
        transport = FakeTransport([nodes_answer([node(1, birthday="March")])])
        client = mt.TagsShopifyClient(mutations_enabled=False, shop_domain=SHOP, api_version="2026-10",
                                      token_provider=direct.StaticTokenProvider("t" * 32), transport=transport, sleep=lambda s: None)
        with self.assertRaises(direct.ShopifyDirectError) as caught:
            client.customers([customer_gid(1)])
        self.assertEqual(caught.exception.code, "shopify_response_shape_invalid")

    def test_the_singapore_month_at_midnight_and_year_end(self):
        at = lambda *a: mt.month_name(mt.sg_today(datetime(*a, tzinfo=timezone.utc)))  # noqa: E731
        self.assertEqual(at(2026, 11, 30, 15, 59, 59), "November")  # 23:59:59 SGT 30 Nov
        self.assertEqual(at(2026, 11, 30, 16, 0, 0), "December")    # 00:00:00 SGT 1 Dec
        self.assertEqual(at(2026, 12, 31, 15, 59, 59), "December")  # 23:59:59 SGT 31 Dec
        self.assertEqual(at(2026, 12, 31, 16, 0, 0), "January")     # 00:00:00 SGT 1 Jan
        self.assertEqual(at(2026, 11, 30, 23, 0, 0), "December")    # UTC still says November
        with self.assertRaises(dl.DirectLocalError):
            mt.sg_today(datetime(2026, 11, 30, 16, 0, 0))  # a naive clock refuses


# --------------------------------------------------------------------------
# Engine (design 1.4 to 1.7, 1.10)
# --------------------------------------------------------------------------

class EngineBase(Base):
    def setUp(self):
        super().setUp()
        self.shopify = FakeShopify()
        self.book = FakeBook()
        self.book.clock = lambda: self.now
        self.ledger = None
        self.sync_links: list = []
        self.make_sync()
        self.make_core()

    def engine(self, **overrides) -> mt.TagsEngine:
        config = self.cfg(**overrides)
        if self.ledger is None:
            self.ledger = mt.TagsLedger(self.root, clock=lambda: self.now)
            self.addCleanup(self.ledger.close)
            self.ledger.init_meta(config)
        return mt.TagsEngine(config, self.ledger, shopify=self.shopify, ac2=self.book)

    def run_tool(self, apply: bool = True, **overrides) -> dict:
        return self.engine(**overrides).run(apply=apply)

    def member(self, n: int, *, member_type="MEMBER", active="T", expiry=FUTURE, tags=(), registration=True, link="sync",
               in_book=True, birthday=None) -> str:
        """Customer n linked to member sg(n) (by the sync, or by a member core claim)."""
        member_no = sg(n)
        if in_book:
            self.book.add(member_no, member_type, active, expiry)
        if link == "sync":
            self.make_sync([(n, member_no)])
        elif link == "claim":
            self.make_core([(n, member_no)])
        self.shopify.add(n, tags, registration, birthday)
        self.private |= {member_no, customer_gid(n)}
        return member_no

    def rows(self, sql="SELECT * FROM tag_writes ORDER BY rowid") -> list:
        conn = sqlite3.connect((self.root / mt.LEDGER_FILE).resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def counts_of(self, table: str) -> int:
        if not (self.root / mt.LEDGER_FILE).exists():
            return 0
        return self.rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]

    def assert_refused(self, call, code: str, *, http_calls: int = 0) -> None:
        self.assertEqual(self.code(call), code)
        self.assertEqual(self.counts_of("runs"), 0, "no runs row")
        self.assertEqual(self.counts_of("tag_writes"), 0, "no tag_writes row")
        self.assertEqual(len(self.shopify.calls), http_calls, self.shopify.calls)
        self.assertEqual(self.shopify.writes, [])


class TailInAReference:
    """#268 row 149: the privacy check after every test failed by chance, when a random reference held seven digits of a member number.
    ``run_with_a_ref``: a real run of the tool that names customer 1 by its reference."""

    KEY = hashlib.sha256(b"made-up key 18378742").hexdigest()  # with this key the reference of customer 1 holds the tail of member 1
    TAIL = sg(1)[-7:]

    def setUp(self):
        super().setUp()
        with mock.patch.object(self.TOOL.secrets, "token_hex", return_value=self.KEY):
            self.engine()
        self.output = self.run_with_a_ref()
        self.assertIn(self.TAIL, self.ledger.ref("c", customer_gid(1)))
        self.assertIn(self.ledger.ref("c", customer_gid(1)), [entry["ref"] for entry in self.output["refs"]])
        self.assertIn(sg(1), self.private)

    def test_a_reference_that_holds_a_tail_by_chance_is_no_leak(self):
        self.printed().append(self.output)
        self.assert_outputs_private()

    def test_a_real_tail_outside_a_reference_is_still_refused(self):
        tail, ref = self.TAIL, self.ledger.ref("c", customer_gid(1))
        for label, leak in (("alone", {"note": tail}), ("a whole number", {"note": int(sg(1))}), ("a key", {tail: 1}), ("beside a reference", {"note": f"{ref} {tail}"}),
                            ("on a reference", {"note": ref + tail}), ("a reference that is too short", {"note": "c-" + tail}),
                            ("in capitals", {"note": "C-" + tail.rjust(20, "0")}), ("on a run id", {"note": "run-" + "0" * 32 + tail})):
            with self.subTest(label):
                self.printed().append({**self.output, **leak})
                with self.assertRaises(AssertionError) as caught:
                    self.assert_outputs_private()
                self.assertIn(tail, str(caught.exception).split(" unexpectedly found in ")[0])
                self.printed().pop()


class TailInATagsReferenceTests(TailInAReference, EngineBase):
    TOOL = mt

    def printed(self) -> list:
        return self.emitted

    def run_with_a_ref(self) -> dict:
        self.member(1)
        return self.run_tool()


class NF2OddMemberNoTests(EngineBase):
    """Slice NF2 (#268, G0 member-number clean-up 5.3): a linked member whose
    MemberNo is outside dl.MEMBER_NO_RE (a "+", a space, a tab) is tagged by
    its type like any other. No per-member pattern check exists here; this
    pins today's behaviour. Fake numbers, built in code."""

    def odd_member(self, n: int, member_no: str, *, member_type: str, tags=(), link="sync") -> None:
        self.book.add(member_no, member_type)
        if link == "sync":
            self.make_sync([(n, member_no)])
        else:
            self.make_core([(n, member_no)])
        self.shopify.add(n, list(tags), True, None)
        self.private |= {member_no, customer_gid(n)}

    def test_odd_member_numbers_are_tagged_and_untagged_by_type(self):
        digits = sg(1)[2:]
        shapes = {1: "+" + sg(1), 2: " " + sg(2), 3: sg(3)[:4] + "\t" + sg(3)[4:], 4: "+65 " + digits[:4] + " " + digits[4:]}
        self.odd_member(1, shapes[1], member_type="MEMBER")
        self.odd_member(2, shapes[2], member_type="MEMBER", link="claim")
        self.odd_member(3, shapes[3], member_type="MEMBER")
        self.odd_member(4, shapes[4], member_type="GUEST", tags=[TAG])
        result = self.run_tool()
        self.assertEqual(result["stopped"], None)
        self.assertEqual(sorted(self.shopify.writes),
                         sorted([("add", customer_gid(1), [TAG]), ("add", customer_gid(2), [TAG]), ("add", customer_gid(3), [TAG]),
                                 ("remove", customer_gid(4), [TAG])]))
        self.assertEqual((result["counts"]["tagged"], result["counts"]["untag_reason:member_not_member"]), (3, 1))
        stored = {row["customer_gid"]: (row["op"], row["state"], row["member_no"]) for row in self.rows()}
        self.assertEqual(stored, {customer_gid(1): ("add", "DONE", shapes[1]), customer_gid(2): ("add", "DONE", shapes[2]),
                                  customer_gid(3): ("add", "DONE", shapes[3]), customer_gid(4): ("remove", "DONE", shapes[4])})
        for entry in result["refs"]:
            if "member_no_masked" in entry:
                self.assertIn(entry["member_no_masked"], {mt.mask(m) for m in shapes.values()})


class DecisionTableTests(EngineBase):
    """Design 1.6: one test per row 1 to 16."""

    def test_row01_conflict_left_alone_alert_once(self):
        self.member(1, tags=[TAG])
        self.make_core([(1, sg(9))])  # the same customer, another member
        self.book.add(sg(9), "GUEST")
        first = self.run_tool()
        self.assertEqual((self.shopify.writes, first["alerts"]), ([], ["link_conflict_customer"]))
        self.assertEqual(first["refs"], [{"ref": self.ledger.ref("c", customer_gid(1)), "code": "link_conflict_customer"}])
        second = self.run_tool()
        self.assertEqual((second["alerts"], second["counts"]["link_conflict_customer"]), ([], 1))

    def test_row01_every_customer_of_a_conflicted_member_is_left_alone(self):
        self.member(1, member_type="GUEST", tags=[TAG])
        self.make_core([(2, sg(1))])
        self.shopify.add(2, [TAG])
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual(result["counts"]["link_conflict_member"], 2)

    def test_row13_a_pair_staff_unlinked_goes_off_also_while_the_sync_still_links_it(self):
        self.make_core([(1, sg(1))], unlinks=[1])
        self.member(1, tags=[TAG])
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["alerts"]), ([("remove", customer_gid(1), [TAG])], []))
        self.assertEqual(result["counts"]["untag_reason:link_voided"], 1)

    def test_row02_customer_not_found(self):
        self.member(1)
        del self.shopify.customers_by_gid[customer_gid(1)]
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["alerts"]), ([], ["customer_not_found"]))

    def test_row03_tag_case_variant(self):
        for n, variant in ((1, "Member-Qualified"), (2, " member-qualified"), (3, "MEMBER-QUALIFIED")):
            self.member(n, tags=[variant])
        self.member(4, member_type="GUEST", tags=[TAG, "Member-Qualified"])
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["counts"]["tag_case_variant"]), ([], 4))

    def test_row04_on_add_then_kept(self):
        self.member(1)
        self.member(2, tags=[TAG, "newsletter"])
        observed = self.run_tool(apply=False)
        self.assertEqual((self.shopify.writes, observed["counts"]["would_tag"], observed["counts"]["kept_tagged"]), ([], 1, 1))
        self.assertEqual([r["code"] for r in observed["refs"]], ["would_tag"])
        self.assertEqual(observed["refs"][0]["member_no_masked"], mt.mask(sg(1)))
        applied = self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(1), [TAG])])
        self.assertEqual((applied["counts"]["tagged"], applied["tagged_now"], applied["stopped"]), (1, 2, None))
        row = self.rows()[0]
        self.assertEqual((row["op"], row["state"], row["reason"], row["basis"], row["member_no"]), ("add", "DONE", "member_active", "sync155", sg(1)))
        again = self.run_tool()
        self.assertEqual((len(self.shopify.writes), again["counts"]["kept_tagged"]), (1, 2))

    def test_row04_a_claim_link_is_a_basis(self):
        self.member(1, link="claim")
        self.run_tool()
        self.assertEqual(self.rows()[0]["basis"], "claim")

    def test_row05_flow_dates_guard(self):
        self.member(1, tags=["member-mg"], registration=False)
        self.member(2, tags=["member-mg"], registration=True)
        self.member(3, tags=["Member-MG "], registration=False)
        self.member(4, tags=["newsletter"], registration=False)  # G2 F3: no member-mg, no start date: the Flow never acts
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(2), [TAG]), ("add", customer_gid(4), [TAG])])
        self.assertEqual(result["counts"]["flow_dates_guard"], 2)
        self.assertIn("flow_dates_guard", result["alerts"])

    def test_row06_inactive_off(self):
        self.member(1, active="F", tags=[TAG])
        self.member(2, active="F", expiry=None, tags=[TAG])
        self.member(3, active="F")
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG]), ("remove", customer_gid(2), [TAG])])
        self.assertEqual((result["counts"]["untag_reason:member_inactive"], result["counts"]["no_change_untagged"]), (2, 1))
        self.assertEqual([r["reason"] for r in self.rows()], ["member_inactive", "member_inactive"])

    def test_row07_expired_off_today_keeps(self):
        self.member(1, expiry=PAST, tags=[TAG])
        self.member(2, expiry=TODAY, tags=[TAG])
        self.member(3, expiry="2020-01-01T00:00:00", tags=[TAG])
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG]), ("remove", customer_gid(3), [TAG])])
        self.assertEqual(result["counts"]["untag_reason:member_expired"], 2)

    def test_row07_singapore_midnight_given_as_utc(self):
        self.member(1, expiry="2026-11-19T00:00:00", tags=[TAG])
        self.now = datetime(2026, 11, 19, 15, 59, 59, tzinfo=timezone.utc)  # 23:59:59 Singapore, 19 Nov
        self.run_tool()
        self.assertEqual(self.shopify.writes, [])
        self.now = datetime(2026, 11, 19, 16, 0, 0, tzinfo=timezone.utc)  # 00:00:00 Singapore, 20 Nov
        self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG])])

    def test_row08_guest_or_default_off(self):
        self.member(1, member_type="GUEST", tags=[TAG])
        self.member(2, member_type="Default", tags=[TAG])
        result = self.run_tool()
        self.assertEqual([w[0] for w in self.shopify.writes], ["remove", "remove"])
        self.assertEqual(result["counts"]["untag_reason:member_not_member"], 2)

    def test_row09_active_flag_unreadable_left_alone(self):
        self.member(1, active=None, tags=[TAG])
        self.member(2, active="X")
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["counts"]["member_active_unreadable"]), ([], 2))

    def test_row10_expiry_unreadable_left_alone_both_ways(self):
        self.member(1, expiry=None, tags=[TAG])
        self.member(2, expiry="2000-01-01T00:00:00")
        self.member(3, expiry="not a date", tags=[TAG])
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["counts"]["expiry_unreadable"]), ([], 3))
        self.assertEqual(self.shopify.tags(1), [TAG])

    def test_row11_in_no_scan_single_read_not_member_off(self):
        self.member(1, member_type="VIP", tags=[TAG])
        result = self.run_tool()
        self.assertEqual(self.book.single_reads, [sg(1)])
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG])])
        self.assertEqual(result["counts"]["untag_reason:member_not_member"], 1)

    def test_row11a_scan_missed_left_alone(self):
        self.member(1, tags=[TAG])
        self.member(2)
        self.book.hidden |= {sg(1), sg(2)}
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["counts"]["member_scan_missed"]), ([], 2))

    def test_row11b_member_not_found_left_alone(self):
        self.member(1, tags=[TAG], in_book=False)
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["alerts"]), ([], ["member_not_found"]))

    def test_row11c_single_reads_capped(self):
        self.member(1, member_type="VIP", tags=[TAG])
        self.member(2, member_type="VIP", tags=[TAG])
        result = self.run_tool(max_member_reads_per_run=1)
        self.assertEqual(self.book.single_reads, [sg(1)])
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG])])
        self.assertIn("member_reads_capped", result["alerts"])

    def test_row12_member_in_two_scans_left_alone(self):
        member_no = self.member(1, tags=[TAG])
        self.book.add(member_no.lower() + " ", "GUEST")
        self.book.members[member_no.lower() + " "]["type"] = "GUEST"
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["alerts"]), ([], ["member_reads_conflict"]))

    def test_row13_voided_link_carrier_off_m2_p1(self):
        self.make_core([(1, sg(1)), (2, sg(2))], unlinks=[1, 2])
        self.shopify.add(1, [TAG])
        self.shopify.add(2, [])  # not tagged: never tagged
        self.book.add(sg(1)), self.book.add(sg(2))
        self.shopify.search_lag.add(customer_gid(1))  # the decision rests on the by-ID read, not the search
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG])])
        row = self.rows()[0]
        self.assertEqual((row["reason"], row["basis"], row["member_no"]), ("link_voided", "voided", None))
        self.assertEqual(result["counts"]["no_change_untagged"], 1)

    def test_row14_tag_without_basis_left_alone(self):
        self.shopify.add(1, [TAG])
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["alerts"], result["carriers_total"]), ([], ["tag_without_basis"], 1))
        self.assertEqual(result["tagged_now"], 0)

    def test_row15_no_change(self):
        self.member(1, tags=[TAG])
        self.member(2, member_type="GUEST")
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual((result["counts"]["kept_tagged"], result["counts"]["no_change_untagged"], result["alerts"]), (1, 1, []))

    def test_row16_open_write_that_cannot_be_settled(self):
        self.member(1, member_type="GUEST", tags=[TAG])
        self.engine()
        self.ledger.add_intent(run_id="run-old", customer_gid=customer_gid(1), tag=TAG, op="add", reason="member_active",
                               member_no=sg(1), basis="sync155")
        self.shopify.fail_customers = ["shopify_http_server_error"]
        observed = self.run_tool(apply=False)
        self.assertEqual(observed["alerts"], ["write_unresolved"])
        self.assertEqual(self.rows()[0]["state"], "INTENT")
        runs = self.counts_of("runs")
        self.shopify.fail_customers = ["shopify_http_server_error"]
        self.shopify.calls.clear()
        self.assertEqual(self.code(lambda: self.run_tool()), "tags_uncertain_unresolved")
        self.assertEqual((self.counts_of("runs"), self.shopify.writes, self.rows()[0]["state"]), (runs, [], "INTENT"))


class GuardTests(EngineBase):
    def test_m2_p2_a_freed_member_tags_its_sync_customer(self):
        self.make_core([(1, sg(5))], unlinks=[1])
        self.book.add(sg(5))
        self.make_sync([(2, sg(5))])
        self.shopify.add(1, [])
        self.shopify.add(2, [])
        self.private |= {sg(5)}
        self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(2), [TAG])])

    def test_m2_p4_voided_then_newer_active_claim_is_the_basis(self):
        self.make_core([(1, sg(1))], unlinks=[1])
        self.make_core([(1, sg(2))])
        self.book.add(sg(1), "GUEST")
        self.book.add(sg(2))
        self.shopify.add(1, [])
        self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(1), [TAG])])
        self.assertEqual(self.rows()[0]["member_no"], sg(2))

    def test_m2_p4_voided_then_newer_active_claim_already_tagged_is_kept(self):
        # G2 F1: the old voided pair is history; the new clean claim keeps the tag (no removal).
        self.make_core([(1, sg(1))], unlinks=[1])
        self.make_core([(1, sg(2))])
        self.book.add(sg(1), "GUEST")
        self.book.add(sg(2))
        self.shopify.add(1, [TAG])
        for apply in (False, True):
            with self.subTest(apply=apply):
                result = self.run_tool(apply=apply)
                self.assertEqual(self.shopify.writes, [])
                self.assertEqual(result["counts"]["kept_tagged"], 1)
                self.assertNotIn("would_untag", result["counts"])

    def test_volume_guard_at_exactly_five_sends_all(self):
        # G2 L3 (G32): exactly at the limit is not over it.
        for n in range(1, 6):
            self.member(n, member_type="GUEST", tags=[TAG])
        result = self.run_tool(max_tag_removes_per_run=50)
        self.assertEqual([w[0] for w in self.shopify.writes], ["remove"] * 5)
        self.assertNotIn("untag_volume_unexpected", result["alerts"])

    def test_volume_guard_at_exactly_ten_percent_sends_all(self):
        for n in range(1, 7):
            self.member(n, member_type="GUEST", tags=[TAG])
        for n in range(10, 64):
            self.member(n, tags=[TAG])  # 60 tagged: the limit is 6
        result = self.run_tool(max_tag_removes_per_run=50)
        self.assertEqual([w[0] for w in self.shopify.writes], ["remove"] * 6)
        self.assertNotIn("untag_volume_unexpected", result["alerts"])

    def test_observe_never_sends_even_with_the_switch_on(self):
        self.member(1)
        self.member(2, member_type="GUEST", tags=[TAG])
        result = self.run_tool(apply=False, tags_write_enabled=True)
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual((result["counts"]["would_tag"], result["counts"]["would_untag"]), (1, 1))
        self.assertEqual(self.counts_of("tag_writes"), 0)

    def test_apply_with_the_switch_off_is_refused_before_anything(self):
        self.member(1)
        self.engine()
        self.assert_refused(lambda: self.run_tool(tags_write_enabled=False), "tags_write_disabled")

    def test_adds_cap_pilot_of_ten_in_customer_order(self):
        for n in range(12, 0, -1):
            self.member(n)
        result = self.run_tool()
        self.assertEqual([w[1] for w in self.shopify.writes], [customer_gid(n) for n in range(1, 11)])
        self.assertEqual((result["counts"]["tagged"], result["counts"]["tag_adds_capped"]), (10, 2))
        self.run_tool()
        self.assertEqual(len(self.shopify.writes), 12)

    def test_removes_cap(self):
        for n in range(1, 8):
            self.member(n, member_type="GUEST", tags=[TAG])
        for n in range(20, 100):
            self.member(n, tags=[TAG])  # 87 tagged: the volume guard allows 8
        result = self.run_tool()
        self.assertEqual([w[0] for w in self.shopify.writes], ["remove"] * 5)
        self.assertEqual(result["counts"]["tag_removes_capped"], 2)
        self.assertIn("tag_removes_capped", result["alerts"])

    def test_volume_guard_withholds_removals_adds_go_on(self):
        for n in range(1, 7):
            self.member(n, member_type="GUEST", tags=[TAG])
        for n in range(10, 20):
            self.member(n, tags=[TAG])
        self.member(30)
        result = self.run_tool(max_tag_removes_per_run=50)
        self.assertEqual(self.shopify.writes, [("add", customer_gid(30), [TAG])])
        self.assertEqual((result["counts"]["untag_withheld"], result["alerts"]), (6, ["untag_volume_unexpected"]))
        observed = self.run_tool(apply=False)
        self.assertIn("untag_volume_unexpected", observed["alerts"])
        # Five or fewer removals are never withheld.
        for n in range(2, 7):
            self.book.members[sg(n)]["type"] = "MEMBER"
        self.run_tool()
        self.assertEqual(self.shopify.writes[-1], ("remove", customer_gid(1), [TAG]))

    def test_stop_file_before_the_next_mutation(self):
        self.member(1)
        self.member(2)
        (self.root / mt.STOP_FILE).write_text("stop", encoding="ascii")
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["stopped"], self.counts_of("runs")), ([], "stop_file_present", 1))
        self.assertEqual(result["counts"]["would_tag"], 2)  # reads and the record still ran
        (self.root / mt.STOP_FILE).unlink()
        self.shopify.after_write = lambda: (self.root / mt.STOP_FILE).write_text("stop", encoding="ascii")
        result = self.run_tool()
        self.assertEqual((len(self.shopify.writes), result["stopped"]), (1, "stop_file_present"))

    def test_flapping_guard(self):
        self.member(1)
        self.run_tool()
        self.shopify.tags(1).remove(TAG)  # another writer removes it
        self.now += timedelta(hours=1)
        self.run_tool()
        self.shopify.tags(1).remove(TAG)
        self.now += timedelta(hours=1)
        result = self.run_tool()
        self.assertEqual(len(self.shopify.writes), 2)
        self.assertIn("tag_keeps_disappearing", result["alerts"])
        self.now += timedelta(hours=25)
        self.run_tool()
        self.assertEqual(len(self.shopify.writes), 3)

    def test_a_bridge_failure_stops_before_any_shopify_write(self):
        self.member(1)
        self.book.fail_scan = "bridge_read_failed:json:x0a0b0c0d:l1"
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["stopped"]), ([], "bridge_read_failed:json:x0a0b0c0d:l1"))
        self.book.fail_scan = None
        self.member(2, member_type="VIP", tags=[TAG])
        self.book.fail_member = "bridge_read_timeout"
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["stopped"]), ([], "bridge_read_timeout"))

    def test_a_count_mismatch_withholds_removals_adds_go_on(self):
        # Slice D design 2.7: a member saved during the scans (or a paging fault).
        self.member(1, member_type="GUEST", tags=[TAG])
        self.member(2)
        for member_type in ("MEMBER", "GUEST", "Default"):
            with self.subTest(member_type=member_type):
                self.book.count_extra = {member_type: 1}
                self.shopify.writes.clear()
                result = self.run_tool()
                self.assertEqual(self.shopify.writes, [("add", customer_gid(2), [TAG])] if member_type == "MEMBER" else [])
                self.assertIn("scan_count_mismatch", result["alerts"])
                self.assertEqual(result["counts"]["untag_withheld_scan_count"], 1)
                self.assertEqual(result["counts"]["would_untag"], 1)
        self.book.count_extra = {"VIP": 3}  # a type the tool never scans does not count
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG])])
        self.assertNotIn("scan_count_mismatch", result["alerts"])

    def test_a_counts_read_failure_stops_before_any_write(self):
        self.member(1)
        self.member(2, member_type="GUEST", tags=[TAG])
        self.book.fail_counts = "bridge_read_timeout"
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["stopped"], self.counts_of("runs")), ([], "bridge_read_timeout", 1))
        self.assertEqual(self.book.counts_calls, 1)
        self.book.fail_counts = None
        bad_rows = ([{"member_type": "MEMBER", "is_active": "T", "members": "2"}], [{"member_type": "MEMBER", "members": True}],
                    [{"member_type": 3, "members": 1}], [{"member_type": "MEMBER", "members": -1}], ["x"])
        real_counts = self.book.counts
        for rows in bad_rows:
            with self.subTest(rows=rows):
                self.book.counts = lambda rows=rows: {**real_counts(), "counts": rows}
                result = self.run_tool()
                self.assertEqual((self.shopify.writes, result["stopped"]), ([], "bridge_output_invalid"))

    def test_the_clock_guard(self):
        # Slice D design 2.2 (C1 G2 L7): the VM clock against the AutoCount server's local time.
        self.member(1)
        for minutes, sends in ((9, True), (-9, True), (10, True), (-10, True), (11, False), (-11, False), (24 * 60, False)):
            with self.subTest(minutes=minutes):
                self.shopify.writes.clear()
                self.shopify.tags(1).clear()
                self.now += timedelta(hours=25)  # past the flapping guard's window
                self.book.skew = timedelta(minutes=minutes)
                result = self.run_tool()
                self.assertEqual(bool(self.shopify.writes), sends)
                self.assertEqual(result["stopped"], None if sends else "clock_mismatch")
                self.assertEqual("clock_mismatch" in result["alerts"], not sends)
                self.assertEqual(result["counts"]["would_tag"], 1)  # reads and the record still ran
        self.book.skew = timedelta(minutes=11)
        self.shopify.tags(1).clear()
        self.assertEqual(self.run_tool(apply=False)["stopped"], "clock_mismatch")  # observe shows it too

    def test_the_clock_guard_across_a_date_change(self):
        self.member(1)
        self.now = datetime(2026, 11, 30, 16, 4, 0, tzinfo=timezone.utc)  # 00:04 SGT 1 Dec
        self.book.skew = timedelta(minutes=-7)                              # server 23:57 30 Nov
        self.assertIsNone(self.run_tool()["stopped"])
        self.assertEqual(len(self.shopify.writes), 1)
        self.shopify.tags(1).clear()
        self.book.skew = timedelta(minutes=-11)                             # server 23:53 30 Nov
        self.assertEqual(self.run_tool()["stopped"], "clock_mismatch")
        self.assertEqual(len(self.shopify.writes), 1)

    def test_a_shopify_read_failure_stops_before_any_write(self):
        self.member(1)
        self.shopify.fail_customers = ["shopify_http_server_error"]
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["stopped"], self.counts_of("runs")), ([], "shopify_http_server_error", 1))

    def test_a_capped_search_decides_nothing(self):
        self.shopify.add(1, [TAG])
        self.shopify.carrier_cap = True
        result = self.run_tool()
        self.assertEqual((result["carriers_total"], result["alerts"]), (None, ["tag_search_incomplete", "tag_without_basis"]))
        self.assertEqual(self.shopify.writes, [])


class WriteStateTests(EngineBase):
    def test_rejected_goes_on_uncertain_stops(self):
        for n in (1, 2, 3):
            self.member(n)
        self.shopify.answers = {customer_gid(1): ["rejected"], customer_gid(2): ["uncertain_unapplied"]}
        result = self.run_tool()
        self.assertEqual([w[1] for w in self.shopify.writes], [customer_gid(1), customer_gid(2)])
        self.assertEqual([(r["state"], r["code"]) for r in self.rows()],
                         [("REJECTED", "shopify_user_error"), ("UNCERTAIN", "shopify_http_server_error")])
        self.assertEqual(result["stopped"], "write_uncertain")
        self.assertEqual(set(result["alerts"]), {"shopify_user_error", "write_uncertain"})

    def test_throttled_budget_is_not_written_and_stops(self):
        self.member(1)
        self.member(2)
        self.shopify.answers = {customer_gid(1): ["budget"]}
        result = self.run_tool()
        self.assertEqual(len(self.shopify.writes), 1)
        self.assertEqual((self.rows()[0]["state"], result["stopped"]), ("NOT_WRITTEN", "shopify_retry_budget_exhausted"))

    def test_next_run_settles_uncertain_by_read_both_ways(self):
        self.member(1)
        self.member(2)
        self.shopify.answers = {customer_gid(1): ["uncertain_applied"]}
        self.run_tool()
        result = self.run_tool()
        self.assertEqual(self.rows()[0]["state"], "DONE")
        self.assertEqual(self.rows()[0]["code"], "resolved_by_read")
        self.assertEqual(result["counts"]["write_settled_done"], 1)
        self.assertEqual([w[1] for w in self.shopify.writes], [customer_gid(1), customer_gid(2)])  # never sent twice
        self.shopify.answers = {customer_gid(3): ["uncertain_unapplied"]}
        self.member(3)
        self.run_tool()
        result = self.run_tool()
        third = [r for r in self.rows() if r["customer_gid"] == customer_gid(3)]
        self.assertEqual([(r["state"], r["code"]) for r in third], [("NOT_WRITTEN", "resolved_by_read"), ("DONE", None)])
        self.assertEqual(result["counts"]["write_settled_not_written"], 1)

    def test_a_customer_gone_settles_not_written(self):
        self.member(1)
        self.shopify.answers = {customer_gid(1): ["uncertain_unapplied"]}
        self.run_tool()
        del self.shopify.customers_by_gid[customer_gid(1)]
        self.run_tool()
        self.assertEqual((self.rows()[0]["state"], self.rows()[0]["code"]), ("NOT_WRITTEN", "customer_not_found"))

    def test_a_crash_after_intent_does_not_double_send(self):
        self.member(1)
        self.shopify.answers = {customer_gid(1): ["crash_applied"]}
        with self.assertRaises(KeyboardInterrupt):
            self.run_tool()
        self.assertEqual(self.rows()[0]["state"], "INTENT")
        self.run_tool()
        self.assertEqual(len(self.shopify.writes), 1)
        self.assertEqual((self.rows()[0]["state"], self.rows()[0]["code"]), ("DONE", "resolved_by_read"))

    def test_a_remove_settles_by_read_too(self):
        self.member(1, member_type="GUEST", tags=[TAG])
        self.shopify.answers = {customer_gid(1): ["uncertain_applied"]}
        self.run_tool()
        self.run_tool()
        self.assertEqual((self.rows()[0]["state"], len(self.shopify.writes)), ("DONE", 1))

    def test_no_mutation_when_the_state_already_matches(self):
        self.member(1, tags=[TAG])
        self.member(2, member_type="GUEST")
        self.run_tool()
        self.assertEqual(self.shopify.writes, [])


class RefusalTests(EngineBase):
    """Every refusal records nothing (no runs row, no tag_writes row) and
    makes no HTTP call where it comes before one."""

    def test_input_ledger_refusals(self):
        self.member(1)
        self.engine()
        for path, prefix in ((self.sync_root / sync.LEDGER_FILE, "sync_ledger"), (self.core_root / bm.LEDGER_FILE, "member_core_ledger")):
            with self.subTest(prefix=prefix):
                saved = path.read_bytes()
                set_user_version(path, 9)
                self.assert_refused(lambda: self.run_tool(), f"{prefix}_version_unknown")
                path.write_bytes(b"not sqlite" * 50)
                self.assert_refused(lambda: self.run_tool(), f"{prefix}_unreadable")
                path.unlink()
                self.assert_refused(lambda: self.run_tool(), f"{prefix}_missing")
                path.write_bytes(saved)
        for name in os.listdir(self.core_root):
            os.remove(self.core_root / name)
        self.make_core(store="gid://shopify/Shop/2")
        self.assert_refused(lambda: self.run_tool(), "member_core_ledger_binding_mismatch")
        for name in os.listdir(self.core_root):
            os.remove(self.core_root / name)
        self.make_core()
        for name in os.listdir(self.sync_root):
            os.remove(self.sync_root / name)
        self.make_sync(store="gid://shopify/Shop/2")
        self.assert_refused(lambda: self.run_tool(), "sync_ledger_binding_mismatch")

    def test_scope_and_store_refusals_after_the_session_call_only(self):
        self.member(1)
        self.engine()
        for scopes in (["read_customers"], ["write_customers", "read_orders"]):
            self.shopify.scopes = scopes
            self.shopify.calls.clear()
            self.assert_refused(lambda: self.run_tool(), "shopify_token_scope_not_expected", http_calls=1)

    def test_ledger_binding_refusal(self):
        self.member(1)
        self.engine()
        other = raw_config(self.root, self.sync_root, self.core_root)
        other["shopify"] = {**other["shopify"], "store_gid": "gid://shopify/Shop/2"}
        engine = mt.TagsEngine(mt.parse_config(other), self.ledger, shopify=self.shopify, ac2=self.book)
        self.assert_refused(lambda: engine.run(apply=True), "tags_ledger_binding_mismatch")


# --------------------------------------------------------------------------
# Slice D: the birthday tag member-bday-month (design 2.3 to 2.5)
# --------------------------------------------------------------------------

NOV, MAR = month("November"), month("March")  # NOW is 19 Nov 2026 (Singapore): November is this month


class BirthdayBase(EngineBase):
    def run_tool(self, apply: bool = True, **overrides) -> dict:
        overrides.setdefault("bday_tag_enabled", True)
        return self.engine(**overrides).run(apply=apply)

    def bday_writes(self) -> list:
        return [w for w in self.shopify.writes if w[2] == [BDAY]]

    def done_add(self, n: int, tag: str, at: datetime) -> None:
        """A DONE add of ``tag`` for customer n recorded at ``at`` (the ledger's clock)."""
        self.engine()
        saved, self.now = self.now, at
        try:
            write_id = self.ledger.add_intent(run_id="run-old", customer_gid=customer_gid(n), tag=tag, op="add", reason="x",
                                              member_no=sg(n), basis="sync155")
            self.ledger.set_outcome(write_id, "DONE", None)
        finally:
            self.now = saved


class BirthdayDecisionTests(BirthdayBase):
    """Design 2.3: one test per row D1 to D15."""

    def test_d01_conflict_not_found_and_open_write_leave_both_tags(self):
        self.member(1, member_type="GUEST", tags=[TAG, BDAY], birthday=MAR)
        self.make_core([(1, sg(9))])  # the same customer, another member: row 1
        self.book.add(sg(9), "GUEST")
        self.member(2, tags=[BDAY], birthday=MAR)
        del self.shopify.customers_by_gid[customer_gid(2)]  # row 2
        self.member(3, member_type="GUEST", tags=[TAG, BDAY], birthday=MAR)
        self.engine()
        self.ledger.add_intent(run_id="run-old", customer_gid=customer_gid(3), tag=BDAY, op="add", reason="x", member_no=sg(3),
                               basis="sync155")
        self.shopify.fail_customers = ["shopify_http_server_error"]  # row 16: the settle read fails (observe goes on)
        result = self.run_tool(apply=False)
        self.assertEqual(self.shopify.writes, [])
        for word in ("would_bday_tag", "would_bday_untag", "would_untag", "bday_left_with_member"):
            self.assertNotIn(word, result["counts"])
        self.assertEqual(set(result["alerts"]), {"link_conflict_customer", "customer_not_found", "write_unresolved"})

    def test_d02_a_birthday_case_variant_is_left_alone_and_the_qualified_tag_goes_on(self):
        self.member(1, tags=["Member-Bday-Month"], birthday=NOV)
        self.member(2, tags=[TAG, BDAY, " member-bday-month"], birthday=MAR)
        self.member(3, member_type="GUEST", tags=[TAG, "MEMBER-BDAY-MONTH"], birthday=NOV)
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(1), [TAG]), ("remove", customer_gid(3), [TAG])])
        self.assertEqual(result["counts"]["bday_tag_case_variant"], 3)
        self.assertIn("bday_tag_case_variant", result["alerts"])
        self.assertEqual(self.run_tool()["alerts"], [])  # alert once per subject

    def test_d03_on_adds_after_every_qualified_write_then_kept(self):
        self.member(1, birthday=NOV)
        self.member(2, birthday=NOV)
        self.member(3, tags=[TAG, BDAY], birthday=NOV)
        self.member(4, member_type="GUEST", tags=[TAG], birthday=NOV)
        observed = self.run_tool(apply=False)
        self.assertEqual((observed["counts"]["would_bday_tag"], observed["counts"]["bday_kept"]), (2, 1))
        self.assertEqual([r["code"] for r in observed["refs"]], ["would_tag", "would_tag", "would_untag", "would_bday_tag", "would_bday_tag"])
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(1), [TAG]), ("add", customer_gid(2), [TAG]),
                                               ("remove", customer_gid(4), [TAG]),
                                               ("add", customer_gid(1), [BDAY]), ("add", customer_gid(2), [BDAY])])
        self.assertEqual((result["counts"]["bday_tagged"], result["counts"]["tagged"]), (2, 2))
        rows = [(r["customer_gid"], r["tag"], r["op"], r["state"], r["reason"], r["basis"]) for r in self.rows()]
        self.assertEqual(rows[3:], [(customer_gid(1), BDAY, "add", "DONE", "bday_month_current", "sync155"),
                                    (customer_gid(2), BDAY, "add", "DONE", "bday_month_current", "sync155")])
        self.assertEqual(self.run_tool()["counts"]["bday_kept"], 3)
        self.assertEqual(len(self.shopify.writes), 5)

    def test_d04_another_valid_month_takes_it_off(self):
        self.member(1, tags=[TAG, BDAY], birthday=MAR)
        self.member(2, tags=[TAG], birthday=MAR)
        self.member(3, tags=[TAG, BDAY], birthday=month("October"))
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(3), [BDAY])])
        self.assertEqual((result["counts"]["bday_untag_reason:bday_month_other"], result["counts"]["bday_no_change_untagged"]), (2, 1))
        self.assertEqual(result["counts"]["bday_untagged"], 2)
        self.assertEqual(self.shopify.tags(1), [TAG])  # only the birthday tag came off

    def test_d05_no_month_on_record_no_add_no_alert(self):
        self.member(1, tags=[TAG])
        self.member(2)
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual((result["counts"]["bday_no_month"], result["alerts"]), (2, []))

    def test_d06_a_missing_month_with_the_tag_is_left_with_an_alert(self):
        self.member(1, tags=[TAG, BDAY])
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["alerts"]), ([], ["bday_month_missing"]))
        self.assertEqual(result["refs"][0]["member_no_masked"], mt.mask(sg(1)))

    def test_d07_an_unreadable_month_is_left_both_ways(self):
        self.member(1, tags=[TAG, BDAY], birthday=month("march"))
        self.member(2, tags=[TAG], birthday=month("November", "list.single_line_text_field"))
        self.member(3, tags=[TAG, BDAY], birthday=month(" November"))
        self.member(4, tags=[TAG], birthday=month("Nov"))
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["counts"]["bday_month_unreadable"]), ([], 4))
        self.assertEqual(result["alerts"], ["bday_month_unreadable"])

    def test_d08_a_positive_fact_takes_it_off_with_the_same_reason(self):
        self.member(1, member_type="GUEST", tags=[TAG, BDAY], birthday=NOV)
        self.member(2, active="F", tags=[BDAY], birthday=month("march"))  # an unreadable month does not hold off a positive fact
        self.member(3, expiry=PAST, tags=[BDAY])
        self.member(4, member_type="VIP", tags=[BDAY], birthday=NOV)  # row 11: the single read
        self.member(5, member_type="Default", birthday=NOV)  # not tagged: nothing
        self.member(6, member_type="GUEST", tags=[BDAY], birthday=MAR)  # fix round 1: Q off keeps its own reason, not the month's
        self.done_add(6, BDAY, datetime(2026, 10, 20, 4, 0, tzinfo=timezone.utc))
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in (1, 2, 3, 4, 6)])
        self.assertEqual({k: v for k, v in result["counts"].items() if k.startswith("bday_untag_reason:")},
                         {"bday_untag_reason:member_not_member": 3, "bday_untag_reason:member_inactive": 1,
                          "bday_untag_reason:member_expired": 1})
        self.assertNotIn("bday_month_change_removals", result["counts"])
        self.assertEqual([r["reason"] for r in self.rows() if r["tag"] == BDAY][-5:],
                         ["member_not_member", "member_inactive", "member_expired", "member_not_member", "member_not_member"])

    def test_d09_leave_for_the_member_leaves_both_ways(self):
        # Fix round 1: the tagged customers carry this month (another valid month comes off whatever Q is: SectionNineTests).
        self.member(1, active=None, tags=[TAG, BDAY], birthday=NOV)        # row 9
        self.member(2, expiry=None, birthday=NOV)                          # row 10
        self.member(3, tags=[BDAY], birthday=NOV)
        self.book.hidden.add(sg(3))                                        # row 11a
        self.book.count_extra = {"MEMBER": -1}                              # (the counts agree with the scans here)
        self.member(4, tags=[BDAY], in_book=False)                         # row 11b (no month on record)
        self.member(5, tags=[BDAY], birthday=month("march"))               # (an unreadable month)
        self.book.add(sg(5) + " ", "GUEST")                                 # row 12
        self.member(6, tags=["Member-Qualified", BDAY], birthday=NOV)      # row 3: the qualified tag left alone
        self.member(7, member_type="VIP", tags=[BDAY], birthday=NOV)
        self.member(8, member_type="VIP", tags=[BDAY], birthday=NOV)       # row 11c (cap 3)
        result = self.run_tool(max_member_reads_per_run=3)
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(7), [BDAY])])
        self.assertEqual(result["counts"]["bday_left_with_member"], 7)
        self.assertEqual(self.book.single_reads, [sg(3), sg(4), sg(7)])  # the birthday tag makes no extra read

    def test_d10_the_flow_guard_on_every_birthday_add(self):
        self.member(1, tags=[TAG, "member-mg"], registration=False, birthday=NOV)
        self.member(2, tags=[TAG, "Member-MG "], registration=False, birthday=NOV)
        self.member(3, tags=[TAG, "member-mg"], registration=True, birthday=NOV)
        self.member(4, tags=[TAG, "newsletter"], registration=False, birthday=NOV)
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(3), [BDAY]), ("add", customer_gid(4), [BDAY])])
        self.assertEqual(result["counts"]["flow_dates_guard"], 2)
        self.assertIn("flow_dates_guard", result["alerts"])

    def test_d11_the_flapping_guard_is_per_tag(self):
        self.member(1, tags=[TAG], birthday=NOV)
        self.member(2, birthday=NOV)
        for hours in (3, 2):
            self.done_add(1, BDAY, self.now - timedelta(hours=hours))  # added twice, gone again
            self.done_add(2, TAG, self.now - timedelta(hours=hours))   # the other tag flapping does not count
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("add", customer_gid(2), [BDAY])])
        self.assertIn("bday_tag_keeps_disappearing", result["alerts"])
        self.assertIn("tag_keeps_disappearing", result["alerts"])
        self.assertNotIn(("add", customer_gid(2), [TAG]), self.shopify.writes)
        self.now += timedelta(hours=25)
        self.run_tool()
        self.assertEqual(self.bday_writes(), [("add", customer_gid(2), [BDAY]), ("add", customer_gid(1), [BDAY])])

    def test_d12_a_voided_pair_takes_it_off(self):
        self.make_core([(1, sg(1)), (2, sg(2))], unlinks=[1, 2])
        self.shopify.add(1, [BDAY], birthday=NOV)
        self.shopify.add(2, [], birthday=NOV)
        self.book.add(sg(1)), self.book.add(sg(2))
        self.shopify.search_lag.add(customer_gid(1))  # the by-ID read decides, not the search
        self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [BDAY])])
        row = self.rows()[0]
        self.assertEqual((row["tag"], row["reason"], row["basis"], row["member_no"]), (BDAY, "link_voided", "voided", None))

    def test_an_undone_link_takes_both_tags_off_and_so_the_discounts(self):  # #268 row 60
        for code in (sync.LINK_PAIR_CODE, sync.OLDER_MEMBER_LINK_CODE, sync.MATCH_RULE_LINK_CODE, "memberno_and_created_time_match", "initial_link_member_no"):
            with self.subTest(code=code):
                self.tearDown()
                self.setUp()
                make_undone_sync_ledger(self.sync_root, STORE_GID, SHOP, code)
                self.private |= {customer_gid(1), customer_gid(2), sg(1), sg(2)}
                self.shopify.add(1, [TAG, BDAY], birthday=NOV)
                self.shopify.add(2, [TAG, BDAY], birthday=NOV)  # an ordinary link keeps both
                self.book.add(sg(1)), self.book.add(sg(2))
                result = self.run_tool()
                self.assertEqual(sorted(self.shopify.writes), [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(1), [TAG])])
                self.assertEqual({(row["reason"], row["basis"]) for row in self.rows()}, {("link_voided", "voided")})
                self.assertEqual(result["alerts"], [])

    def link_again(self, at: str = "2026-12-01T00:00:00Z") -> None:
        """What ``link-pair --apply`` adds after an undo."""

        ledger = sync.SyncLedger(self.sync_root, clock=lambda: dl.parse_ts(at), check_custody=False)
        try:
            sync._add_hand_link(ledger, customer_gid(1), sg(1), lambda: None)
        finally:
            ledger.close()

    def test_a_pair_only_one_ledger_undid_is_not_linked_until_a_person_links_it_again(self):
        """#268 rows 60, 154 and 155, by the member core's own answer: the member core's claim that is left keeps no tag,
        and a link by hand after either undo keeps both."""

        off = [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(1), [TAG])]
        for claim in (None, "left", "unlinked too"):
            for again in (False, True):
                with self.subTest(claim=claim, again=again):
                    self.tearDown()
                    self.setUp()
                    make_undone_sync_ledger(self.sync_root, STORE_GID, SHOP)
                    self.private |= {customer_gid(1), customer_gid(2), sg(1), sg(2)}
                    if claim is not None:
                        self.make_core([(1, sg(1))], unlinks=[1] if claim == "unlinked too" else [])
                    if again:
                        self.link_again()
                    for n in (1, 2):
                        self.shopify.add(n, [TAG, BDAY], birthday=NOV)
                        self.book.add(sg(n))
                    result = self.run_tool()
                    self.assertEqual((sorted(self.shopify.writes), result["alerts"]), ([] if again else off, []))

    def test_a_claim_of_a_pair_called_not_same_keeps_no_tag(self):
        self.make_sync([(2, sg(2))])
        self.make_core([(1, sg(1))])
        ledger = sync.SyncLedger(self.sync_root, check_custody=False)
        try:
            ledger.record_missed_match(customer_gid(1), sg(1), "match_same_mobile_other_name", signed_up=self.now, member_created=None, names_match=True)
            case, = ledger.open_cases(gid=customer_gid(1))
            ledger.dismiss_missed_match(sync._missed_match_view(case, ledger.meta()["ref_key"])["case_ref"], apply=True)
        finally:
            ledger.close()
        for n in (1, 2):
            self.shopify.add(n, [TAG, BDAY], birthday=NOV)
            self.book.add(sg(n))
        self.run_tool()
        self.assertEqual(sorted(self.shopify.writes), [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(1), [TAG])])

    def test_the_tags_tool_and_the_member_core_name_the_same_pairs(self):
        """Every way two ledgers can disagree, at once: the tags tool's own links are the member core's ``basis``."""

        make_undone_sync_ledger(self.sync_root, STORE_GID, SHOP)  # 1 undone, 2 linked
        ledger = sync.SyncLedger(self.sync_root, check_custody=False)
        try:
            with ledger.tx() as conn:
                for n in (3, 4):
                    ledger.add_link(conn, customer_gid(n), sg(n), "matched", "test")
        finally:
            ledger.close()
        self.make_core([(n, sg(n)) for n in (1, 2, 3, 5, 6)], unlinks=[3, 6])
        core = bm.BenefitsLedger(self.core_root, clock=lambda: self.now)
        try:
            engine = bm.BenefitsEngine(self.core_config(), core, shopify=None, ac2=None)
            engine._load_links()
            self.assertEqual(self.links().basis, engine.basis)
            self.assertEqual(sorted(engine.basis), [customer_gid(n) for n in (2, 4, 5)])
        finally:
            core.close()

    def test_d13_a_tag_with_no_basis_is_left_with_an_alert(self):
        self.shopify.add(1, [BDAY], birthday=NOV)
        self.shopify.add(2, [TAG, BDAY])  # fix round 1: no month on record (another valid month comes off: SectionNineTests)
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual((result["counts"]["bday_tag_without_basis"], result["counts"]["tag_without_basis"]), (2, 1))
        self.assertEqual(set(result["alerts"]), {"bday_tag_without_basis", "tag_without_basis"})

    def test_d14_the_switch_off_decides_and_counts_and_sends_nothing(self):
        self.member(1, birthday=NOV)
        self.member(2, tags=[TAG, BDAY], birthday=MAR)
        result = self.run_tool(bday_tag_enabled=False)
        self.assertEqual(self.shopify.writes, [("add", customer_gid(1), [TAG])])
        self.assertEqual((result["counts"]["would_bday_tag"], result["counts"]["would_bday_untag"], result["counts"]["bday_writes_disabled"]),
                         (1, 1, 2))
        self.assertEqual([r["tag"] for r in self.rows()], [TAG])  # no INTENT row for the birthday tag
        value = raw_config(self.root, self.sync_root, self.core_root)
        self.assertFalse(mt.parse_config(value).bday_tag_enabled)  # default off
        self.run_tool(bday_tag_enabled=True)
        self.assertEqual(self.bday_writes(), [("add", customer_gid(1), [BDAY]), ("remove", customer_gid(2), [BDAY])])

    def test_d14_a_pilot_list_never_overrides_the_switch(self):
        # G2 F1: the D3 rollback state (switch off, the test GID still in the list) sends no birthday tag.
        self.member(1, birthday=NOV)                                      # qualified add + birthday add
        self.member(2, tags=[TAG, BDAY], birthday=MAR)                    # birthday removal (another month)
        self.member(3, member_type="GUEST", tags=[TAG, BDAY], birthday=NOV)  # both off (positive fact)
        self.member(4, tags=[TAG], birthday=NOV)                          # birthday add only
        pilot = [customer_gid(n) for n in (1, 2, 3, 4)]
        result = self.run_tool(bday_tag_enabled=False, bday_only_customers=pilot)
        self.assertEqual(self.shopify.writes, [("add", customer_gid(1), [TAG]), ("remove", customer_gid(3), [TAG])])
        self.assertEqual(result["counts"]["bday_writes_disabled"], 4)
        self.assertNotIn("bday_not_in_pilot", result["counts"])
        self.assertEqual([r["tag"] for r in self.rows()], [TAG, TAG])  # no INTENT row for the birthday tag
        self.run_tool(bday_tag_enabled=True, bday_only_customers=pilot)
        self.assertEqual(self.bday_writes(), [("add", customer_gid(1), [BDAY]), ("add", customer_gid(4), [BDAY]),
                                              ("remove", customer_gid(2), [BDAY]), ("remove", customer_gid(3), [BDAY])])

    def test_d15_the_pilot_list_limits_what_is_sent(self):
        for n in (1, 2, 3):
            self.member(n, birthday=NOV)
        self.member(4, tags=[TAG, BDAY], birthday=MAR)
        self.member(5, tags=[TAG, BDAY], birthday=MAR)  # a removal outside the pilot is not sent either
        result = self.run_tool(bday_only_customers=[customer_gid(2), customer_gid(4)])
        self.assertEqual(self.bday_writes(), [("add", customer_gid(2), [BDAY]), ("remove", customer_gid(4), [BDAY])])
        self.assertEqual((result["counts"]["would_bday_tag"], result["counts"]["bday_not_in_pilot"]), (3, 3))
        self.assertEqual(result["counts"]["tagged"], 3)  # the qualified tag is not limited by the pilot

    def test_dp4_the_qualified_plan_is_unchanged_for_every_c1_row_and_birthday_state(self):
        # D-P4: every C1 row 1-16 (plus the flapping guard) crossed with each birthday state, tagged or not.
        self.member(1, tags=[TAG]); self.make_core([(1, sg(91))]); self.book.add(sg(91), "GUEST")  # noqa: E702 row 1
        self.member(2); del self.shopify.customers_by_gid[customer_gid(2)]  # noqa: E702 row 2
        self.member(3, tags=["Member-Qualified"])  # row 3
        self.member(4)  # row 4 add
        self.member(5, tags=[TAG])  # row 4 kept
        self.member(6, tags=["member-mg"], registration=False)  # row 5
        self.member(7, active="F", tags=[TAG])  # row 6
        self.member(8, expiry=PAST, tags=[TAG])  # row 7
        self.member(9, member_type="GUEST", tags=[TAG])  # row 8
        self.member(10, active=None, tags=[TAG])  # row 9
        self.member(11, expiry=None)  # row 10
        self.member(12, member_type="VIP", tags=[TAG])  # row 11
        self.member(13, tags=[TAG]); self.book.hidden.add(sg(13))  # noqa: E702 row 11a
        self.member(14, tags=[TAG], in_book=False)  # row 11b
        self.member(15, member_type="VIP", tags=[TAG])  # row 11c (cap 3)
        self.member(16, tags=[TAG]); self.book.add(sg(16) + " ", "GUEST")  # noqa: E702 row 12
        self.make_core([(17, sg(17))], unlinks=[17]); self.shopify.add(17, [TAG]); self.book.add(sg(17))  # noqa: E702 row 13
        self.shopify.add(18, [TAG])  # row 14
        self.member(19, member_type="GUEST")  # row 15
        self.member(20, tags=[TAG])  # row 16 (open write, settle read fails)
        self.member(21)  # flapping guard
        self.engine()
        self.ledger.add_intent(run_id="run-old", customer_gid=customer_gid(20), tag=TAG, op="add", reason="x", member_no=sg(20),
                               basis="sync155")
        for hours in (3, 2):
            self.done_add(21, TAG, self.now - timedelta(hours=hours))

        def qualified_plan() -> tuple:
            self.shopify.fail_customers = ["shopify_http_server_error"]
            result = self.run_tool(apply=False, max_member_reads_per_run=3)
            plan = sorted((r["ref"], r["code"]) for r in result["refs"] if r["code"] in ("would_tag", "would_untag"))
            reasons = {k: v for k, v in result["counts"].items() if k.startswith("untag_reason:")}
            return plan, reasons, result["counts"].get("would_tag"), result["counts"].get("would_untag")
        baseline = qualified_plan()
        ref = lambda n: self.ledger.ref("c", customer_gid(n))  # noqa: E731
        self.assertEqual(baseline[0], sorted([(ref(4), "would_tag")] + [(ref(n), "would_untag") for n in (7, 8, 9, 12, 17)]))
        for state in (None, NOV, MAR, month("march"), month("November", "list.single_line_text_field")):
            for bday_tagged in (False, True):
                with self.subTest(state=state, bday_tagged=bday_tagged):
                    for customer in self.shopify.customers_by_gid.values():
                        customer["birthday"] = state
                        if bday_tagged and BDAY not in customer["tags"]:
                            customer["tags"].append(BDAY)
                        if not bday_tagged and BDAY in customer["tags"]:
                            customer["tags"].remove(BDAY)
                    self.assertEqual(qualified_plan(), baseline)


class BirthdayGuardTests(BirthdayBase):
    """Design 2.4: caps, the month-change exemption and the birthday volume guard."""

    OCTOBER = datetime(2026, 10, 20, 4, 0, tzinfo=timezone.utc)

    def test_month_change_removals_are_exempt_from_the_volume_guard(self):
        for n in range(1, 9):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)
            self.done_add(n, BDAY, self.OCTOBER)  # added by this tool in an earlier Singapore month
        result = self.run_tool(max_bday_removes_per_run=100)
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in range(1, 9)])
        self.assertEqual(result["counts"]["bday_month_change_removals"], 8)
        self.assertNotIn("bday_untag_volume_unexpected", result["alerts"])

    def test_the_exemption_needs_an_add_in_an_earlier_month_and_the_month_reason(self):
        for n in range(1, 4):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)
            self.done_add(n, BDAY, self.OCTOBER)
        for n in range(4, 6):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)
            self.done_add(n, BDAY, datetime(2026, 10, 31, 16, 0, tzinfo=timezone.utc))  # 00:00 SGT 1 Nov: this month
        self.member(6, tags=[TAG, BDAY], birthday=MAR)  # never added by this tool
        self.member(7, tags=[TAG, BDAY], birthday=MAR)
        self.done_add(7, BDAY, datetime(2025, 11, 30, 4, 0, tzinfo=timezone.utc))  # November a year ago: earlier
        for n in (8, 9, 10):
            self.member(n, member_type="GUEST", tags=[TAG, BDAY], birthday=NOV)
            self.done_add(n, BDAY, self.OCTOBER)  # another reason: never exempt
        result = self.run_tool(max_bday_removes_per_run=100, max_tag_removes_per_run=50)
        # 6 non-exempt removals (4, 5, 6, 8, 9, 10) over max(5, 10 // 10): all withheld; the exempt 1, 2, 3 and 7 go.
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in (1, 2, 3, 7)])
        self.assertEqual((result["counts"]["bday_untag_withheld"], result["counts"]["bday_month_change_removals"]), (6, 4))
        self.assertIn("bday_untag_volume_unexpected", result["alerts"])

    def test_the_birthday_volume_guard_at_exactly_its_limit_sends_and_one_over_withholds(self):
        for n in range(1, 6):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)
        result = self.run_tool(max_bday_removes_per_run=100)
        self.assertEqual(len(self.bday_writes()), 5)
        self.assertNotIn("bday_untag_volume_unexpected", result["alerts"])
        for n in range(1, 7):
            self.member(n + 10, tags=[TAG, BDAY], birthday=MAR)
        for n in range(30, 84):
            self.member(n, tags=[TAG, BDAY], birthday=NOV)  # 60 birthday-tagged: the limit is 6
        result = self.run_tool(max_bday_removes_per_run=100)
        self.assertEqual(len(self.bday_writes()), 11)
        self.assertNotIn("bday_untag_volume_unexpected", result["alerts"])
        self.member(90, tags=[TAG, BDAY], birthday=MAR)
        for n in range(91, 98):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)  # 7 now, 61 tagged: over 6
        result = self.run_tool(max_bday_removes_per_run=100)
        self.assertEqual(len(self.bday_writes()), 11)
        self.assertEqual(result["counts"]["bday_untag_withheld"], 8)
        self.assertEqual(result["counts"].get("untag_withheld"), None)  # the qualified guard counts its own tag only

    def test_the_birthday_caps_are_their_own(self):
        for n in range(1, 5):
            self.member(n, birthday=NOV)
        for n in range(10, 14):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)
            self.done_add(n, BDAY, self.OCTOBER)
        result = self.run_tool(max_tag_adds_per_run=4, max_bday_adds_per_run=2, max_bday_removes_per_run=3)
        self.assertEqual([w for w in self.shopify.writes if w[2] == [TAG]], [("add", customer_gid(n), [TAG]) for n in range(1, 5)])
        self.assertEqual(self.bday_writes(), [("add", customer_gid(1), [BDAY]), ("add", customer_gid(2), [BDAY])]
                         + [("remove", customer_gid(n), [BDAY]) for n in (10, 11, 12)])
        self.assertEqual((result["counts"]["bday_tag_adds_capped"], result["counts"]["bday_tag_removes_capped"]), (2, 1))
        self.assertIn("bday_tag_removes_capped", result["alerts"])
        self.assertNotIn("tag_adds_capped", result["counts"])

    def test_a_count_mismatch_withholds_birthday_removals_too(self):
        self.member(1, tags=[TAG, BDAY], birthday=MAR)
        self.member(2, tags=[TAG], birthday=NOV)
        self.book.count_extra = {"GUEST": 1}
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(2), [BDAY])])
        self.assertEqual(result["counts"]["untag_withheld_scan_count"], 1)

    def test_settle_by_read_is_per_tag(self):
        self.member(1, tags=[TAG], birthday=NOV)
        self.member(2, tags=[TAG, BDAY], birthday=MAR)
        self.shopify.answers = {customer_gid(1): ["uncertain_applied"]}
        self.assertEqual(self.run_tool()["stopped"], "write_uncertain")
        self.assertEqual(self.bday_writes(), [("add", customer_gid(1), [BDAY])])  # the run stopped before customer 2
        result = self.run_tool()
        self.assertEqual(result["counts"]["write_settled_done"], 1)
        self.assertEqual([(r["tag"], r["state"], r["code"]) for r in self.rows()],
                         [(BDAY, "DONE", "resolved_by_read"), (BDAY, "DONE", None)])
        self.assertEqual(self.bday_writes(), [("add", customer_gid(1), [BDAY]), ("remove", customer_gid(2), [BDAY])])

    def test_settle_by_read_reads_the_rows_own_tag(self):
        # The customer carries member-qualified; the birthday add did not land: NOT_WRITTEN (mutation D32).
        self.member(1, tags=[TAG], birthday=NOV)
        self.shopify.answers = {customer_gid(1): ["uncertain_unapplied"]}
        self.run_tool()
        result = self.run_tool()
        self.assertEqual(result["counts"]["write_settled_not_written"], 1)
        self.assertEqual([(r["tag"], r["state"], r["code"]) for r in self.rows()],
                         [(BDAY, "NOT_WRITTEN", "resolved_by_read"), (BDAY, "DONE", None)])
        # And a birthday removal that landed, on a customer without member-qualified: DONE.
        self.member(2, active=None, tags=[BDAY], birthday=MAR)
        self.member(3, member_type="GUEST", tags=[BDAY], birthday=NOV)
        self.shopify.answers = {customer_gid(3): ["uncertain_applied"]}
        self.run_tool()
        result = self.run_tool()
        self.assertEqual(result["counts"]["write_settled_done"], 1)
        self.assertEqual([(r["state"], r["code"]) for r in self.rows() if r["customer_gid"] == customer_gid(3)], [("DONE", "resolved_by_read")])

    def test_the_two_tags_are_counted_apart(self):
        # Mutation D33: the birthday tag is never counted in tagged_now (nor the other way round).
        self.member(1, active=None, tags=[BDAY], birthday=NOV)  # row 9: both left alone
        self.member(2, tags=[TAG])
        self.member(3, active=None, tags=[TAG, BDAY], birthday=NOV)
        result = self.run_tool(apply=False)
        self.assertEqual((result["tagged_now"], result["bday_tagged_now"]), (2, 2))

    def test_the_exemption_needs_an_add_not_a_removal(self):
        # Mutation D36b: an earlier-month birthday removal by this tool (a hand-set tag it took off once) is not an add.
        self.engine()
        for n in range(1, 7):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)
            saved, self.now = self.now, self.OCTOBER
            try:
                write_id = self.ledger.add_intent(run_id="run-old", customer_gid=customer_gid(n), tag=BDAY, op="remove", reason="x",
                                                  member_no=sg(n), basis="sync155")
                self.ledger.set_outcome(write_id, "DONE", None)
            finally:
                self.now = saved
        result = self.run_tool(max_bday_removes_per_run=100)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_untag_withheld"], 6)
        self.assertNotIn("bday_month_change_removals", result["counts"])

    def test_the_stop_file_and_uncertain_stop_the_birthday_writes_too(self):
        self.member(1, birthday=NOV)
        self.shopify.answers = {customer_gid(1): ["uncertain_unapplied"]}
        result = self.run_tool()
        self.assertEqual((self.shopify.writes, result["stopped"]), ([("add", customer_gid(1), [TAG])], "write_uncertain"))
        self.shopify.after_write = lambda: (self.root / mt.STOP_FILE).write_text("stop", encoding="ascii")
        result = self.run_tool()
        self.assertEqual((self.shopify.writes[-1], result["stopped"]), (("add", customer_gid(1), [TAG]), "stop_file_present"))
        self.assertEqual(self.bday_writes(), [])


class MonthChangeInOneGoTests(BirthdayBase):
    """#268 row 196: on the 1st the birthday tags of everybody change in one run. On every other day, and for a number that no
    month change can have, the caps and the alert stay."""

    FIRST = datetime(2026, 11, 30, 16, 11, tzinfo=timezone.utc)  # 1 Dec 2026, 00:11 in Singapore
    OFF_CAP = "bday_tag_removes_capped"

    def month(self, leaving: int, coming: int, members: int = 40) -> None:
        """``members`` tagged members: the first ``leaving`` carry November's tag, the next ``coming`` are born in December."""
        for n in range(1, members + 1):
            born = NOV if n <= leaving else month("December") if n <= leaving + coming else MAR
            self.member(n, tags=[TAG, BDAY] if n <= leaving else [TAG], birthday=born)
            if n <= leaving:
                self.done_add(n, BDAY, NOW)
        self.now = self.FIRST

    def capped(self, **overrides) -> dict:
        return self.run_tool(**{"max_bday_adds_per_run": 3, "max_bday_removes_per_run": 3, **overrides})

    def sent(self) -> tuple[int, int]:
        ops = [op for op, _, _ in self.bday_writes()]
        return ops.count("add"), ops.count("remove")

    def test_on_the_first_everybody_changes_in_one_run_and_nothing_alerts(self):
        self.month(leaving=8, coming=9)
        result = self.capped()
        self.assertEqual(self.sent(), (9, 8))
        self.assertEqual((result["alerts"], result["stopped"], result["bday_tagged_now"], result["bday_tagged_other_month"]), ([], None, 9, 0))
        self.assertFalse({self.OFF_CAP, "bday_tag_adds_capped", "bday_month_change_left"} & set(result["counts"]))
        self.assertEqual(self.capped()["counts"]["bday_kept"], 9)
        self.assertEqual(self.sent(), (9, 8), "the next run finds nothing left")

    def test_on_every_other_day_the_caps_and_the_alert_stay(self):
        self.month(leaving=8, coming=9)
        self.now = self.FIRST + timedelta(days=1)
        result = self.capped()
        self.assertEqual(self.sent(), (3, 3))
        self.assertEqual((result["counts"]["bday_tag_adds_capped"], result["counts"][self.OFF_CAP], result["alerts"]), (6, 5, [self.OFF_CAP]))

    def test_more_than_a_quarter_of_the_members_is_no_month_change(self):
        with self.subTest("a quarter still is one"):
            self.month(leaving=10, coming=10)
            self.assertEqual((self.capped()["alerts"], self.sent()), ([], (10, 10)))

    def test_too_many_coming_on_keep_the_cap_and_alert(self):
        self.month(leaving=8, coming=11)
        result = self.capped()
        self.assertEqual(self.sent(), (3, 8), "the tags that go off are a month change of their own")
        self.assertEqual((result["counts"]["bday_tag_adds_capped"], result["alerts"]), (8, ["bday_month_change_unexpected"]))

    def test_too_many_going_off_keep_the_cap_and_alert(self):
        self.month(leaving=11, coming=9)
        result = self.capped()
        self.assertEqual(self.sent(), (9, 3))
        self.assertEqual((result["counts"][self.OFF_CAP], result["alerts"]), (8, ["bday_month_change_unexpected", self.OFF_CAP]))

    def test_above_a_quarter_every_run_of_the_day_holds_the_cap_and_alerts(self):
        """What the earlier runs of the day changed counts, so the rest does not go at once when less than a quarter is left."""
        self.month(leaving=12, coming=12)
        for run in range(1, 5):
            self.now = self.FIRST + timedelta(hours=2 * (run - 1))
            result = self.capped()
            self.assertEqual(self.sent(), (3 * run, 3 * run))
            self.assertEqual(result["alerts"].count("bday_month_change_unexpected"), 1, "one alert, for both directions")
        self.now += timedelta(hours=2)
        self.assertEqual((self.capped()["alerts"], self.sent()), ([], (12, 12)), "nothing left, nothing to tell")

    def test_what_was_changed_before_the_first_or_the_other_way_does_not_count(self):
        self.month(leaving=10, coming=4)  # 10 tags were put on in November
        self.capped()
        self.assertEqual(self.sent(), (4, 10))
        for n in range(61, 67):
            self.member(n, tags=[TAG], birthday=month("December"))
        self.now = self.FIRST + timedelta(hours=2)
        self.assertEqual((self.capped()["alerts"], self.sent()), ([], (10, 10)), "4 and 6 are within a quarter of 46")

    def test_the_quarter_is_of_the_customers_with_the_member_tag(self):
        self.month(leaving=0, coming=11)
        for n in range(101, 121):
            self.member(n, member_type="VIP", birthday=MAR)
        result = self.capped(max_member_reads_per_run=50)
        self.assertEqual((self.sent(), result["alerts"]), ((3, 0), ["bday_month_change_unexpected"]))

    def slow_reading(self, minutes: int):
        real = mt.scan_members

        def scan(*args, **kwargs):
            self.now += timedelta(minutes=minutes)
            return real(*args, **kwargs)
        return mock.patch.object(mt, "scan_members", scan)

    def test_the_time_counts_from_the_start_of_the_run(self):
        """The wrapper counts from there too: reading takes ten of the 15 minutes, so three tags of 100 seconds fit."""
        self.month(leaving=0, coming=9)
        self.shopify.after_write = lambda: setattr(self, "now", self.now + timedelta(seconds=100))
        with self.slow_reading(10):
            result = self.capped()
        self.assertEqual((self.sent(), result["counts"]["bday_month_change_left"], result["alerts"]), ((3, 0), 6, []))

    def test_time_up_before_the_first_birthday_tag_alerts_and_the_member_tag_still_goes_on(self):
        self.month(leaving=8, coming=9)
        self.member(61, tags=[], birthday=MAR)
        with self.slow_reading(16):
            result = self.capped()
        self.assertEqual([w for w in self.shopify.writes], [("add", customer_gid(61), [TAG])])
        self.assertEqual((result["counts"]["bday_month_change_left"], result["alerts"], result["stopped"]),
                         (17, ["bday_month_change_not_started"], None))

    def test_a_slow_run_with_no_birthday_tag_to_change_says_nothing(self):
        self.month(leaving=0, coming=0)
        with self.slow_reading(16):
            self.assertEqual(self.capped()["alerts"], [])

    def test_the_time_limit_is_for_the_first_only(self):
        self.month(leaving=3, coming=3)
        self.now = self.FIRST + timedelta(days=1)
        with self.slow_reading(16):
            result = self.capped()
        self.assertEqual((self.sent(), result["alerts"]), ((3, 3), []))
        self.assertNotIn("bday_month_change_left", result["counts"])

    def test_few_members_never_alert_below_the_cap(self):
        self.month(leaving=3, coming=3, members=6)
        self.assertEqual((self.capped()["alerts"], self.sent()), ([], (3, 3)))

    def test_other_removals_of_that_day_keep_their_cap(self):
        """A tag that this tool never added is no month change, and takes no room from one."""
        self.month(leaving=8, coming=0)
        for n in range(51, 56):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)
        result = self.capped()
        self.assertEqual([gid for _, gid, _ in self.bday_writes()], [customer_gid(n) for n in (*range(1, 9), 51, 52, 53)])
        self.assertEqual((result["counts"][self.OFF_CAP], result["alerts"]), (2, [self.OFF_CAP]))

    def test_the_run_ends_in_time_and_the_next_one_does_the_rest_without_an_alert(self):
        self.month(leaving=8, coming=9)
        self.shopify.after_write = lambda: setattr(self, "now", self.now + timedelta(seconds=100))
        result = self.capped()
        self.assertEqual(self.sent(), (9, 0))
        self.assertEqual((result["counts"]["bday_month_change_left"], result["alerts"], result["stopped"]), (8, [], None))
        self.shopify.after_write = None
        self.now = self.FIRST + timedelta(hours=2)
        result = self.capped()
        self.assertEqual((self.sent(), result["alerts"], result["bday_tagged_other_month"]), ((9, 8), [], 0))

    def test_the_time_for_it_ends_well_before_the_task_is_stopped(self):
        import xb_task_run_status as wrapper
        self.assertLessEqual(mt.MONTH_CHANGE_RUN_TIME.total_seconds() + 180, wrapper.JOBS["member_tags"].timeout)

    def test_the_runbook_names_the_number(self):
        text = (Path(__file__).resolve().parents[1] / "docs" / "autocount2-automation" / "member_tags_runbook.md").read_text(encoding="utf-8")
        self.assertEqual((mt.MONTH_CHANGE_SHARE, mt.MONTH_CHANGE_RUN_TIME), (4, timedelta(minutes=15)))
        for words in ("more than one in four", "`bday_month_change_unexpected`", "`bday_month_change_left`", "15 minutes after it began",
                      "`bday_month_change_not_started`"):
            self.assertIn(words, text)

    def test_the_switch_the_pilot_list_and_the_stop_file_hold_it(self):
        self.month(leaving=8, coming=9)
        self.assertEqual(self.capped(bday_tag_enabled=False)["counts"]["bday_writes_disabled"], 17)
        self.assertEqual(self.capped(bday_only_customers=[customer_gid(1), customer_gid(9)])["counts"]["bday_not_in_pilot"], 15)
        self.assertEqual(self.sent(), (1, 1))
        self.shopify.after_write = lambda: (self.root / mt.STOP_FILE).write_text("stop", encoding="ascii")
        self.assertEqual((self.capped()["stopped"], self.sent()), ("stop_file_present", (2, 1)))


class SectionNineTests(BirthdayBase):
    """Fix round 1 (G2 section 9): a birthday tag cannot outlive its month.
    Another valid month comes off whatever Q is (not D1, D2); D6 and D7 with
    the tag on come off when this tool's last DONE birthday add was in an
    earlier Singapore month, else they are alerted every run."""

    EARLIER = datetime(2026, 10, 20, 4, 0, tzinfo=timezone.utc)  # 20 Oct (Singapore): a month before NOW

    def other_month_rows(self, birthday) -> list[int]:
        """Q ``leave`` for C1 rows 9, 10, 11a, 11b, 12, 3 and 11c, a customer
        with no basis (D13) and one with Q ``on`` (D4), each birthday-tagged;
        plus D1 (row 1) and D2, which keep the tag. Returns the D4/D9/D13 ones."""

        self.member(1, active=None, tags=[TAG, BDAY], birthday=birthday)    # row 9
        self.member(2, expiry=None, tags=[BDAY], birthday=birthday)         # row 10
        self.member(3, tags=[BDAY], birthday=birthday)
        self.book.hidden.add(sg(3))                                         # row 11a
        self.book.count_extra = {"MEMBER": -1}
        self.member(4, tags=[BDAY], birthday=birthday, in_book=False)       # row 11b
        self.member(5, tags=[BDAY], birthday=birthday)
        self.book.add(sg(5) + " ", "GUEST")                                  # row 12
        self.member(6, tags=["Member-Qualified", BDAY], birthday=birthday)  # row 3
        self.member(7, member_type="VIP", tags=[TAG])                       # row 11: the third single read (qualified off)
        self.member(8, member_type="VIP", tags=[BDAY], birthday=birthday)   # row 11c (reads capped)
        self.member(10, tags=[TAG, BDAY], birthday=birthday)
        self.make_core([(10, sg(90))])
        self.book.add(sg(90), "GUEST")                                       # row 1 (D1): left
        self.member(11, tags=[TAG, BDAY, "Member-Bday-Month"], birthday=birthday)  # D2: left
        self.shopify.add(12, [BDAY], birthday=birthday)                     # no basis (D13)
        self.member(13, tags=[TAG, BDAY], birthday=birthday)                # Q on (D4)
        return [1, 2, 3, 4, 5, 6, 8, 12, 13]

    def test_another_valid_month_comes_off_whatever_q_but_d1_and_d2(self):
        gone = self.other_month_rows(MAR)
        for n in gone + [10, 11]:
            self.done_add(n, BDAY, self.EARLIER)  # this tool's add in an earlier month: month-change removals
        result = self.run_tool(max_member_reads_per_run=3, max_bday_removes_per_run=50)
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in gone])
        self.assertEqual([w for w in self.shopify.writes if w[2] == [TAG]], [("remove", customer_gid(7), [TAG])])  # Q unchanged
        self.assertEqual((result["counts"]["bday_untag_reason:bday_month_other"], result["counts"]["bday_month_change_removals"]),
                         (9, 9))
        self.assertNotIn("bday_left_with_member", result["counts"])
        self.assertEqual([r["reason"] for r in self.rows() if r["tag"] == BDAY][-9:], ["bday_month_other"] * 9)
        for n in (10, 11):
            self.assertIn(BDAY, self.shopify.tags(n))
        self.assertTrue({"link_conflict_customer", "bday_tag_case_variant"} <= set(result["alerts"]))
        self.assertEqual(result["bday_tagged_other_month"], 2)  # D1 and D2 only, each explained by its alert

    def test_this_month_with_q_leave_is_still_left(self):
        self.other_month_rows(NOV)
        result = self.run_tool(max_member_reads_per_run=3)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_left_with_member"], 7)
        self.assertEqual(result["bday_tagged_other_month"], 0)

    def test_other_month_removals_keep_the_switch_the_caps_the_stop_file_and_the_volume_guard(self):
        for n in (1, 2, 5, 6):
            self.member(n, active=None, tags=[BDAY], birthday=MAR)  # row 9: Q leave
        result = self.run_tool(bday_tag_enabled=False)
        self.assertEqual((self.shopify.writes, result["counts"]["bday_writes_disabled"]), ([], 4))
        self.assertEqual(result["counts"]["would_bday_untag"], 4)
        self.shopify.after_write = lambda: (self.root / mt.STOP_FILE).write_text("stop", encoding="ascii")
        result = self.run_tool()
        self.assertEqual((self.bday_writes(), result["stopped"]), ([("remove", customer_gid(1), [BDAY])], "stop_file_present"))
        self.shopify.after_write = None
        (self.root / mt.STOP_FILE).unlink()
        result = self.run_tool(max_bday_removes_per_run=2)
        self.assertEqual(self.bday_writes()[1:], [("remove", customer_gid(2), [BDAY]), ("remove", customer_gid(5), [BDAY])])
        self.assertEqual(result["counts"]["bday_tag_removes_capped"], 1)

    def test_other_month_removals_whatever_q_meet_the_volume_guard(self):
        self.other_month_rows(MAR)  # no add by this tool: none is a month-change removal
        result = self.run_tool(max_member_reads_per_run=3, max_bday_removes_per_run=50)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_untag_withheld"], 9)
        self.assertIn("bday_untag_volume_unexpected", result["alerts"])

    def test_d06_d07_tagged_come_off_when_this_tools_add_was_in_an_earlier_month(self):
        self.member(1, tags=[TAG, BDAY])                                       # D6, added in October
        self.member(2, tags=[TAG, BDAY], birthday=month("march"))             # D7, added in October
        self.member(3, tags=[TAG, BDAY])                                       # D6, added this month: left
        self.member(4, tags=[TAG, BDAY], birthday=month("Nov"))               # D7, never added by this tool: left
        self.member(5, tags=[TAG, BDAY])                                       # D6, only the qualified tag added in October: left
        self.member(6, tags=[TAG], birthday=month("Nov"))                     # D7 untagged: alert once
        for n in (1, 2):
            self.done_add(n, BDAY, self.EARLIER)
        self.done_add(3, BDAY, self.now - timedelta(days=2))
        self.done_add(5, TAG, self.EARLIER)
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(2), [BDAY])])
        self.assertEqual(result["counts"]["bday_untag_reason:bday_added_earlier_month"], 2)
        self.assertNotIn("bday_month_change_removals", result["counts"])  # not exempt from the volume guard
        self.assertEqual([(r["reason"], r["basis"]) for r in self.rows() if r["tag"] == BDAY][-2:],
                         [("bday_added_earlier_month", "sync155")] * 2)
        self.assertEqual((result["counts"]["bday_month_missing"], result["counts"]["bday_month_unreadable"]), (2, 2))
        for run in range(2):  # the tagged ones are alerted every run, with their refs; the untagged one once
            self.now += timedelta(hours=1)
            again = self.run_tool()
            self.assertEqual(set(again["alerts"]), {"bday_month_missing", "bday_month_unreadable"})
            refs = {(r["code"], r["ref"]) for r in again["refs"]}
            expected = {("bday_month_missing", self.ledger.ref("c", customer_gid(3))),
                        ("bday_month_unreadable", self.ledger.ref("c", customer_gid(4))),
                        ("bday_month_missing", self.ledger.ref("c", customer_gid(5)))}
            if run == 0:  # customer 2 is untagged now: its unreadable month is alerted once, here
                expected.add(("bday_month_unreadable", self.ledger.ref("c", customer_gid(2))))
            self.assertEqual(refs, expected)
            self.assertEqual((again["counts"]["bday_month_missing"], again["counts"]["bday_month_unreadable"]), (2, 3))  # 2, 4, 6
        digest = mt.ledger_digest(self.root, hours=24, now=self.now, config=self.cfg())
        self.assertEqual(digest["alerts"]["bday_month_missing"], 3)  # every run
        self.assertIn("bday_month_missing", digest["email"]["alerts"])

    def test_d06_d07_removals_meet_the_volume_guard(self):
        for n in range(1, 7):
            self.member(n, tags=[TAG, BDAY])
            self.done_add(n, BDAY, self.EARLIER)
        result = self.run_tool(max_bday_removes_per_run=50)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_untag_withheld"], 6)

    def test_d06_d07_at_singapore_midnight_on_the_first_given_in_utc(self):
        self.member(1, tags=[TAG, BDAY])                            # D6
        self.member(2, tags=[TAG, BDAY], birthday=month("march"))  # D7
        self.member(3, tags=[TAG, BDAY], birthday=NOV)              # D4 at the flip
        for n in (1, 3):
            self.done_add(n, BDAY, datetime(2026, 11, 30, 15, 59, 58, tzinfo=timezone.utc))  # 23:59:58 SGT 30 Nov
        self.now = datetime(2026, 11, 30, 15, 59, 59, tzinfo=timezone.utc)  # 23:59:59 SGT 30 Nov
        result = self.run_tool()
        self.assertEqual((self.bday_writes(), result["bday_month_now"]), ([], "November"))
        self.done_add(2, BDAY, datetime(2026, 11, 30, 16, 0, 0, tzinfo=timezone.utc))  # 00:00:00 SGT 1 Dec
        self.now = datetime(2026, 11, 30, 16, 0, 1, tzinfo=timezone.utc)  # 00:00:01 SGT 1 Dec
        result = self.run_tool()
        self.assertEqual(result["bday_month_now"], "December")
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(3), [BDAY])])
        self.assertEqual((result["counts"]["bday_untag_reason:bday_added_earlier_month"], result["counts"]["bday_month_change_removals"]),
                         (1, 1))
        self.assertEqual(result["alerts"], ["bday_month_unreadable"])  # customer 2: added this month, left

    def test_a_qualified_only_add_in_an_earlier_month_is_no_exemption(self):
        # G2 L1 (Z05): last_done_add_at reads the birthday tag's own adds only
        for n in range(1, 7):
            self.member(n, tags=[TAG, BDAY], birthday=MAR)  # the birthday tag set by hand, never by this tool
            self.done_add(n, TAG, self.EARLIER)             # the qualified tag added in October
        result = self.run_tool(max_bday_removes_per_run=250)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_untag_withheld"], 6)
        self.assertNotIn("bday_month_change_removals", result["counts"])


class SliceD2Tests(BirthdayBase):
    """Slice D2 (G2 recheck R1, R2, N23): D9 (Q ``leave``) and D13 (no basis)
    with the month cleared or unreadable follow ruling 2's D6/D7 rule: off
    when this tool's last DONE birthday add was in an earlier Singapore month,
    otherwise left and counted every run. A voided pair keeps its own reason."""

    EARLIER = SectionNineTests.EARLIER

    def bday_removes(self) -> list:
        return [(r["customer_gid"], r["reason"], r["basis"], r["member_no"]) for r in self.rows()
                if r["tag"] == BDAY and r["op"] == "remove"]

    def test_q_leave_with_the_month_cleared_or_unreadable_comes_off_after_an_earlier_add(self):
        # The G2 residual probe, widened to C1 rows 9, 10, 11b, 12 and 3
        self.member(1, active=None, tags=[TAG, BDAY])                            # row 9, month cleared
        self.member(2, expiry=None, tags=[TAG, BDAY], birthday=month("march"))  # row 10, month unreadable
        self.member(3, tags=[BDAY], in_book=False)                               # row 11b, month cleared
        self.member(4, tags=[BDAY], birthday=month("Nov"))
        self.book.add(sg(4) + " ", "GUEST")                                       # row 12, month unreadable
        self.member(5, tags=["Member-Qualified", BDAY])                          # row 3, month cleared
        self.member(6, active=None, tags=[TAG, BDAY])                            # added this month: left
        self.member(7, active=None, tags=[TAG, BDAY], birthday=month("march"))  # never added by this tool: left
        self.member(8, active=None, tags=[TAG, BDAY])                            # only the qualified tag added in October: left
        self.member(9, active=None, tags=[TAG, BDAY], birthday=NOV)              # this month on record: left
        self.member(10, active=None, tags=[TAG])                                 # the birthday tag already gone: nothing to send
        for n in (1, 2, 3, 4, 5, 9, 10):
            self.done_add(n, BDAY, self.EARLIER)
        self.done_add(6, BDAY, self.now - timedelta(days=2))
        self.done_add(8, TAG, self.EARLIER)
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in (1, 2, 3, 4, 5)])
        self.assertEqual([w for w in self.shopify.writes if w[2] == [TAG]], [])  # Q unchanged
        self.assertEqual(self.bday_removes(), [(customer_gid(n), "bday_added_earlier_month", "sync155", sg(n)) for n in (1, 2, 3, 4, 5)])
        self.assertEqual(result["counts"]["bday_untag_reason:bday_added_earlier_month"], 5)
        self.assertNotIn("bday_month_change_removals", result["counts"])  # not exempt from the volume guard
        self.assertEqual(result["counts"]["bday_left_with_member"], 5)
        for n in (6, 7, 8, 9):
            self.assertIn(BDAY, self.shopify.tags(n))
        self.now += timedelta(hours=1)
        again = self.run_tool()  # the ones left are counted every run
        self.assertEqual(len(self.bday_writes()), 5)
        self.assertEqual(again["counts"]["bday_left_with_member"], 10)

    def test_no_basis_with_the_month_cleared_or_unreadable_comes_off_after_an_earlier_add(self):
        # The G2 residual probe, widened to the unreadable month
        self.member(20)  # a link set that is not empty
        self.shopify.add(1, [TAG, BDAY])                       # month cleared, added in October
        self.shopify.add(2, [BDAY], birthday=month("march"))  # month unreadable, added in October
        self.shopify.add(3, [BDAY])                            # month cleared, added this month: left
        self.shopify.add(4, [BDAY], birthday=NOV)              # this month on record, added in October: left
        self.shopify.add(5, [BDAY], birthday=month("Nov"))    # never added by this tool: left
        for n in (1, 2, 4):
            self.done_add(n, BDAY, self.EARLIER)
        self.done_add(3, BDAY, self.now - timedelta(days=2))
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(2), [BDAY])])
        self.assertEqual(self.shopify.tags(1), [TAG])  # the qualified tag: C2 is off, left with its alert
        self.assertEqual(self.bday_removes(), [(customer_gid(n), "bday_added_earlier_month", None, None) for n in (1, 2)])
        self.assertNotIn("bday_month_change_removals", result["counts"])
        self.assertEqual(result["counts"]["bday_tag_without_basis"], 3)
        self.now += timedelta(hours=1)
        again = self.run_tool()  # the ones left are counted every run
        self.assertEqual(len(self.bday_writes()), 2)
        self.assertEqual(again["counts"]["bday_tag_without_basis"], 3)

    def test_with_the_c2_switch_on_the_earlier_month_reason_comes_first(self):
        self.member(20)
        self.shopify.add(1, [BDAY])  # month cleared, added in October
        self.shopify.add(2, [BDAY])  # month cleared, never added: C2's own reason
        self.done_add(1, BDAY, self.EARLIER)
        self.run_tool(remove_unbased_tags_enabled=True)
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(2), [BDAY])])
        self.assertEqual([r[1] for r in self.bday_removes()], ["bday_added_earlier_month", "tag_without_basis"])

    def test_r2_n23_a_voided_pair_keeps_its_own_reason_whatever_the_month(self):
        self.make_core([(1, sg(1)), (2, sg(2))], unlinks=[1, 2])
        self.book.add(sg(1)), self.book.add(sg(2))
        self.shopify.add(1, [BDAY], birthday=MAR)  # D12 with another valid month (G2 N07)
        self.shopify.add(2, [BDAY])                # D12 with the month cleared
        self.shopify.add(3, [BDAY], birthday=MAR)  # D13 with another valid month (G1 N23)
        for n in (1, 2, 3):
            self.done_add(n, BDAY, self.EARLIER)
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in (1, 2, 3)])
        self.assertEqual(self.bday_removes(), [(customer_gid(1), "link_voided", "voided", None),
                                               (customer_gid(2), "link_voided", "voided", None),
                                               (customer_gid(3), "bday_month_other", None, None)])
        self.assertEqual(result["counts"]["bday_month_change_removals"], 1)  # only D13: a voided pair is never exempt

    def test_the_new_removals_keep_the_switch_and_meet_the_volume_guard(self):
        # Slice D3 (G2 L1, Q09): the switch half uses 5 removals, so the
        # birthday volume guard (more than 5) does not withhold them first
        for n in range(1, 6):
            self.member(n, active=None, tags=[TAG, BDAY])
            self.done_add(n, BDAY, self.EARLIER)
        result = self.run_tool(bday_tag_enabled=False)
        self.assertEqual((self.shopify.writes, result["counts"]["would_bday_untag"]), ([], 5))
        self.assertEqual(result["counts"]["bday_writes_disabled"], 5)
        self.assertNotIn("bday_untag_withheld", result["counts"])
        self.member(6, active=None, tags=[TAG, BDAY])  # the sixth: now the volume guard withholds them all
        self.done_add(6, BDAY, self.EARLIER)
        result = self.run_tool(max_bday_removes_per_run=50)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_untag_withheld"], 6)
        self.assertIn("bday_untag_volume_unexpected", result["alerts"])


class SliceD3Tests(BirthdayBase):
    """Slice D3 (G2 PR #309 LATER L1 and L2). L1: every guard of ``_write``
    holds the ``bday_added_earlier_month`` removals (the G2's probe P3; one
    test per guard, G2 mutants Q08 to Q13). L2: only an add that is still
    this tool's latest DONE birthday write counts, so a birthday tag set
    again by hand after this tool's own DONE removal is left (the G2's
    probe P4, both ways). Slice D3b (G2 PR #312 LATER L4): a NOT_WRITTEN
    own removal never counts, and a same-second tie with the add recorded
    after a settled removal leaves the add current (the G2's probes R1b,
    R1c and R2a; mutants V01, V02 and V04)."""

    EARLIER = SectionNineTests.EARLIER

    def corners(self) -> None:
        """D9 cleared (1), D9 unreadable (2), D13 cleared (3), D13
        unreadable (4), each added by this tool in October."""

        self.member(1, active=None, tags=[TAG, BDAY])
        self.member(2, active=None, tags=[TAG, BDAY], birthday=month("march"))
        self.member(20, tags=[TAG])  # a link set that is not empty; kept, so no qualified write comes first
        self.shopify.add(3, [BDAY])
        self.shopify.add(4, [BDAY], birthday=month("march"))
        for n in (1, 2, 3, 4):
            self.done_add(n, BDAY, self.EARLIER)

    def done_write(self, n: int, op: str, at: datetime, state: str = "DONE", tag: str = BDAY) -> None:
        """A settled write of ``tag`` for customer n recorded at ``at`` (the ledger's clock)."""
        self.engine()
        saved, self.now = self.now, at
        try:
            write_id = self.ledger.add_intent(run_id="run-old", customer_gid=customer_gid(n), tag=tag, op=op, reason="x",
                                              member_no=sg(n), basis="sync155")
            self.ledger.set_outcome(write_id, state, None)
        finally:
            self.now = saved

    def bday_removes(self) -> list:
        return [(r["customer_gid"], r["reason"]) for r in self.rows()
                if r["tag"] == BDAY and r["op"] == "remove" and r["run_id"] != "run-old"]

    # L1: the guards (fake data, the G2's P3Guards)

    def test_l1_observe_counts_them_and_sends_nothing(self):
        self.corners()
        result = self.run_tool(apply=False)
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual(result["counts"]["would_bday_untag"], 4)
        self.assertEqual(result["counts"]["bday_untag_reason:bday_added_earlier_month"], 4)

    def test_l1_q09_the_birthday_switch_off_sends_none_of_them(self):
        self.corners()
        result = self.run_tool(bday_tag_enabled=False)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_writes_disabled"], 4)

    def test_l1_the_tags_write_switch_off_refuses_apply(self):
        self.corners()
        with self.assertRaises(dl.DirectLocalError):
            self.run_tool(tags_write_enabled=False)
        self.assertEqual(self.shopify.writes, [])

    def test_l1_q10_the_pilot_list_holds_them(self):
        self.corners()
        result = self.run_tool(bday_only_customers=[customer_gid(2), customer_gid(4)])
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(2), [BDAY]), ("remove", customer_gid(4), [BDAY])])
        self.assertEqual(result["counts"]["bday_not_in_pilot"], 2)

    def test_l1_q11_the_birthday_remove_cap_holds_them(self):
        self.corners()
        result = self.run_tool(max_bday_removes_per_run=1)
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(1), [BDAY])])
        self.assertIn("bday_tag_removes_capped", result["alerts"])
        self.assertEqual(result["counts"]["bday_tag_removes_capped"], 3)

    def test_l1_q12_the_stop_file_holds_them(self):
        self.corners()
        (self.root / mt.STOP_FILE).write_text("stop", encoding="ascii")
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["stopped"], "stop_file_present")

    def test_l1_q13_the_clock_guard_holds_them(self):
        self.corners()
        self.book.skew = timedelta(minutes=11)
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [])
        self.assertIn("clock_mismatch", result["alerts"])

    def test_l1_q08_the_type_count_check_holds_them(self):
        self.corners()
        self.book.count_extra = {"MEMBER": 1}
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["untag_withheld_scan_count"], 4)

    def test_l1_the_volume_guard_withholds_six(self):
        self.corners()
        self.member(5, active=None, tags=[TAG, BDAY])
        self.shopify.add(6, [BDAY])
        for n in (5, 6):
            self.done_add(n, BDAY, self.EARLIER)
        result = self.run_tool(max_bday_removes_per_run=50)
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(result["counts"]["bday_untag_withheld"], 6)

    # L2: a hand tag after this tool's own removal

    def l2_fixture(self, *, own_removal: bool) -> None:
        """D9 cleared (1), D6 cleared (2), D13 cleared (3), D7 unreadable (4)
        and D13 unreadable (5): this tool added the birthday tag in October
        and, with ``own_removal``, took it off again in October; the tag is
        on now (set again by hand) and the month is cleared or unreadable."""

        self.member(1, active=None, tags=[TAG, BDAY])
        self.member(2, tags=[TAG, BDAY])
        self.member(20)
        self.shopify.add(3, [BDAY])
        self.member(4, tags=[TAG, BDAY], birthday=month("march"))
        self.shopify.add(5, [BDAY], birthday=month("march"))
        for n in (1, 2, 3, 4, 5):
            self.done_add(n, BDAY, self.EARLIER)
            if own_removal:
                self.done_write(n, "remove", self.EARLIER + timedelta(days=5))

    def test_l2_a_hand_tag_after_this_tools_own_removal_is_left(self):
        # The G2's probe P4: it failed at 6a4ef29 by design and passes now
        self.l2_fixture(own_removal=True)
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [])
        self.assertEqual(self.bday_removes(), [])
        self.assertNotIn("bday_untag_reason:bday_added_earlier_month", result["counts"])
        self.assertEqual(result["counts"]["bday_left_with_member"], 1)  # D9: counted every run
        self.assertEqual(result["counts"]["bday_tag_without_basis"], 2)  # D13: alert once, counted every run
        self.assertEqual(sorted(set(result["alerts"])), ["bday_month_missing", "bday_month_unreadable", "bday_tag_without_basis",
                                                          "member_active_unreadable"])  # the last: C1 row 9
        for n in (1, 2, 3, 4, 5):
            self.assertIn(BDAY, self.shopify.tags(n))
        self.now += timedelta(hours=1)
        again = self.run_tool()  # and on every later run, with D6 and D7 alerted every run
        self.assertEqual(self.bday_writes(), [])
        self.assertIn("bday_month_missing", again["alerts"])
        self.assertIn("bday_month_unreadable", again["alerts"])

    def test_l2_without_the_own_removal_the_earlier_add_still_takes_it_off(self):
        # The G2's probe P4 the other way: the October add is still this tool's latest write
        self.l2_fixture(own_removal=False)
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in (1, 2, 3, 4, 5)])
        self.assertEqual(self.bday_removes(), [(customer_gid(n), "bday_added_earlier_month") for n in (1, 2, 3, 4, 5)])
        self.assertEqual(result["counts"]["bday_untag_reason:bday_added_earlier_month"], 5)

    def test_l2_only_this_tools_latest_done_birthday_write_decides(self):
        september = self.EARLIER - timedelta(days=30)
        for n in range(1, 6):
            self.member(n, active=None, tags=[TAG, BDAY])  # D9, month cleared, the tag on
        self.done_add(1, BDAY, september)                   # 1: added, removed, added again in October: off
        self.done_write(1, "remove", september + timedelta(days=1))
        self.done_add(1, BDAY, self.EARLIER)
        self.done_add(3, BDAY, self.EARLIER)                # 3: the removal was rejected, not DONE: off
        self.done_write(3, "remove", self.EARLIER + timedelta(days=1), state="REJECTED")
        self.done_add(4, BDAY, self.EARLIER)                # 4: only the qualified tag was removed after it: off
        self.done_write(4, "remove", self.EARLIER + timedelta(days=1), tag=TAG)
        late = self.EARLIER + timedelta(days=10)            # 2: removed in the same second as the add, recorded
        self.done_add(2, BDAY, late)                        #    after it: left (the rowid breaks the tie). The
        self.done_write(2, "remove", late)                  #    other tie direction: the L4 same-second test
        self.done_add(5, BDAY, self.now - timedelta(days=2))  # 5: added this month, removed, tagged by hand: left
        self.done_write(5, "remove", self.now - timedelta(days=1))
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in (1, 3, 4)])
        self.assertEqual(self.bday_removes(), [(customer_gid(n), "bday_added_earlier_month") for n in (1, 3, 4)])
        self.assertEqual(result["counts"]["bday_left_with_member"], 2)

    def test_l2_only_the_birthday_tags_own_adds_count(self):
        # G2 Z05 / G1 N20, no longer caught by the qualified-only test once
        # L2 reads the latest birthday write: the qualified tag's adds never count
        self.member(1, active=None, tags=[TAG, BDAY])  # D9 cleared: birthday add in October, qualified add this month: off
        self.member(2, active=None, tags=[TAG, BDAY])  # D9 cleared: birthday add this month, qualified add in October: left
        self.done_add(1, BDAY, self.EARLIER)
        self.done_add(1, TAG, self.now - timedelta(days=2))
        self.done_add(2, BDAY, self.now - timedelta(days=2))
        self.done_add(2, TAG, self.EARLIER)
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(1), [BDAY])])
        self.assertEqual(self.bday_removes(), [(customer_gid(1), "bday_added_earlier_month")])
        self.assertEqual(result["counts"]["bday_left_with_member"], 1)

    def test_l2_after_the_own_removal_another_month_is_no_month_change_removal(self):
        # The exemption reads the same rule: the tag still comes off (another
        # valid month is a fact), but under the birthday volume guard
        self.member(1, tags=[TAG, BDAY], birthday=MAR)  # D4: added in October, removed, set again by hand
        self.member(2, tags=[TAG, BDAY], birthday=MAR)  # D4: added in October, still this tool's latest write
        for n in (1, 2):
            self.done_add(n, BDAY, self.EARLIER)
        self.done_write(1, "remove", self.EARLIER + timedelta(days=5))
        result = self.run_tool()
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(n), [BDAY]) for n in (1, 2)])
        self.assertEqual(self.bday_removes(), [(customer_gid(n), "bday_month_other") for n in (1, 2)])
        self.assertEqual(result["counts"]["bday_month_change_removals"], 1)

    # L4 (slice D3b, G2 PR #312): the edges of the new read through real runs
    # (the G2's probes R1b, R1c and R2a; G2 mutants V01, V02 and V04)

    def bday_rows(self) -> list:
        """This tool's own birthday rows (not the fixture's), in record order:
        (customer, op, reason, state, updated_at)."""

        return [(r["customer_gid"], r["op"], r["reason"], r["state"], r["updated_at"]) for r in self.rows()
                if r["tag"] == BDAY and r["run_id"] != "run-old"]

    def own_removal_in_october(self, answer: str) -> None:
        """Customer 1: Q on, the tag on, March on record; this tool added the
        tag on 1 Oct. The 20 Oct run sends a D4 removal that gets ``answer``."""

        self.member(1, tags=[TAG, BDAY], birthday=MAR)
        self.done_add(1, BDAY, self.EARLIER - timedelta(days=19))
        self.now = self.EARLIER
        self.shopify.answers = {customer_gid(1): [answer]}

    def test_l4_an_own_removal_that_did_not_land_settles_not_written_and_the_tag_comes_off(self):
        # G2 R1b: the removal is UNCERTAIN, the read shows the tag still on, so it
        # settles NOT_WRITTEN; the October add stays this tool's latest DONE write
        self.own_removal_in_october("uncertain_unapplied")
        self.assertEqual(self.run_tool()["stopped"], "write_uncertain")
        self.shopify.customers_by_gid[customer_gid(1)]["birthday"] = None  # staff clear the field
        self.now = NOW
        result = self.run_tool()                               # November: D6
        self.assertEqual(result["counts"]["write_settled_not_written"], 1)
        self.assertEqual([r[1:4] for r in self.bday_rows()], [("remove", "bday_month_other", "NOT_WRITTEN"),
                                                             ("remove", "bday_added_earlier_month", "DONE")])
        self.assertNotIn(BDAY, self.shopify.tags(1))

    def test_l4_an_own_removal_that_landed_then_a_hand_tag_before_the_settle_is_not_written_and_off(self):
        # G2 R1c (V01, V02): the removal landed, but the tag is set again by hand
        # before the next run, so the read settles it NOT_WRITTEN; a NOT_WRITTEN
        # removal never counts, so the October add is current and the tag comes
        # off (the stricter side)
        self.own_removal_in_october("uncertain_applied")
        self.run_tool()
        self.assertNotIn(BDAY, self.shopify.tags(1))
        self.shopify.tags(1).append(BDAY)                      # set again by hand before the next run
        self.shopify.customers_by_gid[customer_gid(1)]["birthday"] = None
        self.now = NOW
        result = self.run_tool()
        self.assertEqual(result["counts"]["write_settled_not_written"], 1)
        self.assertEqual(self.bday_writes(), [("remove", customer_gid(1), [BDAY])] * 2)
        self.assertEqual([r[1:4] for r in self.bday_rows()], [("remove", "bday_month_other", "NOT_WRITTEN"),
                                                             ("remove", "bday_added_earlier_month", "DONE")])
        self.assertNotIn(BDAY, self.shopify.tags(1))

    def test_l4_a_settled_removal_and_a_re_add_in_the_same_second_leave_the_add_current(self):
        # G2 R2a (V04): a settle-by-read and a new write in one run share one
        # second (the fake clock is frozen in a run); the add is recorded after
        # the removal, so the rowid makes the add the latest DONE write. The
        # other tie direction is customer 2 of the "latest DONE write" test
        self.own_removal_in_october("uncertain_applied")
        self.run_tool()                                        # D4 removal, uncertain (landed)
        self.shopify.customers_by_gid[customer_gid(1)]["birthday"] = month("October")  # staff fix the month
        self.now = self.EARLIER + timedelta(hours=2)
        self.run_tool()                                        # settle DONE, then a D3 add DONE, same second
        rows = self.bday_rows()
        self.assertEqual([(r[1], r[3]) for r in rows[-2:]], [("remove", "DONE"), ("add", "DONE")])
        self.assertEqual(rows[-2][4], rows[-1][4])             # a real same-second tie
        self.shopify.customers_by_gid[customer_gid(1)]["birthday"] = None
        self.now = NOW
        self.run_tool()                                        # November, cleared: the October add is current: off
        self.assertEqual(self.bday_rows()[-1][1:4], ("remove", "bday_added_earlier_month", "DONE"))
        self.assertNotIn(BDAY, self.shopify.tags(1))


class BirthdayLaterTests(BirthdayBase):
    """G2 L2 and L3 (fix round 1)."""

    def test_an_impossible_server_time_is_a_read_failure(self):
        # Z08: an impossible date never passes the clock guard
        with self.assertRaises(dl.BridgeError):
            mt.clock_matches("2026-13-45T00:00:00", self.now)

    def test_email_open_writes_counts_intent_rows_too(self):
        # Z17
        self.member(1)
        self.engine()
        self.ledger.add_intent(run_id="run-old", customer_gid=customer_gid(1), tag=TAG, op="add", reason="x", member_no=sg(1),
                               basis="sync155")
        digest = mt.ledger_digest(self.root, hours=24, now=self.now, config=self.cfg())
        self.assertEqual((digest["open"]["intent_writes"], digest["email"]["open_writes"]), (1, 1))

    def test_a_run_that_recorded_no_month_is_stale(self):
        # Z18: the latest completed run stopped before the month was taken
        self.member(1)
        self.book.fail_scan = "bridge_read_timeout"
        result = self.run_tool(apply=False)
        self.assertIsNone(result["bday_month_now"])
        digest = mt.ledger_digest(self.root, hours=24, now=self.now + timedelta(minutes=1), config=self.cfg())
        self.assertTrue(digest["stale_month"])
        self.assertTrue(digest["email"]["stale_month"])


class BirthdayPrivacyEveryPathTests(BirthdayBase):
    def test_no_month_name_anywhere_but_bday_month_now(self):
        # G2 F2: every birthday path with every month; no month name (substring, any case) in any output or the ledger dump
        months = mt.MONTH_NAMES
        n = 0
        for i, name in enumerate(months):
            other = months[(i + 3) % 12]
            n += 1; self.member(n, birthday=month(name))                                        # noqa: E702 D3/D4/D5
            n += 1; self.member(n, tags=[TAG, BDAY], birthday=month(name))                      # noqa: E702 D3 kept / D4
            n += 1; self.member(n, member_type="GUEST", tags=[TAG, BDAY], birthday=month(name))  # noqa: E702 D8
            n += 1; self.member(n, active=None, tags=[BDAY], birthday=month(name))               # noqa: E702 D9
            n += 1; self.member(n, active=None, birthday=month(name))                            # noqa: E702 D9 untagged
            n += 1; self.member(n, tags=[BDAY, "Member-Bday-Month"], birthday=month(name))       # noqa: E702 D2
            n += 1; self.member(n, tags=[BDAY], birthday=month(other.lower()))                   # noqa: E702 D7
        voided = list(range(200, 212))
        self.make_core([(v, sg(v)) for v in voided], unlinks=voided)
        for i, v in enumerate(voided):
            self.shopify.add(v, [BDAY], birthday=month(months[i]))  # D12
            self.book.add(sg(v))
        for i in range(12):
            self.shopify.add(300 + i, [BDAY, TAG], birthday=month(months[i]))  # D13 / row 14
        self.shopify.add(320, [BDAY])                                          # D13, no month on record
        self.member(330, active=None, tags=[BDAY], birthday=month("may"))      # slice D2: D9, unreadable, added earlier
        self.shopify.add(331, [BDAY], birthday=month("june"))                   # slice D2: D13, unreadable, added earlier
        for v in (330, 331):
            self.done_add(v, BDAY, SectionNineTests.EARLIER)
        self.run_tool(apply=False)
        self.run_tool(max_bday_removes_per_run=250, max_bday_adds_per_run=250, max_tag_removes_per_run=50, max_tag_adds_per_run=250)
        self.run_tool(remove_unbased_tags_enabled=True, max_bday_removes_per_run=250, max_tag_removes_per_run=50)
        self.engine()
        texts = [json.dumps(v) for v in self.emitted]
        conn = sqlite3.connect((self.root / mt.LEDGER_FILE).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            texts.append("\n".join(conn.iterdump()))
            texts += [r[0] for r in conn.execute("SELECT summary FROM runs WHERE summary IS NOT NULL")]
        finally:
            conn.close()
        texts.append(json.dumps(mt.ledger_digest(self.root, hours=24, now=self.now, config=self.cfg())))
        texts.append(json.dumps(self.ledger.status(self.cfg())))
        texts.append(json.dumps(self.cfg().summary()))
        for text in texts:
            cleaned = re.sub(r'\\?"bday_month_now\\?": \\?"November\\?"', "", text)
            self.assertNotRegex(cleaned, self.MONTH_WORD_RE)


class UnbasedRemovalTests(BirthdayBase):
    """C2 (slice D design 2.6): ``remove_unbased_tags_enabled``."""

    def test_off_by_default_alert_only_for_both_tags(self):
        self.assertFalse(self.cfg().remove_unbased_tags_enabled)
        for bad in ("yes", 1, None):
            self.assertEqual(self.code(lambda: self.cfg(remove_unbased_tags_enabled=bad)), "tags_config_remove_unbased_tags_enabled_invalid")
        self.member(9)  # a link set that is not empty
        self.shopify.add(1, [TAG, BDAY], birthday=NOV)
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("add", customer_gid(9), [TAG])])
        self.assertEqual(set(result["alerts"]), {"tag_without_basis", "bday_tag_without_basis"})

    def test_on_removes_both_tags_within_caps_and_guards(self):
        self.member(9, tags=[TAG])
        self.shopify.add(1, [TAG, BDAY], birthday=NOV)
        self.shopify.add(2, [BDAY])
        self.shopify.add(3, [TAG])
        result = self.run_tool(remove_unbased_tags_enabled=True, max_tag_removes_per_run=1)
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(1), [TAG]),
                                               ("remove", customer_gid(1), [BDAY]), ("remove", customer_gid(2), [BDAY])])
        self.assertEqual((result["counts"]["untag_reason:tag_without_basis"], result["counts"]["bday_untag_reason:tag_without_basis"]), (2, 2))
        self.assertEqual(result["counts"]["tag_removes_capped"], 1)
        self.assertEqual([(r["reason"], r["basis"], r["member_no"]) for r in self.rows()], [("tag_without_basis", None, None)] * 3)
        self.assertNotIn("tag_without_basis", result["alerts"])

    def test_on_never_exempt_from_the_volume_guards(self):
        self.member(9, tags=[TAG, BDAY], birthday=NOV)
        for n in range(1, 7):
            # this month (fix round 1: another valid month would come off as bday_month_other, which can be exempt)
            self.shopify.add(n, [TAG, BDAY], birthday=NOV)
            self.done_add(n, BDAY, datetime(2026, 10, 20, 4, 0, tzinfo=timezone.utc))  # an earlier-month add is no exemption here
        result = self.run_tool(remove_unbased_tags_enabled=True, max_tag_removes_per_run=50, max_bday_removes_per_run=50)
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual((result["counts"]["untag_withheld"], result["counts"]["bday_untag_withheld"]), (6, 6))

    def test_withheld_on_an_empty_link_set(self):
        self.shopify.add(1, [TAG, BDAY], birthday=NOV)
        result = self.run_tool(remove_unbased_tags_enabled=True)
        self.assertEqual(self.shopify.writes, [])
        self.assertEqual(set(result["alerts"]), {"tags_basis_empty", "tag_without_basis", "bday_tag_without_basis"})
        self.assertNotIn("would_untag", result["counts"])

    def test_withheld_per_tag_on_an_incomplete_search(self):
        self.member(9)
        self.shopify.add(1, [TAG, BDAY], birthday=NOV)
        self.shopify.bday_carrier_cap = True
        result = self.run_tool(remove_unbased_tags_enabled=True)
        self.assertEqual([w for w in self.shopify.writes if w[1] == customer_gid(1)], [("remove", customer_gid(1), [TAG])])
        self.assertIn("bday_tag_search_incomplete", result["alerts"])
        self.assertIsNone(result["counts"].get("bday_untag_reason:tag_without_basis"))
        self.shopify.add(2, [TAG, BDAY], birthday=NOV)
        self.shopify.bday_carrier_cap, self.shopify.carrier_cap = False, True
        result = self.run_tool(remove_unbased_tags_enabled=True)
        self.assertEqual([w for w in self.shopify.writes if w[1] == customer_gid(2)], [("remove", customer_gid(2), [BDAY])])
        self.assertIn("tag_search_incomplete", result["alerts"])


class StoreTransport:
    """A scripted store behind the REAL TagsShopifyClient (G2 probe): answers
    the pinned texts from FakeShopify's customers. ``mutation_script``: per
    mutation, ``"ok"`` or an exception the transport raises before any answer."""

    def __init__(self, fake: FakeShopify):
        self.fake = fake
        self.bodies: list[dict] = []
        self.mutation_script: list = []

    def mutations(self) -> list[dict]:
        return [b for b in self.bodies if b["query"].lstrip().startswith("mutation")]

    def __call__(self, url, body, headers, timeout):
        value = json.loads(body.decode("utf-8"))
        self.bodies.append(value)
        query = value["query"]

        def ok(data):
            return direct.HttpResponse(200, {}, json.dumps({"data": data}).encode("utf-8"))
        if "XbDirectLocalSessionCheck" in query:
            return ok({"shop": {"id": STORE_GID, "myshopifyDomain": SHOP},
                       "currentAppInstallation": {"accessScopes": [{"handle": "write_customers"}]}})
        customers = self.fake.customers_by_gid
        if "XbMemberTagsCustomers" in query:
            return ok({"nodes": [None if customers.get(gid) is None else
                                 {"id": gid, "tags": list(customers[gid]["tags"]),
                                  "registration": {"id": "gid://shopify/Metafield/9"} if customers[gid]["registration"] else None,
                                  "birthday": customers[gid].get("birthday")}
                                 for gid in value["variables"]["ids"]]})
        if "XbMemberTagsCarriers" in query:
            searched = {f"tag:'{t}'": t for t in (TAG, BDAY)}[value["variables"]["search"]]
            return ok({"customers": {"nodes": [{"id": g, "tags": list(c["tags"])} for g, c in customers.items() if searched in c["tags"]],
                                     "pageInfo": {"hasNextPage": False, "endCursor": None}}})
        assert query in (mt.TAGS_ADD_MUTATION, mt.TAGS_REMOVE_MUTATION), query[:40]
        step = self.mutation_script.pop(0) if self.mutation_script else "ok"
        if isinstance(step, BaseException):
            raise step
        gid, add = value["variables"]["id"], query == mt.TAGS_ADD_MUTATION
        (tag,) = value["variables"]["tags"]
        tags = customers[gid]["tags"]
        if add and tag not in tags:
            tags.append(tag)
        if not add and tag in tags:
            tags.remove(tag)
        return ok({"tagsAdd" if add else "tagsRemove": {"node": {"id": gid, "tags": list(tags)}, "userErrors": []}})


class UnmappedTransportErrorTests(EngineBase):
    """G2 L6: an exception the shared transport does not map (an
    ``http.client`` error, a raw socket error) during a mutation is recorded
    UNCERTAIN and stops the run; the next run settles it by read."""

    def real_run(self, script) -> tuple[dict, StoreTransport]:
        transport = StoreTransport(self.shopify)
        transport.mutation_script = list(script)
        engine = self.engine()
        engine.shopify = mt.TagsShopifyClient(mutations_enabled=True, shop_domain=SHOP, api_version="2026-10",
                                              token_provider=direct.StaticTokenProvider("t" * 32), transport=transport, sleep=lambda s: None)
        return engine.run(apply=True), transport

    def test_an_unmapped_transport_error_is_uncertain_and_stops(self):
        self.member(1)
        self.member(2)
        # R6d (PR 305 recheck 1): two more unmapped classes, so a catch narrowed to the first two fails.
        errors = (http.client.IncompleteRead(b"partial"), ConnectionResetError("reset"), http.client.BadStatusLine("x"), OSError("x"))
        for error in errors:
            with self.subTest(error=type(error).__name__):
                result, transport = self.real_run([error])
                self.assertEqual((result["stopped"], result["alerts"]), ("write_uncertain", ["write_uncertain"]))
                self.assertEqual(len(transport.mutations()), 1)  # the second customer is not sent
                last = self.rows()[-1]
                self.assertEqual((last["customer_gid"], last["state"], last["code"]), (customer_gid(1), "UNCERTAIN", "shopify_transport_unmapped"))
                self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM runs WHERE finished_at IS NULL")[0]["n"], 0)
        result, transport = self.real_run([])
        self.assertEqual([b["variables"]["id"] for b in transport.mutations()], [customer_gid(1), customer_gid(2)])
        self.assertEqual(result["counts"]["write_settled_not_written"], 1)
        self.assertEqual([(r["state"], r["code"]) for r in self.rows()],
                         [("NOT_WRITTEN", "resolved_by_read")] * len(errors) + [("DONE", None), ("DONE", None)])


class BirthdayReadEngineTests(UnmappedTransportErrorTests):
    """Slice D design 2.1/2.2 through the real client: a wrong birthday shape
    stops the run before any write; the month is taken once per run."""

    test_an_unmapped_transport_error_is_uncertain_and_stops = None

    def test_a_wrong_birthday_shape_stops_before_any_write(self):
        self.member(1)
        self.member(2, birthday="March")  # a bare string, not a metafield object
        result, transport = self.real_run([])
        self.assertEqual((result["stopped"], transport.mutations()), ("shopify_response_shape_invalid", []))
        self.assertEqual(self.counts_of("tag_writes"), 0)

    def test_one_month_per_run_even_across_midnight(self):
        self.member(1, birthday=month("November"))
        self.now = datetime(2026, 11, 30, 15, 59, 59, tzinfo=timezone.utc)  # 23:59:59 SGT 30 Nov
        engine = self.engine()
        real_customers = self.shopify.customers

        def late(gids):  # the clock passes midnight after the month was taken
            self.now = datetime(2026, 11, 30, 16, 0, 5, tzinfo=timezone.utc)
            return real_customers(gids)
        self.shopify.customers = late
        result = engine.run(apply=False)
        self.assertEqual(engine.month_now, "November")
        # Every customer is decided with the run's month, not the clock at its turn (mutation D08d).
        self.assertEqual((result["bday_month_now"], result["counts"].get("would_bday_tag")), ("November", 1))
        later = self.engine()
        later.run(apply=False)
        self.assertEqual(later.month_now, "December")


class CliTests(EngineBase):
    def run_main(self, *args, factory=True, **overrides) -> int:
        with private_root_allowed(self.temp / "elsewhere"):
            engine_factory = (lambda cfg, led, write: mt.TagsEngine(cfg, led, shopify=self.shopify, ac2=self.book)) if factory else None
            return mt.main([*args, "--config", str(self.write_config(**overrides))], engine_factory=engine_factory, clock=lambda: self.now)

    def test_observe_apply_digest(self):
        self.member(1)
        self.member(2, member_type="GUEST", tags=[TAG])
        self.member(3, tags=["member-mg"], registration=False)
        self.assertEqual(self.run_main("init"), 0)
        self.assertEqual(self.run_main("observe"), 3)  # flow_dates_guard is an alert
        observed = self.emitted[-1]
        self.assertEqual((observed["command"], observed["scope_set"], observed["counts"]["would_tag"]), ("observe", "write_only", 1))
        self.assertEqual(observed["query_costs"], {"XbMemberTagsCustomers": 200, "XbMemberTagsCarriers": 102})
        self.assertEqual(self.run_main("observe"), 0)  # alert once per subject
        self.assertEqual(self.run_main("apply"), 0)
        self.assertEqual(self.emitted[-1]["counts"]["tagged"], 1)
        self.assertEqual(self.run_main("digest", "--hours", "24"), 0)
        digest = self.emitted[-1]
        self.assertEqual((digest["runs"], digest["shadow"], digest["open"]),
                         ({"completed": 3, "unfinished": 0}, {"would_tag": 1, "would_untag": 1, "would_bday_tag": 0, "would_bday_untag": 0},
                          {"uncertain_writes": 0, "intent_writes": 0}))  # slice D: shadow gains the two birthday counts
        self.assertEqual(digest["alerts"], {"flow_dates_guard": 1})
        self.assertEqual(digest["alert_refs"][0]["code"], "flow_dates_guard")
        self.assertEqual(digest["tagged_now"], 1)
        self.assertEqual(self.run_main("digest", "--hours", "0"), 2)
        self.assertEqual(self.run_main("status"), 0)
        self.assertEqual(self.emitted[-1]["tag_writes"], {"add:DONE": 1, "remove:DONE": 1})

    def test_apply_with_the_switch_off_creates_nothing(self):
        self.member(1)
        self.assertEqual(self.run_main("apply", tags_write_enabled=False), 2)
        self.assertEqual(self.emitted[-1], {"status": "refused", "code": "tags_write_disabled"})
        self.assertFalse((self.root / mt.LEDGER_FILE).exists())
        self.assertEqual(self.shopify.calls, [])

    def test_state_root_refusals_create_nothing(self):
        self.assertEqual(self.run_main("observe", member_core_state_root=str(self.root)), 2)
        self.assertEqual(self.emitted[-1]["code"], "tags_state_root_shared")
        self.assertFalse((self.root / mt.LEDGER_FILE).exists())
        self.assertEqual(self.run_main("observe"), 2)
        self.assertEqual(self.emitted[-1]["code"], "tags_ledger_not_initialised")
        self.assertEqual(self.shopify.calls, [])

    def test_a_second_runner_is_refused(self):
        self.run_main("init")
        holder = mt.TagsLedger(self.root)
        try:
            self.assertEqual(self.run_main("observe"), 2)
            self.assertEqual(self.emitted[-1]["code"], "ledger_locked_by_another_owner")
        finally:
            holder.close()
        self.assertEqual(self.shopify.calls, [])

    def test_build_real_engine_mutations_follow_the_command(self):
        self.run_main("init")
        environ = {"XB_SHOPIFY_TAGS_CLIENT_ID": "i" * 20, "XB_SHOPIFY_TAGS_CLIENT_SECRET": "s" * 20}
        ledger = mt.TagsLedger(self.root)
        try:
            observe = mt.build_real_engine(self.cfg(), ledger, environ=environ, apply=False)
            apply = mt.build_real_engine(self.cfg(), ledger, environ=environ, apply=True)
            off = mt.build_real_engine(self.cfg(tags_write_enabled=False), ledger, environ=environ, apply=True)
            self.assertEqual((observe.shopify.mutations_enabled, apply.shopify.mutations_enabled, off.shopify.mutations_enabled), (False, True, False))
            self.assertIsInstance(apply.ac2, mt.TagsReadBridgeClient)
            self.assertEqual(apply.ac2.command[-1], str(mt.BRIDGE_SCRIPT))
        finally:
            ledger.close()


class BirthdayOutputTests(CliTests):
    """Slice D design 2.8: run keys, check-config, status, digest (stale_month,
    the email block) and the month value never stored or printed."""

    test_observe_apply_digest = test_apply_with_the_switch_off_creates_nothing = None
    test_state_root_refusals_create_nothing = test_a_second_runner_is_refused = test_build_real_engine_mutations_follow_the_command = None

    def test_run_keys(self):
        self.member(1, birthday=NOV)
        self.member(2, tags=[TAG, BDAY], birthday=MAR)
        self.member(3, tags=[TAG, BDAY], birthday=month("October"))
        self.member(4, tags=[TAG, BDAY], birthday=NOV)
        self.shopify.add(5, [BDAY])  # a carrier with no basis: counted in the search, not in bday_tagged_now
        self.run_main("init")
        self.assertEqual(self.run_main("observe", bday_tag_enabled=True), 3)
        observed = self.emitted[-1]
        self.assertEqual((observed["bday_month_now"], observed["bday_tagged_now"], observed["bday_carriers_total"],
                          observed["bday_tagged_other_month"]), ("November", 3, 4, 2))
        self.run_main("apply", bday_tag_enabled=True, max_bday_removes_per_run=1)
        applied = self.emitted[-1]
        self.assertEqual((applied["bday_tagged_now"], applied["bday_tagged_other_month"], applied["tagged_now"]), (3, 1, 4))
        self.run_main("apply", bday_tag_enabled=True)
        self.assertEqual((self.emitted[-1]["bday_tagged_now"], self.emitted[-1]["bday_tagged_other_month"]), (2, 0))
        self.shopify.bday_carrier_cap = True
        self.run_main("observe")
        self.assertIsNone(self.emitted[-1]["bday_carriers_total"])
        self.assertIn("bday_tag_search_incomplete", self.emitted[-1]["alerts"])

    def test_check_config_and_status(self):
        self.assertEqual(self.run_main("check-config", bday_only_customers=[customer_gid(1), customer_gid(2)]), 0)
        summary = self.emitted[-1]
        self.assertEqual({k: summary[k] for k in ("bday_tag", "bday_tag_enabled", "max_bday_adds_per_run", "max_bday_removes_per_run",
                                                  "bday_only_customers", "remove_unbased_tags_enabled")},
                         {"bday_tag": BDAY, "bday_tag_enabled": False, "max_bday_adds_per_run": 10, "max_bday_removes_per_run": 10,
                          "bday_only_customers": 2, "remove_unbased_tags_enabled": False})
        self.member(1, birthday=NOV)
        self.member(2, member_type="GUEST", tags=[TAG, BDAY])
        self.run_main("init")
        self.run_main("apply", bday_tag_enabled=True)
        self.assertEqual(self.run_main("status"), 0)
        self.assertEqual(self.emitted[-1]["tag_writes"], {"add:DONE": 1, "remove:DONE": 1, "bday:add:DONE": 1, "bday:remove:DONE": 1})

    def test_digest_birthday_counts_stale_month_and_the_email_block(self):
        self.member(1, birthday=NOV)
        self.member(2, tags=[TAG, BDAY], birthday=MAR)
        self.member(3, tags=[TAG, BDAY])  # month missing with the tag: an alert
        self.now = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)  # 12:00 SGT 30 Nov
        self.run_main("init")
        self.assertEqual(self.run_main("digest"), 0)
        self.assertEqual((self.emitted[-1]["stale_month"], self.emitted[-1]["email"]["runs_completed"]), (False, 0))  # no run: not stale
        self.run_main("observe")
        self.run_main("digest")
        digest = self.emitted[-1]
        self.assertEqual(digest["shadow"], {"would_tag": 1, "would_untag": 0, "would_bday_tag": 1, "would_bday_untag": 1})
        self.assertEqual((digest["bday_tagged_now"], digest["bday_carriers_total"], digest["stale_month"]), (2, 2, False))
        self.assertEqual(digest["email"], {"runs_completed": 1, "runs_unfinished": 0, "tagged_now": 2, "bday_tagged_now": 2,
                                           "would_tag": 1, "would_untag": 0, "would_bday_tag": 1, "would_bday_untag": 1,
                                           "alerts": ["bday_month_missing"], "stale_month": False, "open_writes": 0})
        self.now = datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc)  # 00:30 SGT 1 Dec: the month changed, no run since
        self.run_main("digest", "--hours", "48")
        self.assertTrue(self.emitted[-1]["stale_month"])
        self.assertTrue(self.emitted[-1]["email"]["stale_month"])
        self.run_main("observe")
        self.run_main("digest", "--hours", "48")
        self.assertFalse(self.emitted[-1]["stale_month"])
        self.assertEqual(self.emitted[-1]["shadow"]["would_bday_untag"], 1)  # November's month is now another month

    def test_the_email_alerts_are_codes_and_at_most_twenty(self):
        other = self.temp / "injected"
        other.mkdir()
        ledger = mt.TagsLedger(other, clock=lambda: self.now)
        try:
            ledger.init_meta(self.cfg())
        finally:
            ledger.close()
        codes = [f"code_{chr(97 + i)}" for i in range(25)] + ["Bad Code", "gid://shopify/Customer/1"]
        conn = sqlite3.connect(other / mt.LEDGER_FILE)
        try:
            conn.execute("INSERT INTO runs VALUES ('run-x', 'observe', ?, ?, ?)",
                         (dl.ts(self.now), dl.ts(self.now), json.dumps({"alerts": codes, "counts": {}, "bday_month_now": "November"})))
            conn.commit()
        finally:
            conn.close()
        digest = mt.ledger_digest(other, hours=24, now=self.now + timedelta(minutes=1), config=self.cfg())
        self.assertEqual(digest["email"]["alerts"], sorted(codes[:25])[:20])
        self.assertEqual(len(digest["alerts"]), 25)

    def test_the_month_value_is_never_stored_or_printed(self):
        for n, name in enumerate(mt.MONTH_NAMES, start=1):
            self.member(n, tags=[TAG, BDAY] if n % 2 else [TAG], birthday=month(name))
        self.member(20, tags=[TAG, BDAY], birthday=month("march"))
        self.run_main("init")
        self.run_main("apply", bday_tag_enabled=True, max_bday_removes_per_run=100)
        self.run_main("digest")
        self.run_main("status")
        conn = sqlite3.connect((self.root / mt.LEDGER_FILE).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            tables = "\n".join(conn.iterdump())
        finally:
            conn.close()
        for name in mt.MONTH_NAMES:
            if name != "November":  # this run's own month, in the run summary's bday_month_now only
                self.assertNotIn(name, tables)
                self.assertNotIn(name.lower(), tables.replace("bday_month_other", ""))
        self.assertEqual(tables.count('\\"bday_month_now\\": \\"November\\"') + tables.count('"bday_month_now": "November"'), 1)


class LedgerCliTests(Base):
    def run_main(self, *args, **overrides) -> int:
        with private_root_allowed(self.temp / "elsewhere"):
            return mt.main([*args, "--config", str(self.write_config(**overrides))], clock=lambda: self.now)

    def test_init_then_status(self):
        self.assertEqual(self.run_main("status"), 2)
        self.assertEqual(self.emitted[-1], {"status": "refused", "code": "tags_ledger_not_initialised"})
        self.assertEqual(self.run_main("init"), 0)
        self.assertEqual(self.emitted[-1], {"status": "initialised"})
        self.assertEqual(self.run_main("init"), 0)
        self.assertEqual(self.emitted[-1], {"status": "existing"})
        self.assertEqual(self.run_main("status"), 0)
        self.assertEqual(self.emitted[-1]["tag_writes"], {})
        self.assertFalse(self.emitted[-1]["stop_file_present"])
        (self.root / mt.STOP_FILE).write_text("stop", encoding="ascii")
        self.run_main("status")
        self.assertTrue(self.emitted[-1]["stop_file_present"])

    def test_digest_refilters_an_injected_stored_summary(self):
        # G2 L3 (G64): the digest keeps only keyed refs and masked MemberNos even
        # if a stored summary held more (a second layer; the tool stores masked
        # values only). A separate root, so the base check reads only real runs.
        other = self.temp / "injected"
        other.mkdir()
        ledger = mt.TagsLedger(other, clock=lambda: self.now)
        try:
            ledger.init_meta(self.cfg())
        finally:
            ledger.close()
        full = sg(7)
        good_ref, bad_ref = "c-" + "a" * 20, "c-" + "b" * 20
        summary = {"alerts": ["write_uncertain"], "counts": {"tagged": 1},
                   "refs": [{"ref": good_ref, "code": "write_uncertain", "member_no_masked": "*******" + full[-3:]},
                            {"ref": bad_ref, "code": "write_uncertain", "member_no_masked": full},
                            {"ref": customer_gid(7), "code": "write_uncertain"}]}
        conn = sqlite3.connect(other / mt.LEDGER_FILE)
        try:
            conn.execute("INSERT INTO runs VALUES ('run-x', 'apply', ?, ?, ?)", (dl.ts(self.now), dl.ts(self.now), json.dumps(summary)))
            conn.commit()
        finally:
            conn.close()
        digest = mt.ledger_digest(other, hours=24, now=self.now + timedelta(minutes=1), config=self.cfg())
        self.assertEqual(digest["alert_refs"], [{"ref": good_ref, "code": "write_uncertain", "member_no_masked": "*******" + full[-3:]},
                                               {"ref": bad_ref, "code": "write_uncertain"}])
        text = json.dumps(digest)
        self.assertNotIn(full, text)
        self.assertNotIn("gid://", text)


# --------------------------------------------------------------------------
# #355 member tools slice S3: the tags tool knows the traveller type
# --------------------------------------------------------------------------

TRAVELLER = "TRIPX"  # a fake traveller type; the real name lives only in the XT tool's private config


class TravellerTypeS3Tests(EngineBase):
    """G0 addendum r1 section 5, r2 section 4 (plan T23, T32): a linked member
    of the traveller type never gets ``member-qualified``; the type is a
    positive "not a member" fact with its own code and count; the name is
    read only from the XT tool's config."""

    def xt_config(self, **overrides) -> str:
        path = self.temp / "xt_till_status.json"
        value = {"schema": mv.CONFIG_SCHEMA, "xt_member_type": TRAVELLER, "xt_member_type_max_length": 10}
        value.update(overrides)
        path.write_text(json.dumps(value), encoding="utf-8")
        return str(path)

    def test_a_linked_traveller_is_never_tagged_and_a_tag_comes_off_as_a_positive_fact(self):
        self.member(1, member_type=TRAVELLER)
        self.member(2, member_type=TRAVELLER, tags=[TAG])
        result = self.run_tool(xt_status_config=self.xt_config())
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(2), [TAG])])
        self.assertEqual(sorted(self.book.single_reads), [sg(1), sg(2)])  # the traveller type is not scanned
        self.assertEqual(self.rows()[0]["reason"], "member_traveller")
        self.assertEqual(result["counts"]["traveller_members"], 2)

    def test_without_the_xt_config_a_traveller_is_still_never_tagged(self):
        self.member(1, member_type=TRAVELLER)
        self.member(2, member_type=TRAVELLER, tags=[TAG])
        result = self.run_tool()
        self.assertEqual(self.shopify.writes, [("remove", customer_gid(2), [TAG])])
        self.assertEqual(self.rows()[0]["reason"], "member_not_member")
        self.assertNotIn("traveller_members", result["counts"])

    def test_single_read_verdict_names_the_traveller(self):
        self.assertEqual(mt.single_read_verdict({"found": True, "member_type": TRAVELLER}, TRAVELLER), ("off", "member_traveller"))
        self.assertEqual(mt.single_read_verdict({"found": True, "member_type": "VIP"}, TRAVELLER), ("off", "member_not_member"))
        self.assertEqual(mt.single_read_verdict({"found": True, "member_type": "MEMBER"}, TRAVELLER), ("leave", "member_scan_missed"))

    def test_the_type_comes_only_from_the_xt_config(self):
        self.assertEqual(self.cfg(xt_status_config=self.xt_config()).traveller_type, TRAVELLER)
        self.assertIsNone(self.cfg().traveller_type)
        self.assertTrue(self.cfg(xt_status_config=self.xt_config()).summary()["traveller_type_known"])
        for value, code in ((str(self.temp / "missing.json"), "tags_config_xt_status_config_unreadable"),
                            (self.xt_config(xt_member_type="member"), "tags_config_xt_status_config_invalid"),
                            (self.xt_config(schema=mt.CONFIG_SCHEMA), "tags_config_xt_status_config_invalid")):
            with self.subTest(value=value):
                self.assertEqual(self.code(lambda: self.cfg(xt_status_config=value)), code)
        source = (ROOT / "directlocal" / "xb_member_tags.py").read_text(encoding="utf-8")
        self.assertNotIn("TREKKERS", source)

    def test_the_xt_tool_reads_which_traveller_type_the_member_core_knows(self):
        self.assertEqual(mt.MEMBER_CORE_TRAVELLER_WATERMARK, bm.TRAVELLER_WATERMARK)
        self.assertEqual(mt.read_member_core_traveller_type(self.cfg()), (None, None, None))
        ledger = bm.BenefitsLedger(self.core_root, clock=lambda: self.now)
        try:
            ledger.set_watermark(bm.TRAVELLER_WATERMARK, TRAVELLER)
        finally:
            ledger.close()
        self.assertEqual(mt.read_member_core_traveller_type(self.cfg()), (TRAVELLER, dl.ts(self.now), None))

    def test_a_member_core_rolled_back_to_older_code_is_not_ready(self):
        """G2 M1: code from before slice S3 neither writes nor clears the
        traveller row, so after a rollback the row stays behind, still under a
        day old. That code still records each observe or apply run, so the
        XT tool counts the member core ready only while the row is no older
        than the start of the latest such run: it holds its moves from the
        first run of the old code on (else that code would settle travellers'
        S$300 orders out of scope for good)."""

        cfg = self.cfg()
        ledger = bm.BenefitsLedger(self.core_root, clock=lambda: self.now)
        names = mock.Mock(xt_member_type=TRAVELLER)
        ready = lambda: xt.member_core_ready(names, self.now, lambda: mt.read_member_core_traveller_type(cfg))  # noqa: E731

        def run(*, s3: bool, command: str = "observe") -> None:
            # The member core's run() starts its run row, and (slice S3 only)
            # then writes the traveller row; older code does only the first.
            run_id = ledger.start_run(command)
            if s3:
                ledger.set_watermark(bm.TRAVELLER_WATERMARK, TRAVELLER)
            ledger.finish_run(run_id, {"command": command})

        try:
            self.assertFalse(ready())  # no row, no run
            run(s3=True)
            self.assertTrue(ready())
            self.now += timedelta(minutes=15)
            run(s3=False)  # the first run of the rolled-back code
            self.assertEqual(mt.read_member_core_traveller_type(cfg),
                             (TRAVELLER, dl.ts(self.now - timedelta(minutes=15)), dl.ts(self.now)))
            self.assertFalse(ready())
            self.now += timedelta(minutes=15)
            run(s3=True)  # S3 code again
            self.assertTrue(ready())
            self.now += timedelta(minutes=5)
            for command in ("index_dry_run", "index_apply"):
                run(s3=False, command=command)  # a hand index run settles no receipt and keeps it ready
            self.assertTrue(ready())
            self.now += timedelta(minutes=5)
            run(s3=False, command="apply")  # an older apply run does not
            self.assertFalse(ready())
        finally:
            ledger.close()


if __name__ == "__main__":
    unittest.main()
