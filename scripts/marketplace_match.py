"""Match Shopee and Lazada statements with AutoCount, order by order, and list missing returns.

Offline and read only: it reads statement exports and the nightly AutoCount sales files, and writes
four private files into one local folder. It never contacts AutoCount, SiteGiant or Drive.

    python scripts/marketplace_match.py --settings S.json --out FOLDER \
        --autocount-read-on 2026-12-22 --statements-to 2026-11-25 \
        --shopee income.xlsx [...] --lazada income.csv [...] --sales-lines sales_lines_2026-08.csv [...]

Every order ends as `matches` or with one named reason. An order whose difference no rule explains
to the exact cent fails the run and is named. A refund with no credit note is listed as:

- `Exact match`: the statement and the invoice agree to the cent, and the returned items are known;
- `Held`: something is not certain. The reason is given in plain words.

It only finds and lists. There is no posting step here, by the owner's decision.

How cents are compared: statements include GST, the sales files do not. AutoCount rounds each
document as a whole, so the statement total without GST must equal a single invoice exactly. An order
that also has a credit note may be off by the rounding of the second document; it is then named and held.

With SiteGiant's exports instead of the platforms' statements it gives the monthly net sales per channel, a
reason for every order that differs from AutoCount, and late changes to the two earlier months. The rules are
in marketplace_sales.py, the reader in marketplace_sitegiant.py:

    python scripts/marketplace_match.py --settings S.json --out FOLDER --autocount-read-on 2026-12-22 \
        --month 2026-11 --sitegiant-payments shopee.zip lazada.zip [...] --sitegiant-returns returns.xlsx [...] \
        --previous LAST_FOLDER --sales-lines sales_lines_2026-08.csv [...] [--shopee-files income.xlsx balance.xlsx]

`--sales-feed` adds the margin per item (marketplace_items.py): AutoCount's nightly margin feed has the cost of each item,
and `--stock-receives` the goods that came back to the shop.

`--sitegiant-orders` adds the slim copy of SiteGiant's order export (marketplace_finance_exports.py): the steps from finance's total to
our net sales then begin at that export.

`--shopee-files` adds Shopee's own two files as an extra check (marketplace_shopee_files.py). No month needs them.

Exit codes: 0 every order has a reason, 1 at least one has none, 2 stopped and wrote nothing.
See docs/marketplace_returns.md.
"""

import argparse
import contextlib
import csv
import gzip
import hashlib
import io
import json
import re
import sys
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import marketplace_items  # noqa: E402
import marketplace_own_files  # noqa: E402
import marketplace_sales  # noqa: E402
import marketplace_shopee_files  # noqa: E402
import marketplace_statements as ms  # noqa: E402
from marketplace_finance_exports import NOT_EXPLAINED, read_order_exports  # noqa: E402
from marketplace_sitegiant import COINS_COLUMNS, SiteGiantFiles, read_coins  # noqa: E402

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
GROUP_PART = "Shopee refund, credit note for a part only"
GROUP_NEW = "Shopee order that lost its fees, not on a statement yet"

MAX_QUIET = timedelta(days=3)  # AutoCount has sales every day; a longer silence before the read day means old files
MAX_SUMS = 2000  # different amounts a credit note's lines can add up to; beyond that nothing is concluded

LUMP_NOTE = "Vouchers and LazCoins were booked as one line in August 2026; "
LUMP_FILLED = LUMP_NOTE + "fee_split.csv shows the split from the statement (a fill-in, AutoCount is unchanged)"
LUMP_NO_SPLIT = LUMP_NOTE + "the statement does not add up to that line, so no split is shown"

SALES_COLUMNS = (
    "doc_date", "doc_type", "doc_no", "mp_order_id", "channel", "platform", "item_code", "kind", "qty", "subtotal",
)
KINDS = ("product", "discount", "fee")
FEED_SCHEMA = "xb.ac2.sales_margin_feed"
RECEIVE_COLUMNS = ("document_number", "date", "item_code", "quantity", "return")
RECEIVE_KINDS = ("yes", "exchange", "no")  # whether the goods came in for a return. Only the first counts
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
    return_days: int  # the usual return time, in days after the order
    own_files: marketplace_own_files.OwnFiles = None  # the month that comes from the platforms' own files; None when no month does
    returned_items_folder: str = None  # the shared folder with the platforms' own files, which name the items that came back; None: they are not asked


def load_settings(raw):
    """AutoCount's item codes are private, so they come from a settings file, not from this repository."""
    try:
        if set(raw) - {"notes", "own_files", "returned_items_folder"} != {"created_from", "gst_percent", "platforms", "return_days"} or set(raw["platforms"]) != set(PLATFORM_KEYS):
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
        if type(raw["return_days"]) is not int or raw["return_days"] < 1:
            raise ValueError
        own_files = marketplace_own_files.OwnFiles.load(raw["own_files"]) if raw.get("own_files") is not None else None
        folder = raw.get("returned_items_folder")
        if folder is not None and not (isinstance(folder, str) and folder.strip()):
            raise ValueError
        return Settings(date.fromisoformat(raw["created_from"]), gst, platforms, raw["return_days"], own_files, folder)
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
    text: str = ""  # AutoCount's name of the item


@dataclass
class Booked:
    """Everything AutoCount holds for one marketplace order."""

    lines: list = field(default_factory=list)

    def of(self, doc_type):
        return [l for l in self.lines if l.doc_type == doc_type]

    def total(self, doc_type=None):
        return sum(l.cents for l in self.lines if doc_type in (None, l.doc_type))

    def sales(self, doc_type=None):
        """The total without the fee lines."""
        return sum(l.cents for l in self.lines if l.kind != "fee" and doc_type in (None, l.doc_type))

    def documents(self, doc_type):
        return sorted({l.doc_no for l in self.of(doc_type)})

    @property
    def invoice_day(self):
        return min((l.day for l in self.of("IV")), default=None)

    @property
    def first_day(self):
        return min(l.day for l in self.lines)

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

    def without_credit_notes_for(self, items):
        """The same order without every credit note that names one of the items."""
        documents = {l.doc_no for l in self.of("CN") if l.kind == "product" and l.code in items}
        return Booked([l for l in self.lines if l.doc_type != "CN" or l.doc_no not in documents])

    @property
    def unnamed_credit_notes(self):
        """The credit notes without a unit of any item. Nobody can tell from them what came back."""
        return set(self.documents("CN")) - {l.doc_no for l in self.of("CN") if l.kind == "product" and l.qty}

    @property
    def gives_back_no_item(self):
        """Whether a credit note has no amount for any item, so that it is no part of a refund."""
        return bool(set(self.documents("CN")) - {l.doc_no for l in self.of("CN") if l.kind == "product" and l.cents})

    @property
    def credited_at_its_own_price(self):
        """Every credit note names an item, at the unit price it has on this invoice, and no discount the invoice lacks."""
        value, invoiced, credited = Counter(), self.units("IV"), self.units("CN")
        for l in self.lines:
            if l.kind != "fee":
                value[(l.doc_type, l.kind, l.code)] += abs(l.cents)
        return not self.unnamed_credit_notes and all(  # one cent of rounding for each unit
            abs(value[("CN", "product", code)] * invoiced[code] - value[("IV", "product", code)] * n) <= n * invoiced[code]
            for code, n in credited.items()) and all(
            cents <= value[("IV", kind, code)] for (doc_type, kind, code), cents in value.items() if (doc_type, kind) == ("CN", "discount"))

    def code_cents(self, code):
        return sum(l.cents for l in self.of("IV") if l.code == code)

    def product_cents(self, code):
        return sum(l.cents for l in self.of("IV") if l.kind == "product" and l.code == code)


