"""The nightly check of AutoCount's Shopify sales against Shopify itself (#520 rows 98 and 168).

AutoCount's Shopify sales are too low: a refund can be taken off twice, and an item added by an exchange is not invoiced.
Every night this job reads Shopify's order records, read only, and AutoCount's files of the same night. It writes one list
with the orders that differ. AutoCount's figure plus the list is Shopify's own net sale, per order, item and day.

    python scripts/sales_checks_daily.py check-settings --config FILE
    python scripts/sales_checks_daily.py trial          --config FILE --to FOLDER    the list goes into that folder only
    python scripts/sales_checks_daily.py run            --config FILE

What always holds:

- The key can only read orders. With any other right, or one missing, the job stops before it reads an order. Its question
  names no buyer field.
- The list is made new every night from what AutoCount says that night. It remembers no earlier correction, so an order
  that somebody puts right in AutoCount leaves the list by itself and is never corrected twice. From the last good list it
  takes only since when an order stands on it.
- Shopify's figure is the amount less GST of the product lines and the refund adjustments, on the day in Singapore on which
  each happened. Shipping, tips, gift cards and test orders are left out.
- A line type the job does not know, a cut answer or a missing page stops it. The list of the night before stays. Only a
  line from before AutoCount's first day does not stop it, because that day is never compared: the run says what it left out.
- AutoCount plus the list must be Shopify's figure for every month, read back from the list itself. Else nothing is written.
- The list has order numbers and amounts: it stays in the finance folder and the private work folder. The screen and the
  status file have codes, days and counts only.

Exit codes: 0 done; 1 not done, the reason is on the screen; 2 the settings are not right; 3 a fault in this program.
Standard library only. Docs: docs/sales_checks.md
"""

import argparse
import contextlib
import csv
import io
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import marketplace_weekly as weekly
import sales_margin_outputs as outputs
import xb_daily_health as health

if str(weekly.REPO / "directlocal") not in sys.path:
    sys.path.append(str(weekly.REPO / "directlocal"))
import xb_shopify_direct as direct  # noqa: E402

JobError = weekly.JobError
SETTINGS_SCHEMA = "xb.sales_checks.settings.v1"
LIST_SCHEMA = "xb.shopify_differences.v1"
STATUS_SCHEMA = "xb.sales_checks.status.v1"
LIST_FILE, STATUS_FILE = "shopify_differences.json", "last_run_status.json"
KEY_STORE = "ai-agent-toolkit/env/"  # where `toolkit env` keeps a key in Windows Credential Manager

ROUNDING = 10  # cents. An order that is less than this off on every day is rounding
MOST_ROUNDING = 100  # cents in one month, all orders together
YOUNG_DAYS = 2  # so long an order or a refund may take to reach AutoCount
NEW_DAYS = 7  # so long an order counts as new: after it came on the list or went wrong on it, and after its own last day
MOST_ASKED_BY_NAME = 20  # orders AutoCount has and Shopify's list lacks. More than that and the list was not whole

# Why an order is on the list, the largest cause first: a month's amounts stand under an order's first reason.
NO_NUMBER, NOT_YET, NEVER, NOT_IN_SHOPIFY = "no_order_number", "not_in_autocount_yet", "never_in_autocount", "not_in_shopify"
TWICE, NOT_INVOICED, LIST_PRICE, NO_GST, GIFT_CARD = "refund_twice", "replacement_not_invoiced", "credit_note_at_list_price", "no_gst", "gift_card"
ON_NO_ITEM, OTHER_DAY, NOT_EXPLAINED = "money_on_no_item", "credit_note_on_another_day", "not_explained"

NO_ITEM = "\0no item"  # AutoCount's money that no item of its document could take, in the place of an item code. In the list it is null

CODES = {
    "done": (0, "The new list is made and the Hub can read it."),
    "tried": (0, "A trial: the list is in the folder you named. Nothing else was touched."),
    "settings_ok": (0, "The settings are complete."),
    **{code: weekly.CODES[code] for code in (
        "settings_invalid", "internal_error", "run_in_progress", "work_folder_error",
        "autocount_missing", "autocount_failed", "autocount_old", "autocount_incomplete")},
    "autocount_unreadable": (1, "A nightly file of AutoCount does not have the shape this job knows."),
    "key_missing": (1, "A key is not in toolkit env on this computer. Its name is given."),
    "shopify_key_refused": (1, "Shopify does not accept the key, or it was not saved whole."),
    "shopify_orders_refused": (1, "The key is right, but Shopify does not let the app read orders: its access to protected customer data is missing."),
    "shopify_rights_differ": (1, "The key must have exactly two rights: read orders, and read orders older than 60 days. No order was read."),
    "shopify_wrong_store": (1, "The key belongs to another store. No order was read."),
    "shopify_not_reached": (1, "Shopify did not answer in time."),
    "shopify_cut_short": (1, "Shopify's answer was not whole, so it was not used."),
    "shopify_unknown_line": (1, "An order has a type of line this job does not know. It must be told how to count it."),
    "does_not_add_up": (1, "AutoCount plus the list is not Shopify's figure for a month, so the list was not used."),
    "list_not_copied": (1, "The list is made, but it could not be written into the finance folder. The next run tries again."),
}
# What the Shopify client says, as the code a person reads. Everything else is an answer that cannot be used.
SHOPIFY_CODES = {
    **dict.fromkeys(("shopify_auth_rejected", "shopify_client_credentials_rejected", "shopify_shop_unavailable",
                     "shopify_not_found", "shopify_token_missing"), "shopify_key_refused"),
    "shopify_access_denied": "shopify_orders_refused",
    "shopify_token_scope_not_minimal": "shopify_rights_differ",
    "shopify_store_identity_mismatch": "shopify_wrong_store",
    **dict.fromkeys(("shopify_transport_failed", "shopify_token_request_failed", "shopify_retry_budget_exhausted", "shopify_retry_after_exceeds_bound",
                     "poller_time_budget_exceeded", "shopify_http_error"), "shopify_not_reached"),
}


