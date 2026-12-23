"""Match Shopee and Lazada statements with AutoCount, order by order, and list missing returns.

Offline and read only: it reads statement exports and the nightly AutoCount sales files, and writes
four private files into one local folder. It never contacts AutoCount, SiteGiant or Drive.

    python scripts/marketplace_match.py --settings S.json --out FOLDER \
        --autocount-read-on 2026-12-22 \
        --shopee income.xlsx [...] --lazada income.csv [...] --sales-lines sales_lines_2026-08.csv [...]

Every order ends as `matches` or with one named reason. An order whose difference no rule explains
to the exact cent fails the run and is named. A refund with no credit note is listed as:

- `Exact match`: the statement and the invoice agree to the cent, and the returned items are known;
- `Held`: something is not certain. The reason is given in plain words.

It only finds and lists. There is no posting step here, by the owner's decision.

How cents are compared: statements include GST, the sales files do not. AutoCount rounds each
document as a whole, so the statement total without GST must equal a single invoice exactly. An order
that also has a credit note may be off by the rounding of the second document; it is then named and held.

Exit codes: 0 every order has a reason, 1 at least one has none, 2 stopped and wrote nothing.
See docs/marketplace_returns.md.
"""

import argparse
import csv
import io
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import marketplace_statements as ms  # noqa: E402

MATCHES = "matches"
NOT_BOOKED = "return not booked"
REFUND_LINE = "refund already booked as a line"
REFUND_LINE_LATER = "refund booked as a line, a later refund is not"
CREDITED_KEPT = "return credited, fees kept by the platform"
CREDITED_PART = "return credited, fee refunds not booked"
CREDIT_EARLY = "credit note, return not on a statement yet"
NO_STATEMENT = "not on a statement yet"
NOT_IN_AC = "not in AutoCount"
CREDIT_ALONE = "credit note without an invoice"
NO_REASON = "no reason found"
REFUND = "refund"
LATER_REFUND = "refund after the payout"
FEE_GONE = "fees no longer on the invoice"
FEE_REFUND = "fee refund"
AFFILIATE_REFUND = "affiliate fee refund"
REBATE_REVERSAL = "LazCoins rebate reversal"
ROUNDING = "rounding between the invoice and its credit note"

EXACT, HELD = "Exact match", "Held"

GROUP_A = "A. Shopee full refund, nothing booked"
GROUP_C = "C. Shopee part refund, nothing booked"
GROUP_D = "D. Lazada part return, no credit note"
GROUP_E = "E. Lazada part return, credit note is for another item"
GROUP_L = "Lazada full return, no credit note"
GROUP_LATER = "Shopee refund after the payout, nothing booked"
GROUP_NEW = "Shopee order that lost its fees, not on a statement yet"

MAX_QUIET = timedelta(days=3)  # AutoCount has sales every day; a longer silence before the read day means old files

LUMP_NOTE = "Vouchers and LazCoins were booked as one line in August 2026; "
LUMP_FILLED = LUMP_NOTE + "fee_split.csv shows the split from the statement (a fill-in, AutoCount is unchanged)"
LUMP_NO_SPLIT = LUMP_NOTE + "the statement does not add up to that line, so no split is shown"

SALES_COLUMNS = (
    "doc_date", "doc_type", "doc_no", "mp_order_id", "channel", "platform", "item_code", "kind", "qty", "subtotal",
)
KINDS = ("product", "discount", "fee")
PLATFORM_KEYS = {
    "Shopee": {"refund_line_code", "affiliate_code", "bundle_code"},
    "Lazada": {"affiliate_code", "customer_shipping_code", "lump_fee_code", "lump_fee_until"},
}


class MatchError(Exception):
    """The inputs cannot be matched safely: stop and write nothing."""


@dataclass(frozen=True)
class Settings:
    created_from: date
    gst_percent: Decimal
    platforms: dict  # platform -> {setting: value}


