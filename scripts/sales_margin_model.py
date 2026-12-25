"""Sales margin model: line dataset, settings, views, allocation and the "month is final" rules.

Pure functions and data classes only (no file writes). `sales_margin_build.py` reads the
files and writes the outputs; this module decides what the numbers are.

Line dataset (one CSV row per AutoCount document and item code, written by the VM extract):

    doc_type, doc_no, doc_date, order_id, mp_order_id, debtor_code, company_name,
    item_code, item_description, item_group, qty, subtotal, cost, location, outlet,
    last_modified[, source_ref, item_category, item_brand]

`subtotal` is the ex-GST local SubTotal and `cost` the stock cost, both already signed
(credit notes and returns negative). See docs/autocount2-automation/sales_margin_runbook.md.
"""

import calendar
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction

import overseas_cost

LINE_COLUMNS = (
    "doc_type", "doc_no", "doc_date", "order_id", "mp_order_id", "debtor_code", "company_name",
    "item_code", "item_description", "item_group", "qty", "subtotal", "cost", "location", "outlet",
    "last_modified",
)
# Optional: the till receipt a cash sale or invoice came from (double-count guard), and the item
# master's category and brand (written by the S2 extract; read by the per-item, per-day file), and what the
# extract adds to AutoCount's cost for goods from overseas suppliers (overseas_cost.py).
OPTIONAL_LINE_COLUMNS = ("source_ref", "item_category", "item_brand", "cost_added")
DOC_TYPES = ("IV", "CN", "POS", "CS", "DN")
KINDS = ("product", "discount", "fee")
CENT = Decimal("0.01")
ZERO = Decimal("0")

SETTINGS_KEYS = {
    "notes", "platforms", "fee_item_codes", "fee_item_group", "discount_item_groups", "discount_item_codes", "views",
    "double_count_guard", "final_rules", "pending_orders", "weekly_report_views", "sales_feed", "top_n",
    "customer_groups", "placeholder_item_codes", "cost_note",
}
VIEW_KEYS = {"name", "label", "group", "match", "doc_types", "debtor_codes", "locations", "outlets", "allocate"}
FINAL_RULE_KEYS = {
    "date": {"rule", "final_on_day_of_next_month", "stable_days"},
    "settlement": {
        "rule", "final_on_day_of_month_after_next", "resave_days", "accepted_exception_days", "stable_days",
    },
}
PENDING_KEYS = {"platform", "columns", "pending_error_prefix", "posted_status_values", "amount_basis"}
PENDING_COLUMNS = ("mp_order_id", "order_date", "status", "posted_at", "error", "amount")
CUSTOMER_GROUP_KEYS = {"channels", "groups", "default_group", "debtor_codes"}
# The two words for a sale with no brand, each one plain group. A brand is never read from an item's name or from
# its ItemType, which is often the supplier (#292).
BRAND_MISSING = "Brand missing in AutoCount"
# AutoCount's placeholder item (settings placeholder_item_codes): sales of a product code AutoCount does not
# know, so it has no brand and no cost.
UNMATCHED_ITEM = "Product not matched in AutoCount"


class BuildError(Exception):
    """A hard error: the run stops and reports `failure_class`. Never a provisional month."""

    def __init__(self, failure_class, message):
        super().__init__(f"{failure_class}: {message}")
        self.failure_class = failure_class


# ---------------------------------------------------------------------------------------------
# Settings


@dataclass(frozen=True)
class View:
    name: str
    label: str
    group: str  # "channel" (every line in exactly one) or "overlay" (extra cut of the same lines)
    match: str  # "filter" or "rest"
    doc_types: tuple
    debtor_codes: tuple
    locations: tuple
    outlets: tuple
    allocate: bool

    def matches(self, line):
        if self.match == "none":
            return False
        if self.doc_types and line.doc_type not in self.doc_types:
            return False
        if self.debtor_codes and line.debtor_code not in self.debtor_codes:
            return False
        if self.locations and line.location not in self.locations:
            return False
        if self.outlets and line.outlet not in self.outlets:
            return False
        return True


@dataclass(frozen=True)
class Settings:
    platforms: dict  # debtor_code -> platform name, in display order
    fee_item_codes: frozenset
    fee_item_group: str
    discount_item_groups: frozenset
    discount_item_codes: frozenset
    views: tuple
    double_count_guard: dict
    final_rules: dict  # platform name -> rule dict
    pending_orders: dict
    weekly_report_views: tuple
    priority_locations: tuple
    top_n: int
    digest: str
    # Customer groups (wholesale, key accounts ...) of the channels they split, from the private debtor
    # list in the VM settings: {"channels", "groups": [{name, label}], "default_group",
    # "debtor_codes": {code: group}}. Empty when not set.
    customer_groups: dict = field(default_factory=dict)
    # Item codes the order sync uses when it cannot match a SKU (for example "Default Item").
    placeholder_item_codes: frozenset = frozenset()
    # What a reader of a margin must know about the cost behind it, shown beside every margin. Private
    # wording: it lives in the VM settings only. Empty when there is nothing to say.
    cost_note: str = ""

    @property
    def platform_names(self):
        names = []
        for name in self.platforms.values():
            if name not in names:
                names.append(name)
        return names

    def view(self, name):
        for view in self.views:
            if view.name == name:
                return view
        raise KeyError(name)


def _str_list(value, where):
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise BuildError("settings", f"{where} must be a list of non-empty strings")
    return tuple(value)