# ---------------------------------------------------------------------------------------------
# Settings


@dataclass(frozen=True)
class Settings:
    store_gid: str
    shop_domain: str
    api_version: str
    client_id_name: str  # names in toolkit env, never the keys themselves
    client_secret_name: str
    autocount_finance_folder: Path
    autocount_sales_folder: Path
    list_file: Path
    work_folder: Path
    adjustment_item_code: str  # the line the order sync puts on an invoice when an item comes back
    max_autocount_age_hours: int

    PATHS = ("autocount_finance_folder", "autocount_sales_folder", "list_file", "work_folder")
    SHOPIFY = {"store_gid": r"gid://shopify/Shop/[1-9][0-9]{0,19}", "shop_domain": r"[a-z0-9-]+\.(myshopify\.com|synthetic\.invalid)",
               "api_version": direct.dl.API_VERSION_RE.pattern, "client_id_name": r"[A-Z][A-Z0-9]*(_[A-Z0-9]+){2,}",
               "client_secret_name": r"[A-Z][A-Z0-9]*(_[A-Z0-9]+){2,}"}

    @classmethod
    def load(cls, path):
        try:
            raw = weekly._json(Path(path).read_bytes())
        except OSError:
            raw = None
        if raw is None:
            raise JobError("settings_invalid", "the file cannot be read")
        for key in sorted({"schema", "shopify", *cls.PATHS, "adjustment_item_code", "max_autocount_age_hours"} ^ (set(raw) - {"notes"})):
            raise JobError("settings_invalid", key)
        cls._require(raw["schema"] == SETTINGS_SCHEMA, "schema")
        shopify, values = raw["shopify"], {}
        cls._require(isinstance(shopify, dict) and set(shopify) == set(cls.SHOPIFY), "shopify")
        for key, pattern in cls.SHOPIFY.items():
            cls._require(isinstance(shopify[key], str) and re.fullmatch(pattern, shopify[key]) and "REPLACE" not in shopify[key], f"shopify.{key}")
            values[key] = shopify[key]
        for key in cls.PATHS:
            text = raw[key]
            cls._require(isinstance(text, str) and os.path.isabs(text) and "REPLACE" not in text and ".." not in Path(text).parts, key)
            values[key] = Path(text)
        cls._require(values["list_file"].name == LIST_FILE, "list_file")
        cls._require(not in_a_clone(values["work_folder"]), "work_folder")
        code, hours = raw["adjustment_item_code"], raw["max_autocount_age_hours"]
        cls._require(isinstance(code, str) and code.strip() == code != "" and "REPLACE" not in code, "adjustment_item_code")
        cls._require(type(hours) is int and 1 <= hours <= 72, "max_autocount_age_hours")
        return cls(**values, adjustment_item_code=code, max_autocount_age_hours=hours)

    @staticmethod
    def _require(good, key):
        if not good:
            raise JobError("settings_invalid", key)


def in_a_clone(folder):
    """Real orders never go into a clone that could be published."""
    folder = folder.resolve()
    return any((place / ".git").exists() for place in (folder, *folder.parents))


def read_key(name):
    """One key of toolkit env, from where it keeps it. It is never printed or written."""
    try:
        return health.read_credential_bytes(KEY_STORE + name).decode("utf-8")
    except (health.CredentialUnavailable, UnicodeDecodeError):
        raise JobError("key_missing", name) from None


# ---------------------------------------------------------------------------------------------
# Shopify