def load_settings(raw):
    """AutoCount's item codes are private, so they come from a settings file, not from this repository."""
    try:
        if set(raw) - {"notes"} != {"created_from", "gst_percent", "platforms"} or set(raw["platforms"]) != set(PLATFORM_KEYS):
            raise ValueError
        platforms = {}
        for name, keys in PLATFORM_KEYS.items():
            values = raw["platforms"][name]
            if set(values) != keys or not all(isinstance(v, str) and v.strip() for v in values.values()):
                raise ValueError
            platforms[name] = {k: v.strip() for k, v in values.items()}
        platforms["Lazada"]["lump_fee_until"] = date.fromisoformat(platforms["Lazada"]["lump_fee_until"])
        gst = Decimal(str(raw["gst_percent"]))
        if not 0 <= gst < 100:
            raise ValueError
        return Settings(date.fromisoformat(raw["created_from"]), gst, platforms)
    except (AttributeError, InvalidOperation, KeyError, TypeError, ValueError):
        raise MatchError("the settings file is incomplete or has an unknown key; compare it with "
                         "config/marketplace_match.example.json") from None


# ---------------------------------------------------------------------------------------------
# AutoCount side


@dataclass(frozen=True)
class BookedLine:
    doc_type: str
    doc_no: str
    day: date
    kind: str
    code: str
    qty: int
    cents: int  # GST not included, signed (credit notes negative)


@dataclass
class Booked:
    """Everything AutoCount holds for one marketplace order."""

    lines: list = field(default_factory=list)

    def of(self, doc_type):
        return [l for l in self.lines if l.doc_type == doc_type]

    def total(self, doc_type=None):
        return sum(l.cents for l in self.lines if doc_type in (None, l.doc_type))

    def documents(self, doc_type):
        return sorted({l.doc_no for l in self.of(doc_type)})

    @property
    def invoice_day(self):
        return min((l.day for l in self.of("IV")), default=None)

    def has(self, code):
        return any(l.code == code for l in self.of("IV"))

    @property
    def bare(self):
        """The plugin took the fee lines off: only products (and their own bundle discount) are left."""
        return not any(l.kind == "fee" for l in self.of("IV"))

    @property
    def credited_whole(self):
        return bool(self.of("CN")) and self.total() == 0

    def units(self, doc_type):
        """Units per item, positive for invoices and for credit notes."""
        units = Counter()
        for l in self.of(doc_type):
            if l.kind == "product":
                units[l.code] += abs(l.qty)
        return units

    def product_cents(self, code):
        return sum(l.cents for l in self.of("IV") if l.kind == "product" and l.code == code)


@dataclass
class Extract:
    orders: dict  # (platform, order number) -> Booked
    newest: date


def read_sales_files(paths, platforms, created_from, read_on):
    """Read the nightly sales_lines_<month>.csv files.

    Every month from the start date to the day the files were read must be there. A credit note in a
    file that was left out would make a credited refund look open.
    """
    orders, days, seen = defaultdict(Booked), set(), set()
    for path in sorted(paths, key=lambda p: Path(p).name):
        name = Path(path).name
        months = set()
        try:
            with open(path, encoding="utf-8-sig", newline="") as handle:
                rows = csv.DictReader(handle)
                missing = [c for c in SALES_COLUMNS if c not in (rows.fieldnames or [])]
                if missing:
                    raise MatchError(f"{name}: missing columns {missing}")
                for n, row in enumerate(rows, 2):
                    day = _parse(date.fromisoformat, row["doc_date"], f"{name} row {n}", "doc_date")
                    days.add(day)
                    months.add((day.year, day.month))
                    if row["channel"] == "marketplace":
                        _add_line(orders, row, day, platforms, f"{name} row {n}")
        except (OSError, UnicodeDecodeError, csv.Error):
            raise MatchError(f"{name}: not a readable CSV file") from None
        if months & seen:
            raise MatchError(f"{name}: a month is in two sales files, so its lines would count twice")
        seen |= months
    if not days:
        raise MatchError("the AutoCount sales files are empty")
    newest = max(days)
    if newest > read_on:
        raise MatchError(f"the AutoCount sales files have lines dated after the day given as read ({read_on})")
    year, month = created_from.year, created_from.month
    while (year, month) <= (read_on.year, read_on.month):
        if (year, month) not in seen:
            raise MatchError(f"no AutoCount sales file for {year}-{month:02d}; a credit note in it would be missed")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    if newest < read_on - MAX_QUIET:
        raise MatchError(f"the newest AutoCount line is dated {newest}, too long before the day given as read ({read_on}); "
                         "this looks like an older copy")
    return Extract(dict(orders), newest)