@dataclass
class Extract:
    orders: dict  # (platform, order number) -> Booked
    newest: date


def read_sales_files(paths, platforms, created_from, read_on, no_sale_yet=False):
    """Read the nightly sales_lines_<month>.csv files.

    Every month from the start date to the day the files were read must be there, and each earlier month
    must reach its last day: AutoCount has sales every day, so a file that ends sooner is an older copy.
    A credit note in a file that was left out or is too old would make a credited refund look open.
    With `no_sale_yet` the month of `read_on` itself has no file, because AutoCount had no sale in it.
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
        if (year, month) not in seen and not (no_sale_yet and (year, month) == (read_on.year, read_on.month)):
            raise MatchError(f"no AutoCount sales file for {year}-{month:02d}; a credit note in it would be missed")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    for year, month in sorted(seen):
        ends = max(d for d in days if (d.year, d.month) == (year, month))
        if (year, month) != (read_on.year, read_on.month) and (ends + timedelta(days=1)).month == month:
            raise MatchError(f"the AutoCount sales file for {year}-{month:02d} ends on {ends}, before the end of the month; "
                             "this looks like an older copy, and a later credit note would be missed")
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
        row["doc_type"], row["doc_no"].strip(), day, row["kind"], row["item_code"].strip(), int(qty), int(cents), (row.get("item_description") or "").strip()))


def read_sales_feed(path, read_on):
    """{(platform, order number): {(document, item): [units, cents, cost in cents or None]}} of AutoCount's nightly margin feed."""
    name = Path(path).name
    try:
        data = Path(path).read_bytes()
        raw = json.loads(gzip.decompress(data) if name.endswith(".gz") else data)
        if (raw["schema"], raw["version"]) != (FEED_SCHEMA, 1):
            raise ValueError
        made = datetime.fromisoformat(raw["as_of_local"]).date()
        costs = {}
        for order in (order for month in raw["months"] for order in month["orders"] if order["channel"] == "marketplace"):
            items = costs.setdefault((order["platform"], str(order["mp_order_id"]).strip()), {})
            for document in order["documents"]:
                for code, _, units, price, cost, *_ in document["products"]:
                    if units != int(units):
                        raise ValueError
                    cents = [_whole_cents(price), None if cost is None else _whole_cents(cost)]
                    _add_item(items.setdefault((document["doc_no"].strip(), code.strip()), [0, 0, 0]), int(units), *cents)
    except (OSError, EOFError, zlib.error, AttributeError, InvalidOperation, KeyError, TypeError, ValueError):
        raise MatchError(f"{name}: AutoCount's margin feed cannot be read") from None
    if made != read_on:
        raise MatchError(f"{name}: the margin feed was read on {made}, and the sales files on {read_on}; take both from the same night")
    return costs


def _whole_cents(amount):
    return int((Decimal(str(amount)) * 100).to_integral_value(ROUND_HALF_UP))


def _add_item(item, units, cents, cost):
    """A line without a cost leaves the whole item without one: nought would make it look free."""
    item[:] = item[0] + units, item[1] + cents, item[2] + cost if cost and item[2] is not None else None


def read_stock_receives(path, today):
    """The goods received at the shop for a return, from the list that was read from AutoCount. The day it was made is in its name."""
    name, made = Path(path).name, None
    match = re.search(r"-(\d{4})(\d\d)(\d\d)\.csv$", name)
    if match:
        with contextlib.suppress(ValueError):
            made = date(*map(int, match.groups()))
    if made is None:
        raise MatchError(f"{name}: the name must end with the day the list was made, as in -20270131.csv")
    if made > today:
        raise MatchError(f"{name}: the day in its name is still to come. Give it the day the list was made")
    received = []
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
    except (OSError, UnicodeDecodeError, csv.Error):
        raise MatchError(f"{name}: not a readable CSV file") from None
    if not rows or rows[0] != list(RECEIVE_COLUMNS):
        raise MatchError(f"{name}: the first line must be {','.join(RECEIVE_COLUMNS)}")
    for n, row in enumerate(rows[1:], 2):
        cells = [cell.strip() for cell in row]
        if len(cells) != len(RECEIVE_COLUMNS) or not cells[2] or not re.fullmatch(r"[1-9]\d*", cells[3]) or cells[4] not in RECEIVE_KINDS:
            raise MatchError(f"{name} row {n}: not a document, a day, an item, a number of units and one of {', '.join(RECEIVE_KINDS)}")
        day = _parse(date.fromisoformat, cells[1], f"{name} row {n}", "the day")
        if day > made:
            raise MatchError(f"{name} row {n}: a day after the list was made")
        if cells[4] == RECEIVE_KINDS[0]:
            received.append((cells[2], day, int(cells[3])))
    return marketplace_items.ReceivedGoods(made, received)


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
    stray_credit: bool = False  # a credit note that its own order does not fully explain; it may belong to another order