def load_settings(raw):
    """Validate a parsed settings JSON object. Unknown keys are refused (they are usually typos)."""
    if not isinstance(raw, dict):
        raise BuildError("settings", "settings must be a JSON object")
    unknown = set(raw) - SETTINGS_KEYS
    if unknown:
        raise BuildError("settings", f"unknown settings keys: {sorted(unknown)}")
    platforms = raw.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        raise BuildError("settings", "platforms must map debtor codes to platform names")
    for code, name in platforms.items():
        if not code or not isinstance(name, str) or not name:
            raise BuildError("settings", "platforms must map debtor codes to platform names")
    fee_codes = frozenset(_str_list(raw.get("fee_item_codes"), "fee_item_codes"))
    if not fee_codes:
        raise BuildError("settings", "fee_item_codes is empty")
    fee_group = raw.get("fee_item_group", "")
    if not isinstance(fee_group, str):
        raise BuildError("settings", "fee_item_group must be a string")
    discount_groups = frozenset(_str_list(raw.get("discount_item_groups", []), "discount_item_groups"))
    # Discount and adjustment item codes (for example a manual adjustment or a customer discount
    # in the fee group, or the extract's NO-ITEM-CODE placeholder): shared over their document's
    # products on every channel, never an item sale.
    discount_codes = frozenset(_str_list(raw.get("discount_item_codes", []), "discount_item_codes"))
    if discount_codes & fee_codes:
        raise BuildError("settings", "discount_item_codes and fee_item_codes overlap")

    views = []
    for item in raw.get("views") or []:
        if not isinstance(item, dict):
            raise BuildError("settings", "each view must be an object")
        bad = set(item) - VIEW_KEYS
        if bad:
            raise BuildError("settings", f"view {item.get('name')!r} has unknown keys {sorted(bad)}")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise BuildError("settings", "every view needs a name")
        group = item.get("group", "channel")
        match = item.get("match", "filter")
        if group not in ("channel", "overlay") or match not in ("filter", "rest", "none"):
            raise BuildError("settings", f"view {name}: group must be channel/overlay, match filter/rest/none")
        if match == "none" and (set(item) & {"doc_types", "debtor_codes", "locations", "outlets", "allocate"}):
            # A view whose source is not known yet: it takes no lines, so it cannot carry a filter.
            raise BuildError("settings", f"view {name}: a match none view has no filter")
        doc_types = _str_list(item.get("doc_types", []), f"view {name} doc_types")
        if set(doc_types) - set(DOC_TYPES):
            raise BuildError("settings", f"view {name}: unknown doc types {sorted(set(doc_types) - set(DOC_TYPES))}")
        view = View(
            name=name,
            label=item.get("label") or name,
            group=group,
            match=match,
            doc_types=doc_types,
            debtor_codes=_str_list(item.get("debtor_codes", []), f"view {name} debtor_codes"),
            locations=_str_list(item.get("locations", []), f"view {name} locations"),
            outlets=_str_list(item.get("outlets", []), f"view {name} outlets"),
            allocate=bool(item.get("allocate", False)),
        )
        if view.match == "rest" and (view.group != "channel" or view.allocate):
            raise BuildError("settings", f"view {name}: a rest view must be a channel view without allocation")
        if view.match == "filter" and not (view.doc_types or view.debtor_codes or view.locations or view.outlets):
            # A filter view with no filter matches every line: as a channel it would take every sale.
            raise BuildError("settings", f"view {name} has no filter (doc_types, debtor_codes, locations or outlets)")
        if view.allocate:
            if not view.debtor_codes or set(view.debtor_codes) - set(platforms):
                raise BuildError("settings", f"view {name}: an allocated view needs debtor_codes listed in platforms")
            if set(view.doc_types) != {"IV", "CN"}:
                raise BuildError("settings", f"view {name}: an allocated (marketplace) view reads IV and CN only")
        views.append(view)
    names = [v.name for v in views]
    if len(set(names)) != len(names):
        raise BuildError("settings", "view names must be unique")
    if sum(1 for v in views if v.allocate) != 1:
        raise BuildError("settings", "exactly one view must have allocate: true (the marketplace view)")
    # Channel views are tried in order and the first match wins: a filtered view before the allocated one
    # would take marketplace lines out of the fee allocation.
    first = next((v for v in views if v.group == "channel" and v.match == "filter"), None)
    if first is None or not first.allocate:
        allocated = next(v.name for v in views if v.allocate)
        raise BuildError("settings", f"the allocated view {allocated} must be the first channel view with a filter")
    if sum(1 for v in views if v.match == "rest") > 1:
        raise BuildError("settings", "at most one rest view")

    guard = raw.get("double_count_guard") or {}
    if guard:
        if set(guard) - {"views", "primary_doc_type", "secondary_doc_types"}:
            raise BuildError("settings", "double_count_guard has unknown keys")
        for view_name in _str_list(guard.get("views", []), "double_count_guard.views"):
            if view_name not in names:
                raise BuildError("settings", f"double_count_guard names unknown view {view_name}")
        if guard.get("primary_doc_type") not in DOC_TYPES:
            raise BuildError("settings", "double_count_guard.primary_doc_type must be a doc type")
        _str_list(guard.get("secondary_doc_types", []), "double_count_guard.secondary_doc_types")

    final_rules = {}
    platform_names = list(dict.fromkeys(platforms.values()))
    for name, rule in (raw.get("final_rules") or {}).items():
        if name not in platform_names or not isinstance(rule, dict):
            raise BuildError("settings", f"final_rules: unknown platform {name!r}")
        kind = rule.get("rule")
        if kind not in FINAL_RULE_KEYS or set(rule) != FINAL_RULE_KEYS[kind]:
            raise BuildError("settings", f"final_rules.{name}: needs exactly {sorted(FINAL_RULE_KEYS.get(kind, {'rule'}))}")
        for key, value in rule.items():
            if key != "rule" and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise BuildError("settings", f"final_rules.{name}.{key} must be a whole number")
        final_rules[name] = dict(rule)
    missing_rules = set(platform_names) - set(final_rules)
    if missing_rules:
        raise BuildError("settings", f"final_rules missing for {sorted(missing_rules)}")

    pending = raw.get("pending_orders") or {}
    if pending:
        if set(pending) - PENDING_KEYS:
            raise BuildError("settings", f"pending_orders has unknown keys {sorted(set(pending) - PENDING_KEYS)}")
        if pending.get("platform") not in platform_names:
            raise BuildError("settings", "pending_orders.platform must be a platform name")
        columns = pending.get("columns")
        if not isinstance(columns, dict) or set(columns) != set(PENDING_COLUMNS):
            raise BuildError("settings", f"pending_orders.columns must name exactly {list(PENDING_COLUMNS)}")
        if pending.get("amount_basis") not in (None, "ex-GST", "inc-GST"):
            raise BuildError("settings", "pending_orders.amount_basis must be ex-GST, inc-GST or null")
        if not isinstance(pending.get("pending_error_prefix"), str) or not pending["pending_error_prefix"]:
            raise BuildError("settings", "pending_orders.pending_error_prefix is required")
        _str_list(pending.get("posted_status_values"), "pending_orders.posted_status_values")

    weekly = _str_list(raw.get("weekly_report_views", []), "weekly_report_views")
    for view_name in weekly:
        if view_name not in names:
            raise BuildError("settings", f"weekly_report_views names unknown view {view_name}")
    sales_feed = raw.get("sales_feed") or {}
    if set(sales_feed) - {"priority_locations"}:
        raise BuildError("settings", "sales_feed has unknown keys")
    top_n = raw.get("top_n", 10)
    if not isinstance(top_n, int) or isinstance(top_n, bool) or top_n < 1:
        raise BuildError("settings", "top_n must be a positive whole number")
    customer_groups = _customer_groups(raw.get("customer_groups"), views)
    placeholders = frozenset(_str_list(raw.get("placeholder_item_codes", []), "placeholder_item_codes"))
    cost_note = raw.get("cost_note", "")
    if not isinstance(cost_note, str) or cost_note != " ".join(cost_note.split()) or len(cost_note) > 400:
        raise BuildError("settings", "cost_note must be one line of at most 400 characters")
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()
    return Settings(
        platforms=dict(platforms),
        fee_item_codes=fee_codes,
        fee_item_group=fee_group,
        discount_item_groups=discount_groups,
        discount_item_codes=discount_codes,
        views=tuple(views),
        double_count_guard=dict(guard),
        final_rules=final_rules,
        pending_orders=dict(pending),
        weekly_report_views=weekly,
        priority_locations=_str_list(sales_feed.get("priority_locations", []), "sales_feed.priority_locations"),
        top_n=top_n,
        digest=digest,
        customer_groups=customer_groups,
        placeholder_item_codes=placeholders,
        cost_note=cost_note,
    )