def _add_line(orders, row, day, platforms, where):
    platform, number = row["platform"].strip(), row["mp_order_id"].strip()
    if platform not in platforms or row["doc_type"] not in ("IV", "CN") or row["kind"] not in KINDS or not number:
        raise MatchError(f"{where}: unexpected platform, document type, line kind or blank order number")
    qty = _parse(Decimal, row["qty"], where, "qty")
    cents = _parse(Decimal, row["subtotal"], where, "subtotal") * 100
    if qty != qty.to_integral_value() or cents != cents.to_integral_value():
        raise MatchError(f"{where}: a part unit or part of a cent cannot be matched")
    orders[(platform, number)].lines.append(BookedLine(
        row["doc_type"], row["doc_no"].strip(), day, row["kind"], row["item_code"].strip(), int(qty), int(cents)))


def _parse(kind, text, where, column):
    try:
        value = kind(text.strip())
        if isinstance(value, Decimal) and not value.is_finite():
            raise ValueError
        return value
    except (AttributeError, InvalidOperation, ValueError):
        raise MatchError(f"{where}: {column} is not readable") from None


# ---------------------------------------------------------------------------------------------
# Matching


@dataclass
class MissingReturn:
    """A refund with no credit note. `held` empty means it matches to the cent."""

    group: str
    held: list
    refund_day: object = None
    items: Counter = field(default_factory=Counter)
    refund: int = 0  # GST included
    kept: int = 0  # fees the platform kept on a fully refunded order, GST included


@dataclass
class Result:
    platform: str
    number: str
    booked: Booked
    reason: str
    gap: object = None  # AutoCount minus statement, cents without GST; None without a statement
    statement: object = None
    missing: Counter = field(default_factory=Counter)  # what AutoCount lacks: name -> cents with GST
    note: str = ""
    leftover: str = ""  # a small named rest that keeps a return from being an exact match
    fee_split: list = field(default_factory=list)  # (fee, cents with GST, cents without)
    missing_return: object = None