class Matcher:
    """Gives one order its reason. Holds only the settings; every method is a plain calculation."""

    def __init__(self, settings):
        self.settings = settings

    def ex(self, cents):
        return ms.ex_gst(cents, self.settings.gst_percent)

    def with_gst(self, cents):
        """An AutoCount amount as the platform shows it. The original can be one cent off, so it never makes an exact match."""
        value = Decimal(cents) * (100 + self.settings.gst_percent) / 100
        return int(value.quantize(Decimal(1), ROUND_HALF_UP))

    def match(self, statement_orders, booked_orders):
        """Match every in-scope order of all platforms. Returns results in a fixed order."""
        results = []
        for key in sorted(set(statement_orders) | set(booked_orders)):
            order, booked = statement_orders.get(key), booked_orders.get(key, Booked())
            misfits = self._misfits(order, booked)
            own = booked.without_credit_notes_for(misfits) if misfits else booked
            if order is None:
                result = self._without_statement(key, own)
            else:
                result = self._shopee(order, own) if key[0] == "Shopee" else self._lazada(order, own)
                if result.reason != NO_STATEMENT:
                    result.statement = self.ex(order.total())
                    result.gap = booked.total() - result.statement
                if own.of("CN") and self._refund_given_back(order):  # the sale may stand, also when nothing is open here
                    result.stray_credit = True
                    result.note = "; ".join(filter(None, (
                        result.note, "Shopee gave a refund back, or a part of one, so a credit note here may belong to another order")))
            if misfits:
                self._name_misfits(result, booked, misfits)
            results.append(result)
        self._hold_for_stray_credit_notes(results)
        return results

    @staticmethod
    def _misfits(order, booked):
        """Credited units that cannot be this order's own, by item, whatever their amounts add up to.

        Lazada's statement names the items. On Shopee, or without a statement, only the invoice does.
        An order without an invoice has its own result, so it is not judged here.
        """
        if not booked.of("IV"):
            return Counter()
        invoiced, credited = booked.units("IV"), booked.units("CN")
        sold, returned = (Counter(l.sku for l in order.named(n)) if order else Counter() for n in (ms.ITEM_SOLD, ms.ITEM_RETURNED))
        if booked.credited_whole:  # the return itself may not be on a statement yet
            return credited - (invoiced | sold)
        return credited - returned - (invoiced - sold)  # came back, or cancelled before delivery

    @staticmethod
    def _name_misfits(result, booked, misfits):
        """The order was judged without those credit notes, so its own refund is listed in full. A person must look."""
        why = f"a credit note here names {', '.join(sorted(misfits))}, which does not fit this order"
        result.booked, result.reason = booked, NO_REASON
        result.note = "; ".join(filter(None, (why, result.note)))
        if result.missing_return:
            result.missing_return.held.append(why)

    @staticmethod
    def _hold_for_stray_credit_notes(results):
        """A credit note that its own order does not explain may be typed with a wrong order number or account.

        Every exact match it could belong to is held, so that one refund is never credited twice: the same
        item on the same platform (any item when one of its notes names none), or the same number on the other one.
        """
        exact = [r for r in results if r.missing_return and not r.missing_return.held]
        for stray in (r for r in results if r.stray_credit or r.reason == NO_REASON and r.booked.of("CN")):
            any_item, items = bool(stray.booked.unnamed_credit_notes), stray.booked.units("CN")
            for r in exact:
                same_item = r.platform == stray.platform and (any_item or items & r.missing_return.items)
                if same_item or (r.number == stray.number and r is not stray):
                    r.missing_return.held.append(
                        f"a credit note on {stray.platform} order ..{stray.number[-4:]}, which that order does not fully explain, may belong here")

    # --- shared rules

    def _without_statement(self, key, booked):
        platform, number = key
        if not booked.of("IV"):
            return self._not_in_autocount(platform, number, booked, 0)
        if booked.total() == 0:
            return Result(platform, number, booked, MATCHES, note="Cancelled: invoice and credit note cancel out")
        return self._lost_its_fees(Result(platform, number, booked, NO_STATEMENT, stray_credit=bool(booked.of("CN"))))

    @staticmethod
    def _lost_its_fees(result):
        """The plugin takes the fee lines off an invoice once an order is refunded in full."""
        if result.platform == "Shopee" and result.booked.bare and not result.booked.of("CN"):
            result.missing_return = MissingReturn(
                GROUP_NEW, ["its fee lines are gone, so this looks like a full refund, but no statement shows it yet"])
        return result

    def _unbooked(self, order, booked):
        """Statement amounts AutoCount never books, or misses because they came after the invoice."""
        code = self.settings.platforms[order.platform]["affiliate_code"]
        booked_fee = booked.has(code)  # then only a later refund of the fee can be missing
        missing = Counter()
        for l in order.lines:
            if l.kind == ms.AFFILIATE and booked_fee and l.name != ms.SHOPEE_LATER_AFFILIATE:
                if l.name in ms.AFFILIATE_REFUNDS:
                    missing[AFFILIATE_REFUND] += l.cents
            elif l.kind not in (ms.SALE, ms.RETURN):
                missing[l.kind] += l.cents
        return missing

    def _still_missing(self, order, total, missing, fits, maybe=None):
        """Take out what AutoCount already holds, so that it is never booked twice.

        `maybe` names the amounts a credit note or refund line may already cover. The rebate, the boost and
        Shopee's later affiliate charge are always asked: they have no item code of their own today but can
        get one at any time, even one another fee uses. So the total decides, not the code: what makes
        AutoCount fit the statement is booked.
        Returns None when nothing fits.
        """
        booked_here = {
            **(maybe or {}),
            ms.REBATE: sum(l.cents for l in order.lines if l.kind == ms.REBATE and l.name != ms.REBATE_REVERSAL),
            ms.BOOST: order.total(ms.BOOST),
            ms.AFFILIATE: sum(l.cents for l in order.named(ms.SHOPEE_LATER_AFFILIATE)),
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

    def _finish(self, order, booked, missing, first=(), otherwise=None, maybe=None, partly=()):
        """Name the order's reason, or say that none fits.

        `first` is ((name, reason), ...): the first name still missing gives the reason. If none is,
        it is `otherwise`, else the largest missing amount. `partly` holds other versions of `missing`,
        for a credit note that covers a part only. They are tried when nothing else fits.
        """
        gap = booked.total() - self.ex(order.total())
        if gap == 0 and booked.of("CN"):
            return Result(order.platform, order.number, booked, MATCHES)
        for fits in (lambda rest: rest == 0, lambda rest: self._leftover(order, booked, rest)):
            left = self._still_missing(order, booked.total(), missing, fits, maybe)
            if left is not None:
                missing = left
                break
        else:
            missing = self._partly_missing(order, booked, list(partly), missing[FEE_GONE]) or missing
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

    def _partly_missing(self, order, booked, partly, fees_gone):
        """The one version of `partly` that fits. None when several do, because the total cannot tell them apart."""
        for fits in (lambda rest: rest == 0, lambda rest: self._leftover(order, booked, rest)):
            found = []
            for missing in partly:
                left = self._still_missing(order, booked.total(), missing, fits, {FEE_GONE: fees_gone})
                left = left and {k: v for k, v in left.items() if v}
                if left and left not in found:
                    found.append(left)
            if found:
                return found[0] if len(found) == 1 else None
        return None

    def _credited(self, booked):
        """What each item and discount line of the credit notes gives back, with GST. A discount line takes a part off again."""
        return [self.with_gst(-l.cents) for l in booked.of("CN") if l.kind != "fee"]

    def _can_cover(self, booked):
        """Every amount with GST the credit notes can stand for: any of a note's items, always less all discounts of that note."""
        amounts = {0}
        for number in booked.documents("CN"):
            lines = [l for l in booked.of("CN") if l.doc_no == number]
            off = sum(self.with_gst(-l.cents) for l in lines if l.kind == "discount")
            items = _sums(self.with_gst(-l.cents) for l in lines if l.kind == "product")
            amounts = {a + b for a in amounts for b in (0, *(cents + off for cents in items if cents))}
            if len(amounts) > MAX_SUMS:
                return set()
        return amounts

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
            return Result(order.platform, order.number, booked, reason, stray_credit=True)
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
        later = max(0, -sum(l.cents for l in order.named(*ms.SHOPEE_LATER_REFUNDS)))
        if not booked.of("IV"):
            return self._not_in_autocount(order.platform, order.number, booked, order.total())
        if not order.named(ms.SHOPEE_PRICE):
            return self._shopee_not_paid_out(order, booked, later)
        if booked.credited_whole:
            return self._credited_whole(order, booked, price and refund + later == price)
        missing, maybe, partly = self._unbooked(order, booked), {}, ()
        missing[ms.COMPENSATION] += self._more_given_back(order)
        on_invoice = booked.has(self.settings.platforms["Shopee"]["refund_line_code"])
        if on_invoice:
            # Hard stop: the refund is already on the invoice. Only one taken back later can be missing.
            maybe[LATER_REFUND] = -later
        else:
            if booked.bare:
                missing = self._after_the_payout(order)
                missing[FEE_GONE] = order.total() - price + refund + later - sum(missing.values())
            missing[REFUND] = -refund
            if booked.of("CN"):
                maybe = {REFUND: -refund, LATER_REFUND: -later, FEE_GONE: missing[FEE_GONE]}
        missing[LATER_REFUND] = -later
        if booked.of("CN"):
            partly = self._partly_credited(booked, missing)
        result = self._finish(
            order, booked, missing, ((REFUND, NOT_BOOKED), (LATER_REFUND, REFUND_LINE_LATER if on_invoice else NOT_BOOKED)),
            REFUND_LINE if on_invoice else None, maybe, partly)
        if result.reason == NO_REASON and REFUND in result.missing and refund != price and not booked.bare:
            self._fees_worked_out_again(order, booked, price, result.missing, result)
        if REFUND in result.missing or LATER_REFUND in result.missing:
            result.missing_return = self._shopee_missing(order, booked, price, result)
            # The statement names no item, so a credit note that leaves a refund open may belong to another order.
            # When every unit came back, this order needs a credit note for each of them itself.
            result.stray_credit = bool(booked.of("CN")) and not (
                self._all_came_back(order, booked, price, refund, later) and booked.credited_at_its_own_price)
        return result

    def _all_came_back(self, order, booked, price, refund, later):
        """Every unit came back, and the order needs a credit note for all of it.

        A refund line on the invoice covers a part that nobody can name. When Shopee paid us, the sale may stand after all.
        """
        on_invoice, paid_to_us = booked.has(self.settings.platforms["Shopee"]["refund_line_code"]), self._after_the_payout(order)[ms.COMPENSATION]
        return bool(price) and not on_invoice and not paid_to_us and price in (refund, refund + later)

    @staticmethod
    def _after_the_payout(order):
        """What came after the payout, refunds left out."""
        missing = Counter()
        for l in order.lines:
            if l.name in ms.SHOPEE_LATER_KINDS:
                missing[l.kind] += l.cents
        missing[ms.COMPENSATION] += Matcher._more_given_back(order)
        return missing

    @staticmethod
    def _more_given_back(order):
        """Shopee can give back more than it took under the same name. That is money paid to us, not a refund."""
        return max(0, sum(l.cents for l in order.named(*ms.SHOPEE_LATER_REFUNDS)))

    @staticmethod
    def _refund_given_back(order):
        """Whether Shopee gave any refund back, also when it kept another one under the same name.

        Not the compensation for a lost parcel: there the goods are gone, and the credit note is right.
        """
        return any(l.cents > 0 for l in order.named(*ms.SHOPEE_LATER_REFUNDS)) or bool(order.named(ms.SHOPEE_REFUND_PAID_BACK))

    def _partly_credited(self, booked, missing):
        """The refund less every amount the credited items and discounts can add up to, earlier refund first. The total tells which."""
        refund, later = -missing[REFUND], -missing[LATER_REFUND]
        for credited in _sums(self._credited(booked)):
            if 0 < credited < refund + later:
                first = min(credited, refund)
                yield Counter({**missing, REFUND: first - refund, LATER_REFUND: credited - first - later})

    def _shopee_missing(self, order, booked, price, result):
        refund, later = -result.missing[REFUND], -result.missing[LATER_REFUND]
        whole = [-sum(l.cents for l in order.named(*names)) for names in ((ms.SHOPEE_REFUND,), ms.SHOPEE_LATER_REFUNDS)]
        part = bool(booked.of("CN")) and any(0 < left < all_of_it for left, all_of_it in zip((refund, later), whole))
        on_invoice = booked.has(self.settings.platforms["Shopee"]["refund_line_code"])
        full = refund == price or part and not on_invoice and sum(whole) == price  # every unit came back
        held = self._invoice_held(booked)
        if refund and not full:
            held.append("the statement does not say which item came back")
        elif full and not part and not booked.bare:
            held.append("the invoice still has its fee lines, so it may still change")
        elif full and not part and booked.total() != self.ex(refund):
            held.append("the invoice total does not equal the refund to the cent")
        if later:
            held.append("Shopee took this back after the payout and does not name the item")
            if on_invoice:
                held.append("an earlier refund is already on the invoice as a line")
        if booked.of("CN"):
            held.append("part of the invoice already has a credit note")
        paid_to_us = self._after_the_payout(order)[ms.COMPENSATION]
        fees = price - whole[0] - max(0, whole[1]) + paid_to_us - order.total()  # what the payout lacks beside all refunds
        if paid_to_us:
            held.append("Shopee paid us compensation for this order")
        if result.reason == NO_REASON:
            held.append("the rest of the invoice does not match the statement to the cent")
        names = [n for of_these, cents in (((ms.SHOPEE_REFUND,), refund), (ms.SHOPEE_LATER_REFUNDS, later)) if cents for n in of_these]
        return MissingReturn(
            GROUP_PART if part else GROUP_A if full else GROUP_C if refund else GROUP_LATER, held,
            min(l.day for l in order.named(*names)),
            booked.units("IV") - booked.units("CN") if full else Counter(), refund + later,
            fees if full else 0)

    def _shopee_not_paid_out(self, order, booked, later):
        """Shopee already lists an adjustment, but the sale itself is on none of the statements."""
        result = Result(order.platform, order.number, booked, NO_STATEMENT, missing=self._unbooked(order, booked))
        line, credited = booked.code_cents(self.settings.platforms["Shopee"]["refund_line_code"]), self._credited(booked)
        by_line = bool(line) and abs(line + self.ex(later)) <= 1
        # One cent of rounding for each line is no surplus.
        surplus = bool(booked.of("CN")) and (by_line or sum(credited) > later + max(1, len(credited)))
        if booked.credited_whole:
            if later and surplus:  # not a cancelled order: Shopee gave back less than the credit notes do
                result.note = "More is credited than Shopee gave back, so a credit note may belong to another order"
                result.stray_credit = True
            return result
        if not later:
            result.stray_credit = bool(booked.of("CN"))
            return self._lost_its_fees(result)
        # No total can decide here, so only the refund's own amount counts as booked.
        if by_line or any(abs(cents - later) <= 1 for cents in self._can_cover(booked)):
            result.note = f"The {'refund line on the invoice' if by_line else 'credit note'} covers the refund"
            if surplus:
                result.note += ". More than that is credited, so a credit note may belong to another order"
            elif booked.gives_back_no_item:
                result.note += ". Another credit note gives back no item, so it may belong to another order"
            result.stray_credit = surplus or booked.gives_back_no_item
        else:
            held = ["the sale is not on a statement yet, so only the refund is known"]
            if line:
                held.append("the invoice has a refund line for another amount")
            if booked.of("CN"):
                held.append("the order has a credit note for another amount")
                result.stray_credit = True
            result.missing_return = MissingReturn(
                GROUP_LATER, held, min(l.day for l in order.named(*ms.SHOPEE_LATER_REFUNDS)), refund=later)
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
            return Result(platform, number, booked, CREDIT_ALONE, stray_credit=True,
                          note="Its order number or account may be wrong. Exact matches it could belong to are held")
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
            maybe={FEE_REFUND: fees, FEE_GONE: missing[FEE_GONE]} if done else None,
            partly=self._fees_partly_credited(order, missing) if len(done) > 1 else ())
        if REFUND in result.missing:
            result.missing_return = self._lazada_missing(order, booked, done, still_open, sold, result)
        elif still_open:
            result.note = "The credit note names no returned item, but AutoCount equals the statement"
        return result

    @staticmethod
    def _fees_partly_credited(order, missing):
        """The fee refunds of some of the credited units: each unit's own are on its credit note, or missing."""
        per_unit = Counter()
        for l in order.lines:
            if l.kind == ms.RETURN and l.name != ms.ITEM_RETURNED:
                per_unit[l.line_id] += l.cents
        for cents in _sums(per_unit.values()):
            if 0 < cents < missing[FEE_REFUND]:
                yield Counter({**missing, FEE_REFUND: cents})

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


