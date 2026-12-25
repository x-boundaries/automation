"""AutoCount item probe (#546 slice A1), for the test book AED_TESTINGAPI only.

Creates ONE obviously fake stock item through AutoCount's own API and reports, as codes and field names, what
AutoCount does not document: which members take each product-sheet column (S to AJ) and the barcode, what a
second save of the same item code answers, which fields a new item needs, and whether an unused item can be
deleted. The item with only the needed fields comes first, so that a value AutoCount fills in by itself is told
apart from one that was sent. Exit 0 means every one of these has an answer that SQL confirms. The runbook is docs/autocount2-automation/item_create_runbook.md.

Commands (run by hand on the AutoCount server):
  check-config   read the settings; nothing else
  members        no login: the DLL hashes to pin and the item members this AutoCount build has
  run            a dry run: SQL reads only, no AutoCount login; names every problem at once
  run --write    the probe itself
  cleanup        the fake items still in the book; with --write, delete them (or make them inactive);
                 exit 0 only when none is left, not even an inactive one

Safety: the only book is AED_TESTINGAPI; sa and administrators are refused; the AutoCount DLLs must match
their pins; nothing is written without --write; a STOP file in the state folder ends a run before its next
AutoCount call. Every write goes through ac2_item_probe_bridge.ps1 and is read back by SQL, which only reads.
The login, pins, identity and refusal code is the AP poster's (../autocount-ap-poster).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "autocount-ap-poster"))

import xb_ap_poster as ap  # noqa: E402

SETTINGS_SCHEMA = "xb.item_probe.settings.v1"
RESULT_SCHEMA = "xb.item_probe.result.v1"
BOOK = ap.TEST_BOOK
# The AutoCount files whose hashes must be pinned. Must equal XbApAssemblies in the bridge, which loads them.
ASSEMBLIES = ("AutoCount.dll", "AutoCount.Stock.dll", "AutoCount.StockMaint.dll", "AutoCount.Accounting.dll")
REFUSED_USERS = ("sa", "admin")
# New to create the item; Edit so that an item AutoCount will not delete can still be made inactive.
NEEDED_RIGHTS = ("STK_ITEM_NEW", "STK_ITEM_EDIT")
SGT = timezone(timedelta(hours=8))
# Must equal the bridge's own pattern: no real item code looks like this, so nothing else can be touched.
ITEM_CODE_RE = re.compile(r"\AXBPROBE-[0-9]{14}\Z")
FAKE_NAME = "XB PROBE FAKE ITEM"


@dataclass(frozen=True)
class Field:
    """One value the probe sets: its product-sheet column (None for the barcode, which the sheet does not
    carry) and where AutoCount keeps it."""

    sheet: str | None
    table: str
    column: str


# In the sheet's order. The bridge holds the same names and tries the item members for each.
FIELDS: dict[str, Field] = {
    "ItemCode": Field("S", "Item", "ItemCode"),
    "Description": Field("T", "Item", "Description"),
    "Desc2": Field("U", "Item", "Desc2"),
    "ItemGroup": Field("V", "Item", "ItemGroup"),
    "ItemType": Field("W", "Item", "ItemType"),
    "ItemBrand": Field("X", "Item", "ItemBrand"),
    "ItemCategory": Field("Y", "Item", "ItemCategory"),
    "ItemClass": Field("Z", "Item", "ItemClass"),
    "LeadTime": Field("AA", "Item", "LeadTime"),
    "StockControl": Field("AB", "Item", "StockControl"),
    "UOM": Field("AC", "ItemUOM", "UOM"),
    "Rate": Field("AD", "ItemUOM", "Rate"),
    "Price": Field("AE", "ItemUOM", "Price"),
    "Cost": Field("AF", "ItemUOM", "Cost"),
    "UDF_StockColour": Field("AG", "Item", "UDF_StockColour"),
    "UDF_StockSize": Field("AH", "Item", "UDF_StockSize"),
    "UDF_StockGender": Field("AI", "Item", "UDF_StockGender"),
    "UDF_UOM_AutoSync": Field("AJ", "ItemUOM", "UDF_AutoSync"),
    "BarCode": Field(None, "ItemUOM", "BarCode"),
}
NUMBER_FIELDS = ("Rate", "Price", "Cost")
# A new item's base unit always has rate 1, so AutoCount's own value is enough for this one (and never a proof).
DEFAULT_IS_ENOUGH = ("Rate",)
MASTERS = ("ItemGroup", "ItemType", "ItemBrand", "ItemCategory", "ItemClass")
# AutoCount can fill these in by itself (it may reuse the last ones), so the full item gets another group, type
# and unit than the first item got. Only then does reading back what was sent prove the setter.
FILLED_IN = ("ItemGroup", "ItemType", "UOM")
# What a new item gets in columns the sheet does not carry: flags and short codes only.
DEFAULT_COLUMNS = ("CostingMethod", "IsActive", "Discontinued", "BackOrderControl", "AutoUOMConversion", "IsCalcBonusPoint", "HasSerialNo", "HasBatchNo",
                   "HasPromoter", "IsSalesItem", "IsPurchaseItem", "IsPOSItem", "IsRawMaterialItem", "IsFinishGoodsItem", "BaseUOM", "SalesUOM",
                   "PurchaseUOM", "ReportUOM")
# Tried in this order, each with everything before it, until AutoCount saves one.
REQUIRED_TRIES = (("ItemCode",), ("ItemCode", "Description"), ("ItemCode", "Description", "ItemGroup"),
                  ("ItemCode", "Description", "ItemGroup", "UOM", "Rate"))
# Fixed names for what an AutoCount refusal is about; its message never leaves the bridge.
HINTS = ("duplicate", "required", "too_long", "item_code", "item_group", "description", "uom", "barcode", "costing", "tax", "access_right", "in_use")
# A database that refuses a missing value answers with one of these types, not with AutoCount's own refusal.
NULL_REFUSALS = ("System.Data.SqlClient.SqlException", "System.Data.NoNullAllowedException")
SET_RE = re.compile(r"\A(?:(?:property|udf):[A-Za-z0-9_]{1,64}|no_member|read_only|refused)\Z")


class Stopped(Exception):
    """The STOP file is there."""


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    state_root: Path
    ac2: Mapping[str, Any]
    sql: Mapping[str, Any]
    book: str = BOOK
    live_ok: bool = False  # what the poster's Bridge reads; the probe has no live switch

    @property
    def pinned(self) -> bool:
        return set(self.ac2["assembly_pins"]) == set(ASSEMBLIES)


def parse_settings(value: Any) -> Settings:
    """Default-deny, with the AP poster's checks for the ac2 and sql blocks."""

    if not isinstance(value, dict) or set(value) - {"schema", "book", "state_root", "ac2", "sql"}:
        raise ap.PosterError("settings_keys_invalid")
    if value.get("schema") != SETTINGS_SCHEMA:
        raise ap.PosterError("settings_schema_invalid")
    if value.get("book") != BOOK:
        raise ap.PosterError("settings_book_not_allowed")
    state_root = Path(ap._text(value.get("state_root"), "settings_state_root_invalid"))
    ac2 = value.get("ac2")
    if isinstance(ac2, dict) and "expected_rights" in ac2:
        raise ap.PosterError("settings_ac2_keys_invalid")
    return Settings(state_root, ap.parse_ac2(ac2, ASSEMBLIES), ap.parse_sql(value.get("sql")))