# Sizes that keep one question below Shopify's limit of 1,000 points. An order with more events or lines is read by itself.
ORDERS_ON_A_PAGE, EVENTS_ON_A_PAGE, LINES_ON_A_PAGE, LINES_IN_ONE_ORDER = 6, 3, 5, 60
_LINE = """
fragment SaleLine on Sale {
  actionType lineType quantity
  totalAmount { shopMoney { amount } }
  totalTaxAmount { shopMoney { amount } }
  totalDiscountAmountAfterTaxes { shopMoney { amount } }
  ... on ProductSale { lineItem { sku } }
}"""
ORDERS_QUERY = """query XbSalesChecksOrders($first: Int, $after: String, $search: String) {
  orders(first: $first, after: $after, query: $search, sortKey: ID) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id name edited test
      agreements(first: %d) {
        pageInfo { hasNextPage endCursor }
        nodes { happenedAt sales(first: %d) { pageInfo { hasNextPage endCursor } nodes { ...SaleLine } } }
      }
    }
  }
}""" % (EVENTS_ON_A_PAGE, LINES_ON_A_PAGE) + _LINE
ONE_ORDER_QUERY = """query XbSalesChecksOneOrder($id: ID!, $event: String, $line: String) {
  order(id: $id) {
    id name edited test
    agreements(first: 1, after: $event) {
      pageInfo { hasNextPage endCursor }
      nodes { happenedAt sales(first: %d, after: $line) { pageInfo { hasNextPage endCursor } nodes { ...SaleLine } } }
    }
  }
}""" % LINES_IN_ONE_ORDER + _LINE

PRODUCT, ADJUSTMENT, GIFT = "PRODUCT", "ADJUSTMENT", "GIFT_CARD"
NO_SALE = ("SHIPPING", "TIP")  # in no net sale, as in Shopify's own report
LINE_TYPES = (PRODUCT, ADJUSTMENT, GIFT, *NO_SALE)
TYPE_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,39}")  # as Shopify names one: it can stand on the screen
ACTIONS = ("ORDER", "RETURN", "UPDATE")


@dataclass(frozen=True)
class SaleLine:
    """Money in cents."""
    day: date
    type: str
    action: str
    code: str  # empty when Shopify has none
    units: int
    amount: int
    tax: int
    discount: int

    @property
    def net(self):
        return self.amount - self.tax


@dataclass(frozen=True)
class ShopifyOrder:
    name: str
    edited: bool
    lines: tuple  # of its product, adjustment and gift card lines
    left_out: tuple = ()  # the unknown type of each line from before AutoCount's first day

    @property
    def counted(self):
        return [line for line in self.lines if line.type != GIFT]


def _cut_short(good):
    if not good:
        raise JobError("shopify_cut_short")


@contextlib.contextmanager
def _in_our_words():
    """What the Shopify client says, as one of this job's codes."""
    try:
        yield
    except direct.ShopifyDirectError as error:
        raise JobError(SHOPIFY_CODES.get(error.code, "shopify_cut_short"), error.code) from None


class ShopifyOrders(direct.ShopifyDirectClient):
    """Reads order records with a key that has two rights and no other."""

    accepted_scopes = frozenset({frozenset({"read_orders", "read_all_orders"})})
    max_total_wait_seconds = 600  # reading all orders costs more points than Shopify hands out in one go
    MOST_SECONDS = 1200  # the task itself is stopped after 30 minutes

    def __init__(self, settings, read_key, transport):
        with _in_our_words():
            tokens = direct.ClientCredentialsTokenProvider(
                settings.shop_domain, read_key(settings.client_id_name), read_key(settings.client_secret_name),
                transport=transport, clock=lambda: datetime.now(direct.timezone.utc), accepted_scopes=self.accepted_scopes)
        super().__init__(shop_domain=settings.shop_domain, api_version=settings.api_version, token_provider=tokens, transport=transport,
                         sleep=lambda seconds: direct.time.sleep(seconds), deadline=direct.time.monotonic() + self.MOST_SECONDS)
        self._store_gid = settings.store_gid

    def _query_allowed(self, query):
        return query in (direct.SESSION_QUERY, ORDERS_QUERY, ONE_ORDER_QUERY)

    def read(self, first_day, wanted):
        """{number: order} of every order that changed since `first_day`, and of the `wanted` numbers when Shopify has them."""
        with _in_our_words():
            self.verify_session(store_gid=self._store_gid)
            since = datetime(first_day.year, first_day.month, first_day.day) - timedelta(hours=8)
            found = self._orders(f"updated_at:>='{since:%Y-%m-%dT%H:%M:%SZ}'", first_day)
            missing = sorted(set(wanted) - set(found))
            _cut_short(found and len(missing) <= MOST_ASKED_BY_NAME)
            for number in missing:
                found.update({name: order for name, order in self._orders(f"name:'{number}'", first_day).items() if name == number})
        return found

    def _orders(self, search, first_day):
        found, after = {}, None
        while True:
            page = self.execute(ORDERS_QUERY, {"first": ORDERS_ON_A_PAGE, "after": after, "search": search}).get("orders")
            nodes, following = self._page(page, after)
            for node in nodes:
                order = self._order(node, first_day)
                _cut_short(order.name not in found)
                found[order.name] = order
            if following is None:
                return found
            after = following

    @staticmethod
    def _page(page, after=None):
        """(its nodes, where the next page starts or None)"""
        try:
            nodes, more, cursor = page["nodes"], page["pageInfo"]["hasNextPage"], page["pageInfo"]["endCursor"]
        except (KeyError, TypeError):
            raise JobError("shopify_cut_short") from None
        _cut_short(isinstance(nodes, list) and isinstance(more, bool))
        _cut_short(not more or (isinstance(cursor, str) and cursor not in ("", after)))
        return nodes, cursor if more else None

    def _order(self, node, first_day):
        try:
            events, more_events = self._page(node["agreements"])
            pages = [(event, *self._page(event["sales"])) for event in events]
            if more_events or any(more for _, _, more in pages):
                pages = self._one_by_one(node["id"])
            _cut_short(pages and isinstance(node["edited"], bool) and isinstance(node["test"], bool) and re.fullmatch(r"#\S{1,30}", node["name"]))
            lines = [self._line(event["happenedAt"], line, first_day) for event, sales, _ in pages for line in sales]
        except (KeyError, TypeError, ValueError, ArithmeticError):
            raise JobError("shopify_cut_short") from None
        if node["test"]:
            lines = []
        return ShopifyOrder(node["name"], node["edited"], tuple(line for line in lines if line.type in (PRODUCT, ADJUSTMENT, GIFT)),
                            tuple(line.type for line in lines if line.type not in LINE_TYPES))

    def _one_by_one(self, gid):
        pages, event_after, line_after = [], None, None
        while True:
            order = self.execute(ONE_ORDER_QUERY, {"id": gid, "event": event_after, "line": line_after})["order"]
            _cut_short(order["id"] == gid)
            events, more_events = self._page(order["agreements"], event_after)
            (event,) = events
            sales, more_lines = self._page(event["sales"], line_after)
            pages.append((event, sales, None))
            if more_lines is None and more_events is None:
                return pages
            line_after = more_lines
            event_after = event_after if more_lines else more_events

    @staticmethod
    def _line(happened_at, raw, first_day):
        """One line. A type nobody has decided on stops the job, but for one from before the first day that is compared."""
        kind, action = raw["lineType"], raw["actionType"]
        day = (datetime.strptime(happened_at, "%Y-%m-%dT%H:%M:%SZ") + timedelta(hours=8)).date()
        never_compared = kind not in LINE_TYPES and day < first_day and TYPE_NAME.fullmatch(str(kind))
        for word, known in () if never_compared else ((kind, LINE_TYPES), (action, ACTIONS)):
            if word not in known:
                raise JobError("shopify_unknown_line", word if TYPE_NAME.fullmatch(str(word)) else "")
        amount, tax, discount = (cents(raw[key]["shopMoney"]["amount"]) for key in ("totalAmount", "totalTaxAmount", "totalDiscountAmountAfterTaxes"))
        units = raw["quantity"] if kind == PRODUCT else 0
        _cut_short(type(units) is int)
        code = (raw["lineItem"]["sku"] or "").strip() if kind == PRODUCT else ""
        return SaleLine(day, kind, action, code, units, amount, tax, discount)