def _sums(amounts):
    """Every total that some of the amounts can add up to, in order. Empty when there are too many to tell apart."""
    sums = {0}
    for cents in amounts:
        sums |= {total + cents for total in sums}
        if len(sums) > MAX_SUMS:
            return []
    return sorted(sums)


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
    out = _private_folder(args.out)
    read_on = _parse(date.fromisoformat, args.autocount_read_on, "--autocount-read-on", "the day")
    statements = []
    if args.shopee:
        statements.append(ms.read_shopee(args.shopee))
    if args.lazada:
        statements.append(ms.read_lazada(args.lazada))
    if not statements:
        raise MatchError("give at least one statement file (--shopee or --lazada)")
    statements_to = _parse(date.fromisoformat, args.statements_to, "--statements-to", "the day")
    if statements_to < settings.created_from:
        raise MatchError(f"--statements-to {statements_to} is before the start date {settings.created_from}, so no missing "
                         "statement would be found; check the year")
    for s in statements:
        gaps = ", ".join(f"{a} to {b}" for a, b in s.missing_days(settings.created_from, statements_to))
        if gaps:
            raise MatchError(f"{s.platform}: no statement for {gaps}; a refund in it would be missed. Add the file for those days")
    platforms = {s.platform for s in statements}
    extract = read_sales_files(args.sales_lines, set(settings.platforms), settings.created_from, read_on, args.no_sale_yet)
    last = max(s.last for s in statements)
    if read_on < last:
        raise MatchError(f"the AutoCount sales files were read on {read_on}, older than the statement ({last}); "
                         "a later credit note would be missed")
    early = {(s.platform, n) for s in statements for n, o in s.orders.items() if o.created < settings.created_from}
    orders = {(s.platform, n): o for s in statements for n, o in s.orders.items() if (s.platform, n) not in early}
    # A credit note on the account of a platform with no statement here still counts when an order here has its number.
    numbers = {number for _, number in orders}
    booked = {k: b for k, b in extract.orders.items() if k not in early and (k[0] in platforms or k[1] in numbers)}
    matcher = Matcher(settings)
    report = Report(matcher.match(orders, booked), matcher, {
        "statement_ends": {s.platform: s.last.isoformat() for s in statements},
        "statements_complete_from": settings.created_from.isoformat(),
        "statements_complete_to": statements_to.isoformat(),
        "autocount_read_on": read_on.isoformat(),
        "autocount_newest_line": extract.newest.isoformat(),
        "created_before_start": len(early),
        "statement_lines_without_an_order": sum(s.lines_without_order for s in statements),
    })
    _write(out, report.files())
    _print(report)
    return 1 if report.unexplained else 0