class Matcher:
    """Gives one order its reason. Holds only the settings; every method is a plain calculation."""

    def __init__(self, settings):
        self.settings = settings

    def ex(self, cents):
        return ms.ex_gst(cents, self.settings.gst_percent)

    def match(self, statement_orders, booked_orders):
        """Match every in-scope order of all platforms. Returns results in a fixed order."""
        results = []
        for key in sorted(set(statement_orders) | set(booked_orders)):
            order, booked = statement_orders.get(key), booked_orders.get(key, Booked())
            if order is None:
                result = self._without_statement(key, booked)
            else:
                result = self._shopee(order, booked) if key[0] == "Shopee" else self._lazada(order, booked)
                if result.reason != NO_STATEMENT:
                    result.statement = self.ex(order.total())
                    result.gap = booked.total() - result.statement
            results.append(result)
        self._hold_for_stray_credit_notes(results)
        return results

    @staticmethod
    def _hold_for_stray_credit_notes(results):
        """A credit note whose order has no invoice may be typed with a wrong order number.

        Every exact match it could belong to (same item, or no item named) is held, so that one
        refund is never credited twice.
        """
        for stray in (r for r in results if r.booked.of("CN") and not r.booked.of("IV")):
            items = stray.booked.units("CN")
            for r in results:
                m = r.missing_return
                if m and not m.held and r.platform == stray.platform and (not items or items & m.items):
                    m.held.append(f"a credit note on order ..{stray.number[-4:]}, which has no invoice, may belong to this order")

    # --- shared rules

    def _without_statement(self, key, booked):
        platform, number = key
        if not booked.of("IV"):
            return self._not_in_autocount(platform, number, booked, 0)
        if booked.total() == 0:
            return Result(platform, number, booked, MATCHES, note="Cancelled: invoice and credit note cancel out")
        result = Result(platform, number, booked, NO_STATEMENT)
        if platform == "Shopee" and booked.bare and not booked.of("CN"):
            result.missing_return = MissingReturn(
                GROUP_NEW, ["its fee lines are gone, so this looks like a full refund, but no statement shows it yet"])
        return result

    def _unbooked(self, order, booked):
        """Statement amounts AutoCount never books, or misses because they came after the invoice."""
        code = self.settings.platforms[order.platform]["affiliate_code"]
        booked_fee = booked.has(code)  # then only a later refund of the fee can be missing
        missing = Counter()
        for l in order.lines:
            if l.kind == ms.AFFILIATE and booked_fee:
                if l.name in ms.AFFILIATE_REFUNDS:
                    missing[AFFILIATE_REFUND] += l.cents
            elif l.kind not in (ms.SALE, ms.RETURN):
                missing[l.kind] += l.cents
        return missing

    def _still_missing(self, order, total, missing, fits, maybe=None):
        """Take out what AutoCount already holds, so that it is never booked twice.

        `maybe` names the amounts a credit note or refund line may already cover. The rebate and boost
        are always asked: they have no item code today but can get one at any time, even one another fee
        uses. So the total decides, not the code: what makes AutoCount fit the statement is booked.
        Returns None when nothing fits.
        """
        booked_here = {
            **(maybe or {}),
            ms.REBATE: sum(l.cents for l in order.lines if l.kind == ms.REBATE and l.name != ms.REBATE_REVERSAL),
            ms.BOOST: order.total(ms.BOOST),
        }
        kinds = [k for k, cents in booked_here.items() if cents]
        for n in range(len(kinds), -1, -1):
            for chosen in combinations(kinds, n):
                left = Counter(missing)
                for kind in chosen:
                    left[kind] -= booked_here[kind]
                if ms.REBATE in chosen:
                    left[REBATE_REVERSAL] = left.pop(ms.REBATE)
                if fits(total - self.ex(order.total() - sum(left.values()))):
                    return left
        return None

    def _finish(self, order, booked, missing, first=(), otherwise=None, maybe=None):
        """Name the order's reason, or say that none fits.

        `first` is ((name, reason), ...): the first name still missing gives the reason. If none is,
        it is `otherwise`, else the largest missing amount.
        """
        gap = booked.total() - self.ex(order.total())
        if gap == 0 and booked.of("CN"):
            return Result(order.platform, order.number, booked, MATCHES)
        for fits in (lambda rest: rest == 0, lambda rest: self._leftover(order, booked, rest)):
            left = self._still_missing(order, booked.total(), missing, fits, maybe)
            if left is not None:
                missing = left
                break
        missing = Counter({k: v for k, v in missing.items() if v})
        rest = booked.total() - self.ex(order.total() - sum(missing.values()))
        leftover = self._leftover(order, booked, rest)
        reason = next((why for name, why in first if name in missing), otherwise)
        if rest and not leftover:
            reason = NO_REASON
        elif reason is None:
            biggest = min(missing, key=lambda k: (-abs(missing[k]), k), default="")
            reason = MATCHES if gap == 0 else f"{biggest} not booked" if biggest else leftover
        if reason == MATCHES:
            missing = Counter()
        note = f"{_money(rest)} ex GST of {leftover}" if leftover else ""
        return Result(order.platform, order.number, booked, reason, missing=missing, note=note, leftover=leftover)

    def _leftover(self, order, booked, rest):
        """Name a rest that only an order with a part credit note can have. Empty when no rule fits."""
        if not rest or not booked.of("CN"):
            return ""
        if order.platform == "Lazada":
            code = self.settings.platforms["Lazada"]["customer_shipping_code"]
            on_statement = self.ex(sum(l.cents for l in order.named(ms.CUSTOMER_SHIPPING)))
            if sum(l.cents for l in booked.lines if l.code == code) - on_statement == rest:
                return "shipping paid by the customer for a cancelled item, still on the invoice"
        # AutoCount rounds each document by itself, so every extra document can add one cent.
        documents = len(booked.documents("IV")) + len(booked.documents("CN"))
        return ROUNDING if abs(rest) < documents else ""

    def _credited_whole(self, order, booked, returned_all):
        """Invoice and credit note cancel out, so whatever the statement still shows was kept or is to come."""
        if not returned_all:
            fits = self._still_missing(
                order, booked.total("IV"), self._unbooked(order, booked), lambda rest: rest == 0) is not None
            reason = CREDIT_EARLY if fits else NO_REASON
            return Result(order.platform, order.number, booked, reason)
        kept = Counter()
        for l in order.lines:
            kept[l.kind if l.kind not in (ms.SALE, ms.RETURN) else "fees kept"] += l.cents
        return self._finish(order, booked, kept, otherwise=CREDITED_KEPT)

    @staticmethod
    def _invoice_held(booked):
        held = []
        if len(booked.documents("IV")) > 1:
            held.append("the order has more than one invoice")
        return held

    # --- Shopee

    def _shopee(self, order, booked):
        price = sum(l.cents for l in order.named(ms.SHOPEE_PRICE))
        refund = -sum(l.cents for l in order.named(ms.SHOPEE_REFUND))
        later = -sum(l.cents for l in order.named(ms.SHOPEE_LATER_REFUND))
        if not booked.of("IV"):
            return self._not_in_autocount(order.platform, order.number, booked, order.total())
        if not order.named(ms.SHOPEE_PRICE):
            return self._shopee_not_paid_out(order, booked, later)
        if booked.credited_whole:
            return self._credited_whole(order, booked, price and refund + later == price)
        missing, maybe = self._unbooked(order, booked), {}
        on_invoice = booked.has(self.settings.platforms["Shopee"]["refund_line_code"])
        if on_invoice:
            # Hard stop: the refund is already on the invoice. Only one taken back later can be missing.
            maybe[LATER_REFUND] = -later
        else:
            if booked.bare:
                handling = missing[ms.HANDLING]
                missing = Counter({FEE_GONE: order.total() - price + refund + later - handling, ms.HANDLING: handling})
            missing[REFUND] = -refund
            if booked.of("CN"):
                maybe = {REFUND: -refund, LATER_REFUND: -later, FEE_GONE: missing[FEE_GONE]}
        missing[LATER_REFUND] = -later
        result = self._finish(
            order, booked, missing, ((REFUND, NOT_BOOKED), (LATER_REFUND, REFUND_LINE_LATER if on_invoice else NOT_BOOKED)),
            REFUND_LINE if on_invoice else None, maybe)
        if result.reason == NO_REASON and REFUND in result.missing and refund != price and not booked.bare:
            self._fees_worked_out_again(order, booked, price, result.missing, result)
        if REFUND in result.missing or LATER_REFUND in result.missing:
            result.missing_return = self._shopee_missing(order, booked, price, result)
        return result

    def _shopee_missing(self, order, booked, price, result):
        refund, later = -result.missing[REFUND], -result.missing[LATER_REFUND]
        full = refund == price
        held = self._invoice_held(booked)
        if refund and not full:
            held.append("the statement does not say which item came back")
        elif full and not booked.bare:
            held.append("the invoice still has its fee lines, so it may still change")
        elif full and booked.total() != self.ex(refund):
            held.append("the invoice total does not equal the refund to the cent")
        if later:
            held.append("Shopee took this back after the payout and does not name the item")
            if booked.has(self.settings.platforms["Shopee"]["refund_line_code"]):
                held.append("an earlier refund is already on the invoice as a line")
        if booked.of("CN"):
            held.append("part of the invoice already has a credit note")
        if result.reason == NO_REASON:
            held.append("the rest of the invoice does not match the statement to the cent")
        names = [n for n, cents in ((ms.SHOPEE_REFUND, refund), (ms.SHOPEE_LATER_REFUND, later)) if cents]
        return MissingReturn(
            GROUP_A if full else GROUP_C if refund else GROUP_LATER, held, min(l.day for n in names for l in order.named(n)),
            booked.units("IV") - booked.units("CN") if full else Counter(), refund + later, -order.total() if full else 0)

    def _shopee_not_paid_out(self, order, booked, later):
        """Shopee already lists an adjustment, but the sale itself is on none of the statements."""
        result = Result(order.platform, order.number, booked, NO_STATEMENT, missing=self._unbooked(order, booked))
        if later and not booked.credited_whole:
            result.missing_return = MissingReturn(
                GROUP_LATER, ["the sale is not on a statement yet, so only the refund is known"],
                min(l.day for l in order.named(ms.SHOPEE_LATER_REFUND)), refund=later)
        return result

    def _fees_worked_out_again(self, order, booked, price, missing, result):
        """After a part refund Shopee shows smaller fees; the invoice keeps the first ones.

        Accepted as the reason only when the sale price on the invoice still equals the statement exactly.
        """
        bundle = self.settings.platforms["Shopee"]["bundle_code"]
        sold = sum(l.cents for l in booked.of("IV") if l.kind == "product" or l.code == bundle)
        if sold == self.ex(price) and not booked.of("CN"):
            fees = booked.total() - self.ex(order.total() - sum(missing.values()))
            result.reason = NOT_BOOKED
            result.note = f"Shopee worked out its fees and voucher again after the refund ({_money(fees)} ex GST)"

    def _not_in_autocount(self, platform, number, booked, statement_total):
        if booked.of("CN"):
            return Result(platform, number, booked, CREDIT_ALONE,
                          note="Its order number may be mistyped. Exact matches it could belong to are held")
        if self.ex(statement_total):
            return Result(platform, number, booked, NOT_IN_AC)
        return Result(platform, number, booked, MATCHES, note="Not in AutoCount; the statement nets to zero")

    # --- Lazada

    def _lazada(self, order, booked):
        if not booked.of("IV"):
            return self._not_in_autocount(order.platform, order.number, booked, order.total())
        sold, returned = (Counter(l.sku for l in order.named(n)) for n in (ms.ITEM_SOLD, ms.ITEM_RETURNED))
        if booked.credited_whole:
            result = self._credited_whole(order, booked, returned and returned == sold)
        else:
            result = self._lazada_returns(order, booked, sold)
        self._lump(order, booked, result)
        return result

    @staticmethod
    def _split_returns(order, booked, sold):
        """Returned units that already have a credit note, oldest first, and those that have none."""
        invoiced, credited = booked.units("IV"), booked.units("CN")
        # A unit invoiced but never on the statement was cancelled before delivery; its credit note
        # does not cover a returned unit.
        left = Counter({s: n - max(0, invoiced[s] - sold[s]) for s, n in credited.items()})
        done, still_open = [], []
        for l in order.named(ms.ITEM_RETURNED):
            (done if left[l.sku] > 0 else still_open).append(l)
            left[l.sku] -= 1
        return done, still_open

    def _lazada_returns(self, order, booked, sold):
        done, still_open = self._split_returns(order, booked, sold)
        missing = self._unbooked(order, booked)
        after = sum(l.cents for l in order.lines if l.kind == ms.RETURN) - sum(l.cents for l in done)
        # The fees given back for a credited unit are missing by themselves, or are on its credit note.
        lines = {l.line_id for l in done} - {l.line_id for l in still_open}
        fees = after if not still_open else sum(
            l.cents for l in order.lines if l.kind == ms.RETURN and l.name != ms.ITEM_RETURNED and l.line_id in lines)
        missing[FEE_REFUND], missing[REFUND] = fees, after - fees
        if booked.bare:
            missing[FEE_GONE] = sum(l.cents for l in order.lines if l.kind == ms.SALE and l.name != ms.ITEM_SOLD)
        result = self._finish(
            order, booked, missing, ((REFUND, NOT_BOOKED), *([(FEE_REFUND, CREDITED_PART)] if done else [])),
            maybe={FEE_REFUND: fees, FEE_GONE: missing[FEE_GONE]} if done else None)
        if REFUND in result.missing:
            result.missing_return = self._lazada_missing(order, booked, done, still_open, sold, result)
        elif still_open:
            result.note = "The credit note names no returned item, but AutoCount equals the statement"
        return result

    def _lazada_missing(self, order, booked, done, still_open, sold, result):
        returns = order.named(ms.ITEM_RETURNED)
        items = Counter(l.sku for l in still_open)
        full = Counter(l.sku for l in returns) == sold
        held = self._invoice_held(booked)
        if full:
            held.append("the plugin credits full Lazada returns itself, so wait for its credit note")
        if booked.has(self.settings.platforms["Lazada"]["lump_fee_code"]):
            held.append("its vouchers and LazCoins were booked as one line in August, and those orders need their own OK")
        if booked.bare:
            held.append("the invoice has no fee lines, so the fees Lazada kept are missing too")
        invoiced = booked.units("IV")
        left = Counter()  # per order line: what it was sold for less what was refunded
        for l in order.named(ms.ITEM_SOLD) + returns:
            left[(l.line_id, l.sku)] += l.cents
        for sku in sorted(items):
            if not invoiced[sku]:
                held.append(f"returned item {sku} is not on the invoice")
                continue
            if invoiced[sku] != sold[sku]:
                held.append(f"the units of {sku} on the invoice and the statement differ")
            if any(l.sku == sku for l in done) and len({l.cents for l in returns if l.sku == sku}) > 1:
                held.append(f"units of {sku} were sold at different prices, and one already has a credit note")
            sold_cents = self.ex(sum(l.cents for l in order.named(ms.ITEM_SOLD) if l.sku == sku))
            off = abs(booked.product_cents(sku) - sold_cents)
            if off:
                held.append(f"the invoice line of {sku} is {_money(off)} away from the statement before GST")
        if any(left[(l.line_id, l.sku)] for l in returns if invoiced[l.sku]):
            held.append("the refund is not the price the item was sold at")
        if result.reason == NO_REASON:
            held.append("the rest of the invoice does not match the statement to the cent")
        elif result.leftover:
            held.append(f"there is also {result.leftover}")
        return MissingReturn(
            GROUP_L if full else GROUP_E if booked.of("CN") and not done else GROUP_D, held, min(l.day for l in still_open),
            items, -sum(l.cents for l in still_open))

    def _lump(self, order, booked, result):
        codes = self.settings.platforms["Lazada"]
        if not booked.has(codes["lump_fee_code"]) or booked.invoice_day > codes["lump_fee_until"]:
            return
        line = sum(l.cents for l in booked.of("IV") if l.code == codes["lump_fee_code"])
        split = {fee: sum(l.cents for l in order.named(fee)) for fee in sorted(ms.LUMP_FEES)}
        split = {fee: cents for fee, cents in split.items() if cents}
        filled = bool(split) and abs(self.ex(sum(split.values())) - line) <= 1  # AutoCount spreads a cent over its lines
        if filled:
            parts = {fee: self.ex(cents) for fee, cents in split.items()}
            parts[max(parts, key=lambda fee: abs(parts[fee]))] += line - sum(parts.values())
            result.fee_split = [(fee, split[fee], parts[fee]) for fee in split]
        result.note = "; ".join(filter(None, (LUMP_FILLED if filled else LUMP_NO_SPLIT, result.note)))