def cents(text):
    value = Decimal(text) * 100
    _cut_short(isinstance(text, str) and value == value.to_integral_value())
    return int(value)


# ---------------------------------------------------------------------------------------------
# AutoCount


@dataclass(frozen=True)
class Document:
    day: date
    type: str
    number: str
    order: str  # empty when AutoCount has none
    lines: tuple  # of (item code or NO_ITEM, units, net cents, cost cents)


class AutoCountSales:
    """Last night's Shopify documents. `checked_to` is the last day that both sides have whole."""

    def __init__(self, settings, now):
        self._files = weekly.AutoCountFiles(settings, now)
        self.read_at, self.read_on = self._files.read_at, self._files.read_on
        self.checked_to = self.read_on - timedelta(days=1)
        try:
            self._read_documents()
            self._read_sales_lines(settings.adjustment_item_code)
        except (KeyError, IndexError, TypeError, ValueError, ArithmeticError, EOFError, OSError):
            raise JobError("autocount_unreadable") from None

    def _read_documents(self):
        raw = self._files.order_lines()
        self.first_day = date.fromisoformat(raw["data_from"])
        shopify = [channel["name"] for channel in raw["channels"]].index(outputs.SHOPIFY_CHANNEL)
        self.documents, self._newest_cost = [], {}
        for row in sorted((dict(zip(raw["document_fields"], row, strict=True)) for row in raw["documents"]), key=lambda row: row["day"]):
            lines = []
            for line in (dict(zip(raw["line_fields"], line, strict=True)) for line in row["lines"]):
                code, units = raw["items"][line["item"]], Decimal(str(line["units"]))
                lines.append((code, units, int(line["net_sale"]), int(line["cost"])))
                if units and line["cost"]:
                    self._newest_cost[code] = line["cost"] / units
            if row["channel"] == shopify:
                day = self.first_day + timedelta(days=row["day"])
                self.documents.append(Document(day, row["doc_type"], row["doc_no"], row["shopify_order"], tuple(lines)))

    def _read_sales_lines(self, adjustment_code):
        """What the order lines do not have: the money on no item, and the orders that still have the plugin's own line on an invoice.

        A discount line gives its money to the items of its document. What it has left has no item there to take it, for
        example on a correction with only an adjustment line. The Hub counts it as sales on no product, so it counts here."""
        adjusted, on_no_item = defaultdict(Decimal), defaultdict(Decimal)
        for _, data in self._files.sales_lines_from(self.first_day):
            for row in csv.DictReader(io.StringIO(data.decode("utf-8"))):
                if row["channel"] != outputs.SHOPIFY_CHANNEL:
                    continue
                if row["item_code"] == adjustment_code:
                    adjusted[row["mp_order_id"].strip()] += Decimal(row["subtotal"])
                if row["kind"] == "discount" and Decimal(row["net_subtotal"]):
                    on_no_item[(date.fromisoformat(row["doc_date"]), row["doc_type"], row["doc_no"])] += Decimal(row["net_subtotal"])
        self.adjusted = {order for order, amount in adjusted.items() if amount}
        for place, document in enumerate(self.documents):
            net = on_no_item.pop((document.day, document.type, document.number), None)
            if net is not None:  # also when its amounts cancel out: one of them can be changed later
                net = outputs.to_cents(net)
                self.documents[place] = replace(document, lines=(*document.lines, (NO_ITEM, 0, net, 0)))
        if any(day >= self.first_day for day, _, _ in on_no_item):
            raise ValueError  # money of a document that the order lines do not have

    def unit_cost(self, code, documents):
        """What the item cost on this order, else what it cost last anywhere. None when AutoCount never sold it."""
        own = [cost / units for document in documents for item, units, _, cost in document.lines if item == code and units]
        return own[0] if own else self._newest_cost.get(code)