@dataclass(frozen=True)
class SalesFacts:
    """What a monthly run found, as data for a job that must act on it (marketplace_weekly.py). A person reads the screen."""

    without_reason: int  # orders that differ from AutoCount and that no rule explains
    changed_after_confirmed: list  # one entry per month and channel; see MonthlySales.confirmed_changes
    run_again: list  # earlier months, as text, that this run did not read and that a new run can settle
    same_files: list  # names of files that an earlier run read too
    shopee_check_done: bool  # Shopee's own files of this run were usable for the check
    shopee_checked: tuple  # (first day, last day) checked so far, over all runs; None and None when it never was
    stock_receives: dict  # the day of the list of goods received back and the warning about it, by their names in the net sales file
    lines_missing: list  # months, as text, whose payment report lines are not in the net sales file
    returned_items_not_read: list  # names of the platforms' own files, or folders, that could not say which items came back

    @property
    def exit_code(self):
        return 1 if self.without_reason else 0


def run_sales(args, today):
    """Monthly net sales from SiteGiant against AutoCount, run on the day `today`. Returns SalesFacts."""
    settings = load_settings(_read_json(args.settings))
    out = _private_folder(args.out)
    read_on = _parse(date.fromisoformat, args.autocount_read_on, "--autocount-read-on", "the day")
    month = marketplace_sales.Month.parse(args.month)
    if read_on < month.first:
        raise MatchError(f"the AutoCount sales files were read on {read_on}, before {month} had started")
    reported = marketplace_sales.Reported()
    if args.previous:
        previous = Path(args.previous).resolve()
        if previous == out:
            raise MatchError("--out is the folder of the last run; choose a new folder, so that what was reported stays")
        reported = marketplace_sales.Reported.load(_read_text(previous / marketplace_sales.REPORTED_FILE, "the last run"))
    coins = {**reported.coins, **(read_coins(args.shopee_coins) if args.shopee_coins else {})}
    shopee_files = marketplace_shopee_files.read(args.shopee_files, reported.shopee_files)
    data = shopee_files.with_orders(SiteGiantFiles(args.sitegiant_payments, args.sitegiant_returns, coins).read())
    order_export = read_order_exports(args.sitegiant_orders)
    checksums = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in (*args.sitegiant_payments, *args.sitegiant_returns)}
    again = [Path(path).name for path, checksum in checksums.items() if checksum in reported.files]
    extract = read_sales_files(args.sales_lines, set(settings.platforms), settings.created_from, read_on, args.no_sale_yet)
    shopee = settings.platforms["Shopee"]
    comparer = marketplace_sales.Comparer(settings.gst_percent, shopee["refund_line_code"], shopee["bundle_code"])
    old_files = any(checksums[path] in reported.files for path in args.sitegiant_payments)
    rule = marketplace_sales.ConfirmRule(settings.return_days, data.newest_returns, read_on, old_files, data.newest_entry, shopee_files)
    sales = marketplace_sales.MonthlySales(data, extract.orders, Booked(), comparer, month, reported, tuple(PLATFORM_KEYS), rule, order_export)
    if sales.months[0].first < settings.created_from:
        raise MatchError(f"AutoCount holds full orders from {settings.created_from} only, so {sales.months[0]} cannot be compared")
    files = {name: _csv(rows[0], rows[1:]) for name, rows in marketplace_sales.tables(sales).items()}
    own = _own_month(settings, sales, comparer, extract.orders, read_on)
    named = None
    if args.sales_feed and settings.returned_items_folder:
        named = marketplace_own_files.ReturnedItems(settings.returned_items_folder, comparer, extract.orders, Booked(), rule, sales.order_money())
    margins = _item_margins(args, settings, sales, own, extract.orders, read_on, data, today, named) if args.sales_feed else None
    reports = marketplace_sales.payment_reports_json(sales, _plain(settings.gst_percent))
    finance = marketplace_sales.finance_exports_json(sales, _plain(settings.gst_percent), reports)
    # The figures are the same whatever else is given: that follows.
    figures, with_own = marketplace_sales.net_sales_json(sales), own.named_missing if own else lambda part: part
    figures["months"] = [*(own.months_json() if own else ()), *figures["months"]]
    net_sales = marketplace_sales.with_long_parts(json.dumps(figures, indent=1), sitegiant=margins, payment_reports=with_own(reports), finance_exports=with_own(finance))
    files[marketplace_sales.NET_SALES_FILE] = net_sales.encode("utf-8")
    files[marketplace_sales.REPORTED_FILE] = sales.to_report(checksums.values()).dump().encode("utf-8")
    _write(out, files)
    _print_sales(sales, data.newest_returns, read_on, again)
    for line in own.says() if own else ():
        print(line)
    _print_margins(margins)
    for line in named.says() if named else ():
        print(line)
    _print_payment_reports(reports, set(map(str, sales.months)))
    _print_finance_exports(finance, sales)
    return SalesFacts(
        len(sales.failing), sales.confirmed_changes(), [str(month) for month in sales.months_to_run_again()], again,
        bool(args.shopee_files) and not shopee_files.reasons, (shopee_files.first, shopee_files.last),
        {name: margins[name] for name in marketplace_items.LIST_FACTS} if margins else {},
        sorted({m["month"] for m in reports["months_missing"]}), [name for name, _ in named.not_read] if named else [])