def load_settings(path: str | Path) -> Settings:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ap.PosterError("settings_unreadable") from None
    return parse_settings(raw)


# --------------------------------------------------------------------------
# Reads (pinned SELECT texts only, on the poster's checked connection)
# --------------------------------------------------------------------------


def _columns(table: str) -> tuple[str, ...]:
    own = tuple(spec.column for spec in FIELDS.values() if spec.table == table)
    return own + tuple(c for c in DEFAULT_COLUMNS if c not in own) if table == "Item" else own


class ItemReader(ap.SqlReader):
    app = "xb_item_probe"
    required_columns = {"Item": _columns("Item"), "ItemUOM": ("ItemCode", *_columns("ItemUOM")), **{t: (t,) for t in MASTERS},
                        "UsersGroup": ("UserID", "UserGroupID"), "AccessRight": ("CmdID", "UserID")}
    texts = {
        **{name: ap.SQL[name] for name in ("identity", "user_admin", "user_rights")},
        "columns": "SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME IN (%s)"
                   % ", ".join("'%s'" % t for t in ("Item", "ItemUOM", *MASTERS, "UsersGroup", "AccessRight")),
        "item": "SELECT %s FROM Item WHERE ItemCode = ?" % ", ".join(_columns("Item")),
        "units": "SELECT %s FROM ItemUOM WHERE ItemCode = ?" % ", ".join(_columns("ItemUOM")),
        "in_use": ("SELECT (SELECT COUNT(*) FROM Item WHERE ItemCode = ?) + (SELECT COUNT(*) FROM ItemUOM WHERE ItemCode = ?) "
                   "+ (SELECT COUNT(*) FROM ItemUOM WHERE BarCode IN (?, ?)) AS n"),
        "probe_items": "SELECT ItemCode AS code, IsActive AS active FROM Item WHERE ItemCode LIKE 'XBPROBE-%' ORDER BY ItemCode",
        "unit_rows": ("SELECT DISTINCT ItemCode AS code FROM ItemUOM WHERE ItemCode LIKE 'XBPROBE-%' AND ItemCode NOT IN (SELECT ItemCode FROM Item) "
                      "ORDER BY ItemCode"),
        **{"codes_" + n: f"SELECT MIN({n}) AS low, MAX({n}) AS high FROM {t} WHERE {n} <> ''" for n, t in (*((t, t) for t in MASTERS), ("UOM", "ItemUOM"))},
    }

    def item(self, code: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return self._rows("item", code), self._rows("units", code)

    def in_use(self, code: str, barcodes: tuple[str, str]) -> bool:
        return int(self._rows("in_use", code, code, *barcodes)[0]["n"]) > 0

    def probe_items(self) -> dict[str, bool]:
        """The probe's own items in the book: code -> still active."""
        return {str(r["code"]): _flag(r["active"]) != "F" for r in self._rows("probe_items") if ITEM_CODE_RE.match(str(r["code"]))}

    def unit_rows(self) -> list[str]:
        """The probe's own codes that have a unit row but no item any more."""
        return [str(r["code"]) for r in self._rows("unit_rows") if ITEM_CODE_RE.match(str(r["code"]))]

    def codes(self) -> dict[str, tuple[str, ...]]:
        """The first and last code of each master table and of the units in use, once when they are the same.
        AutoCount takes no other master codes. Used, never shown."""
        rows = {n: self._rows("codes_" + n)[0] for n in (*MASTERS, "UOM")}
        found = {n: (str(r["low"]), str(r["high"])) for n, r in rows.items() if r["low"] not in (None, "")}
        return {n: pair[:1] if _key(pair[0]) == _key(pair[1]) else pair for n, pair in found.items()}


def _flag(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _key(value: Any) -> str:
    """A code as AutoCount's database compares it: capitals and a blank at the end make no difference."""
    return str(value if value is not None else "").rstrip(" ").casefold()


# --------------------------------------------------------------------------
# The bridge (the only path that writes)
# --------------------------------------------------------------------------


def clean_refusal(raw: Any) -> dict[str, str] | None:
    """A refusal as the result keeps it: a fixed code, type and call names and hint names. Nothing else."""

    if not isinstance(raw, Mapping):
        return None
    code = raw.get("code")
    out = {"code": code if isinstance(code, str) and ap.BRIDGE_CODE_RE.match(code) else "bridge_failed"}
    out.update(ap.bridge_detail({k: v for k, v in raw.items() if k != "refusal_hints"}))
    hints = raw.get("hints")
    if isinstance(hints, str) and (hints == "none" or set(hints.split(",")) <= set(HINTS)):
        out["hints"] = hints
    return out


class ItemBridge(ap.Bridge):
    """ac2_item_probe_bridge.ps1, one operation per process, called the way the AP poster calls its own."""

    def __init__(self, settings: Settings, credential: ap.Ac2Credential | None, **kw: Any):
        kw.setdefault("script", Path(__file__).resolve().parent / "ac2_item_probe_bridge.ps1")
        super().__init__(settings, credential, **kw)  # type: ignore[arg-type]

    def run(self, operation: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        deadline = datetime.now(timezone.utc) + timedelta(seconds=self.settings.ac2["bridge_timeout_seconds"])
        try:
            return self._call(operation, "fence-" + secrets.token_hex(16), deadline, payload, self.settings.state_root / "claims")
        except ap.BridgeOutcomeUnknown as exc:
            return {"error": "bridge_no_answer", **(exc.detail or {})}


# --------------------------------------------------------------------------
# The probe
# --------------------------------------------------------------------------


def _matches(name: str, found: Any, wanted: str) -> bool:
    if found is None:
        return False
    if name in NUMBER_FIELDS:
        try:
            return Decimal(str(found)) == Decimal(wanted)
        except InvalidOperation:
            return False
    # As AutoCount's database compares: a blank at the end makes no difference, one at the start is another code.
    return str(found).rstrip(" ") == wanted.rstrip(" ")


def _cell(name: str, item: Mapping[str, Any], unit: Mapping[str, Any]) -> Any:
    spec = FIELDS[name]
    return (item if spec.table == "Item" else unit).get(spec.column)


class Report:
    """The result file, rewritten after every step, so a run that dies still names the item it left."""

    def __init__(self, settings: Settings, mode: str, now: datetime, name: str):
        self.path = settings.state_root / "results" / f"{name}_{now:%Y%m%d%H%M%S}.json"
        self.value: dict[str, Any] = {"schema": RESULT_SCHEMA, "book": settings.book, "mode": mode, "at": now.isoformat(timespec="seconds"),
                                      "result": "running", "ok": False}

    def save(self, **changes: Any) -> None:
        self.value.update(changes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.value, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, self.path)


class ItemProbe:
    def __init__(self, settings: Settings, reader: ItemReader, credential: Callable[[], ap.Ac2Credential], bridge_factory: Callable[..., Any],
                 clock: Callable[[], datetime]):
        self.settings, self.reader, self.clock = settings, reader, clock
        self._credential, self._bridge_factory = credential, bridge_factory
        self._bridge: Any = None

    # guards -------------------------------------------------------------

    def check_stop(self) -> None:
        if (self.settings.state_root / "STOP").exists():
            raise Stopped()

    def _login_problems(self) -> list[str]:
        """Refuses sa and administrators outright; returns what else would stop a write."""

        user = self._credential().user_id  # refuses sa
        if user.casefold() in REFUSED_USERS:
            raise ap.PosterError("ac2_user_refused")
        if self.reader.user_is_admin(user):
            raise ap.PosterError("ac2_user_is_admins_member")
        held = {r.upper() for r in self.reader.user_rights(user)}
        problems = [] if self.settings.pinned else ["assembly_pins_required"]
        return problems + ["ac2_right_missing:" + r for r in NEEDED_RIGHTS if r not in held]

    def _call(self, operation: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        self.check_stop()
        if self._bridge is None:
            self._bridge = self._bridge_factory(self.settings, self._credential())
        answer = self._bridge.run(operation, {"book": self.settings.book, **payload})
        if "error" in answer:
            error = ap.LOGIN_REFUSED if ap.is_login_refusal(answer) else answer["error"]
            return {**{k: v for k, v in answer.items() if k in ("stage", "exit_code", "last_step")}, **ap.bridge_detail(answer), "error": error}
        return answer

    # commands -----------------------------------------------------------

    def run(self, write: bool) -> tuple[int, dict[str, Any]]:
        now = self.clock().astimezone(SGT)
        code = f"XBPROBE-{now:%Y%m%d%H%M%S}"
        report = Report(self.settings, "write" if write else "dry_run", now, "item_probe")
        missing = self.reader.missing_columns()
        if missing:
            report.save(result="refused", problems=["columns_missing"], missing_columns=missing, item_left="none")
            return ap.EXIT_ATTENTION, report.value
        problems = self._login_problems()
        if any(self.reader.probe_items().values()):
            problems.append("probe_item_left_over")
        codes = self.reader.codes()
        problems += ["master_code_missing:" + n for n in (*MASTERS, "UOM") if n not in codes]
        problems += ["second_code_missing:" + n for n in FILLED_IN if len(codes.get(n, ())) == 1]
        first = {n: found[0] for n, found in codes.items()}
        if self.reader.in_use(code, (self.fake_fields(code, first)["BarCode"], self.fake_fields(code, first, second=True)["BarCode"])):
            problems.append("item_code_in_use")
        if problems or not write:
            report.save(result="refused" if write else "dry_run", ok=not problems, problems=problems, would_set=list(FIELDS), item_left="none")
            return (ap.EXIT_ATTENTION if problems else ap.EXIT_OK), report.value
        report.save(item_code=code, item_left="unknown", facts={})
        try:
            self._probe(report, code, codes)
        except Stopped:
            report.save(result="stopped")
            return ap.EXIT_STOPPED, report.value
        facts = report.value["facts"]
        # Every question has its answer, the call and SQL agree on it, and nothing is left behind.
        ok = (facts["required_fields"]["outcome"] == "accepted" and self._deleted(facts["cleanup_after_required"])
              and facts["create"] == {"saved": True} and not facts["not_proved"] and facts["duplicate"]["outcome"] == "refused"
              and self._deleted(facts["cleanup"]) and report.value["item_left"] == "none")
        report.save(result="done", ok=ok)
        return (ap.EXIT_OK if ok else ap.EXIT_ATTENTION), report.value

    def cleanup(self, write: bool) -> tuple[int, dict[str, Any]]:
        report = Report(self.settings, "write" if write else "dry_run", self.clock().astimezone(SGT), "item_cleanup")
        problems = self._login_problems()
        items = self.reader.probe_items()
        unit_rows = self.reader.unit_rows()  # shown, never touched: no AutoCount call removes a unit row without its item
        if not write or problems:
            ok = not problems and not items and not unit_rows
            states = {code: "active" if active else "inactive" for code, active in items.items()}
            report.save(result="refused" if write else "dry_run", ok=ok, problems=problems, items=states, unit_rows=unit_rows)
            return (ap.EXIT_OK if ok else ap.EXIT_ATTENTION), report.value
        left: dict[str, str] = {}
        detail: dict[str, Any] = {}
        try:
            for code in items:
                left[code] = "unknown"
                detail[code], left[code] = self._clean(code)
                report.save(left=left, cleanup=detail)
        except Stopped:
            report.save(result="stopped", left=left, cleanup=detail)
            return ap.EXIT_STOPPED, report.value
        unit_rows = self.reader.unit_rows()
        ok = all(self._deleted(done) for done in detail.values()) and not unit_rows
        report.save(result="done", ok=ok, left=left, unit_rows=unit_rows, cleanup=detail)
        return (ap.EXIT_OK if ok else ap.EXIT_ATTENTION), report.value

    # steps --------------------------------------------------------------

    @staticmethod
    def fake_fields(code: str, codes: Mapping[str, str], second: bool = False) -> dict[str, str]:
        # `codes`: a master code each and a unit, all from the book itself.
        # The second save has its own barcode, so that a refusal can only be about the item code.
        # StockControl is F because a new item starts with T, which would read back even if the setter did nothing.
        values = {
            "ItemCode": code, "Description": FAKE_NAME + (" SECOND SAVE" if second else ""), "Desc2": "Made by the item probe, safe to delete",
            **{n: codes.get(n, "") for n in (*MASTERS, "UOM")}, "LeadTime": "PROBE", "StockControl": "F", "Rate": "1", "Price": "12.34", "Cost": "5.67",
            "UDF_StockColour": "ProbeColour", "UDF_StockSize": "ProbeSize", "UDF_StockGender": "ProbeGender", "UDF_UOM_AutoSync": "T",
            "BarCode": "XBPBAR-" + code[-14:] + ("-2" if second else ""),
        }
        return {name: values[name] for name in FIELDS}

    def _probe(self, report: Report, code: str, codes: Mapping[str, tuple[str, ...]]) -> None:
        facts = report.value["facts"]
        facts.update(required_fields={"outcome": "not_tried"}, create={}, fields={}, not_proved=list(FIELDS), duplicate={"outcome": "not_tried"})

        fields = self.fake_fields(code, {n: found[0] for n, found in codes.items()})
        answer = self._call("required", {"item_code": code, "fields": fields, "tries": [list(t) for t in REQUIRED_TRIES]})
        items, units = self.reader.item(code)
        required = facts["required_fields"] = self._required(answer, items[0] if items else None, units[0] if units else {}, fields)
        left = "active" if items else self._gone(required["tries"][-1:], units)
        report.save(item_left=left)
        if items:
            facts["cleanup_after_required"], left = self._clean(code)
            report.save(item_left=left)
        if required["outcome"] not in ("accepted", "refused_unclear"):
            facts["create"] = {"saved": False, "reason": "own_values_unknown"}
        elif left != "none":
            facts["create"] = {"saved": False, "reason": "item_not_deleted"}
        else:
            # The same code again, and only now that the first item is gone: never two fake items.
            got = {n: _cell(n, items[0], units[0] if units else {}) for n in FIELDS}
            picks = {n: next(c for c in found if n not in FILLED_IN or _key(c) != _key(got[n])) for n, found in codes.items()}
            own = {n: value for n, value in got.items() if n not in required["tries"][-1]["fields"]}
            self._full_item(report, code, self.fake_fields(code, picks), own)
        report.save()

    def _full_item(self, report: Report, code: str, fields: dict[str, str], own: Mapping[str, Any]) -> None:
        """The item with every field, the same code once more, and the delete. `own`: what AutoCount filled in by
        itself in the first item."""

        facts = report.value["facts"]
        report.save(item_left="unknown")
        answer = self._call("create", {"item_code": code, "fields": fields})
        items, units = self.reader.item(code)
        facts["create"] = self._saved(answer, bool(items))
        if not items:
            report.save(item_left=self._gone(answer, units))
            return
        report.save(item_left="active")
        self._read_back(facts, answer.get("fields"), items[0], units, fields, own)
        report.save()

        if facts["create"] == {"saved": True}:
            second = self.fake_fields(code, fields, second=True)
            answer = self._call("duplicate", {"item_code": code, "fields": second})
            facts["duplicate"] = self._duplicate(answer, code, (items, units))
            report.save()

        facts["cleanup"], left = self._clean(code)
        report.save(item_left=left)

    @staticmethod
    def _saved(answer: Mapping[str, Any], in_book: bool) -> dict[str, Any]:
        """What the save answered, with SQL deciding whether the item is there."""

        out: dict[str, Any] = {"saved": in_book}
        if "error" in answer:
            out.update(answer)
        elif (answer.get("saved") is True) != in_book:
            out["error"] = "answer_and_book_differ"
        refusal = clean_refusal(answer.get("refusal"))
        if refusal:
            out["refusal"] = refusal
        return out

    @staticmethod
    def _read_back(facts: dict[str, Any], routes: Any, item: Mapping[str, Any], units: list[dict[str, Any]], fields: Mapping[str, str],
                   own: Mapping[str, Any]) -> None:
        """A field is proved when a member took it, it reads back the same and AutoCount did not fill in that same
        value by itself in the first item."""

        unit = units[0] if len(units) == 1 else {}
        routes = routes if isinstance(routes, Mapping) else {}
        proved: dict[str, Any] = {}
        for name in FIELDS:
            route = routes.get(name) if isinstance(routes.get(name), Mapping) else {}
            how = route.get("set") if isinstance(route.get("set"), str) and SET_RE.match(route["set"]) else "unknown"
            same = _matches(name, _cell(name, item, unit), fields[name])
            was_set = how.startswith(("property:", "udf:"))
            if same:
                outcome = "proved" if was_set and name not in DEFAULT_IS_ENOUGH and not _matches(name, own.get(name), fields[name]) else "default"
            else:
                outcome = "reads_back_different" if was_set else "not_set"
            proved[name] = {"outcome": outcome, "set": how}
            refusal = clean_refusal(route.get("refusal"))
            if refusal:
                proved[name]["refusal"] = refusal
        facts["fields"] = proved
        facts["not_proved"] = [n for n, p in proved.items() if p["outcome"] != "proved" and not (p["outcome"] == "default" and n in DEFAULT_IS_ENOUGH)]
        facts["unit_rows"] = len(units)
        # The unit sent is one of the book's own codes: named, not shown.
        facts["defaults"] = {c: "as_sent" if c.endswith("UOM") and _key(item[c]) == _key(fields["UOM"]) else
                             _flag(item[c]) if re.fullmatch(r"[A-Za-z0-9]{0,8}", _flag(item[c])) else "other" for c in DEFAULT_COLUMNS}

    @staticmethod
    def _gone(answer: Any, units: list[dict[str, Any]]) -> str:
        """What is left when SQL finds no item: "unknown" when the bridge says it saved one all the same."""

        said_saved = any(a.get("saved") is True for a in (answer if isinstance(answer, list) else [answer]))
        return "unit_row" if units else "unknown" if said_saved else "none"

    def _duplicate(self, answer: Mapping[str, Any], code: str, before: tuple[list[dict[str, Any]], list[dict[str, Any]]]) -> dict[str, Any]:
        items, units = self.reader.item(code)
        if "error" in answer:
            return {"outcome": "no_answer", **answer}
        changed = (items, units) != before
        if len(items) > 1:
            outcome = "second_item"
        elif answer.get("saved") is True:
            outcome = "saved_over_the_first" if changed else "saved_no_change"
        else:
            outcome = "refused_but_changed" if changed else "refused"
        refusal = clean_refusal(answer.get("refusal"))
        if outcome == "refused" and not self._about_the_code(refusal):
            outcome = "refused_unclear"
        return {"outcome": outcome, **({"refusal": refusal} if refusal else {})}

    @staticmethod
    def _hints(refusal: Mapping[str, str]) -> set[str]:
        return set(refusal.get("hints", "none").split(",")) - {"none"}

    @staticmethod
    def _about_the_code(refusal: Mapping[str, str] | None) -> bool:
        """AutoCount itself refused a duplicate, and named nothing but the item code."""

        if not refusal:
            return False
        hints = ItemProbe._hints(refusal)
        duplicate = refusal["code"] == "ac2_refused_duplicate" or (refusal["code"] == "ac2_refused_other" and "duplicate" in hints)
        return duplicate and hints <= {"duplicate", "item_code"}

    @staticmethod
    def _about_a_missing_field(refusal: Mapping[str, str] | None) -> bool:
        """A value is required, and nothing says the refusal is about something else. The hint "required" also
        matches "must not", so a right, a duplicate, a length or an item in use beside it is not this."""

        if not refusal:
            return False
        hints = ItemProbe._hints(refusal)
        said = refusal["code"] == "ac2_refused_other" or (refusal["code"] == "ac2_call_failed" and refusal.get("exception_type") in NULL_REFUSALS)
        return said and "required" in hints and not hints & {"duplicate", "too_long", "access_right", "in_use"}

    @staticmethod
    def _required(answer: Mapping[str, Any], item: Mapping[str, Any] | None, unit: Mapping[str, Any], fields: Mapping[str, str]) -> dict[str, Any]:
        """What the tries answered, with SQL deciding whether an item was saved and what it holds."""

        saved = item is not None
        if "error" in answer:
            return {"outcome": "no_answer", "saved": saved, "tries": [], **answer}
        tries, asked = [], True
        for wanted, got in zip(REQUIRED_TRIES, answer.get("tries") or []):
            refusal = clean_refusal(got.get("refusal"))
            asked = asked and list(got.get("fields") or ()) == list(wanted)
            tries.append({"fields": list(wanted), "saved": got.get("saved") is True, **({"refusal": refusal} if refusal else {})})
        out: dict[str, Any] = {"saved": saved, "tries": tries}
        # The tries stop at the first save, so only the last one can have saved, and without a save all were made.
        accepted = tries[-1]["fields"] if tries and tries[-1]["saved"] else None
        if not asked or any(t["saved"] for t in tries[:-1]) or (accepted is None and len(tries) != len(REQUIRED_TRIES)):
            return {"outcome": "answer_incomplete", **out}
        if (accepted is not None) != saved or not all(_matches(n, _cell(n, item or {}, unit), fields[n]) for n in accepted or ()):
            return {"outcome": "answer_and_book_differ", **out}
        if accepted is None:
            return {"outcome": "all_tries_refused", **out}
        # A shorter list was not enough only when AutoCount missed a field in it.
        if not all(ItemProbe._about_a_missing_field(t.get("refusal")) for t in tries[:-1]):
            return {"outcome": "refused_unclear", **out}
        return {"outcome": "accepted", "accepted_with": accepted, **out}

    @staticmethod
    def _deleted(done: Mapping[str, Any]) -> bool:
        """AutoCount said it deleted the item, and SQL agrees."""

        return done["delete"] == {"done": True}

    def _clean(self, code: str) -> tuple[dict[str, Any], str]:
        """Delete the fake item, else make it inactive. SQL says which it is now."""

        done: dict[str, Any] = {}
        for operation in ("delete", "inactivate"):
            answer = self._call(operation, {"item_code": code})
            items, units = self.reader.item(code)
            active = bool(items) and _flag(items[0]["IsActive"]) != "F"
            done[operation] = {"done": not active if operation == "inactivate" else not items}
            if "error" in answer:
                done[operation].update(answer)
            elif (answer.get("done") is True) != done[operation]["done"]:
                done[operation]["error"] = "answer_and_book_differ"
            refusal = clean_refusal(answer.get("refusal"))
            if refusal:
                done[operation]["refusal"] = refusal
            if not items:
                return done, "unit_row" if units else "none"
        return done, "active" if active else "inactive"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None, *, reader_factory: Callable[[Settings], ItemReader] = ItemReader, bridge_factory: Callable[..., Any] = ItemBridge,
         cred_read: Callable[[str], tuple[str, str] | None] | None = None, clock: Callable[[], datetime] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="xb_item_probe", description="Creates one fake stock item on the AutoCount test book. Dry run unless --write.")
    parser.add_argument("command", choices=("check-config", "members", "run", "cleanup"))
    parser.add_argument("--settings", required=True)
    parser.add_argument("--write", action="store_true", help="run and cleanup only: write to the test book")
    args = parser.parse_args(argv)
    now = clock or (lambda: datetime.now(SGT))

    def emit(code: int, value: Mapping[str, Any]) -> int:
        print(json.dumps(value))
        return code

    try:
        settings = load_settings(args.settings)
        if args.write and args.command not in ("run", "cleanup"):
            raise ap.PosterError("write_not_for_this_command")
    except ap.PosterError as exc:
        return emit(ap.EXIT_USAGE, {"ok": False, "error": exc.code})
    if args.command == "check-config":
        return emit(ap.EXIT_OK, {"ok": True, "book": settings.book, "assembly_pins": sorted(settings.ac2["assembly_pins"]), "pinned": settings.pinned})
    if args.command == "members":
        answer = bridge_factory(settings, None).probe()
        return emit(ap.EXIT_OK if answer.get("supported") is True else ap.EXIT_ATTENTION, answer)

    reader = reader_factory(settings)
    try:
        with ap.run_lock(settings.state_root):
            probe = ItemProbe(settings, reader, lambda: ap.load_credential(settings.ac2["credential_target"], cred_read), bridge_factory, now)
            probe.check_stop()
            return emit(*(probe.run if args.command == "run" else probe.cleanup)(args.write))
    except Stopped:
        return emit(ap.EXIT_STOPPED, {"ok": False, "result": "stopped"})
    except ap.PosterError as exc:
        locked = exc.code == "poster_already_running"
        return emit(ap.EXIT_LOCKED if locked else ap.EXIT_ATTENTION, {"ok": False, "error": "probe_already_running" if locked else exc.code})
    finally:
        reader.close()


if __name__ == "__main__":
    sys.exit(main())