# ---------------------------------------------------------------------------------------------
# Output


def _money(cents):
    return "" if cents is None else f"{'-' if cents < 0 else ''}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def _csv(header, rows):
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\r\n").writerows([header, *rows])
    return out.getvalue().encode("utf-8-sig")


ORDER_COLUMNS = (
    "Platform", "Order number", "Invoice", "Invoice date", "Credit note", "Result", "AutoCount ex GST", "Statement ex GST",
    "AutoCount minus statement", "Missing in AutoCount", "Note",
)
RETURN_COLUMNS = (
    "Platform", "Order number", "Invoice", "Invoice date", "Group", "Decision", "Why held", "Refund date", "Returned items",
    "Refund incl GST", "Refund ex GST", "Fees kept by the platform incl GST", "AutoCount minus statement",
)
SPLIT_COLUMNS = ("Order number", "Invoice", "Fee", "Amount incl GST", "Amount ex GST")


class Report:
    """Turns results into the four files. Same inputs, same bytes: no clock, no file paths."""

    def __init__(self, results, matcher, facts):
        self.results, self.matcher, self.facts = results, matcher, facts

    @property
    def unexplained(self):
        return [r for r in self.results if r.reason == NO_REASON]

    @staticmethod
    def _invoice(r):
        return ", ".join(r.booked.documents("IV"))

    def files(self):
        listed = [r for r in self.results if r.missing_return]
        return {
            "orders.csv": _csv(ORDER_COLUMNS, map(self._order_row, self.results)),
            "returns_not_credited.csv": _csv(RETURN_COLUMNS, map(self._return_row, listed)),
            "fee_split.csv": _csv(SPLIT_COLUMNS, (
                (r.number, self._invoice(r), fee, _money(cents), _money(without))
                for r in self.results for fee, cents, without in r.fee_split)),
            "summary.json": (json.dumps(self.summary(), indent=2, sort_keys=True) + "\n").encode("utf-8"),
        }

    def _order_row(self, r):
        missing = "; ".join(f"{k} {'+' if v > 0 else ''}{_money(v)}" for k, v in sorted(r.missing.items()))
        return (
            r.platform, r.number, self._invoice(r), r.booked.invoice_day or "", ", ".join(r.booked.documents("CN")), r.reason,
            _money(r.booked.total()), _money(r.statement), _money(r.gap), missing, r.note)

    def _return_row(self, r):
        m = r.missing_return
        return (
            r.platform, r.number, self._invoice(r), r.booked.invoice_day, m.group, HELD if m.held else EXACT,
            "; ".join(m.held), m.refund_day or "", ", ".join(f"{sku} x{n}" for sku, n in sorted(m.items.items())),
            _money(m.refund) if m.refund else "", _money(self.matcher.ex(m.refund)) if m.refund else "",
            _money(m.kept) if m.kept else "", _money(r.gap))

    def summary(self):
        """Counts and dates only, so it can be shown where order details may not be."""
        listed = [r.missing_return for r in self.results if r.missing_return]
        groups = defaultdict(lambda: {EXACT: 0, HELD: 0})
        for m in listed:
            groups[m.group][HELD if m.held else EXACT] += 1
        return {
            "status": "unexplained" if self.unexplained else "ok",
            "results": dict(Counter(r.reason for r in self.results)),
            "returns_not_credited": {EXACT: sum(not m.held for m in listed), HELD: sum(bool(m.held) for m in listed)},
            "returns_by_group": dict(groups),
            **self.facts,
        }