def _customer_groups(raw, views):
    """Validate the customer_groups block (optional). Returns {} when it is not set."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or set(raw) != CUSTOMER_GROUP_KEYS:
        raise BuildError("settings", f"customer_groups needs exactly {sorted(CUSTOMER_GROUP_KEYS)}")
    channel_names = {v.name for v in views if v.group == "channel"}
    allocated = {v.name for v in views if v.allocate}
    channels = _str_list(raw["channels"], "customer_groups.channels")
    if not channels or set(channels) - channel_names or set(channels) & allocated:
        raise BuildError("settings", "customer_groups.channels must name channel views other than the marketplace view")
    groups = raw["groups"]
    if not isinstance(groups, list) or not groups:
        raise BuildError("settings", "customer_groups.groups must be a non-empty list")
    out_groups = []
    for g in groups:
        if not isinstance(g, dict) or set(g) - {"name", "label"} or not isinstance(g.get("name"), str) or not g["name"]:
            raise BuildError("settings", "each customer group needs a name (and an optional label)")
        label = g.get("label", g["name"])
        if not isinstance(label, str) or not label:
            raise BuildError("settings", f"customer group {g['name']}: label must be a non-empty string")
        out_groups.append({"name": g["name"], "label": label})
    names = [g["name"] for g in out_groups]
    if len(set(names)) != len(names):
        raise BuildError("settings", "customer group names must be unique")
    if raw["default_group"] not in names:
        raise BuildError("settings", "customer_groups.default_group must be one of the groups")
    codes = raw["debtor_codes"]
    if not isinstance(codes, dict) or not all(isinstance(k, str) and k for k in codes):
        raise BuildError("settings", "customer_groups.debtor_codes must map customer codes to group names")
    if any(v not in names for v in codes.values()):
        raise BuildError("settings", "customer_groups.debtor_codes names a group that is not listed")
    return {"channels": channels, "groups": out_groups, "default_group": raw["default_group"],
            "debtor_codes": dict(codes)}


def customer_group_of(line, channel, settings):
    """(group name, matched) of a line in a channel the customer groups split, else (None, None).

    A customer code that is not in the private list takes the default group and is counted as
    unmatched (Data checks), so a new customer is never dropped or guessed silently.
    """
    cg = settings.customer_groups
    if not cg or channel not in cg["channels"]:
        return None, None
    group = cg["debtor_codes"].get(line.debtor_code)
    if group is None:
        return cg["default_group"], False
    return group, True


# ---------------------------------------------------------------------------------------------
# Lines


@dataclass(frozen=True)
class Line:
    seq: int
    doc_type: str
    doc_no: str
    doc_date: date
    order_id: str
    mp_order_id: str
    debtor_code: str
    company_name: str
    item_code: str
    item_description: str
    item_group: str
    qty: Decimal
    subtotal: Decimal
    book_cost: Decimal  # AutoCount's own stock cost
    location: str
    outlet: str
    last_modified: object  # datetime or None
    source_ref: str = ""
    item_category: str = ""
    item_brand: str = ""
    cost_added: Decimal = ZERO

    @property
    def cost(self):
        """The cost every output shows: goods from overseas suppliers at the supplier's full price."""
        return self.book_cost + self.cost_added

    @property
    def overseas_part(self):
        """What the notes report as added. An impossible cost that was replaced by the average is not such a part."""
        return ZERO if overseas_cost.impossible_line(self.book_cost, self.qty) else self.cost_added

    @property
    def month(self):
        return self.doc_date.strftime("%Y-%m")

    @property
    def doc_key(self):
        return (self.doc_type, self.doc_no)


