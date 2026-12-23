"""#268 slice S2: fill an empty Shopify birthday month from AutoCount.

Scope: the accepted G0 plan of 22 Dec 2026, section 5, S2 (row 42). For a
customer with one clean link to an active, in-date AutoCount ``MEMBER``, whose
Shopify field ``membership.birthday_month`` does not exist, write the English
month name of the member's AutoCount birth date. Attended and one-off: no
schedule. Runs on the AutoCount VM from its own state root and config, with
the import app (``read_customers`` and ``write_customers``).

``run`` is a dry run; ``run --apply`` also needs ``fill_write_enabled``.

1. Reads the two link ledgers read-only, through the tags tool's readers (so
   the sync's shared link reader decides which links count).
2. Checks the Shopify session: store, domain, exactly the two scopes.
3. ``--apply`` only: settles this tool's open writes by reading, never by
   sending again.
4. Reads every AutoCount member (``sync-member-scan``, the only operation this
   client can start), then every linked customer's field by ID.
5. Puts each customer in exactly one class and, with ``--apply``, writes the
   ``would_fill`` ones within the caps, each one read back.

Never an overwrite: ``metafieldsSet`` is sent with ``compareDigest: null``, so
Shopify itself refuses it (``STALE_OBJECT``) when any value exists, also one
typed after our read. ``undo`` removes a month only while it is exactly the
one this tool wrote: same value, type, created and updated time.

Privacy: the ledger (private state root on the VM) keeps customer GIDs,
MemberNos and the month written. Output carries codes, counts, keyed customer
refs and MemberNos masked to the last 3 characters; never a month or a date.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))

import xb_directlocal as dl  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_tags as mt  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402

CONFIG_SCHEMA = "xb.directlocal.member_birthday_fill.config.v1"
LEDGER_FILE = "member_birthday_fill.sqlite3"
LOCK_FILE = "member_birthday_fill.lock"
STOP_FILE = "STOP"
TOOL = "xb268_member_birthday_fill"
SCHEMA_VERSION = 1

# The field the tags tool reads (a choice list of these exact names).
FIELD_NAMESPACE, FIELD_KEY, FIELD_TYPE = "membership", "birthday_month", mt.BDAY_FIELD_TYPE
MONTH_NAMES = mt.MONTH_NAMES
# The compare-and-set rule this tool depends on was read in this version's docs.
API_VERSION = "2026-10"
SCOPE_SET = "read_write"  # of mt.SCOPE_SETS: exactly read_customers and write_customers

# An unanswered write may still land for a while: until it is this old, "not
# there" settles nothing. Also how far a field's created time may be from our
# send for it to be ours (the VM clock and Shopify's differ a little).
SETTLE_AFTER = timedelta(minutes=10)

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

_SHARED_REQUIRED = {"state_root", "autocount_book", "shopify", "member_sync_state_root", "member_core_state_root"}
_SHARED_OPTIONAL = {"http_timeout_seconds", "ac2_credential_target", "ac2_login_mode", "ac2_refused_user_ids"}
_OWN_DEFAULTS: dict[str, Any] = {
    "fill_write_enabled": False, "undo_write_enabled": False, "max_writes_per_call": 5, "max_writes_per_hour": 60,
}
_BOUNDS = {"max_writes_per_call": (1, 100), "max_writes_per_hour": (1, 300)}


def _renamed(call: Callable[[], Any]) -> Any:
    """The tags tool's own check, with its refusal under this tool's name."""

    try:
        return call()
    except dl.DirectLocalError as exc:
        raise dl.DirectLocalError(re.sub(r"^tags_", "birthday_", exc.code)) from None


@dataclass(frozen=True)
class FillConfig:
    """``base``: the settings shared with the tags tool (book, store, app,
    login, the two input ledgers), checked by its rules. Its tag switches stay
    at their defaults (off) and are never read here."""

    base: mt.TagsConfig
    fill_write_enabled: bool
    undo_write_enabled: bool
    max_writes_per_call: int
    max_writes_per_hour: int

    def summary(self) -> dict[str, Any]:
        """PII-free view for ``check-config``."""

        return {
            "status": "ok", "autocount_book": self.base.autocount_book, "api_version": self.base.shopify.api_version,
            "field": f"{FIELD_NAMESPACE}.{FIELD_KEY}", "fill_write_enabled": self.fill_write_enabled,
            "undo_write_enabled": self.undo_write_enabled, "max_writes_per_call": self.max_writes_per_call,
            "max_writes_per_hour": self.max_writes_per_hour,
            "ac2_credential": "credential_manager" if self.base.ac2_credential_target else "owner_console_environment",
            "ac2_login_mode": self.base.ac2_login_mode,
        }


def parse_config(value: Any) -> FillConfig:
    if not isinstance(value, dict):
        raise dl.DirectLocalError("birthday_config_invalid")
    if value.get("schema") != CONFIG_SCHEMA:
        raise dl.DirectLocalError("birthday_config_schema_invalid")
    shared = {key: value[key] for key in value if key in _SHARED_REQUIRED | _SHARED_OPTIONAL}
    if not _SHARED_REQUIRED <= set(shared) or not set(value) <= set(shared) | set(_OWN_DEFAULTS) | {"schema"}:
        raise dl.DirectLocalError("birthday_config_keys_invalid")
    base = _renamed(lambda: mt.parse_config({**shared, "schema": mt.CONFIG_SCHEMA}))
    if base.shopify.api_version != API_VERSION:
        raise dl.DirectLocalError("birthday_config_api_version_invalid")
    if base.shopify.token_cache != "none":
        # The import app is attended: its token is never kept on disk.
        raise dl.DirectLocalError("birthday_config_token_cache_invalid")
    own = {**_OWN_DEFAULTS, **{key: value[key] for key in value if key in _OWN_DEFAULTS}}
    for key in ("fill_write_enabled", "undo_write_enabled"):
        if not isinstance(own[key], bool):
            raise dl.DirectLocalError(f"birthday_config_{key}_invalid")
    for key, (low, high) in _BOUNDS.items():
        if isinstance(own[key], bool) or not isinstance(own[key], int) or not low <= own[key] <= high:
            raise dl.DirectLocalError(f"birthday_config_{key}_invalid")
    if own["max_writes_per_call"] > own["max_writes_per_hour"]:
        raise dl.DirectLocalError("birthday_config_max_writes_per_call_invalid")
    return FillConfig(base=base, **own)


def load_config(path: str | Path) -> FillConfig:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise dl.DirectLocalError("birthday_config_unreadable") from None
    try:
        value = json.loads(raw.decode("utf-8")) if len(raw) <= 65_536 else None
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        value = None
    return parse_config(value)


def state_root(config: FillConfig) -> Path:
    """This tool's own private root, by the tags tool's rule, and never the
    tags tool's own root either."""

    root = _renamed(lambda: mt.state_root(config.base))
    if (root / mt.LEDGER_FILE).exists():
        raise dl.DirectLocalError("birthday_state_root_shared")
    return root