# ---------------------------------------------------------------------------------------------
# The comparison


@dataclass
class Difference:
    """One order that differs. Days, item codes, units and cents; the cost is None when AutoCount has none for the item."""
    order: str
    document: str  # its number, only for a document without an order number
    why: list
    to_put_right: bool
    autocount: tuple  # what AutoCount has of it, so that the Hub sees when that changed after this list: _in_the_order_lines()
    shopify: tuple
    lines: list  # of (day, item code or NO_ITEM, units, net cents, cost cents)
    last_day: date  # of the last sale, refund or document. A refund of today can make the day of an old sale differ

    def as_written(self, first_day):
        units, net, documents, sold = self.autocount
        return {"order": self.order, "document": self.document, "why": self.why, "to_put_right": self.to_put_right,
                "autocount": [_number(units), net], "autocount_documents": documents, "autocount_lines": [[(day - first_day).days, code, _number(units), net] for day, code, units, net in sold], "shopify": [_number(self.shopify[0]), self.shopify[1]],
                "lines": [[(day - first_day).days, None if code == NO_ITEM else code, _number(units), net, cost] for day, code, units, net, cost in self.lines]}


def _number(units):
    return int(units) if units == int(units) else float(units)


def _whole(value):
    return int(Decimal(value).quantize(Decimal(1), ROUND_HALF_UP))