def _decimal(text, column, where):
    try:
        value = Decimal(text.strip())
    except (InvalidOperation, AttributeError):
        raise BuildError("line_value", f"{where}: {column} is not a number") from None
    if not value.is_finite():
        raise BuildError("line_value", f"{where}: {column} is not a number")
    return value


def _cents(value, where):
    """SubTotals are money in whole cents; vouchers and fees are shared out in cents."""
    if value != value.quantize(CENT):
        raise BuildError("line_value", f"{where}: subtotal is not in whole cents")
    return value


def _date(text, where):
    try:
        return date.fromisoformat(text.strip()[:10])
    except ValueError:
        raise BuildError("line_value", f"{where}: doc_date is not YYYY-MM-DD") from None


def _datetime(text, column, where):
    text = (text or "").strip()
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise BuildError("line_value", f"{where}: {column} is not an ISO date-time") from None
    if value.tzinfo is not None:
        raise BuildError("line_value", f"{where}: {column} must be local time without a zone")
    return value


def parse_lines(rows, header, source, start_seq=0):
    """Parse the line dataset. `rows` are dicts from csv.DictReader with `header` as fieldnames."""
    header = [h.strip() for h in (header or [])]
    missing = [c for c in LINE_COLUMNS if c not in header]
    if missing:
        raise BuildError("line_columns", f"{source} is missing columns {missing}")
    extra = [c for c in header if c not in LINE_COLUMNS and c not in OPTIONAL_LINE_COLUMNS]
    if extra:
        raise BuildError("line_columns", f"{source} has unexpected columns {extra}")
    lines = []
    for n, row in enumerate(rows, 2):
        where = f"{source} row {n}"
        if None in row:
            raise BuildError("line_value", f"{where}: more cells than columns")
        get = lambda c: (row.get(c) or "").strip()  # noqa: E731
        doc_type = get("doc_type").upper()
        if doc_type not in DOC_TYPES:
            raise BuildError("line_value", f"{where}: unknown doc_type {doc_type!r}")
        for required in ("doc_no", "item_code"):
            if not get(required):
                raise BuildError("line_value", f"{where}: {required} is blank")
        lines.append(Line(
            seq=start_seq + len(lines),
            doc_type=doc_type,
            doc_no=get("doc_no"),
            doc_date=_date(get("doc_date"), where),
            order_id=get("order_id"),
            mp_order_id=get("mp_order_id"),
            debtor_code=get("debtor_code"),
            company_name=get("company_name"),
            item_code=get("item_code"),
            item_description=get("item_description") or get("item_code"),
            item_group=get("item_group"),
            qty=_decimal(get("qty") or "0", "qty", where),
            subtotal=_cents(_decimal(get("subtotal"), "subtotal", where), where),
            book_cost=_decimal(get("cost") or "0", "cost", where),
            location=get("location"),
            outlet=get("outlet"),
            last_modified=_datetime(get("last_modified"), "last_modified", where),
            source_ref=get("source_ref"),
            item_category=get("item_category"),
            item_brand=get("item_brand"),
            cost_added=_decimal(get("cost_added") or "0", "cost_added", where),
        ))
    return lines


def merge_files(files):
    """Merge the line lists of several input files, given oldest first.

    Files may overlap (each run re-reads a window of whole months). Each month is taken whole
    from the latest file that holds it, so a document or line that a re-read no longer returns
    (cancelled, deleted, changed) drops out too. A file must therefore hold whole months.
    """
    owner = {}
    for index, lines in enumerate(files):
        for line in lines:
            owner[line.month] = index
    return [line for index, lines in enumerate(files) for line in lines if owner[line.month] == index]


def on_ring_day(lines, times):
    """Put every till receipt on the day it was rung (#292 row 137). Pure.

    AutoCount dates a receipt by the day the counter was opened, so a day can read empty and the day before too full.
    Only the day moves, never the month: a receipt rung in another month than AutoCount's stays on AutoCount's day, so
    every month still ties to the books. So does one without a ring time.

    times {receipt number: when it was rung}. Returns (lines, {receipt number: (AutoCount's day, day rung or None)}).
    """
    out, receipts = [], {}
    for line in lines:
        if line.doc_type == "POS":
            rung = times[line.doc_no].date() if line.doc_no in times else None
            receipts[line.doc_no] = (line.doc_date, rung)
            if rung and (rung.year, rung.month) == (line.doc_date.year, line.doc_date.month):
                line = replace(line, doc_date=rung)
        out.append(line)
    return out, receipts


# ---------------------------------------------------------------------------------------------
# Classification and views