# --------------------------------------------------------------------------
# Inputs: links (read only), AutoCount (read only), the birth date rule
# --------------------------------------------------------------------------

def read_links(config: FillConfig) -> tuple[mt.LinkSet, set[str]]:
    """The tags tool's link set, plus the customers whose every link was
    voided or undone (in the sync or the member core)."""

    base = config.base
    effective = mt.read_sync_links(base)
    raw = mt._read_input(Path(base.member_sync_state_root) / mt.SYNC_LEDGER_FILE, "sync_ledger", mt.SYNC_LEDGER_VERSIONS, base, None,
                         lambda conn: {row["customer_gid"] for row in conn.execute(sync.LINKS_SQL)})
    links = mt.build_links(effective, *mt.read_member_core(base))
    return links, (raw | links.voided) - set(links.basis) - set(links.conflicts)


class BirthdayReadBridgeClient(sync.SyncBridgeClient):
    """The sync's AutoCount bridge with one operation left: ``member_scan``.
    Every child start goes through ``_start``, which admits exactly
    ``sync-member-scan``; every write and every other read is refused before
    a process starts."""

    def __repr__(self) -> str:
        return "BirthdayReadBridgeClient()"

    def _start(self, arguments: list[str]):
        if arguments != ["-Operation", "sync-member-scan", "-EnableProductionAdapter"]:
            raise dl.DirectLocalError("birthday_autocount_operation_refused")
        return super()._start(arguments)


def scan_members(ac2: Any) -> dict[str, list[sync.Ac2Member]]:
    """MemberNo key -> every member with it. A page that does not advance or
    a list past the page bound is a read failure, never a partial list."""

    found: dict[str, list[sync.Ac2Member]] = {}
    after = ""
    for _ in range(sync.BF2_SCAN_MAX_PAGES):
        page = ac2.member_scan(after)
        for member in page:
            found.setdefault(sync.member_no_key(member.member_no), []).append(member)
        if len(page) < sync.BF2_SCAN_PAGE:
            return found
        if page[-1].member_no == after:
            break
        after = page[-1].member_no
    raise dl.DirectLocalError("birthday_scan_incomplete")