def _own_month(settings, sales, comparer, booked, read_on):
    """The month of the setting `own_files`, or None when there is none."""
    if not settings.own_files:
        return None
    month = settings.own_files.month
    if month.first < settings.created_from:
        raise MatchError(f"AutoCount holds full orders from {settings.created_from} only, so {month} cannot come from the platforms' own files")
    if month in sales.all_months():
        raise MatchError(f"SiteGiant's figures have {month}, so it cannot come from the platforms' own files too: take own_files out of the settings")
    elsewhere = {(money.platform, money.number) for orders in sales.order_money().values() for money in orders}
    return marketplace_own_files.OwnMonth(settings.own_files, comparer, booked, Booked(), read_on, settings.return_days, elsewhere)


def _item_margins(args, settings, sales, own, booked, read_on, data, today, named):
    """The key `sitegiant` of the net sales file: every order of every month, item by item. `named`: the ReturnedItems, or None."""
    costs = read_sales_feed(args.sales_feed, read_on)
    received = read_stock_receives(args.stock_receives, today) if args.stock_receives else None
    bundle_code = settings.platforms["Shopee"]["bundle_code"]

    def goods_of(key):
        return marketplace_items.Goods.of(key, booked.get(key, Booked()), costs.get(key, {}), bundle_code)

    rule = marketplace_items.ItemRule(settings.gst_percent)
    split = marketplace_items.item_margins(named.months if named else sales.order_money(), goods_of, received, rule)
    figures = {(month, platform): entry["net_sales"] for month, platforms in sales.all_months().items() for platform, entry in platforms.items()}
    if own:  # it gets what SiteGiant's months left of the goods received back, so none of those moves
        split.update(marketplace_items.item_margins(own.order_money(), goods_of, received, rule))
        figures.update(own.figures())
    exported = max((order.exported for order in data.orders.values() if order.exported), default=read_on)
    return marketplace_items.block(split, figures, _plain(settings.gst_percent), exported, read_on, received)


def _plain(percent):
    """As JSON can hold it."""
    return int(percent) if percent == int(percent) else float(percent)


def _print_margins(margins):
    if margins is None:
        return
    months = margins["months"]
    print(f"Margin per item: {', '.join(f'{m['month']} {m['platform']}' for m in months)}")
    received = margins["stock_receives_read_on"]
    print(f"  goods received back known up to {received}" if received else "  no list of goods received back was given: only goods with a credit note count as back in stock")
    if margins["stock_receives_warning"]:
        print(f"CHECK: {margins['stock_receives_warning']}")
    for m in months:
        orders = [dict(zip(margins["order_columns"], order)) for order in m["orders"]]
        differ = sum(bool(o["not_in_payout"]) for o in orders)
        noted = sum(bool(o["note"]) for o in orders)
        if noted:
            print(f"  {m['month']} {m['platform']}: {noted} order{'' if noted == 1 else 's'} with a note in the file, {differ} of them not equal to SiteGiant's payout")