class Comparison:
    """AutoCount against Shopify, order by order. The amounts never depend on the reason."""

    def __init__(self, books, orders):
        self._books, self._orders = books, orders
        self.differences, self.rounding_left = [], Counter()  # {month: cents of the orders that are only rounding off}
        by_order = defaultdict(list)
        for document in books.documents:
            if document.order:
                by_order[document.order].append(document)
            elif document.day <= books.checked_to:
                difference = self._without_a_number(document)
                self.differences += [difference] if difference else []
        for number in {*by_order, *orders}:
            difference = self._compare(number, by_order[number])
            self.differences += [difference] if difference else []
        self.differences.sort(key=lambda d: (len(d.order), d.order, d.document))

    def _without_a_number(self, document):
        """Shopify's side of it stands under its own order, so this one is left out: together they would count twice. None when it sells nothing."""
        has = self._in_autocount([document])
        if not any(any(figures[:2]) for figures in has.values()):
            return None
        lines = [(day, code, -units, -net, -cost) for (day, code), (units, net, cost) in sorted(has.items()) if units or net or code == NO_ITEM]
        return Difference("", document.number, [NO_NUMBER], True, self._in_the_order_lines([document]), (0, 0), lines, document.day)

    def _compare(self, number, documents):
        ours, theirs = self._in_autocount(documents), self._in_shopify(self._orders.get(number))
        self._give_codes(theirs, ours)
        per_day, units = Counter(), Counter()
        for sign, side in ((-1, ours), (1, theirs)):
            for (day, code), figures in side.items():
                per_day[day] += sign * figures[1]
                units[code] += sign * figures[0]
        order = self._orders.get(number)
        items_differ, on_no_item = any(units.values()), any(code == NO_ITEM and net for (_, code), (_, net, _) in ours.items())
        # Money on no item has no day in the Hub, so an order with some is on the list also when each day adds up.
        if all(abs(net) < ROUNDING for net in per_day.values()) and not on_no_item and not (order and order.edited and items_differ):
            for day, net in per_day.items():
                self.rounding_left[f"{day:%Y-%m}"] += net
            return None
        lines = []
        for day, code in sorted({*ours, *theirs}):
            (had, had_net, _), (has, net) = ours.get((day, code), (0, 0, 0)), theirs.get((day, code), (0, 0))
            # Money on no item keeps its line also when it cancels out: it tells the Hub that a later change of it cannot be seen in the order lines.
            if has != had or net != had_net or code == NO_ITEM:
                lines.append((day, code, has - had, net - had_net, self._cost(code, documents, has - had)))
        off = sum(per_day.values())
        adds_up = abs(off) < ROUNDING
        why = self._why(order, documents, [line for line in lines if any(line[2:4])], any(change > 0 for change in units.values()), ON_NO_ITEM if on_no_item and adds_up else OTHER_DAY if adds_up and not items_differ else NOT_EXPLAINED)
        wrong = why != [NOT_YET] and (items_differ or not adds_up)
        days = [thing.day for thing in (*documents, *(order.lines if order else ())) if thing.day <= self._books.checked_to]
        return Difference(number, "", why, wrong, self._in_the_order_lines(documents), _sum(theirs), lines, max(days))

    def _in_autocount(self, documents):
        """{(day, item code): [units, net, cost]}"""
        found = defaultdict(lambda: [0, 0, 0])
        for document in documents:
            if document.day <= self._books.checked_to:
                for code, *figures in document.lines:
                    found[(document.day, code)] = [a + b for a, b in zip(found[(document.day, code)], figures)]
        return dict(found)

    def _in_the_order_lines(self, documents):
        """(units, net, number of documents, [(day, item code, units, net)]) as a reader finds them in the nightly order lines, which have no money on no item."""
        sold = {key: figures for key, figures in self._in_autocount(documents).items() if key[1] != NO_ITEM and any(figures[:2])}
        return (*_sum(sold), sum(document.day <= self._books.checked_to for document in documents), [(*key, *figures[:2]) for key, figures in sorted(sold.items())])

    def _in_shopify(self, order):
        """{(day, item code): [units, net]}. Money that is on no item goes to the largest item of that day, else of any day."""
        found, sold = defaultdict(lambda: [0, 0]), Counter()
        counted = order.counted if order else []
        for line in counted:
            if line.type == PRODUCT:
                sold[(line.day, line.code)] += line.net
        for line in counted:
            if self._books.first_day <= line.day <= self._books.checked_to:
                code = line.code
                if line.type == ADJUSTMENT:
                    near = {k: v for k, v in sold.items() if k[0] == line.day} or sold
                    code = max(sorted(near), key=lambda k: abs(near[k]))[1] if near else ""
                figures = found[(line.day, code)]
                figures[0] += line.units
                figures[1] += line.net
        return {key: figures for key, figures in found.items() if any(figures)}

    @staticmethod
    def _give_codes(theirs, ours):
        """A Shopify line without a code takes the only AutoCount item of the same order, day and units."""
        for key in [key for key in theirs if not key[1]]:
            same = [k for k, figures in ours.items() if k[0] == key[0] and k[1] != NO_ITEM and k not in theirs and figures[0] == theirs[key][0]]
            if len(same) == 1:
                theirs[same[0]] = theirs.pop(key)

    def _cost(self, code, documents, units):
        each = self._books.unit_cost(code, documents) if units else 0
        return None if each is None else _whole(units * each)

    def _why(self, order, documents, lines, lacks_an_item, otherwise):
        if all((self._books.read_on - line[0]).days < YOUNG_DAYS for line in lines):
            return [NOT_YET]
        if order is None:
            return [NOT_IN_SHOPIFY]
        if not documents:
            return [NEVER]
        credited = any(document.type == "CN" for document in documents)
        bought = [line for line in order.lines if line.type == PRODUCT and line.action == "ORDER" and line.amount]
        why = [reason for reason, holds in (
            (TWICE, credited and order.name in self._books.adjusted),
            (NOT_INVOICED, order.edited and lacks_an_item),
            (LIST_PRICE, self._at_list_price(bought, documents)),
            (NO_GST, bought and not any(line.tax for line in bought)),
            (GIFT_CARD, any(line.type == GIFT for line in order.lines))) if holds]
        return why or [otherwise]

    @staticmethod
    def _at_list_price(bought, documents):
        """Whether a credit note gives back the price before the discount."""
        for document in documents:
            for code, units, net, _ in document.lines if document.type == "CN" else ():
                for line in bought:
                    if line.code == code and line.discount > 0 and line.units > 0 and units:
                        paid = Decimal(line.net) / line.units
                        at_list = paid * (line.amount + line.discount) / line.amount
                        if abs(net / units - at_list) <= 2 < at_list - paid:
                            return True
        return False


def _sum(side):
    return sum(figures[0] for figures in side.values()), sum(figures[1] for figures in side.values())


# ---------------------------------------------------------------------------------------------
# The list


def how_wrong(to_put_right, why):
    """0: nothing to do, 1: to put right, 2: and nobody knows why."""
    return bool(to_put_right) + (NOT_EXPLAINED in why)