def classify_lines(lines, settings):
    """Return ({seq: kind}, warnings). Kinds: fee, discount, product.

    Listed fee codes are fees (they carry no cost). Listed discount codes and the discount item
    groups are discounts on every channel. A fee-group item that is in neither list is a discount
    or adjustment of its own document when that document has product lines to share it over, and
    each such code is named in the warnings; with no product line on its document it stops the
    run (`unknown_fee_item`): a new charge must be classified, never guessed.
    """
    kinds, unlisted = {}, defaultdict(set)
    for line in lines:
        if line.item_code in settings.fee_item_codes:
            if line.cost != 0:
                raise BuildError("fee_with_cost", f"{line.doc_no}: fee item {line.item_code} carries a cost")
            kinds[line.seq] = "fee"
        elif line.item_code in settings.discount_item_codes:
            kinds[line.seq] = "discount"
        elif settings.fee_item_group and line.item_group == settings.fee_item_group:
            kinds[line.seq] = None
            unlisted[line.item_code].add(line.doc_key)
        elif line.item_group in settings.discount_item_groups:
            kinds[line.seq] = "discount"
        else:
            kinds[line.seq] = "product"
    with_products = {line.doc_key for line in lines if kinds[line.seq] == "product"}
    for line in lines:
        if kinds[line.seq] is None:
            if line.doc_key not in with_products:
                raise BuildError(
                    "unknown_fee_item",
                    f"{line.doc_no}: item {line.item_code} is in the fee item group, not in fee_item_codes or "
                    "discount_item_codes, and its document has no product line",
                )
            kinds[line.seq] = "discount"
    warnings = [
        f"item {code} is in the fee item group but not listed: shared as a discount or adjustment on "
        f"{len(docs)} document(s); list it in fee_item_codes or discount_item_codes"
        for code, docs in sorted(unlisted.items())
    ]
    return kinds, warnings


def channel_view_finder(settings):
    """A function that gives a line's channel view, or None when no channel takes it."""
    # A "none" view (its source is not known yet) takes no lines.
    channel_views = [v for v in settings.views if v.group == "channel" and v.match == "filter"]
    rest = next((v for v in settings.views if v.match == "rest"), None)
    return lambda line: next((v for v in channel_views if v.matches(line)), rest)


def assign_views(lines, settings):
    """Return {seq: channel view name} and {view name: [lines]} (overlay views included).

    Channel views are tried in settings order and the first match wins, so every line lands in
    exactly one channel (the marketplace view comes first). The rest view takes what is left; a
    line no channel takes is a hard error.
    """
    view_of = channel_view_finder(settings)
    channel = {}
    members = defaultdict(list)
    for line in lines:
        hit = view_of(line)
        if hit is None:
            raise BuildError("view_unmatched", f"{line.doc_no} {line.item_code} matches no channel view")
        channel[line.seq] = hit.name
        members[hit.name].append(line)
        for view in settings.views:
            if view.group == "overlay" and view.matches(line):
                members[view.name].append(line)
    _double_count_guard(lines, members, settings)
    return channel, members


def _double_count_guard(lines, members, settings):
    """Stop when a sale is in AutoCount twice: a store receipt (POS) also posted as a cash sale
    or invoice that points back to it (`source_ref`), whichever view that copy landed in."""
    guard = settings.double_count_guard
    if not guard:
        return
    primary = guard["primary_doc_type"]
    secondary = set(guard.get("secondary_doc_types", []))
    primary_docs = {
        l.doc_no for view_name in guard.get("views", []) for l in members.get(view_name, []) if l.doc_type == primary
    }
    for line in lines:
        if line.doc_type in secondary and line.source_ref and line.source_ref in primary_docs:
            raise BuildError("double_count", f"{line.doc_type} {line.doc_no} repeats {primary} {line.source_ref}")


# ---------------------------------------------------------------------------------------------
# Documents


@dataclass
class Document:
    doc_type: str
    doc_no: str
    doc_date: date
    order_id: str
    mp_order_id: str
    debtor_code: str
    company_name: str
    platform: str
    last_modified: object
    lines: list = field(default_factory=list)
    kinds: dict = field(default_factory=dict)  # seq -> kind

    @property
    def month(self):
        return self.doc_date.strftime("%Y-%m")

    def total(self, kind):
        return sum((l.subtotal for l in self.lines if self.kinds[l.seq] == kind), ZERO)

    def of_kind(self, kind):
        return [l for l in self.lines if self.kinds[l.seq] == kind]


def build_documents(lines, settings, kinds):
    docs = {}
    for line in lines:
        doc = docs.get(line.doc_key)
        header = (line.doc_date, line.order_id, line.mp_order_id, line.debtor_code, line.company_name)
        if doc is None:
            doc = Document(
                doc_type=line.doc_type, doc_no=line.doc_no, doc_date=line.doc_date, order_id=line.order_id,
                mp_order_id=line.mp_order_id, debtor_code=line.debtor_code, company_name=line.company_name,
                platform=settings.platforms.get(line.debtor_code, ""), last_modified=line.last_modified,
            )
            docs[line.doc_key] = doc
        elif header != (doc.doc_date, doc.order_id, doc.mp_order_id, doc.debtor_code, doc.company_name):
            raise BuildError("document_header_mismatch", f"{line.doc_no}: lines disagree on the document header")
        if line.last_modified and (doc.last_modified is None or line.last_modified > doc.last_modified):
            doc.last_modified = line.last_modified
        doc.lines.append(line)
        doc.kinds[line.seq] = kinds[line.seq]
    return docs


def check_credit_note_signs(lines, kinds):
    """The extract stores credit notes negative (AutoCount keeps them positive). A credit note
    whose products add up above zero means the sign was not applied: stop, never guess."""
    totals = defaultdict(lambda: ZERO)
    for line in lines:
        if line.doc_type == "CN" and kinds[line.seq] == "product":
            totals[line.doc_no] += line.subtotal
    wrong = sorted(doc for doc, total in totals.items() if total > 0)
    if wrong:
        raise BuildError("credit_note_sign", f"credit notes with positive products: {wrong[:5]}")


def brand_label(item_brand):
    """(brand, source): one brand rule for every output (owner, 8 and 23 Dec 2026). The item's AutoCount Brand
    (ItemBrand), upper-cased so Montbell and MONTBELL stay one brand (source item_brand), else BRAND_MISSING
    (source none)."""
    brand = (item_brand or "").strip().upper()
    return (brand, "item_brand") if brand else (BRAND_MISSING, "none")