def _named(months):
    return ", ".join(f"{m['month']} {m['platform']}" for m in months)


def _print_payment_reports(reports, months):
    """Only the `months` that this run read. The earlier ones are in the file as they were."""
    read = [m for m in reports["months"] if m["month"] in months]
    print(f"SiteGiant's payment reports line by line: {_named(read)}")
    if reports["months_missing"]:
        print(f"  CHECK: the payment report lines of {_named(reports['months_missing'])} are not in the file, because an older tool read them last. "
              "The runbook says how to bring them in")
    for m in read:
        differ = [f"{s['says']} ({s['orders']} order{'' if s['orders'] == 1 else 's'})" for s in m["steps"] if s["step"] in ("twice", "difference")]
        if differ:
            print(f"  {m['month']} {m['platform']}, not as in SiteGiant's payment report: {'; '.join(differ)}")


def _print_finance_exports(finance, sales):
    """Counts only, of the months that this run read or got an order export for."""
    read = {(str(month), platform) for month, platform in sales.finance_months_read}
    months, missing = ([m for m in finance[name] if (m["month"], m["platform"]) in read] for name in ("months", "months_missing"))
    named = [f"{m['month']} {m['platform']}{'' if m['order_export']['read'] else ' (without its order export)'}" for m in months]
    print(f"From finance's two exports to our net sales: {', '.join(named) or 'no month'}")
    for month, platform, gap in sales.exports_not_used:
        print(f"  CHECK: the order export of {month} {platform} has no order for {gap}: the one of an earlier run counts")
    for month, platform in sales.exports_not_kept:
        print(f"  CHECK: the order export has orders of {month} {platform}, and no run with this tool read that month: they are not kept")
    for m in missing:
        print(f"  CHECK: {m['month']} {m['platform']}: no steps from finance's two exports, because {m['why']}")
    for m in months:
        for step in m["steps"]:
            if step["step"] == NOT_EXPLAINED:
                print(f"  CHECK: {m['month']} {m['platform']}: {step['orders']} order{' is' if step['orders'] == 1 else 's are'} not explained; the file names them")


def _print_sales(sales, newest_returns, read_on, again):
    """Counts and dates only. The amounts are in the files."""
    print(f"AutoCount read on {read_on}")
    for platform in sales.platforms:
        newest = newest_returns.get(platform)
        print(f"Newest {platform} return on SiteGiant's list: {newest or 'none'}")
        if newest is None or newest < read_on - MAX_QUIET:
            print("  CHECK: that is old. Press Sync in SiteGiant's return list and export it again, or later returns are missing")
    for month in sales.left_out:
        print(f"{month}: not checked, no payment reports for it")
    if sales.not_used:
        print(f"Orders of other months in the payment reports, not used: {sales.not_used}")
    for month, platform in sales.figures:
        print(f"{month} {platform}: {sales.status(month, platform)}{'' if sales.is_over(month) else ', the month is not over'}")
        checked = sales.shopee_check(month, platform)
        if checked:
            print(f"  {checked}")
        for reason, (orders, _) in sales.reasons(month, platform).items():
            print(f"  {orders:5d}  {reason}")
        for what, (orders, _) in sales.not_final(month, platform).items():
            print(f"         {orders} order{'' if orders == 1 else 's'} not final: {what}")
        for why, orders in sales.still_open(month, platform).items():
            if why not in marketplace_sales.NOT_FINAL:
                print(f"         {orders} order{'' if orders == 1 else 's'} still open: {why}")
        waiting = [f"..{c.number[-4:]}" for c in sales.of(month, platform) if marketplace_sales.CLOSED_RETURN in c.not_final]
        if waiting:
            many = "s wait for Shopee's own files past their" if len(waiting) > 1 else " waits for Shopee's own files past its"
            print(f"  {len(waiting)} order{many} return time: {', '.join(waiting)}; the amount is in not_final.csv")
        typed = [f"..{c.number[-4:]}" for c in sales.of(month, platform) if c.order and c.order.typed_coins not in (None, c.order.coins)]
        if typed:
            print(f"  {len(typed)} order{' has' if len(typed) == 1 else 's have'} other Shopee coins typed in than Shopee's own file shows. "
                  f"The file counts: {', '.join(typed)}")
        not_taken = [f"..{c.number[-4:]}" for c in sales.of(month, platform) if c.own_files == marketplace_sales.NOT_TAKEN]
        if not_taken:
            print(f"  CHECK: {len(not_taken)} return{'' if len(not_taken) == 1 else 's'} on SiteGiant's list for which Shopee's own files "
                  f"show no deduction: {', '.join(not_taken)}")
        changed = sales.changed_after_confirmed(month, platform)
        if changed:
            print(f"  CHECK: {changed} order{'' if changed == 1 else 's'} changed after Confirmed; see changed_after_confirmed.csv")
        month_moved, days_moved = sales.moved_after_confirmed(month, platform)
        if month_moved or days_moved:
            moved = ["the month"] * month_moved + [f"{days_moved} day{'' if days_moved == 1 else 's'}"] * bool(days_moved)
            print(f"  CHECK: {' and '.join(moved)} changed after Confirmed; see net_sales.csv and net_sales_by_day.csv")
        orders = sales.not_listed.get((month, platform))
        if orders:
            many = "s in the payment report are" if len(orders) > 1 else " in the payment report is"
            print(f"  CHECK: {len(orders)} {platform} refund{many} not on the return list: {', '.join(orders)}")
        if sales.reported_before(month, platform) is None:
            print("         not reported before, so no late change can be shown")
    changes = Counter((month, platform) for month, platform, *_ in sales.late_changes())
    for (month, platform), count in changes.items():
        print(f"Changed since the last run: {count} {platform} order{'' if count == 1 else 's'} of {month}")
    if not changes:
        print("Changed since the last run: nothing")
    for (month, platform), orders in sales.late_returns().items():
        many = ("s", "have") if orders > 1 else ("", "has")
        print(f"  CHECK: {orders} {platform} order{many[0]} of {month} {many[1]} a new return on the list, but this run does not read that month. Run {month} again")
    for (month, platform), orders in sales.returns_taken_back().items():
        many = ("s", "have") if orders > 1 else ("", "has")
        print(f"  CHECK: {orders} {platform} order{many[0]} of {month} {many[1]} a return that no longer counts on the list, but this run does not read that month. Run {month} again")
    for month, orders in sales.late_deductions().items():
        print(f"  CHECK: Shopee's own files show a deduction for {orders} order{'' if orders == 1 else 's'} of {month}, "
              f"but this run does not read that month. Run {month} again")
    for (month, platform), (orders, reasons, can_settle) in sales.left_open().items():
        many = "s of {} are" if orders > 1 else " of {} is"
        then = f"Run {month} again" if can_settle else f"A new run cannot settle {'them' if orders > 1 else 'it'} yet"
        print(f"  CHECK: {orders} {platform} order{many.format(month)} still open, but this run does not read that month. {then}")
        for why, waiting in reasons.items():
            print(f"         {waiting} order{' waits' if waiting == 1 else 's wait'} for: {why}")
    if again:
        same = "is the same file" if len(again) == 1 else "are the same files"
        print(f"  CHECK: {', '.join(again)} {same} as in an earlier run. Export again, or later changes are missed")
    if sales.repeated:
        many = "orders are twice in one payment file and count" if len(sales.repeated) > 1 else "order is twice in one payment file and counts"
        print(f"  CHECK: {len(sales.repeated)} {many} once: {', '.join(f'{platform} ..{number[-4:]}' for platform, number in sales.repeated)}")
    for c in sales.failing:
        print(f"{c.reason[0].upper()}{c.reason[1:]}: {c.platform} ..{c.number[-4:]} ({', '.join(c.booked.documents('IV'))})")