class DifferencesList:
    """The file the Hub reads, as bytes."""

    BASIS = ("Shopify's own net sale less AutoCount's, without GST and shipping, in cents. day counts from data_from. AutoCount's figure of an order holds "
             "until checked_to. cost is AutoCount's; null when it never sold the item. Add every line of an order, or none. "
             "item_code null takes off money that AutoCount has on no item, which sales_item_days has under unallocated; also 0, when it cancels out. "
             "since is the night on which the order came on the list or went wrong on it; on the first list its own last day.")

    def __init__(self, data):
        self.data, self.raw = data, weekly._json(data)
        if self.raw is None or self.raw.get("schema") != LIST_SCHEMA:
            raise ValueError
        self.list_of = date.fromisoformat(self.raw["autocount_as_of"][:10])
        self.orders, self.counts = self.raw["orders"], self.raw["counts"]
        self._stood = {(order["order"], order["document"]): (how_wrong(order["to_put_right"], order["why"]), date.fromisoformat(order["since"])) for order in self.orders}

    def since(self, difference, tonight):
        """Since when the order stands on the list as it does tonight. One that was not on this list, or that got worse, counts from tonight."""
        wrong, since = self._stood.get((difference.order, difference.document), (-1, None))
        return since if wrong >= how_wrong(difference.to_put_right, difference.why) else tonight

    @classmethod
    def make(cls, books, orders, now, last=None):
        """`last` is the last good list. Only the day on which an order came on the list is taken from it, never an amount."""
        comparison = Comparison(books, orders)
        found, months = comparison.differences, cls._months(books, orders, comparison)
        since = {id(d): last.since(d, books.read_on) if last else d.last_day for d in found}
        new = {id(d) for d in found if (books.read_on - max(since[id(d)], d.last_day)).days <= NEW_DAYS}
        right, unexplained = [d for d in found if d.to_put_right], [d for d in found if NOT_EXPLAINED in d.why]
        raw = {
            "schema": LIST_SCHEMA, "made_at": now.isoformat(timespec="seconds"), "autocount_as_of": books.read_at.isoformat(),
            "data_from": str(books.first_day), "checked_to": str(books.checked_to), "basis": cls.BASIS,
            "line_fields": ["day", "item_code", "units", "net_sale", "cost"],
            "orders": [{**d.as_written(books.first_day), "since": str(since[id(d)])} for d in found], "months": months,
            "counts": {
                "orders_compared": len(orders), "to_put_right": len(right), "new_to_put_right": sum(id(d) in new for d in right),
                "not_explained": len(unexplained), "new_not_explained": sum(id(d) in new for d in unexplained),
                "lines_without_cost": sum(line[4] is None for d in found for line in d.lines),
                "by_reason": dict(sorted(Counter(reason for d in found for reason in d.why).items())),
                "left_out_before_first_day": dict(sorted(Counter(kind for order in orders.values() for kind in order.left_out).items()))}}
        made = cls((json.dumps(raw, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        made._must_add_up()
        return made

    @staticmethod
    def _months(books, orders, comparison):
        """Both totals, each straight from its own source, and what lies between them."""
        months = defaultdict(lambda: {"autocount": 0, "shopify": 0, "rounding_left": 0, "reasons": Counter()})
        for document in books.documents:
            if document.day <= books.checked_to:
                months[f"{document.day:%Y-%m}"]["autocount"] += sum(line[2] for line in document.lines)
        for order in orders.values():
            for line in order.counted:
                if books.first_day <= line.day <= books.checked_to:
                    months[f"{line.day:%Y-%m}"]["shopify"] += line.net
        for month, left in comparison.rounding_left.items():
            months[month]["rounding_left"] += left
        for difference in comparison.differences:
            for day, _, _, net, _ in difference.lines:
                months[f"{day:%Y-%m}"]["reasons"][difference.why[0]] += net
        return dict(sorted(months.items()))

    def _must_add_up(self):
        """From the finished file: AutoCount plus its lines is Shopify, but for the rounding, and that is small."""
        lines, first_day = Counter(), date.fromisoformat(self.raw["data_from"])
        for order in self.raw["orders"]:
            for day, _, _, net, _ in order["lines"]:
                lines[f"{first_day + timedelta(days=day):%Y-%m}"] += net
        for month, figures in self.raw["months"].items():
            if figures["autocount"] + lines[month] + figures["rounding_left"] != figures["shopify"] or abs(figures["rounding_left"]) > MOST_ROUNDING:
                raise JobError("does_not_add_up", month)


class ListFile:
    """The last good list in the private work folder, and the Hub's copy of it, which follows."""

    def __init__(self, settings):
        self._own, self._hub = settings.work_folder / LIST_FILE, settings.list_file

    def last(self):
        """The last good list. None before the first, and when it is damaged: tonight's list does not need it."""
        try:
            return DifferencesList(self._own.read_bytes())
        except (FileNotFoundError, KeyError, TypeError, ValueError):
            return None

    def keep(self, made):
        weekly._write_whole(self._own, made.data)

    def give_to_the_hub(self, made):
        """Write it over the Hub's copy in place and read it back. This also puts right a copy that was cut short.

        When that fails, the copy from before is put back: half a list is no list."""
        try:
            if not self._hub.exists():
                with open(self._hub, "xb"):  # the folder itself is never made: a drive that is not there must be seen
                    pass
            before = self._hub.read_bytes()
            try:
                self._write(made.data)
            except OSError:
                self._write(before)
                raise
        except OSError:
            raise JobError("list_not_copied") from None

    def _write(self, data):
        """The opening brace goes in last: the start of a new list with the end of an old one behind it can be read as a list."""
        if self._hub.read_bytes() != data:
            for whole in (b" " + data[1:], data) if data else (data,):
                weekly._write_in_place(self._hub, whole)
        if self._hub.read_bytes() != data:
            raise OSError

    def the_hub_has(self):
        """The list that the Hub can read now, or None."""
        try:
            return DifferencesList(self._hub.read_bytes())
        except (KeyError, TypeError, ValueError, OSError):
            return None


# ---------------------------------------------------------------------------------------------
# The job


class SalesChecks:
    def __init__(self, settings, now, read_key, transport):
        self._settings, self._now, self._read_key, self._transport = settings, now, read_key, transport
        self._file = ListFile(settings)

    def make(self, last=None):
        """Tonight's list. `last` is the last good one, if there is one."""
        books = AutoCountSales(self._settings, self._now)
        if last and books.read_on < last.list_of:
            raise JobError("autocount_old")
        wanted = {document.order for document in books.documents if document.order}
        orders = ShopifyOrders(self._settings, self._read_key, self._transport).read(books.first_day, wanted)
        return DifferencesList.make(books, orders, self._now, last)

    def trial(self, folder):
        if folder.resolve() == self._settings.list_file.parent.resolve() or in_a_clone(folder):
            raise JobError("settings_invalid", "--to")
        made = self.make()
        weekly._write_whole(folder / LIST_FILE, made.data)
        return made

    def run(self):
        """(code, where, the list the Hub can read now or None). Whatever happens, the status file says how the night ended."""
        code, where, last = "done", "", None
        try:
            last = self._file.last()
            made = self.make(last)
            self._file.keep(made)
            last = made
        except JobError as error:
            code, where = error.code, error.where
        except OSError:
            code = "work_folder_error"
        except Exception as error:  # the task must leave a status whatever is wrong
            code, where = "internal_error", type(error).__name__
        if last:
            try:
                self._file.give_to_the_hub(last)
            except JobError as error:
                code = error.code if code == "done" else code  # the first thing that went wrong is what a person must know
        shown = self._file.the_hub_has()
        self._write_status(code, shown)
        return code, where, shown

    def _no_list_since(self):
        """The Hub has no list tonight. The day of the last one it had, as the status of the run before says; when it says neither, today."""
        try:
            before = json.loads((self._settings.work_folder / STATUS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            before = None
        return (before["list_of"] or before["no_list_since"]) if health.SalesChecksRules().valid(before) else str(self._now.date())

    def _write_status(self, code, shown):
        counts = shown.counts if shown else {}
        weekly._write_json(self._settings.work_folder / STATUS_FILE, {
            "schema": STATUS_SCHEMA, "finished_at": self._now.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "code": code, "exit": CODES[code][0],
            "list_of": shown and str(shown.list_of), "no_list_since": None if shown else self._no_list_since(), "orders": len(shown.orders) if shown else 0,
            **{name: counts.get(name, 0) for name in ("to_put_right", "new_to_put_right", "not_explained", "new_not_explained", "lines_without_cost")}})


# ---------------------------------------------------------------------------------------------
# Command line


def _said(code, where="", made=None):
    number, sentence = CODES[code]
    print(f"{sentence} ({code}){': ' + where if where else ''}", file=sys.stderr if number else sys.stdout)
    if made and not number:
        counts = made.counts
        print(f"Checked to {made.raw['checked_to']}: {counts['orders_compared']} orders of Shopify, {len(made.orders)} differ, {counts['to_put_right']} to put right, "
              f"{counts['not_explained']} not explained, {counts['lines_without_cost']} lines without a cost.")
        print("Reasons: " + (", ".join(f"{reason} {count}" for reason, count in counts["by_reason"].items()) or "none") + ".")
        left_out = counts["left_out_before_first_day"]
        if left_out:
            print(f"Left out from before {made.raw['data_from']}, of a type this job does not know: " + ", ".join(f"{kind} {count}" for kind, count in left_out.items()) + ".")
    return number


def main(argv=None, now=None, read_key=read_key, transport=None):
    parser = argparse.ArgumentParser(description="The nightly check of AutoCount's Shopify sales against Shopify.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check-settings", "read the settings and stop"), ("trial", "make the list in a folder of your own"), ("run", "one night")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--config", required=True, help="the private settings file")
        if name == "trial":
            command.add_argument("--to", required=True, type=Path, help="a private folder for the list")
    args = parser.parse_args(argv)
    clock = (now or (lambda: datetime.now(weekly.SGT)))().replace(tzinfo=None)
    try:
        settings = Settings.load(args.config)
        if args.command == "check-settings":
            return _said("settings_ok")
        job = SalesChecks(settings, clock, read_key, transport or direct.UrllibTransport())
        with weekly.RunLock(settings.work_folder):
            return _said("tried", made=job.trial(args.to)) if args.command == "trial" else _said(*job.run())
    except JobError as error:
        return _said(error.code, error.where)
    except OSError:
        return _said("work_folder_error")


if __name__ == "__main__":
    sys.exit(main())