def run(args):
    settings = load_settings(_read_json(args.settings))
    out = Path(args.out).resolve()
    if any((folder / ".git").exists() for folder in (out, *out.parents)):
        raise MatchError("the output folder is inside a Git checkout, which could publish real orders; choose a private local folder")
    read_on = _parse(date.fromisoformat, args.autocount_read_on, "--autocount-read-on", "the day")
    statements = []
    if args.shopee:
        statements.append(ms.read_shopee(args.shopee))
    if args.lazada:
        statements.append(ms.read_lazada(args.lazada))
    if not statements:
        raise MatchError("give at least one statement file (--shopee or --lazada)")
    platforms = {s.platform for s in statements}
    extract = read_sales_files(args.sales_lines, set(settings.platforms), settings.created_from, read_on)
    last = max(s.last for s in statements)
    if read_on < last:
        raise MatchError(f"the AutoCount sales files were read on {read_on}, older than the statement ({last}); "
                         "a later credit note would be missed")
    early = {(s.platform, n) for s in statements for n, o in s.orders.items() if o.created < settings.created_from}
    orders = {(s.platform, n): o for s in statements for n, o in s.orders.items() if (s.platform, n) not in early}
    booked = {k: b for k, b in extract.orders.items() if k[0] in platforms and k not in early}
    matcher = Matcher(settings)
    report = Report(matcher.match(orders, booked), matcher, {
        "statement_ends": {s.platform: s.last.isoformat() for s in statements},
        "autocount_read_on": read_on.isoformat(),
        "autocount_newest_line": extract.newest.isoformat(),
        "created_before_start": len(early),
        "statement_lines_without_an_order": sum(s.lines_without_order for s in statements),
    })
    _write(out, report.files())
    _print(report)
    return 1 if report.unexplained else 0


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise MatchError("the settings file cannot be read") from None