def item_brands(lines, placeholder_codes=(), item_list=None):
    """{item code: (brand, source)}, one brand per item for every month.

    The brand on the item's card now (`item_list`, {item code: ItemBrand}), else the newest non-blank ItemBrand
    on its lines: a Final month's file keeps the brand it was read with, so an item sold only in Final months
    needs the item list. A placeholder item is UNMATCHED_ITEM.
    """
    listed = {code.strip().upper(): brand for code, brand in (item_list or {}).items() if brand.strip()}
    placeholders = {code.strip().upper() for code in placeholder_codes}
    latest = {}
    for line in lines:
        order = (line.doc_date, line.seq) if line.item_brand.strip() else (date.min, -1)
        if order >= latest.get(line.item_code, ((date.min, -1), ""))[0]:
            latest[line.item_code] = (order, line.item_brand)
    return {code: (UNMATCHED_ITEM, "none") if code.strip().upper() in placeholders
            else brand_label(listed.get(code.strip().upper()) or brand)
            for code, (_, brand) in latest.items()}


# ---------------------------------------------------------------------------------------------
# Allocation


def split_cents(total, weights):
    """Split `total` (2 dp) over `weights` (>= 0, not all 0). Shares are whole cents and add up
    exactly; the leftover cents go to the largest remainders (ties: earlier weight first)."""
    weights = [Fraction(w) for w in weights]
    weight_sum = sum(weights)
    if weight_sum <= 0:
        raise ValueError("weights must not all be zero")
    cents = int((abs(total) * 100).to_integral_value())
    if Decimal(cents) != abs(total) * 100:
        raise ValueError(f"total {total} is not whole cents")
    exact = [cents * w / weight_sum for w in weights]
    base = [int(e) for e in exact]  # floor: all values are >= 0
    left = cents - sum(base)
    order = sorted(range(len(exact)), key=lambda i: (-(exact[i] - base[i]), i))
    for i in order[:left]:
        base[i] += 1
    sign = -1 if total < 0 else 1
    return [Decimal(sign * b) / 100 for b in base]


def share_discounts(lines, kinds):
    """Per document, on every channel: its discount lines shared over its product lines.

    Returns {seq: allocated} for every non-fee line. A product line gets its share of the
    document's discount total, pro rata to its SubTotal (absolute values, whole cents, the
    marketplace rule); each discount line gives its own amount away (allocated = -SubTotal), so a
    document's allocated amounts add up to 0 and SubTotal + allocated is its net sale. A document
    with discounts but no product line (or only zero-SubTotal products) keeps its discounts where
    they are (allocated 0): counted in channel totals, never an item.
    """
    by_doc = defaultdict(list)
    for line in lines:
        if kinds[line.seq] != "fee":
            by_doc[line.doc_key].append(line)
    out = {}
    for doc_lines in by_doc.values():
        products = [l for l in doc_lines if kinds[l.seq] == "product"]
        discounts = [l for l in doc_lines if kinds[l.seq] == "discount"]
        for line in doc_lines:
            out[line.seq] = ZERO
        if not discounts or not any(l.subtotal != 0 for l in products):
            continue
        total = sum((l.subtotal for l in discounts), ZERO)
        if total:
            for line, share in zip(products, split_cents(total, [abs(l.subtotal) for l in products])):
                out[line.seq] = share.quantize(CENT)
        for line in discounts:
            out[line.seq] = -line.subtotal
    return out


@dataclass
class ProductResult:
    line: object
    doc: object
    discount_share: Decimal = ZERO
    fee_share: Decimal = ZERO
    late_fee_share: Decimal = ZERO  # part of fee_share that came from a later fee-only document
    flags: list = field(default_factory=list)
    # (later document, discount share, fee share): the parts of discount_share / fee_share that
    # came from a later document with no products, so a per-day view can date them on that document.
    late_parts: list = field(default_factory=list)

    @property
    def gross(self):
        return self.line.subtotal

    @property
    def net_sale(self):
        return self.line.subtotal + self.discount_share

    @property
    def net_profit(self):
        return self.net_sale - self.line.cost

    @property
    def profit_after_fees(self):
        return self.net_profit + self.fee_share


@dataclass
class Allocation:
    products: list  # ProductResult, input order
    unallocated: list  # dicts: doc, platform, month, discounts, fees, reason
    issues: list  # dicts: kind, doc, detail