def _private_folder(path):
    out = Path(path).resolve()
    if any((folder / ".git").exists() for folder in (out, *out.parents)):
        raise MatchError("the output folder is inside a Git checkout, which could publish real orders; choose a private local folder")
    return out


def _read_text(path, what):
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise MatchError(f"{what} cannot be read: no usable {Path(path).name} there") from None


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
    print(f"Statements complete from {summary['statements_complete_from']} to {summary['statements_complete_to']}")
    print(f"AutoCount read on {summary['autocount_read_on']}, newest line {summary['autocount_newest_line']}")
    print("Orders by result:")
    for reason, count in sorted(summary["results"].items()):
        print(f"  {count:5d}  {reason}")
    print("Refunds with no credit note:")
    for group, counts in sorted(summary["returns_by_group"].items()):
        print(f"  {counts[EXACT]:5d} exact, {counts[HELD]} held  {group}")
    for r in report.unexplained:
        print(f"No reason found: {r.platform} ..{r.number[-4:]} ({Report._invoice(r)})")


def read_arguments(argv=None):
    """The command line, checked. `month` is given for the monthly net sales, and only then."""
    parser = argparse.ArgumentParser(
        description="Match marketplace statements, or SiteGiant's monthly exports, with AutoCount (offline, read only).")
    parser.add_argument("--settings", required=True, help="private settings file; see config/marketplace_match.example.json")
    parser.add_argument("--out", required=True, help="private local folder for the result files")
    parser.add_argument("--shopee", nargs="+", default=[], help="Shopee income workbooks")
    parser.add_argument("--lazada", nargs="+", default=[], help="Lazada income reports, CSV or workbook")
    parser.add_argument("--sales-lines", nargs="+", required=True, help="nightly sales_lines_<month>.csv files")
    parser.add_argument("--autocount-read-on", required=True, metavar="YYYY-MM-DD",
                        help="the day the nightly files were made; its month must be among them")
    parser.add_argument("--no-sale-yet", action="store_true",
                        help="AutoCount had no sale yet in the month the files were made, so that month has no file. The weekly job says so after it "
                             "checked it; never add this by hand to get past a missing file")
    parser.add_argument("--statements-to", metavar="YYYY-MM-DD",
                        help="the last day every statement must cover; the run stops when a file for an earlier day is missing")
    sitegiant = parser.add_argument_group("monthly net sales from SiteGiant (instead of --shopee, --lazada and --statements-to)")
    sitegiant.add_argument("--sitegiant-payments", nargs="+", default=[], help="Shopee and Lazada payment reconciliation exports")
    sitegiant.add_argument("--sitegiant-returns", nargs="+", default=[], help="marketplace order return exports")
    sitegiant.add_argument("--sitegiant-orders", nargs="+", default=[], metavar="FILE",
                           help="slim copies of the order export, for finance's own total; later runs remember them. Never SiteGiant's own file")
    sitegiant.add_argument("--shopee-coins", metavar="FILE",
                           help=f"CSV file with the columns {','.join(COINS_COLUMNS)}, for the orders the last try named; later runs remember them")
    sitegiant.add_argument("--shopee-files", nargs="+", default=[], metavar="FILE",
                           help="Shopee's own income workbooks and balance reports, with the month's statement (PDF) when there is one, an extra check; only the newest are needed, later runs remember the rest")
    sitegiant.add_argument("--sales-feed", metavar="FILE",
                           help="AutoCount's margin feed of the same night as the sales files (sales_margin_feed.json.gz): adds the margin per item")
    sitegiant.add_argument("--stock-receives", metavar="FILE",
                           help=f"with --sales-feed: goods received back, a CSV file with the columns {','.join(RECEIVE_COLUMNS)} and its day at the end of the name")
    sitegiant.add_argument("--month", metavar="YYYY-MM", help="the month to report, which stays Provisional until it is over; the two before it are checked for late changes")
    sitegiant.add_argument("--previous", metavar="FOLDER", help="the result folder of the last run")
    sitegiant.add_argument("--first-run", action="store_true", help="there is no last run, so late changes cannot be shown")
    args = parser.parse_args(argv)
    from_sitegiant = args.sitegiant_payments or args.sitegiant_returns or args.sitegiant_orders or args.shopee_coins or args.shopee_files or args.sales_feed or args.stock_receives or args.month or args.previous or args.first_run
    if from_sitegiant:
        if args.shopee or args.lazada or args.statements_to:
            parser.error("SiteGiant's exports and the platforms' statements are two different checks; run them one at a time")
        if not (args.sitegiant_payments and args.sitegiant_returns and args.month):
            parser.error("give --sitegiant-payments, --sitegiant-returns and --month together")
        if args.stock_receives and not args.sales_feed:
            parser.error("--stock-receives needs --sales-feed")
        if bool(args.previous) == args.first_run:
            parser.error("give the last run's folder with --previous, or --first-run when there is none")
    elif not args.statements_to:
        parser.error("the following arguments are required: --statements-to")
    return args


def main(argv=None, today=None):
    args = read_arguments(argv)
    try:
        return run_sales(args, today or date.today()).exit_code if args.month else run(args)
    except (MatchError, ms.StatementError) as error:
        print(f"Stopped, nothing written: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