def _write(out, files):
    """Write all files beside their targets first, so a failed write never leaves a half-new set of names."""
    try:
        out.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (out / (name + ".new")).write_bytes(data)
        for name in files:
            (out / (name + ".new")).replace(out / name)
    except OSError as error:
        raise MatchError(f"cannot write the output folder ({error.__class__.__name__})") from None


def _print(report):
    summary = report.summary()
    for platform, last in summary["statement_ends"].items():
        print(f"{platform} statement to {last}")
    print(f"AutoCount read on {summary['autocount_read_on']}, newest line {summary['autocount_newest_line']}")
    print("Orders by result:")
    for reason, count in sorted(summary["results"].items()):
        print(f"  {count:5d}  {reason}")
    print("Refunds with no credit note:")
    for group, counts in sorted(summary["returns_by_group"].items()):
        print(f"  {counts[EXACT]:5d} exact, {counts[HELD]} held  {group}")
    for r in report.unexplained:
        print(f"No reason found: {r.platform} ..{r.number[-4:]} ({Report._invoice(r)})")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Match marketplace statements with AutoCount (offline, read only).")
    parser.add_argument("--settings", required=True, help="private settings file; see config/marketplace_match.example.json")
    parser.add_argument("--out", required=True, help="private local folder for the four result files")
    parser.add_argument("--shopee", nargs="+", default=[], help="Shopee income workbooks")
    parser.add_argument("--lazada", nargs="+", default=[], help="Lazada income reports, CSV or workbook")
    parser.add_argument("--sales-lines", nargs="+", required=True, help="nightly sales_lines_<month>.csv files")
    parser.add_argument("--autocount-read-on", required=True, metavar="YYYY-MM-DD",
                        help="the day the nightly files were made; its month must be among them")
    try:
        return run(parser.parse_args(argv))
    except (MatchError, ms.StatementError) as error:
        print(f"Stopped, nothing written: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