def allocate(docs):
    """Allocate each document's discounts and fees to its product lines, pro rata to SubTotal.

    `docs` are the marketplace (allocated view) documents. Cost never moves. Per document:
    weight = product SubTotal / document product SubTotal (absolute values when the signs are
    mixed, which is flagged). A document with deductions but no product lines (fees for an
    earlier sale) goes to the same marketplace order's earlier invoices; failing that, and for a
    document whose products are all zero, the deductions are "unallocated" for the platform.
    """
    results = {}
    unallocated, issues = [], []
    ordered = sorted(docs.values(), key=lambda d: (d.doc_date, d.doc_no))
    for doc in ordered:
        for line in doc.of_kind("product"):
            results[line.seq] = ProductResult(line=line, doc=doc)
    invoices_by_mp = defaultdict(list)
    for doc in ordered:
        if doc.doc_type == "IV" and doc.mp_order_id and any(l.subtotal != 0 for l in doc.of_kind("product")):
            invoices_by_mp[(doc.platform, doc.mp_order_id)].append(doc)

    for doc in ordered:
        products = doc.of_kind("product")
        discounts, fees = doc.total("discount"), doc.total("fee")
        for line in products:
            if line.subtotal == 0:
                results[line.seq].flags.append("giveaway")
                issues.append({"kind": "giveaway", "doc": doc, "line": line})
        if discounts == 0 and fees == 0:
            continue
        targets, late = products, False
        if not products:
            earlier = [
                d for d in invoices_by_mp.get((doc.platform, doc.mp_order_id), [])
                if d is not doc and (d.doc_date, d.doc_no) <= (doc.doc_date, doc.doc_no)
            ]
            targets = [l for d in earlier for l in d.of_kind("product")]
            late = True
            if targets:
                issues.append({"kind": "late_deductions", "doc": doc, "detail": [d.doc_no for d in earlier]})
        if not targets or all(l.subtotal == 0 for l in targets):
            reason = "no earlier invoice for this order" if not products else "all products are zero"
            unallocated.append({
                "doc": doc, "platform": doc.platform, "month": doc.month,
                "discounts": discounts, "fees": fees, "reason": reason,
            })
            issues.append({"kind": "unallocated", "doc": doc, "detail": reason})
            continue
        signs = {l.subtotal > 0 for l in targets if l.subtotal != 0}
        if len(signs) > 1:
            issues.append({"kind": "mixed_sign", "doc": doc, "detail": "weights use absolute SubTotal"})
        weights = [abs(l.subtotal) for l in targets]
        d_shares = split_cents(discounts, weights) if discounts else [ZERO] * len(targets)
        f_shares = split_cents(fees, weights) if fees else [ZERO] * len(targets)
        for line, d_share, f_share in zip(targets, d_shares, f_shares):
            result = results[line.seq]
            result.discount_share += d_share
            result.fee_share += f_share
            if late:
                result.late_fee_share += f_share
                result.late_parts.append((doc, d_share, f_share))
    products = sorted(results.values(), key=lambda r: r.line.seq)
    return Allocation(products=products, unallocated=unallocated, issues=issues)


# ---------------------------------------------------------------------------------------------
# Platform figures (Kar Han's definitions: margin view = every non-fee line)


def platform_month_figures(docs, platform, month):
    sel = [d for d in docs.values() if d.platform == platform and d.month == month]
    sales = sum((l.subtotal for d in sel for l in d.lines if d.kinds[l.seq] != "fee"), ZERO)
    cost = sum((l.cost for d in sel for l in d.lines if d.kinds[l.seq] != "fee"), ZERO)
    fees = sum((d.total("fee") for d in sel), ZERO)
    discounts = sum((d.total("discount") for d in sel), ZERO)
    orders = {d.order_id for d in sel if any(d.kinds[l.seq] != "fee" for l in d.lines)}
    profit_before = sales - cost
    profit_after = profit_before + fees
    no_fee = no_fee_invoices(sel)
    no_fee_value = sum((v for _, v in no_fee), ZERO)
    return {
        "orders": len(orders),
        "documents": len(sel),
        "sales": sales,
        "discounts": discounts,
        "cost": cost,
        "profit_before_fees": profit_before,
        "margin_before_fees": ratio(profit_before, sales),
        "fees": fees,
        "fees_pct_of_sales": ratio(-fees, sales),
        "profit_after_fees": profit_after,
        "margin_after_fees": ratio(profit_after, sales),
        "no_fee_orders": {"count": len(no_fee), "value": no_fee_value, "pct_of_sales": ratio(no_fee_value, sales)},
    }


def no_fee_invoices(docs):
    """Invoices with at least one non-fee line and no fee line: [(doc, non-fee SubTotal)]."""
    out = []
    for d in docs:
        if d.doc_type != "IV":
            continue
        kinds = {d.kinds[l.seq] for l in d.lines}
        if "fee" not in kinds and kinds:
            out.append((d, sum((l.subtotal for l in d.lines), ZERO)))
    return sorted(out, key=lambda x: (x[0].doc_date, x[0].doc_no))


def ratio(numerator, denominator):
    if not denominator:
        return None
    return float(Decimal(numerator) / Decimal(denominator))