def member_code(members: list[sync.Ac2Member], today: date) -> str:
    """The tags tool's verdict code: ``member_active`` for an active, in-date
    ``MEMBER``, so a month is filled only where the tags tool would tag."""

    def text(value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else None

    entries = [(text(m.member_type), {"is_active": text(m.is_active), "expiry_local": f"{text(m.expiry_date)}T00:00:00"}) for m in members]
    verdict = mt.member_verdict(entries, today)
    return "member_not_found" if verdict is None else verdict[1]


def fill_month(dob: Any) -> tuple[str | None, str]:
    """``(month name, "ok")``, or ``(None, code)``. The sync's
    ``birthday_metafield_value`` alone decides which dates are placeholders;
    a real date it gives no month for is counted as one."""

    if dob is None or (isinstance(dob, str) and not dob.strip()):
        return None, "dob_missing"
    try:
        real = isinstance(dob, str) and sync.DATE_RE.fullmatch(dob) and date.fromisoformat(dob)
    except ValueError:
        real = None
    if not real:
        return None, "dob_unreadable"
    month = sync.birthday_metafield_value(dob, FIELD_TYPE)
    return (month, "ok") if month in MONTH_NAMES else (None, "dob_placeholder")


# --------------------------------------------------------------------------
# Shopify: pinned texts, Admin GraphQL 2026-10
# --------------------------------------------------------------------------

FIELDS_QUERY = """query XbMemberBirthdayFields($ids: [ID!]!) {
  nodes(ids: $ids) { ... on Customer { id
    birthday: metafield(namespace: "membership", key: "birthday_month") { value type createdAt updatedAt } } }
}"""
SET_MUTATION = """mutation XbMemberBirthdaySet($metafields: [MetafieldsSetInput!]!) {
  metafieldsSet(metafields: $metafields) { metafields { namespace key value type createdAt updatedAt } userErrors { field message code } }
}"""
DELETE_MUTATION = """mutation XbMemberBirthdayDelete($metafields: [MetafieldIdentifierInput!]!) {
  metafieldsDelete(metafields: $metafields) { deletedMetafields { ownerId namespace key } userErrors { field message } }
}"""
# At most 100 x (Customer 1 + metafield 1) = 200 points a page (Shopify refuses a query over 1,000).
NODES_PAGE = 100

DONE, REJECTED, NOT_WRITTEN, UNCERTAIN = mt.DONE, mt.REJECTED, mt.NOT_WRITTEN, mt.UNCERTAIN
TYPED_MEANWHILE = "month_typed_meanwhile"
OTHER_VALUE = "other_value_found"


@dataclass(frozen=True)
class FieldReading:
    """One customer's birthday field as read by ID; ``value`` is None when
    the field does not exist."""

    value: str | None = None
    type: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __repr__(self) -> str:  # never render customer data
        return "FieldReading()"

    @property
    def exists(self) -> bool:
        return self.value is not None

    def is_month(self, month: str) -> bool:
        return self.value == month and self.type == FIELD_TYPE


def _shape(ok: bool) -> None:
    if not ok:
        raise direct.ShopifyDirectError("shopify_response_shape_invalid")


def field_reading(node: Any) -> FieldReading:
    if node is None:
        return FieldReading()
    _shape(isinstance(node, dict) and isinstance(node.get("value"), str) and isinstance(node.get("type"), str))
    created, updated = (dl.parse_created_at(node[key]) if isinstance(node.get(key), str) else None for key in ("createdAt", "updatedAt"))
    _shape(created is not None and updated is not None)
    return FieldReading(node["value"], node["type"], created, updated)


def _check_gid(gid: Any) -> None:
    if not isinstance(gid, str) or not dl.GID_RE.fullmatch(gid):
        raise dl.DirectLocalError("birthday_customer_gid_invalid")


class FillShopifyClient(direct.ShopifyDirectClient):
    """One pinned read and two pinned mutations, each mutation only behind its
    own switch. A mutation is sent again only after a throttled answer (not
    executed), never after a transport failure, timeout or 5xx."""

    def __init__(self, *, fill_enabled: bool, undo_enabled: bool, **kwargs: Any):
        super().__init__(**kwargs)
        self._mutations = {text for text, on in ((SET_MUTATION, fill_enabled), (DELETE_MUTATION, undo_enabled)) if on}
        self._mutation_errors: list[str] = []

    def __repr__(self) -> str:
        return "FillShopifyClient()"

    def _query_allowed(self, query: str) -> bool:
        return query in (direct.SESSION_QUERY, FIELDS_QUERY) or query in self._mutations

    def _retry_allowed(self, query: str, error: direct.ShopifyDirectError) -> bool:
        if query in self._mutations:
            self._mutation_errors.append(error.code)
            return error.code == mt.THROTTLED
        return True

    def verify_session(self, *, store_gid: str) -> None:
        """Store and domain equal the config; the app holds exactly
        ``read_customers`` and ``write_customers``."""

        data = self.execute(direct.SESSION_QUERY, {})
        if set(data) != {"shop", "currentAppInstallation"} or data.get("shop") != {"id": store_gid, "myshopifyDomain": self.shop_domain}:
            raise direct.ShopifyDirectError("shopify_store_identity_mismatch")
        installation = data["currentAppInstallation"]
        scopes = installation.get("accessScopes") if isinstance(installation, dict) else None
        _shape(isinstance(scopes, list) and all(isinstance(item, dict) and isinstance(item.get("handle"), str) for item in scopes))
        if mt.SCOPE_SETS.get(frozenset(item["handle"] for item in scopes)) != SCOPE_SET:
            raise direct.ShopifyDirectError("shopify_token_scope_not_expected")

    def fields(self, gids: Iterable[str]) -> dict[str, FieldReading | None]:
        """Each customer's field by ID; None for a customer that is gone."""

        wanted = sorted(set(gids), key=mt.customer_number)
        found: dict[str, FieldReading | None] = {}
        for start in range(0, len(wanted), NODES_PAGE):
            page = wanted[start:start + NODES_PAGE]
            try:
                nodes = self.execute(FIELDS_QUERY, {"ids": page}).get("nodes")
            except (http.client.HTTPException, OSError):
                raise direct.ShopifyDirectError("shopify_transport_unmapped") from None
            _shape(isinstance(nodes, list) and len(nodes) == len(page))
            for gid, node in zip(page, nodes):
                if node is None or node == {}:
                    found[gid] = None
                    continue
                _shape(isinstance(node, dict) and node.get("id") == gid and "birthday" in node)
                found[gid] = field_reading(node["birthday"])
        return found

    def _mutate(self, query: str, payload_field: str, entry: Mapping[str, Any]) -> tuple[str | None, str | None, dict[str, Any]]:
        """``(state, code, payload)``; state None means a proven answer with
        no user error, for the caller to check."""

        if not self._query_allowed(query):
            raise direct.ShopifyDirectError("shopify_query_not_pinned")
        sent_before = self.stats.requests
        self._mutation_errors = []
        try:
            data = self.execute(query, {"metafields": [dict(entry)]})
        except direct.ShopifyDirectError as exc:
            if self.stats.requests == sent_before:
                return NOT_WRITTEN, exc.code, {}  # never sent
            if exc.code in mt.BUDGET_CODES and self._mutation_errors and all(code == mt.THROTTLED for code in self._mutation_errors):
                return NOT_WRITTEN, exc.code, {}  # every answer said: not executed
            return UNCERTAIN, exc.code, {}
        except (http.client.HTTPException, OSError):
            return UNCERTAIN, "shopify_transport_unmapped", {}
        payload = data.get(payload_field)
        if set(data) != {payload_field} or not isinstance(payload, dict) or not isinstance(payload.get("userErrors"), list):
            return UNCERTAIN, "month_response_unproven", {}
        errors = payload["userErrors"]
        if errors:  # the request is atomic: nothing was changed; no message is stored or printed
            if all(isinstance(e, dict) and e.get("code") == "STALE_OBJECT" for e in errors):
                return NOT_WRITTEN, TYPED_MEANWHILE, payload
            return REJECTED, "shopify_user_error", payload
        return None, None, payload

    def set_month(self, gid: str, month: str) -> tuple[str, str | None, FieldReading | None]:
        """Create the field; ``compareDigest`` null makes Shopify refuse the
        write when the field already exists. ``(state, code, the field)``."""

        _check_gid(gid)
        if month not in MONTH_NAMES:
            raise dl.DirectLocalError("birthday_month_invalid")
        state, code, payload = self._mutate(SET_MUTATION, "metafieldsSet", {
            "ownerId": gid, "namespace": FIELD_NAMESPACE, "key": FIELD_KEY, "type": FIELD_TYPE, "value": month, "compareDigest": None})
        if state is not None:
            return state, code, None
        try:
            (item,) = payload["metafields"]
            written = field_reading(item)
            proven = (item.get("namespace"), item.get("key")) == (FIELD_NAMESPACE, FIELD_KEY) and written.is_month(month)
        except (KeyError, TypeError, ValueError, AttributeError, direct.ShopifyDirectError):
            proven = False
        return (DONE, None, written) if proven else (UNCERTAIN, "month_response_unproven", None)

    def delete_month(self, gid: str) -> tuple[str, str | None]:
        _check_gid(gid)
        identifier = {"ownerId": gid, "namespace": FIELD_NAMESPACE, "key": FIELD_KEY}
        state, code, payload = self._mutate(DELETE_MUTATION, "metafieldsDelete", identifier)
        if state is not None:
            return state, code
        # A null entry: the field was already gone. Either way it does not exist now.
        return (DONE, None) if payload.get("deletedMetafields") in ([identifier], [None]) else (UNCERTAIN, "month_response_unproven")


# --------------------------------------------------------------------------
# Own ledger (append-only; a settled row never changes)
# --------------------------------------------------------------------------

_MONTHS_SQL = ", ".join(f"'{name}'" for name in MONTH_NAMES)
LEDGER_SCHEMA = f"""
CREATE TABLE meta(
  id INTEGER PRIMARY KEY CHECK (id = 1), tool TEXT NOT NULL CHECK (tool = '{TOOL}'), ledger_id TEXT NOT NULL,
  autocount_book TEXT NOT NULL, store_gid TEXT NOT NULL, shop_domain TEXT NOT NULL,
  ref_key TEXT NOT NULL CHECK (length(ref_key) = 64), created_at TEXT NOT NULL);
CREATE TABLE month_writes(
  write_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, customer_gid TEXT NOT NULL CHECK (customer_gid GLOB 'gid://shopify/Customer/[1-9]*'),
  member_no TEXT NOT NULL, op TEXT NOT NULL CHECK (op IN ('fill', 'remove')), month TEXT NOT NULL CHECK (month IN ({_MONTHS_SQL})),
  fill_id TEXT REFERENCES month_writes(write_id), state TEXT NOT NULL, code TEXT,
  field_created_at TEXT, field_updated_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK ((op = 'remove') = (fill_id IS NOT NULL)),
  CHECK (NOT (op = 'fill' AND state = 'DONE') OR (field_created_at IS NOT NULL AND field_updated_at IS NOT NULL)));
CREATE UNIQUE INDEX month_writes_one_open ON month_writes(customer_gid) WHERE state IN ('INTENT', 'UNCERTAIN');
CREATE TABLE runs(run_id TEXT PRIMARY KEY, command TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, summary TEXT);
CREATE TRIGGER meta_immutable BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER month_writes_new_is_intent BEFORE INSERT ON month_writes
  WHEN NEW.state <> 'INTENT' BEGIN SELECT RAISE(ABORT, 'month_write_must_start_intent'); END;
CREATE TRIGGER month_writes_no_delete BEFORE DELETE ON month_writes BEGIN SELECT RAISE(ABORT, 'month_write_immutable'); END;
CREATE TRIGGER month_writes_binding_immutable BEFORE UPDATE OF write_id, run_id, customer_gid, member_no, op, month, fill_id, created_at
  ON month_writes BEGIN SELECT RAISE(ABORT, 'month_write_immutable'); END;
CREATE TRIGGER month_writes_transition BEFORE UPDATE ON month_writes
  WHEN NOT ((OLD.state = 'INTENT' AND NEW.state IN ('DONE', 'REJECTED', 'NOT_WRITTEN', 'UNCERTAIN'))
         OR (OLD.state = 'UNCERTAIN' AND NEW.state IN ('DONE', 'NOT_WRITTEN')))
  BEGIN SELECT RAISE(ABORT, 'month_write_transition_invalid'); END;
CREATE TRIGGER runs_no_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT, 'run_immutable'); END;
"""


class FillLedger:
    """Single-owner SQLite ledger in the tool's own private root."""

    def __init__(self, root: Path, *, clock: Callable[[], datetime] = dl.utc_now):
        self.root = Path(root)
        self.clock = clock
        self._lock = dl._OwnerLock(self.root / LOCK_FILE)
        self.conn = None
        try:
            self.conn = sqlite3.connect(self.root / LEDGER_FILE, isolation_level=None, timeout=0)
            self.conn.row_factory = sqlite3.Row
            # The version is checked before any pragma that could change the file.
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            tables = {row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            fresh = version == 0 and not tables
            if not fresh and (version != SCHEMA_VERSION or "month_writes" not in tables):
                raise dl.DirectLocalError("birthday_ledger_not_recognised")
            for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON", "trusted_schema=OFF", "recursive_triggers=ON"):
                self.conn.execute(f"PRAGMA {pragma}")
            if fresh:
                with self.tx() as conn:
                    for statement in dl._split_sql(LEDGER_SCHEMA):
                        conn.execute(statement)
                    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except BaseException as exc:
            if self.conn is not None:
                self.conn.close()
            self._lock.release()
            if isinstance(exc, sqlite3.DatabaseError):
                raise dl.DirectLocalError("birthday_ledger_not_recognised") from None
            raise

    def now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            raise dl.DirectLocalError("clock_must_be_timezone_aware")
        return value.astimezone(timezone.utc)

    def close(self) -> None:
        try:
            self.conn.close()
        finally:
            self._lock.release()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def _meta(self) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()

    def init_meta(self, config: FillConfig) -> dict[str, Any]:
        if self._meta() is not None:
            self.check_binding(config)
            return {"status": "existing"}
        base = config.base
        with self.tx() as conn:
            conn.execute("INSERT INTO meta(id, tool, ledger_id, autocount_book, store_gid, shop_domain, ref_key, created_at) "
                         "VALUES (1, ?, ?, ?, ?, ?, ?, ?)",
                         (TOOL, f"mbf-{uuid.uuid4().hex}", base.autocount_book, base.shopify.store_gid, base.shopify.shop_domain,
                          secrets.token_hex(32), dl.ts(self.now())))
        return {"status": "initialised"}

    def check_binding(self, config: FillConfig) -> None:
        row, base = self._meta(), config.base
        if row is None:
            raise dl.DirectLocalError("birthday_ledger_not_initialised")
        if (row["autocount_book"], row["store_gid"], row["shop_domain"]) != (
                base.autocount_book, base.shopify.store_gid, base.shopify.shop_domain):
            raise dl.DirectLocalError("birthday_ledger_binding_mismatch")

    def ref(self, kind: str, value: str) -> str:
        key = bytes.fromhex(self._meta()["ref_key"])
        return f"{kind}-" + hmac.new(key, f"{kind}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()[:dl.MEMBER_REF_HEX]

    def start_run(self, command: str) -> str:
        run_id = f"run-{uuid.uuid4().hex}"
        with self.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, command, started_at) VALUES (?, ?, ?)", (run_id, command, dl.ts(self.now())))
        return run_id

    def finish_run(self, run_id: str, summary: Mapping[str, Any]) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE runs SET finished_at = ?, summary = ? WHERE run_id = ?",
                         (dl.ts(self.now()), json.dumps(summary, sort_keys=True), run_id))

    def add_intent(self, *, run_id: str, customer_gid: str, member_no: str, op: str, month: str, fill_id: str | None) -> str:
        """Committed before the send. The one-open index refuses a second
        send for a customer whose last answer is still unknown."""

        write_id, now = f"bday-{uuid.uuid4().hex}", dl.ts(self.now())
        with self.tx() as conn:
            conn.execute("INSERT INTO month_writes(write_id, run_id, customer_gid, member_no, op, month, fill_id, state, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, 'INTENT', ?, ?)",
                         (write_id, run_id, customer_gid, member_no, op, month, fill_id, now, now))
        return write_id

    def set_outcome(self, write_id: str, state: str, code: str | None, seen: FieldReading | None = None) -> None:
        created, updated = (dl.ts(seen.created_at), dl.ts(seen.updated_at)) if seen is not None else (None, None)
        with self.tx() as conn:
            conn.execute("UPDATE month_writes SET state = ?, code = ?, field_created_at = COALESCE(?, field_created_at), "
                         "field_updated_at = COALESCE(?, field_updated_at), updated_at = ? WHERE write_id = ?", (state, code, created, updated, dl.ts(self.now()), write_id))

    def open_writes(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM month_writes WHERE state IN ('INTENT', 'UNCERTAIN') ORDER BY rowid").fetchall()

    def fill_row(self, write_id: str) -> sqlite3.Row:
        return self.conn.execute("SELECT * FROM month_writes WHERE write_id = ?", (write_id,)).fetchone()

    def customers_with(self, state: str) -> set[str]:
        """Customers with a fill in this state."""

        return {row[0] for row in self.conn.execute("SELECT customer_gid FROM month_writes WHERE op = 'fill' AND state = ?", (state,))}

    def customers_filled(self) -> set[str]:
        """Customers never to fill again: a fill landed, or may have before a
        person saved the field (``other_value_found``)."""

        return self.customers_with(DONE) | {row[0] for row in self.conn.execute(
            "SELECT customer_gid FROM month_writes WHERE op = 'fill' AND code = ?", (OTHER_VALUE,))}

    def undoable(self) -> list[sqlite3.Row]:
        """Fills that landed, or may have, and were not removed since."""

        return self.conn.execute(
            "SELECT * FROM month_writes f WHERE op = 'fill' AND state IN ('DONE', 'INTENT', 'UNCERTAIN') AND NOT EXISTS "
            "(SELECT 1 FROM month_writes r WHERE r.fill_id = f.write_id AND r.state = 'DONE') ORDER BY rowid").fetchall()

    def writes_since(self, since: datetime) -> int:
        """Every send of the period, fills and removals, whatever came of it."""

        return self.conn.execute("SELECT COUNT(*) FROM month_writes WHERE created_at >= ?", (dl.ts(since),)).fetchone()[0]

    def status(self) -> dict[str, Any]:
        writes = {f"{row[0]}:{row[1]}": row[2] for row in self.conn.execute("SELECT op, state, COUNT(*) FROM month_writes GROUP BY op, state")}
        return {"status": "ok", "command": "status", "month_writes": writes, "open_writes": len(self.open_writes()),
                "runs": self.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], "stop_file_present": (self.root / STOP_FILE).exists()}


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class PlannedWrite:
    gid: str
    member_no: str
    month: str
    fill: sqlite3.Row | None = None  # the fill an undo removes


def is_ours(reading: FieldReading, fill: Mapping[str, Any]) -> bool:
    """Exactly the field this fill wrote: any later save by anyone, also of
    the same month, changes the updated time and makes it theirs."""

    return (reading.is_month(fill["month"]) and dl.ts(reading.created_at) == fill["field_created_at"]
            and dl.ts(reading.updated_at) == fill["field_updated_at"])


_RUN_RE = re.compile(r"^run-[0-9a-f]{32}\Z")
_REF_RE = re.compile(r"^c-[0-9a-f]{20}\Z")


class FillEngine:
    """One bounded call. ``shopify``: ``verify_session``, ``fields``,
    ``set_month``, ``delete_month``. ``ac2``: ``member_scan`` (``run`` only)."""

    def __init__(self, config: FillConfig, ledger: FillLedger, *, shopify: Any, ac2: Any):
        self.config = config
        self.ledger = ledger
        self.shopify = shopify
        self.ac2 = ac2
        self.summary = mt.RunSummary("")

    # -- the three commands ---------------------------------------------------
    def run(self, *, apply: bool = False, limit: int | None = None) -> dict[str, Any]:
        if apply and not self.config.fill_write_enabled:
            raise dl.DirectLocalError("birthday_fill_write_disabled")
        cap = self._call_cap(limit)
        self.ledger.check_binding(self.config)
        links, voided = read_links(self.config)
        return self._call("run", "apply" if apply else "dry_run", lambda run_id: self._run(run_id, links, voided, apply, cap))

    def settle(self) -> dict[str, Any]:
        """Settles open writes by reading; sends nothing."""

        self.ledger.check_binding(self.config)

        def body(_run_id: str) -> None:
            for gid in sorted(self._settle(), key=mt.customer_number):
                self.summary.alert("write_unresolved", self.ledger.ref("c", gid))
        return self._call("settle", "read_only", body)

    def undo(self, *, apply: bool = False, limit: int | None = None, run: str | None = None, ref: str | None = None) -> dict[str, Any]:
        """Removes months this tool wrote: all of them, those of one ``run``,
        or one customer's (``ref``). Reads no AutoCount."""

        if apply and not self.config.undo_write_enabled:
            raise dl.DirectLocalError("birthday_undo_write_disabled")
        if (run is not None and ref is not None) or (run is not None and not _RUN_RE.fullmatch(run)) or (ref is not None and not _REF_RE.fullmatch(ref)):
            raise dl.DirectLocalError("birthday_undo_selector_invalid")
        cap = self._call_cap(limit)
        self.ledger.check_binding(self.config)
        links, _voided = read_links(self.config)
        fills = [f for f in self.ledger.undoable() if (run is None or f["run_id"] == run)
                 and (ref is None or self.ledger.ref("c", f["customer_gid"]) == ref)]
        return self._call("undo", "apply" if apply else "dry_run", lambda run_id: self._undo(run_id, links, fills, apply, cap))

    # -- shared ----------------------------------------------------------------
    def _call_cap(self, limit: int | None) -> int:
        """``--max`` only ever lowers the configured cap."""

        if limit is not None and limit < 1:
            raise dl.DirectLocalError("birthday_max_invalid")
        return self.config.max_writes_per_call if limit is None else min(limit, self.config.max_writes_per_call)

    def _call(self, command: str, mode: str, body: Callable[[str], None]) -> dict[str, Any]:
        self.shopify.verify_session(store_gid=self.config.base.shopify.store_gid)
        run_id = self.ledger.start_run(f"{command}:{mode}")
        self.summary = summary = mt.RunSummary(command)
        try:
            body(run_id)
        except dl.DirectLocalError as exc:
            self._stop(exc.code)
        result = {"status": "ok", "command": command, "mode": mode, "run_id": run_id, "counts": dict(sorted(summary.counts.items())),
                  "alerts": list(summary.alerts), "refs": list(summary.refs), "stopped": summary.stopped}
        self.ledger.finish_run(run_id, result)
        return result

    def _stop(self, code: str) -> None:
        self.summary.stopped = code
        self.summary.flag(code)

    def _settle(self) -> set[str]:
        """Each open write against the field as it is now. Returns the
        customers still open: not there yet, but young enough to land."""

        rows = self.ledger.open_writes()
        readings = self.shopify.fields({row["customer_gid"] for row in rows}) if rows else {}
        still_open: set[str] = set()
        for row in rows:
            reading = readings[row["customer_gid"]]
            sent = dl.parse_ts(row["created_at"])
            may_land = self.ledger.now() - sent < SETTLE_AFTER
            seen = None
            if row["field_created_at"] is not None:
                # Shopify's answer proved this fill and only our read back
                # failed: the times of that answer stay the ones that are ours.
                state, code = DONE, "proven_by_answer"
            elif reading is None:
                state, code = NOT_WRITTEN, "customer_not_found"
            elif row["op"] == "fill":
                if not reading.exists:
                    state, code = (None if may_land else NOT_WRITTEN), "resolved_by_read"
                elif (reading.is_month(row["month"]) and abs(reading.created_at - sent) <= SETTLE_AFTER
                      and reading.updated_at == reading.created_at):
                    state, code, seen = DONE, "resolved_by_read", reading
                else:  # typed by someone else, or saved again since: theirs
                    state, code = NOT_WRITTEN, OTHER_VALUE
            elif reading.exists and is_ours(reading, self.ledger.fill_row(row["fill_id"])):
                state, code = (None if may_land else NOT_WRITTEN), "resolved_by_read"
            else:
                state, code = DONE, "resolved_by_read"  # our value is gone
            if state is None:
                still_open.add(row["customer_gid"])
                continue
            self.ledger.set_outcome(row["write_id"], state, code, seen)
            if code == OTHER_VALUE:  # a person may have to look, so with the customer
                self.summary.count("write_settled_other_value", self.ledger.ref("c", row["customer_gid"]), row["member_no"])
            else:
                self.summary.count("write_settled_done" if state == DONE else "write_settled_not_written")
        return still_open

    def _send(self, run_id: str, plans: list[PlannedWrite], cap: int, write: Callable[[str, PlannedWrite], None]) -> None:
        """The caps, the stop file before each write, then ``write``, which
        may stop the call."""

        hour_left = max(0, self.config.max_writes_per_hour - self.ledger.writes_since(self.ledger.now() - timedelta(hours=1)))
        allowed = min(cap, hour_left)
        if len(plans) > allowed:
            self.summary.counts["not_sent_hour_cap" if hour_left < cap else "not_sent_call_cap"] = len(plans) - allowed
        for plan in plans[:allowed]:
            if (self.ledger.root / STOP_FILE).exists():
                self._stop("stop_file_present")
            else:
                write(run_id, plan)
            if self.summary.stopped is not None:
                return

    def _record(self, write_id: str, plan: PlannedWrite, state: str, code: str | None, written: FieldReading | None = None) -> None:
        """An answer other than DONE: recorded, and the call stops, except
        when Shopify kept a value typed after our read. ``written``: the field
        as Shopify's answer gave it, when only our read back failed."""

        self.ledger.set_outcome(write_id, state, code, written)
        if code == TYPED_MEANWHILE:
            self.summary.count(TYPED_MEANWHILE, self.ledger.ref("c", plan.gid), plan.member_no)
            return
        stop = "write_uncertain" if state == UNCERTAIN else code
        self.summary.alert(stop, self.ledger.ref("c", plan.gid), plan.member_no)
        self.summary.stopped = stop

    def _read_back(self, gid: str) -> tuple[bool, FieldReading | None]:
        try:
            return True, self.shopify.fields([gid])[gid]
        except dl.DirectLocalError:
            return False, None

    # -- run ---------------------------------------------------------------------
    def _run(self, run_id: str, links: mt.LinkSet, voided: set[str], apply: bool, cap: int) -> None:
        still_open = self._settle() if apply else {row["customer_gid"] for row in self.ledger.open_writes()}
        members = scan_members(self.ac2)
        today = mt.sg_today(self.ledger.now())
        readings = self.shopify.fields(links.basis)
        filled, rejected = self.ledger.customers_filled(), self.ledger.customers_with(REJECTED)
        plans: list[PlannedWrite] = []
        customers = set(links.basis) | set(links.conflicts) | voided | still_open
        self.summary.counts["linked_customers"] = len(customers)
        for gid in sorted(customers, key=mt.customer_number):
            ref = self.ledger.ref("c", gid)
            if gid in still_open:
                self.summary.alert("write_unresolved", ref)
                continue
            if gid not in links.basis:
                self.summary.count(links.conflicts.get(gid, "link_voided_or_undone"), ref)
                continue
            member_no = links.basis[gid][0]
            code, month = self._classify(readings[gid], members.get(sync.member_no_key(member_no), []), today, gid in filled, gid in rejected)
            if month is not None:
                plans.append(PlannedWrite(gid, member_no, month))
            # A ref only where a person may want to look.
            self.summary.count(code, None if code in ("would_fill", "month_present", "member_not_member", "member_expired") else ref, member_no)
        if apply:
            self._send(run_id, plans, cap, self._fill_one)

    @staticmethod
    def _classify(reading: FieldReading | None, members: list[sync.Ac2Member], today: date, filled: bool, rejected: bool) -> tuple[str, str | None]:
        """The plan's state table for one cleanly linked customer."""

        if reading is None:
            return "customer_not_found", None
        if reading.exists:
            return "month_present", None  # any value at all: never changed
        verdict = member_code(members, today)
        if verdict != "member_active":
            return verdict, None
        month, code = fill_month(members[0].dob)
        if month is None:
            return code, None
        if filled:  # undone, or cleared by a person since: never put back
            return "held_filled_before", None
        if rejected:
            return "held_rejected", None
        return "would_fill", month

    def _fill_one(self, run_id: str, plan: PlannedWrite) -> None:
        write_id = self.ledger.add_intent(run_id=run_id, customer_gid=plan.gid, member_no=plan.member_no, op="fill", month=plan.month, fill_id=None)
        state, code, written = self.shopify.set_month(plan.gid, plan.month)
        if state != DONE:
            self._record(write_id, plan, state, code)
            return
        read, now = self._read_back(plan.gid)
        if not read:
            self._record(write_id, plan, UNCERTAIN, "read_back_failed", written)
            return
        ref = self.ledger.ref("c", plan.gid)
        if now != written:
            # Ours landed, then someone saved over it (the same month too): it is
            # theirs now, and a person looks before the next write.
            self.ledger.set_outcome(write_id, DONE, "read_back_mismatch", written)
            self.summary.alert("read_back_mismatch", ref, plan.member_no)
            self.summary.stopped = "read_back_mismatch"
            return
        self.ledger.set_outcome(write_id, DONE, None, written)
        self.summary.count("filled", ref, plan.member_no)

    # -- undo --------------------------------------------------------------------
    def _undo(self, run_id: str, links: mt.LinkSet, fills: list[sqlite3.Row], apply: bool, cap: int) -> None:
        if not fills:
            self.summary.count("undo_nothing_to_do")
            return
        still_open = {row["customer_gid"] for row in self.ledger.open_writes()}
        readings = self.shopify.fields({f["customer_gid"] for f in fills})
        plans: list[PlannedWrite] = []
        for fill in fills:
            gid, member_no = fill["customer_gid"], fill["member_no"]
            ref = self.ledger.ref("c", gid)
            basis = links.basis.get(gid)
            if gid in still_open:
                self.summary.alert("undo_refused_unsettled", ref, member_no)
            elif basis is None or sync.member_no_key(basis[0]) != sync.member_no_key(member_no):
                self.summary.count("undo_link_not_clean", ref, member_no)
            else:
                code = self._undo_code(readings[gid], fill)
                self.summary.count(code, ref, member_no)
                if code == "would_undo":
                    plans.append(PlannedWrite(gid, member_no, fill["month"], fill))
        if apply:
            self._send(run_id, plans, cap, self._undo_one)

    @staticmethod
    def _undo_code(reading: FieldReading | None, fill: sqlite3.Row) -> str:
        if reading is None:
            return "customer_not_found"
        if not reading.exists:
            return "undo_already_empty"
        return "would_undo" if is_ours(reading, fill) else "undo_value_changed"

    def _undo_one(self, run_id: str, plan: PlannedWrite) -> None:
        ref = self.ledger.ref("c", plan.gid)
        # Shopify's delete has no compare-and-set, so the field is read again
        # right before it.
        code = self._undo_code(self.shopify.fields([plan.gid])[plan.gid], plan.fill)
        if code != "would_undo":
            self.summary.count(code, ref, plan.member_no)
            return
        write_id = self.ledger.add_intent(run_id=run_id, customer_gid=plan.gid, member_no=plan.member_no, op="remove", month=plan.month,
                                          fill_id=plan.fill["write_id"])
        state, code = self.shopify.delete_month(plan.gid)
        if state != DONE:
            self._record(write_id, plan, state, code)
            return
        read, now = self._read_back(plan.gid)
        if not read or (now is not None and now.exists and is_ours(now, plan.fill)):
            self._record(write_id, plan, UNCERTAIN, "read_back_failed")
            return
        self.ledger.set_outcome(write_id, DONE, None)
        self.summary.count("undone", ref, plan.member_no)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _emit(value: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def build_real_engine(config: FillConfig, ledger: FillLedger, *, environ: Mapping[str, str], command: str, apply: bool) -> FillEngine:
    base, transport = config.base, direct.UrllibTransport()
    shopify = FillShopifyClient(
        fill_enabled=command == "run" and apply and config.fill_write_enabled,
        undo_enabled=command == "undo" and apply and config.undo_write_enabled,
        shop_domain=base.shopify.shop_domain, api_version=base.shopify.api_version,
        token_provider=mt.token_provider(base.shopify, environ, transport, dl.utc_now, root=ledger.root), transport=transport,
        timeout=base.http_timeout_seconds,
    )
    ac2 = None
    if command == "run":  # settle and undo need no AutoCount login
        env = None
        if base.ac2_credential_target is not None:
            env = sync.load_ac2_credential(base.ac2_credential_target, refused_user_ids=base.ac2_refused_user_ids).child_environment(environ)
        # The claims folder is required by the parent class and never used.
        ac2 = BirthdayReadBridgeClient(dl.default_bridge_command(), autocount_book=base.autocount_book, claims=ledger.root / "claims-unused", env=env)
    return FillEngine(config, ledger, shopify=shopify, ac2=ac2)


# Which options each command takes; any other one is refused, never ignored.
COMMANDS: dict[str, frozenset[str]] = {
    "check-config": frozenset(), "init": frozenset(), "status": frozenset(), "settle": frozenset(),
    "run": frozenset({"apply", "max"}), "undo": frozenset({"apply", "max", "all", "run", "ref"}),
}


def main(argv: list[str] | None = None, *, engine_factory: Callable[[FillConfig, FillLedger], FillEngine] | None = None,
         clock: Callable[[], datetime] = dl.utc_now) -> int:
    parser = argparse.ArgumentParser(description="#268: fill an empty Shopify birthday month from AutoCount (dry run unless --apply)")
    parser.add_argument("command", choices=tuple(COMMANDS))
    parser.add_argument("--config", required=True)
    parser.add_argument("--apply", action="store_true", help="run, undo: write to Shopify (its switch must be on too)")
    parser.add_argument("--max", type=int, help="run, undo: at most this many writes in this call (only lowers the setting)")
    parser.add_argument("--all", action="store_true", help="undo: every month this tool wrote")
    parser.add_argument("--run", help="undo: the months of one run (its run_id)")
    parser.add_argument("--ref", help="undo: one customer (its c- ref)")
    args = parser.parse_args(argv)
    try:
        given = {name for name in ("apply", "max", "all", "run", "ref") if getattr(args, name) not in (None, False)}
        if not given <= COMMANDS[args.command]:
            raise dl.DirectLocalError("birthday_option_not_for_command")
        if args.command == "undo" and len(given & {"all", "run", "ref"}) != 1:
            raise dl.DirectLocalError("birthday_undo_selector_invalid")
        config = load_config(args.config)
        if args.command == "check-config":
            _emit(config.summary())
            return 0
        # A write switch that is off is refused before any login, read or ledger write.
        if args.apply and not (config.fill_write_enabled if args.command == "run" else config.undo_write_enabled):
            raise dl.DirectLocalError("birthday_fill_write_disabled" if args.command == "run" else "birthday_undo_write_disabled")
        ledger = FillLedger(state_root(config), clock=clock)
        try:
            if args.command == "init":
                _emit(ledger.init_meta(config))
                return 0
            ledger.check_binding(config)
            if args.command == "status":
                _emit(ledger.status())
                return 0
            engine = engine_factory(config, ledger) if engine_factory else build_real_engine(
                config, ledger, environ=os.environ, command=args.command, apply=args.apply)
            if args.command == "run":
                result = engine.run(apply=args.apply, limit=args.max)
            elif args.command == "undo":
                result = engine.undo(apply=args.apply, limit=args.max, run=args.run, ref=args.ref)
            else:
                result = engine.settle()
            _emit(result)
            return 3 if result["alerts"] or result["stopped"] else 0
        finally:
            ledger.close()
    except dl.DirectLocalError as exc:
        _emit({"status": "refused", "code": exc.code})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