def month_fingerprint(docs, platform, month):
    """Changes when a document of the month changes in AutoCount, not when only the added overseas part does."""
    rows = sorted(
        (d.doc_no, str(l.item_code), str(l.subtotal), str(l.book_cost))
        for d in docs.values() if d.platform == platform and d.month == month for l in d.lines
    )
    return hashlib.sha256(json.dumps(rows).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------------------
# "Month is final" rules


@dataclass(frozen=True)
class PendingOrder:
    mp_order_id: str
    order_date: date
    state: str  # "pending" | "posted" | "other"
    posted_at: object
    amount: object  # Decimal or None


def parse_pending_orders(rows, header, settings, source):
    """Read a Unicart+ per-order status export (column names from settings). Not stored today: optional."""
    cfg = settings.pending_orders
    if not cfg:
        raise BuildError("settings", "a pending-orders file was given but settings.pending_orders is empty")
    columns = cfg["columns"]
    header = [h.strip() for h in (header or [])]
    missing = [columns[c] for c in PENDING_COLUMNS if columns[c] and columns[c] not in header]
    if missing:
        raise BuildError("pending_columns", f"{source} is missing columns {missing}")
    posted_values = {v.casefold() for v in cfg["posted_status_values"]}
    prefix = cfg["pending_error_prefix"].casefold()
    out = []
    for n, row in enumerate(rows, 2):
        where = f"{source} row {n}"
        get = lambda c: (row.get(columns[c]) or "").strip() if columns[c] else ""  # noqa: E731
        status, error = get("status"), get("error")
        if not status and error.casefold().startswith(prefix):
            state = "pending"
        elif status.casefold() in posted_values:
            state = "posted"
        else:
            state = "other"
        amount_text = get("amount")
        out.append(PendingOrder(
            mp_order_id=get("mp_order_id"),
            order_date=_date(get("order_date"), where),
            state=state,
            posted_at=_datetime(get("posted_at"), "posted_at", where),
            amount=_decimal(amount_text, "amount", where) if amount_text else None,
        ))
    return out


def _add_months(year, month, n):
    month += n
    year += (month - 1) // 12
    month = (month - 1) % 12 + 1
    return year, month


def month_bounds(month):
    year, mon = int(month[:4]), int(month[5:7])
    first = date(year, mon, 1)
    return first, date(year, mon, calendar.monthrange(year, mon)[1])


def _day_of_month_after(month, months_ahead, day):
    year, mon = _add_months(int(month[:4]), int(month[5:7]), months_ahead)
    return date(year, mon, min(day, calendar.monthrange(year, mon)[1]))


def _fmt_day(d):
    return f"{d.day} {d.strftime('%b')}"


def _stability(sel, as_of, stable_days):
    cutoff = as_of - timedelta(days=stable_days)
    unknown = [d for d in sel if d.last_modified is None]
    recent = [d for d in sel if d.last_modified is not None and d.last_modified > cutoff]
    return recent, unknown


def month_status(docs, platform, month, as_of, rule, pending=None):
    """Decide Final or Provisional for one platform and month. Returns a dict for the feed.

    `pending` is the list of PendingOrder rows for this platform, or None when the Unicart+
    status is not available (then the re-save window stands in for it).
    """
    sel = [d for d in docs.values() if d.platform == platform and d.month == month]
    today = as_of.date()
    reasons, checks = [], {}
    recent, unknown = _stability(sel, as_of, rule["stable_days"])
    no_fee = no_fee_invoices(sel)

    if rule["rule"] == "date":
        final_from = _day_of_month_after(month, 1, rule["final_on_day_of_next_month"])
        checks["final_from"] = final_from.isoformat()
        if today < final_from:
            reasons.append(f"Provisional: {platform} final from {_fmt_day(final_from)}")
        checks["no_fee_orders_info"] = len(no_fee)
    else:
        pending_rows = pending or []
        pending_in_month = [
            p for p in pending_rows if p.state == "pending" and p.order_date.strftime("%Y-%m") == month
        ]
        pending_ids = {p.mp_order_id for p in pending_rows if p.state == "pending"}
        posted = {p.mp_order_id: p for p in pending_rows if p.state == "posted"}
        stored = pending is not None
        checks["reconciliation_status_stored"] = stored
        if stored:
            checks["pending_orders"] = len(pending_in_month)
            if pending_in_month:
                reasons.append(f"Provisional: {len(pending_in_month)} {platform} orders awaiting reconciliation")
        # B2 guard: a young invoice can still be re-saved (late fees, re-costed products), unless
        # Unicart+ shows it Posted and AutoCount saved it after that. Without the Unicart+ status
        # the month also waits for the fixed re-save window (day N of month M+2).
        wait_until = None if stored else _day_of_month_after(month, 2, rule["final_on_day_of_month_after_next"])
        for d in sel:
            if d.doc_type != "IV":
                continue
            p = posted.get(d.mp_order_id)
            if p and p.posted_at and d.last_modified and d.last_modified > p.posted_at:
                continue
            settled_on = d.doc_date + timedelta(days=rule["resave_days"])
            wait_until = max(wait_until or settled_on, settled_on)
        checks["resave_window_until"] = wait_until.isoformat() if wait_until else None
        if wait_until and today < wait_until:
            reasons.append(f"Provisional: {platform} re-save window until {_fmt_day(wait_until)}")
        waiting, accepted = [], []
        for d, value in no_fee:
            age = (today - d.doc_date).days
            if age >= rule["accepted_exception_days"] and d.mp_order_id not in pending_ids:
                accepted.append((d, value))
            else:
                waiting.append((d, value))
        checks["no_fee_orders_waiting"] = len(waiting)
        checks["accepted_exceptions"] = len(accepted)
        if waiting:
            total = sum((v for _, v in waiting), ZERO)
            reasons.append(f"Provisional: {len(waiting)} {platform} orders (S${total:,.2f}) have no fees yet")
    if recent:
        reasons.append(f"Provisional: {len(recent)} {platform} documents changed in the last {rule['stable_days']} days")
    if unknown:
        reasons.append(f"Provisional: {len(unknown)} {platform} documents have no last-modified time")
    checks["recently_changed_documents"] = len(recent)
    state = "provisional" if reasons else "final"
    return {
        "state": state,
        "reason": reasons[0] if reasons else "Final",
        "reasons": reasons,
        "checks": checks,
    }


def held_orders(pending, platform, month, as_of, amount_basis, window_end_day):
    """The Lazada tile: orders Unicart+ has not posted yet (not in AutoCount, not in sales)."""
    if pending is None:
        end = _day_of_month_after(month, 2, window_end_day)
        return {
            "stored": False,
            "count": None,
            "value": None,
            "value_basis": None,
            "orders": [],
            "text": f"{platform} reconciliation status not available; month final by re-save window ({_fmt_day(end)})",
        }
    rows = sorted(
        (p for p in pending if p.state == "pending" and p.order_date.strftime("%Y-%m") == month),
        key=lambda p: (p.order_date, p.mp_order_id),
    )
    value = None
    if amount_basis and rows and all(p.amount is not None for p in rows):
        value = sum((p.amount for p in rows), ZERO)
    if not rows:
        text = f"No {platform} orders awaiting reconciliation"
    elif value is not None:
        text = f"{len(rows)} {platform} orders awaiting reconciliation (S${value:,.2f} {amount_basis})"
    else:
        text = f"{len(rows)} {platform} orders awaiting reconciliation (value not available)"
    return {
        "stored": True,
        "count": len(rows),
        "value": value,
        "value_basis": amount_basis if value is not None else None,
        "orders": [
            {
                "mp_order_id": p.mp_order_id,
                "order_date": p.order_date.isoformat(),
                "days_pending": (as_of.date() - p.order_date).days,
                "amount": p.amount if amount_basis else None,
            }
            for p in rows
        ],
        "text": text,
    }
