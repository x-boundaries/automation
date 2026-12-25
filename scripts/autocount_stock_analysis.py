"""Nightly buying-analysis files for the AC2 stock export (#292 slice S2).

Pure helpers used by scripts/autocount_stock_balance_hourly.py. Nothing here opens a database
connection, a file or a network socket: the exporter reads the rows, calls these builders and
publishes the bytes with its own verified-set writer.

Files (all units only, latest-only, gzip with a fixed header time, one verified set):

* analysis_sales_daily.json.gz   item x location x day x channel: sold (net of returns), returned
* analysis_stock_state.json.gz   item x pool: first stock day, zero-or-negative intervals, qty now,
                                 opening at go-live, received per month; with analysis.adjustments
                                 on (#246 L8-A) also the intervals without manual adjustments and
                                 the adjustment days and units
* analysis_placement.json.gz     item x placement pair x zero location: zero days 30/90, open now
* analysis_highlights.json.gz    rule-based lines, each with its rule id and inputs
* analysis_purchasing.json.gz    (#292 S4, analysis.purchasing.enabled, default off) PO lines,
                                 goods received, lead days, vendor labels and the ordered vs
                                 received size split; units only
* consignment_*.json.gz, stock_issues_*.json.gz  (#197, analysis.consignment.enabled, default off)
                                 monthly consignment and stock issue units, built by
                                 autocount_consignment_month.py; only its settings live here
* analysis_manifest.json         run, close day, file hashes, counts, settings digest, coverage

Privacy contract: no cost, price or amount column, no document number, no debtor or creditor
code, no debtor name, no personal data. The purchasing file carries the vendor (creditor) NAME
only (owner decision Q1, 8 Nov 2026); creditor codes and PO/GR document numbers are only used
inside SQL Server joins and never come back. The debtor code is only compared inside SQL Server (a CASE over
parameter markers that returns a channel id), so it never reaches Python, a file or a log. The
stock adjustment description is likewise only compared inside SQL Server (LIKE ?), and only the
kind id comes back.
Channel, pool, placement and size rules all come from settings (analysis.*).
"""

import copy
import hashlib
import json
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

SALES_NAME = "analysis_sales_daily.json.gz"
STATE_NAME = "analysis_stock_state.json.gz"
PLACEMENT_NAME = "analysis_placement.json.gz"
HIGHLIGHTS_NAME = "analysis_highlights.json.gz"
PURCHASING_NAME = "analysis_purchasing.json.gz"
MANIFEST_NAME = "analysis_manifest.json"
SALES_SCHEMA = "xb.ac2.analysis_sales_daily"
STATE_SCHEMA = "xb.ac2.analysis_stock_state"
PLACEMENT_SCHEMA = "xb.ac2.analysis_placement"
HIGHLIGHTS_SCHEMA = "xb.ac2.analysis_highlights"
PURCHASING_SCHEMA = "xb.ac2.analysis_purchasing"
MANIFEST_SCHEMA = "xb.ac2.analysis_manifest"
SCHEMA_VERSION = 1
# Data files in publish order; the manifest is always published last. The purchasing file (S4) is
# published after these, only when analysis.purchasing.enabled is true and its build succeeded.
DATA_FILES = (
    (SALES_NAME, SALES_SCHEMA),
    (STATE_NAME, STATE_SCHEMA),
    (PLACEMENT_NAME, PLACEMENT_SCHEMA),
    (HIGHLIGHTS_NAME, HIGHLIGHTS_SCHEMA),
)

# A blank ItemBrand in the buying files: the words of the sales files and the Hub (sales_margin_model.BRAND_MISSING).
BRAND_MISSING = "Brand missing in AutoCount"

# Same wording as the feed and the item index.
QUANTITY_RULE = "Units only; non-stock-controlled items excluded"

# Closed channel set: the Buying tab (S3) knows exactly these ids.
CHANNELS = ("outlet", "marketplace", "shopify", "wholesale", "other")
OTHER = "other"
# Sales header tables that carry the debtor, keyed by DocType. These identifiers are fixed here
# and never come from settings; settings only decide which of these DocTypes are read.
DEBTOR_HEADER_TABLES = {"CN": "CN", "DO": "DO", "IV": "IV"}

PLACEMENT_WINDOW_DAYS = 90
PLACEMENT_SHORT_DAYS = 30
MAX_SALES_WINDOW_DAYS = 400
UNRECOGNISED_LIST_CAP = 50

HIGHLIGHT_RULES = ("sold_out_early", "open_placement", "size_drift", "slow_seller")
MAIN_SECTION = "main"
OTHER_SECTION = "other"
NET_RETURNS_FLAG = "net returns in window"
SIZE_CLASSES = ("letter", "one_size", "numeric", "footwear", "footwear_us", "kids", "waist", "range", "volume", "other")
GENDERS = ("M", "W", "U", "K")

DOC_TYPE_RE = re.compile(r"\A[A-Z]{2,4}\Z")
ID_RE = re.compile(r"\A[a-z][a-z0-9_]{0,39}\Z")
DAY_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
MONTH_RE = re.compile(r"\A\d{4}-(0[1-9]|1[0-2])\Z")
NUMERIC_SIZE_RE = re.compile(r"\A\d{1,3}(\.\d{1,2})?\Z")
PAIR_SIZE_RE = re.compile(r"\A([A-Z0-9.]{1,6})-([A-Z0-9.]{1,6})\Z")
# A letter prefix then a number (J8, US9.5) or a number then a unit (140CM, 0.5L, 21 OZ).
PREFIX_SIZE_RE = re.compile(r"\A([A-Z]{1,3}) ?(\d{1,3}(?:\.\d{1,2})?)\Z")
UNIT_SIZE_RE = re.compile(r"\A(\d{1,4}(?:\.\d{1,2})?) ?([A-Z]{1,3})\Z")
SIZE_TOKEN_RE = re.compile(r"\A[A-Z]{1,3}\Z")

# Sort keys: letters 100.., one size 200, numeric 1000 + 10 x value, unrecognised 9000.
ORDER_LETTER_BASE = 100
ORDER_ONE_SIZE = 200
ORDER_NUMERIC_BASE = 1000
ORDER_OTHER = 9000

DEFAULT_ANALYSIS = {
    "enabled": False,
    # Item codes left out of every analysis file (counted in the manifest). "Default Item" is
    # AutoCount's placeholder item (owner, 8 Nov 2026). Matched without regard to case.
    "exclude_item_codes": ["Default Item"],
    # Opening stock day (go-live) and the stock-take reset day used as the default window.
    "golive_day": "2026-07-31",
    "stock_take_day": None,
    "sales_window_days": MAX_SALES_WINDOW_DAYS,
    # AutoCount's standard DocType codes. Internal types (adjustments, transfers, issues,
    # receives) are simply not listed, so they are never read as sales.
    "doc_types": {"sales": ["OS", "IV", "DO"], "returns": ["CN"], "receipts": ["GR", "PI"]},
    # location -> {DocType -> channel}
    "channel_by_location": {},
    # debtor code -> channel. Used only as SQL parameters; never written anywhere.
    "channel_by_debtor": {},
    # A debtor DocType row whose debtor matched no rule above (null = "other").
    "debtor_default_channel": "wholesale",
    # pool name -> locations. Locations in no pool (transit, defective) are never counted.
    "pools": {},
    "placement": {"min_hold": 2, "pairs": []},
    "highlights": {
        "pool": "retail_network",
        "channels": ["outlet", "marketplace", "shopify"],
        # ItemGroup codes that are main stock. Their lines are the "main" section; every other
        # group (for example consignment) gets its own section, capped and ranked on its own.
        "main_groups": ["XB"],
        "top_n": 20,
        # open_placement lines need at least this many units sold at the zero location in the
        # placement window (demand evidence). 0 lists every open row, demand rows still first.
        "placement_min_sold": 1,
        "sold_out_days": 28,
        "sell_through_pct": 80,
        "drift_pts": 3,
        "drift_min_units": 100,
        "slow_days": 60,
    },
    # #292 S4: purchasing and vendors (analysis_purchasing.json.gz). Off by default; it needs
    # analysis.enabled too. A PO line is stale when it still has open units after stale_days.
    "purchasing": {"enabled": False, "stale_days": 60},
    # #246 L8-A: stock-state closes without manual adjustments (zero_intervals_ex_adjust,
    # adjust_days, adjust_units). Off by default; it needs analysis.enabled too. Every stock
    # adjustment row (DocType SA, header ADJ) dated after golive_day is read and given a kind:
    # stock_take (linked by StockTake.ToAdjDocKey, else a Description starting with one of
    # stock_take_prefixes), staff_purchase (Description containing one of staff_purchase_markers)
    # or correction (anything else). remove_kinds are taken out of the ex_adjust closes; the
    # other kinds stay, like a sale. Everything up to golive_day (the opening) always stays.
    # remove_direction "out_only" takes out only their units out (write-offs, corrections out) and
    # keeps the units in (stock a count found), so the ex_adjust closes are never below the real
    # ones and the field can only remove zero days; "both" takes out the net units.
    "adjustments": {
        "enabled": False,
        "remove_kinds": ["stock_take", "correction"],
        "remove_direction": "out_only",
        "stock_take_prefixes": ["POSTED FROM STOCK TAKE"],
        "staff_purchase_markers": ["STAFF PURCHASE"],
    },
    # #197 S1: monthly consignment and stock issue units (autocount_consignment_month.py). Off by
    # default; it needs analysis.enabled too. groups are the consignment ItemGroup codes. Nothing
    # before first_month is ever counted (those months were reported by hand). Every month since then is
    # counted again at each build, and a change to a closed month is reported as late units.
    # issue_reasons group the free text of a stock issue: the first rule with a marker in the text
    # (any case) wins; ISSUE_NO_TEXT and ISSUE_OTHER are built in.
    "consignment": {
        "enabled": False,
        "groups": ["CSGN"],
        "first_month": "2026-12",
        "issue_reasons": [
            {"label": "Staff purchase", "markers": ["STAFF PURCHASE"]},
            {"label": "Exchange", "markers": ["EXCHANGE"]},
            {"label": "Gift", "markers": ["GIFT", "BDAY", "BIRTHDAY"]},
            {"label": "Missing item", "markers": ["MISSING"]},
        ],
    },
    "attributes": {
        # Raw size (upper case, spaces collapsed) -> canonical size. Extend at VM proof.
        "size_map": {
            "2XL": "XXL", "3XL": "XXXL", "2XS": "XXS",
            "O.S": "OS", "O/S": "OS", "OS": "OS", "F": "OS", "FREE": "OS", "FREESIZE": "OS", "ONE SIZE": "OS",
        },
        # Combined sizes (S/M, M/L) sit between their neighbours.
        "letter_order": ["XXS", "XS", "S", "S/M", "M", "M/L", "L", "L/XL", "XL", "XXL", "XXXL"],
        # Values that mean "no value" for size and colour (blank always counts).
        "blank_values": ["DEFAULT"],
        # Values that mean "no size" for the size only (packaging such as packs); colour is kept.
        "size_blank_values": ["PACK", "PKG", "BOX", "PEG"],
        # Letter prefix + number -> size class (kids J8, US shoe US9.5).
        "size_prefix_class": {"J": "kids", "US": "footwear_us"},
        # Number + unit -> size class (heights 140CM, volumes 20L/0.5L/21OZ). "numeric" takes
        # the category's class, as plain numbers do.
        "size_unit_class": {"CM": "numeric", "L": "volume", "ML": "volume", "OZ": "volume"},
        # Non-size length codes allowed after a dash (32-R): size 32 with length R.
        "length_codes": ["R", "REG", "SH", "LG", "T"],
        # In a footwear category, plain numbers below this are US/UK sizes (class footwear_us);
        # from it up they are cm (class footwear). 0 turns the split off.
        "footwear_cm_min": 18,
        "gender_map": {
            "M": "M", "MEN": "M", "MALE": "M",
            "F": "W", "W": "W", "WOMEN": "W", "FEMALE": "W",
            "U": "U", "BOTH": "U", "UNISEX": "U",
        },
        "kids_categories": [],
        # category -> size class for numeric sizes and pairs ("waist" turns XL-S into size + length).
        "size_class_by_category": {},
    },
}
NESTED_CLOSED = ("doc_types", "placement", "highlights", "purchasing", "adjustments", "consignment", "attributes")

# #246 L8-A. The stock adjustment DocType and its header table are fixed here (VM data check,
# 8 Dec 2026: stock takes post as SA through an ADJ document; there is no stock-take DocType).
ADJUST_DOC_TYPE = "SA"
ADJUST_KINDS = ("stock_take", "staff_purchase", "correction")
ADJUST_DIRECTIONS = ("out_only", "both")
# Movement key "UOM" of the removed adjustment entries added to the ex_adjust ledger copy. The
# stock-state walk sums every UOM of an item, so this never meets a real key's meaning.
ADJUST_UOM = None
LIKE_ESCAPE = "!"
# #197 S1. The stock issue DocType (header table ISS) and the two reason groups no rule names.
ISSUE_DOC_TYPE = "SI"
ISSUE_OTHER = "Other"
ISSUE_NO_TEXT = "No reason"
MAX_ISSUE_REASONS = 20


class AnalysisSettingsError(ValueError):
    """Invalid analysis settings. Messages name the setting path only, never a value or key."""


# ---------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------


def clean(value):
    if value is None:
        return ""
    return str(value).strip()


def to_dec(value):
    if value is None:
        return Decimal(0)
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("a quantity was not numeric") from exc


def num(value):
    """A Decimal as a JSON number: whole numbers as int, others as float."""
    value = to_dec(value).normalize()
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def as_day(value):
    if hasattr(value, "date") and callable(value.date):
        return value.date()
    if isinstance(value, date):
        return value
    raise ValueError("a row had no usable date")


OPTIONAL_BLOCKS = ("purchasing", "adjustments", "consignment")


def inert_blocks_removed(cfg):
    """cfg without the optional blocks (OPTIONAL_BLOCKS) that are switched off. Used for the
    analysis digest and the hourly settings hash, so pulling new code never changes either."""
    if not isinstance(cfg, dict):
        return cfg
    inert = [k for k in OPTIONAL_BLOCKS if isinstance(cfg.get(k), dict) and not cfg[k].get("enabled")]
    return {k: v for k, v in cfg.items() if k not in inert} if inert else cfg


def settings_digest(cfg):
    """sha256 of the analysis settings. The digest is published; the values never are.

    While an optional block (OPTIONAL_BLOCKS) is off it is left out, so the digest
    of settings that do not use it is the same as before the block existed (off changes nothing).
    """
    cfg = inert_blocks_removed(cfg)
    raw = json.dumps(cfg, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _code(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 64 and not any(ord(c) < 32 for c in value)


def _codes(value, path, allow_empty=False):
    if not isinstance(value, list) or (not value and not allow_empty) or not all(_code(v) for v in value):
        raise AnalysisSettingsError("%s must be a %slist of codes" % (path, "" if allow_empty else "non-empty "))
    if len(set(value)) != len(value):
        raise AnalysisSettingsError("%s has duplicates" % path)


def _int(value, path, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise AnalysisSettingsError("%s must be a whole number from %d to %d" % (path, low, high))


def _day(value, path, allow_none=False):
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not DAY_RE.match(value):
        raise AnalysisSettingsError("%s must be a date as YYYY-MM-DD" % path)
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise AnalysisSettingsError("%s must be a date as YYYY-MM-DD" % path) from exc


def _channel(value, path, allow_none=False):
    if value is None and allow_none:
        return
    if value not in CHANNELS:
        raise AnalysisSettingsError("%s must be one of the channel ids" % path)


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------


def validate_analysis(raw):
    """Return the complete analysis settings (defaults applied) or raise AnalysisSettingsError.

    Values that are set are always checked, enabled or not. Enabling also needs the highlights
    pool to exist. Messages name the setting path only: never a location, debtor or size value.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise AnalysisSettingsError("analysis must be an object")
    unknown = set(raw) - set(DEFAULT_ANALYSIS)
    if unknown:
        raise AnalysisSettingsError("analysis has unknown setting(s)")
    cfg = copy.deepcopy(DEFAULT_ANALYSIS)
    for key, value in raw.items():
        if key in NESTED_CLOSED:
            if not isinstance(value, dict):
                raise AnalysisSettingsError("analysis.%s must be an object" % key)
            if set(value) - set(DEFAULT_ANALYSIS[key]):
                raise AnalysisSettingsError("analysis.%s has unknown setting(s)" % key)
            cfg[key].update(copy.deepcopy(value))
        else:
            cfg[key] = copy.deepcopy(value)

    if not isinstance(cfg["enabled"], bool):
        raise AnalysisSettingsError("analysis.enabled must be true or false")
    golive = _day(cfg["golive_day"], "analysis.golive_day")
    take = _day(cfg["stock_take_day"], "analysis.stock_take_day", allow_none=True)
    if take is not None and take < golive:
        raise AnalysisSettingsError("analysis.stock_take_day must not be before analysis.golive_day")
    _int(cfg["sales_window_days"], "analysis.sales_window_days", 1, MAX_SALES_WINDOW_DAYS)
    _codes(cfg["exclude_item_codes"], "analysis.exclude_item_codes", allow_empty=True)
    if len({c.strip().upper() for c in cfg["exclude_item_codes"]}) != len(cfg["exclude_item_codes"]):
        raise AnalysisSettingsError("analysis.exclude_item_codes has duplicates")

    doc_types = cfg["doc_types"]
    seen = set()
    for group in ("sales", "returns", "receipts"):
        values = doc_types[group]
        if not isinstance(values, list) or not all(isinstance(v, str) and DOC_TYPE_RE.match(v) for v in values):
            raise AnalysisSettingsError("analysis.doc_types.%s must be a list of DocType codes" % group)
        if len(set(values)) != len(values) or seen & set(values):
            raise AnalysisSettingsError("analysis.doc_types: a DocType is listed twice")
        seen |= set(values)
    if not doc_types["sales"]:
        raise AnalysisSettingsError("analysis.doc_types.sales must not be empty")
    sale_types = set(doc_types["sales"]) | set(doc_types["returns"])

    by_loc = cfg["channel_by_location"]
    if not isinstance(by_loc, dict) or not all(_code(k) for k in by_loc):
        raise AnalysisSettingsError("analysis.channel_by_location must map location codes to objects")
    for rules in by_loc.values():
        if not isinstance(rules, dict) or not rules:
            raise AnalysisSettingsError("analysis.channel_by_location values must map DocTypes to channels")
        for doc_type, channel in rules.items():
            if doc_type not in sale_types:
                raise AnalysisSettingsError("analysis.channel_by_location uses a DocType that is not a sales or returns type")
            _channel(channel, "analysis.channel_by_location")
    by_debtor = cfg["channel_by_debtor"]
    if not isinstance(by_debtor, dict) or not all(_code(k) for k in by_debtor):
        raise AnalysisSettingsError("analysis.channel_by_debtor must map debtor codes to channels")
    for channel in by_debtor.values():
        _channel(channel, "analysis.channel_by_debtor")
    if by_debtor and not (sale_types & set(DEBTOR_HEADER_TABLES)):
        raise AnalysisSettingsError("analysis.channel_by_debtor needs a debtor DocType in analysis.doc_types")
    _channel(cfg["debtor_default_channel"], "analysis.debtor_default_channel", allow_none=True)

    pools = cfg["pools"]
    if not isinstance(pools, dict) or not all(isinstance(k, str) and ID_RE.match(k) for k in pools):
        raise AnalysisSettingsError("analysis.pools must map pool ids to location lists")
    for name in pools:
        _codes(pools[name], "analysis.pools.%s" % name)

    placement = cfg["placement"]
    _int(placement["min_hold"], "analysis.placement.min_hold", 1, 1000000)
    pairs = placement["pairs"]
    if not isinstance(pairs, list) or len(pairs) > 20:
        raise AnalysisSettingsError("analysis.placement.pairs must be a list of at most 20 pairs")
    pair_ids = set()
    for n, pair in enumerate(pairs):
        path = "analysis.placement.pairs[%d]" % n
        if not isinstance(pair, dict) or set(pair) != {"id", "label", "zero_locations", "holder_locations"}:
            raise AnalysisSettingsError("%s must have id, label, zero_locations and holder_locations" % path)
        if not isinstance(pair["id"], str) or not ID_RE.match(pair["id"]) or pair["id"] in pair_ids:
            raise AnalysisSettingsError("%s.id must be a unique lower-case id" % path)
        pair_ids.add(pair["id"])
        if not isinstance(pair["label"], str) or not 0 < len(pair["label"].strip()) <= 80:
            raise AnalysisSettingsError("%s.label must be a short label" % path)
        _codes(pair["zero_locations"], path + ".zero_locations")
        _codes(pair["holder_locations"], path + ".holder_locations")
        if set(pair["zero_locations"]) & set(pair["holder_locations"]):
            raise AnalysisSettingsError("%s: a location is on both sides" % path)

    hl = cfg["highlights"]
    if not isinstance(hl["pool"], str) or not ID_RE.match(hl["pool"]):
        raise AnalysisSettingsError("analysis.highlights.pool must be a pool id")
    if not isinstance(hl["channels"], list) or not hl["channels"] or len(set(hl["channels"])) != len(hl["channels"]):
        raise AnalysisSettingsError("analysis.highlights.channels must be a non-empty list of channel ids")
    for channel in hl["channels"]:
        _channel(channel, "analysis.highlights.channels")
    _int(hl["top_n"], "analysis.highlights.top_n", 1, 200)
    _codes(hl["main_groups"], "analysis.highlights.main_groups", allow_empty=True)
    _int(hl["placement_min_sold"], "analysis.highlights.placement_min_sold", 0, 1000000)
    _int(hl["sold_out_days"], "analysis.highlights.sold_out_days", 1, 365)
    _int(hl["sell_through_pct"], "analysis.highlights.sell_through_pct", 1, 100)
    _int(hl["drift_pts"], "analysis.highlights.drift_pts", 1, 100)
    _int(hl["drift_min_units"], "analysis.highlights.drift_min_units", 1, 1000000)
    _int(hl["slow_days"], "analysis.highlights.slow_days", 1, 365)

    purchasing = cfg["purchasing"]
    if not isinstance(purchasing["enabled"], bool):
        raise AnalysisSettingsError("analysis.purchasing.enabled must be true or false")
    _int(purchasing["stale_days"], "analysis.purchasing.stale_days", 1, 365)

    adjust = cfg["adjustments"]
    if not isinstance(adjust["enabled"], bool):
        raise AnalysisSettingsError("analysis.adjustments.enabled must be true or false")
    kinds = adjust["remove_kinds"]
    if not isinstance(kinds, list) or not all(k in ADJUST_KINDS for k in kinds) or len(set(kinds)) != len(kinds):
        raise AnalysisSettingsError("analysis.adjustments.remove_kinds must list adjustment kinds once each")
    if adjust["remove_direction"] not in ADJUST_DIRECTIONS:
        raise AnalysisSettingsError("analysis.adjustments.remove_direction must be out_only or both")
    for key in ("stock_take_prefixes", "staff_purchase_markers"):
        _codes(adjust[key], "analysis.adjustments.%s" % key, allow_empty=True)
        if len({v.strip().upper() for v in adjust[key]}) != len(adjust[key]):
            raise AnalysisSettingsError("analysis.adjustments.%s has duplicates" % key)

    _validate_consignment(cfg["consignment"], golive, sale_types)

    attrs = cfg["attributes"]
    size_map = attrs["size_map"]
    if not isinstance(size_map, dict) or not all(
        isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in size_map.items()
    ):
        raise AnalysisSettingsError("analysis.attributes.size_map must map sizes to sizes")
    _codes(attrs["letter_order"], "analysis.attributes.letter_order")
    _codes(attrs["blank_values"], "analysis.attributes.blank_values", allow_empty=True)
    _codes(attrs["size_blank_values"], "analysis.attributes.size_blank_values", allow_empty=True)
    _codes(attrs["length_codes"], "analysis.attributes.length_codes", allow_empty=True)
    for key in ("size_prefix_class", "size_unit_class"):
        rules = attrs[key]
        if not isinstance(rules, dict) or not all(
            isinstance(k, str) and SIZE_TOKEN_RE.match(k) and v in SIZE_CLASSES and v != "other" for k, v in rules.items()
        ):
            raise AnalysisSettingsError("analysis.attributes.%s must map 1-3 upper-case letters to size classes" % key)
    _int(attrs["footwear_cm_min"], "analysis.attributes.footwear_cm_min", 0, 100)
    gender_map = attrs["gender_map"]
    if not isinstance(gender_map, dict) or not all(isinstance(k, str) and k.strip() and v in GENDERS for k, v in gender_map.items()):
        raise AnalysisSettingsError("analysis.attributes.gender_map must map values to M, W, U or K")
    _codes(attrs["kids_categories"], "analysis.attributes.kids_categories", allow_empty=True)
    classes = attrs["size_class_by_category"]
    if not isinstance(classes, dict) or not all(_code(k) and v in SIZE_CLASSES for k, v in classes.items()):
        raise AnalysisSettingsError("analysis.attributes.size_class_by_category must map categories to size classes")

    if cfg["enabled"]:
        if not pools:
            raise AnalysisSettingsError("analysis.pools is required when analysis.enabled is true")
        if hl["pool"] not in pools:
            raise AnalysisSettingsError("analysis.highlights.pool must be one of analysis.pools")
    return cfg


def _validate_consignment(block, golive, sale_types):
    path = "analysis.consignment."
    if not isinstance(block["enabled"], bool):
        raise AnalysisSettingsError(path + "enabled must be true or false")
    _codes(block["groups"], path + "groups")
    if not isinstance(block["first_month"], str) or not MONTH_RE.match(block["first_month"]):
        raise AnalysisSettingsError(path + "first_month must be a month as YYYY-MM")
    if block["enabled"] and block["first_month"] <= golive.strftime("%Y-%m"):
        raise AnalysisSettingsError(path + "first_month must be after the month of analysis.golive_day")
    reasons = block["issue_reasons"]
    if not isinstance(reasons, list) or not 0 < len(reasons) <= MAX_ISSUE_REASONS:
        raise AnalysisSettingsError(path + "issue_reasons must be a list of 1 to %d rules" % MAX_ISSUE_REASONS)
    labels = {ISSUE_OTHER.upper(), ISSUE_NO_TEXT.upper()}
    for n, rule in enumerate(reasons):
        rule_path = "%sissue_reasons[%d]" % (path, n)
        if not isinstance(rule, dict) or set(rule) != {"label", "markers"}:
            raise AnalysisSettingsError(rule_path + " must have a label and markers")
        label = rule["label"]
        if not _code(label) or len(label) > 40 or label.strip().upper() in labels:
            raise AnalysisSettingsError(rule_path + ".label must be a short label used once")
        labels.add(label.strip().upper())
        _codes(rule["markers"], rule_path + ".markers")
    if block["enabled"] and sale_types & {ISSUE_DOC_TYPE, ADJUST_DOC_TYPE}:
        raise AnalysisSettingsError("analysis.doc_types: stock issues and adjustments cannot be sales or returns")


def consignment_enabled(cfg):
    return bool(cfg["enabled"] and cfg["consignment"]["enabled"])


def debtor_doc_types(cfg):
    """The configured sales/returns DocTypes that have a debtor header table, sorted."""
    types = set(cfg["doc_types"]["sales"]) | set(cfg["doc_types"]["returns"])
    return sorted(types & set(DEBTOR_HEADER_TABLES))


def read_doc_types(cfg):
    """Every DocType the analysis read selects, in a stable order."""
    d = cfg["doc_types"]
    return list(d["sales"]) + list(d["returns"]) + list(d["receipts"])


# ---------------------------------------------------------------------------------------------
# SQL: one grouped, SELECT-only read of the stock ledger with the debtor channel
# ---------------------------------------------------------------------------------------------


def sales_query(cfg):
    """The analysis read for these settings. Parameter markers only; no identifier from settings.

    The debtor code is compared inside SQL Server (CASE ... WHEN ? THEN ?) and only the matched
    channel id and a has-a-debtor flag come back, never the code. The row-level CASE sits in a
    derived table so the outer GROUP BY never repeats a parameter marker. No cost column, no
    DocNo, no free-text column. Window: DocDate >= ? AND DocDate < ? (next local midnight).
    """
    types = debtor_doc_types(cfg)
    joins = []
    debtor_terms = []
    for doc_type in types:
        alias = "h" + doc_type.lower()
        joins.append(
            "LEFT JOIN dbo.[%s] AS %s ON d.DocType = N'%s' AND %s.DocKey = d.DocKey"
            % (DEBTOR_HEADER_TABLES[doc_type], alias, doc_type, alias)
        )
        debtor_terms.append("%s.DebtorCode" % alias)
    if debtor_terms:
        debtor = debtor_terms[0] if len(debtor_terms) == 1 else "COALESCE(%s)" % ", ".join(debtor_terms)
        has_debtor = "CASE WHEN %s IS NOT NULL AND %s <> N'' THEN 1 ELSE 0 END" % (debtor, debtor)
        if cfg["channel_by_debtor"]:
            # The result marker is cast so SQL Server never has to infer its type.
            whens = " ".join("WHEN ? THEN CAST(? AS nvarchar(20))" for _ in cfg["channel_by_debtor"])
            debtor_channel = "CASE %s %s ELSE NULL END" % (debtor, whens)
        else:
            debtor_channel = "CAST(NULL AS nvarchar(20))"
    else:
        has_debtor = "0"
        debtor_channel = "CAST(NULL AS nvarchar(20))"
    markers = ", ".join("?" for _ in read_doc_types(cfg))
    return (
        "SELECT s.ItemCode, s.Location, s.DocDay, s.DocType, s.DebtorChannel, s.HasDebtor,\n"
        "    SUM(s.Qty) AS Qty,\n"
        "    SUM(CASE WHEN s.Qty > 0 THEN s.Qty ELSE 0 END) AS QtyIn,\n"
        "    COUNT_BIG(*) AS LedgerRows\n"
        "FROM (\n"
        "    SELECT d.ItemCode, d.Location, CAST(d.DocDate AS date) AS DocDay, d.DocType, d.Qty,\n"
        "        %s AS DebtorChannel,\n"
        "        %s AS HasDebtor\n"
        "    FROM dbo.StockDTL AS d\n"
        "%s"
        "    WHERE d.DocType IN (%s) AND d.DocDate >= ? AND d.DocDate < ?\n"
        ") AS s\n"
        "GROUP BY s.ItemCode, s.Location, s.DocDay, s.DocType, s.DebtorChannel, s.HasDebtor"
        % (debtor_channel, has_debtor, "".join("    " + j + "\n" for j in joins), markers)
    )


def sales_params(cfg, window_from, last_day):
    """Parameters in marker order: debtor/channel pairs, DocTypes, window start, next midnight."""
    params = []
    if debtor_doc_types(cfg) and cfg["channel_by_debtor"]:
        for code, channel in sorted(cfg["channel_by_debtor"].items()):
            params.extend([code, channel])
    params.extend(read_doc_types(cfg))
    params.extend([window_from, last_day + timedelta(days=1)])
    return params


def window_from(first_ledger_day, last_day, cfg):
    """First day of the sales window: the first ledger day, capped at sales_window_days."""
    cap = last_day - timedelta(days=cfg["sales_window_days"] - 1)
    if first_ledger_day is None:
        return last_day
    return max(first_ledger_day, cap)


# ---------------------------------------------------------------------------------------------
# #246 L8-A: stock adjustments by kind (analysis.adjustments.enabled, default off)
# ---------------------------------------------------------------------------------------------
#
# AutoCount facts this rests on (VM data check, 8 Dec 2026): every stock take posts to the ledger
# as DocType SA through an ADJ document, linked by StockTake.ToAdjDocKey = ADJ.DocKey; a few
# stock-take postings have no link but say "POSTED FROM STOCK TAKE ..." in ADJ.Description. The
# other ADJ documents are staff purchases, corrections, the opening import and a few others. ADJ
# has no reason-code column. The opening sits on golive_day and is never read here.


def adjustments_enabled(cfg):
    return bool(cfg["enabled"] and cfg["adjustments"]["enabled"])


def adjustments_query(cfg):
    """The adjustment read: SA ledger rows after golive_day, summed per item, location, day and kind.

    The kind is decided inside SQL Server; ADJ.Description is only compared (LIKE ?) and never
    comes back. The patterns are parameters, never text in the query. No cost column, no DocNo.
    """
    a = cfg["adjustments"]
    whens = ["WHEN EXISTS (SELECT 1 FROM dbo.StockTake AS t WHERE t.ToAdjDocKey = d.DocKey) THEN N'stock_take'"]
    like = "WHEN UPPER(h.Description) LIKE ? ESCAPE N'%s' THEN N'%%s'" % LIKE_ESCAPE
    whens += [like % "stock_take" for _ in a["stock_take_prefixes"]]
    whens += [like % "staff_purchase" for _ in a["staff_purchase_markers"]]
    return (
        "SELECT s.ItemCode, s.Location, s.DocDay, s.AdjustKind,\n"
        "    SUM(s.Qty) AS Qty,\n"
        "    SUM(CASE WHEN s.Qty > 0 THEN s.Qty ELSE 0 END) AS QtyIn,\n"
        "    SUM(CASE WHEN s.Qty < 0 THEN 0 - s.Qty ELSE 0 END) AS QtyOut,\n"
        "    COUNT_BIG(*) AS LedgerRows\n"
        "FROM (\n"
        "    SELECT d.ItemCode, d.Location, CAST(d.DocDate AS date) AS DocDay, d.Qty,\n"
        "        CASE %s ELSE N'correction' END AS AdjustKind\n"
        "    FROM dbo.StockDTL AS d\n"
        "    LEFT JOIN dbo.ADJ AS h ON h.DocKey = d.DocKey\n"
        "    WHERE d.DocType = N'%s' AND d.DocDate >= ? AND d.DocDate < ?\n"
        ") AS s\n"
        "GROUP BY s.ItemCode, s.Location, s.DocDay, s.AdjustKind" % (" ".join(whens), ADJUST_DOC_TYPE)
    )


def like_literal(text):
    """Upper-case text with the LIKE wildcards escaped (escape character LIKE_ESCAPE)."""
    return re.sub(r"([%s%%_\[])" % re.escape(LIKE_ESCAPE), LIKE_ESCAPE + r"\1", text.strip().upper())


def adjustments_params(cfg, last_day):
    """Parameters in marker order: stock-take prefixes, staff-purchase markers, the day after
    golive_day, the next local midnight."""
    a = cfg["adjustments"]
    params = [like_literal(p) + "%" for p in a["stock_take_prefixes"]]
    params += ["%" + like_literal(m) + "%" for m in a["staff_purchase_markers"]]
    params += [date.fromisoformat(cfg["golive_day"]) + timedelta(days=1), last_day + timedelta(days=1)]
    return params


def build_adjustments(rows, cfg, is_non_stock, is_excluded_item, last_day):
    """Aggregate the adjustment read. Pure.

    Returns (removed, moved, counts):
      removed  {day: {(item, ADJUST_UOM, location): qty}} for the remove_kinds rows: added to a
               copy of the ledger, it takes them out of the ex_adjust closes. remove_direction
               out_only adds back the units out only (never negative, so the ex_adjust closes are
               never below the real ones); both takes out the net units (-qty);
      moved    {(item, location, day): units} the units taken out: units out (out_only) or units
               in plus units out (both);
      counts   per kind: ledger rows, units in, units out, removed or kept; rows left out.
    A kind outside ADJUST_KINDS is a contract break and fails the build.
    """
    golive = date.fromisoformat(cfg["golive_day"])
    remove = set(cfg["adjustments"]["remove_kinds"])
    out_only = cfg["adjustments"]["remove_direction"] == "out_only"
    removed, moved = {}, {}
    per_kind = {k: {"ledger_rows": 0, "units_in": Decimal(0), "units_out": Decimal(0)} for k in ADJUST_KINDS}
    counts = {"non_stock_rows_excluded": 0, "excluded_item_rows": 0, "out_of_window_groups": 0}
    for r in rows:
        kind = clean(r.get("AdjustKind"))
        if kind not in ADJUST_KINDS:
            raise ValueError("an adjustment row had an unknown kind")
        n_rows = int(r.get("LedgerRows") or 0)
        item = clean(r.get("ItemCode"))
        if is_non_stock(item):
            counts["non_stock_rows_excluded"] += n_rows
            continue
        if is_excluded_item(item):
            counts["excluded_item_rows"] += n_rows
            continue
        day = as_day(r.get("DocDay"))
        if day <= golive or day > last_day:
            counts["out_of_window_groups"] += 1
            continue
        qty, qty_in, qty_out = to_dec(r.get("Qty")), to_dec(r.get("QtyIn")), to_dec(r.get("QtyOut"))
        k = per_kind[kind]
        k["ledger_rows"] += n_rows
        k["units_in"] += qty_in
        k["units_out"] += qty_out
        if kind not in remove:
            continue
        back, units = (qty_out, qty_out) if out_only else (-qty, qty_in + qty_out)
        if units == 0:
            continue
        location = clean(r.get("Location"))
        key = (item, ADJUST_UOM, location)
        day_moves = removed.setdefault(day, {})
        day_moves[key] = day_moves.get(key, Decimal(0)) + back
        mkey = (item, location, day)
        moved[mkey] = moved.get(mkey, Decimal(0)) + units
    counts.update({
        "from_day": (golive + timedelta(days=1)).isoformat(),
        "remove_kinds": [k for k in ADJUST_KINDS if k in remove],
        "remove_direction": cfg["adjustments"]["remove_direction"],
        "kinds": {k: {"ledger_rows": v["ledger_rows"], "units_in": num(v["units_in"]),
                      "units_out": num(v["units_out"]), "removed": k in remove}
                  for k, v in per_kind.items()},
    })
    return removed, moved, counts


def merged_moves(movements, extra):
    """A copy of movements with the extra entries added. Pure."""
    out = {day: dict(moves) for day, moves in movements.items()}
    for day, moves in extra.items():
        day_moves = out.setdefault(day, {})
        for key, qty in moves.items():
            day_moves[key] = day_moves.get(key, Decimal(0)) + qty
    return out


def adjust_by_pool(moved, pools):
    """{(item, pool): (days, units)} from {(item, location, day): gross units}."""
    acc = {}
    for (item, loc, day), units in moved.items():
        if units == 0:
            continue
        for pool, locs in pools.items():
            if loc in locs:
                days, total = acc.setdefault((item, pool), (set(), [Decimal(0)]))
                days.add(day)
                total[0] += units
    return {key: (len(days), total[0]) for key, (days, total) in acc.items()}


# ---------------------------------------------------------------------------------------------
# Item attributes (table-driven; no description parsing)
# ---------------------------------------------------------------------------------------------

ATTRIBUTE_FIELDS = (
    "category", "size", "size_raw", "size_order", "size_class", "length", "gender", "colour", "style_code", "style_name",
)


def _upper(value):
    return " ".join(clean(value).upper().split())


def _number(text):
    """(canonical text, value, sort key) for a plain number."""
    value = Decimal(text).normalize()
    return format(value, "f"), value, ORDER_NUMERIC_BASE + int(value * 10)


def _numeric_class(value, cat_class, attrs):
    """The class of a plain number: the category's class, with footwear split into US and cm."""
    if not cat_class:
        return "numeric"
    if cat_class == "footwear" and attrs["footwear_cm_min"] and value < attrs["footwear_cm_min"]:
        return "footwear_us"
    return cat_class


def _size_part(token, attrs, cat_class=None):
    """(canonical, class, order) for one size token, or None when it is not a size."""
    token = attrs["size_map"].get(token, token)
    letters = attrs["letter_order"]
    if token == "OS":
        return "OS", "one_size", ORDER_ONE_SIZE
    if token in letters:
        return token, "letter", ORDER_LETTER_BASE + letters.index(token)
    if NUMERIC_SIZE_RE.match(token):
        text, value, order = _number(token)
        return text, _numeric_class(value, cat_class, attrs), order
    prefixed = PREFIX_SIZE_RE.match(token)
    if prefixed and prefixed.group(1) in attrs["size_prefix_class"]:
        text, _value, order = _number(prefixed.group(2))
        return prefixed.group(1) + text, attrs["size_prefix_class"][prefixed.group(1)], order
    unit = UNIT_SIZE_RE.match(token)
    if unit and unit.group(2) in attrs["size_unit_class"]:
        text, value, order = _number(unit.group(1))
        size_class = attrs["size_unit_class"][unit.group(2)]
        if size_class == "numeric":
            size_class = _numeric_class(value, cat_class, attrs)
        return text + unit.group(2), size_class, order
    return None


def normalise_size(raw, category, attrs):
    """{size, size_raw, size_order, size_class, length} for one item. Pure, table-driven.

    * blank, a blank_values entry or a size_blank_values entry (packs) -> no size ("not sized");
    * size_map first (2XL -> XXL, O.S -> OS, ...), then the letter order (with S/M, M/L), then
      numbers, prefixed numbers (J8 kids, US9 footwear_us) and numbers with a unit (140CM, 20L);
    * a pair "A-B" (also when it is a size_map target) in a category whose size class is
      "waist" -> size A, length B; in any other category it stays one size with class "range",
      ordered by A. A length code as B (32-R) always gives size A with length B;
    * numeric sizes take their class from size_class_by_category (footwear, kids, waist ...);
      in footwear, numbers below footwear_cm_min are US/UK sizes (footwear_us);
    * anything else is kept as given with class "other": counted for the size map, never
      counted as sized.
    """
    size_raw = clean(raw)
    token = _upper(raw)
    out = {"size": None, "size_raw": size_raw, "size_order": None, "size_class": None, "length": None}
    no_size = set(attrs["blank_values"]) | set(attrs["size_blank_values"])
    mapped = attrs["size_map"].get(token, token)
    if not token or token in no_size or mapped in no_size:
        return out
    cat_class = attrs["size_class_by_category"].get(clean(category))
    part = _size_part(mapped, attrs, cat_class)
    if part is not None:
        size, size_class, order = part
        out.update(size=size, size_class=size_class, size_order=order)
        return out
    pair = PAIR_SIZE_RE.match(mapped)
    if pair:
        first = _size_part(pair.group(1), attrs, cat_class)
        second = _size_part(pair.group(2), attrs, cat_class)
        if first is not None and second is None and pair.group(2) in attrs["length_codes"]:
            size_class = "waist" if cat_class == "waist" else first[1]
            out.update(size=first[0], size_class=size_class, size_order=first[2], length=pair.group(2))
            return out
        if first is not None and second is not None:
            if cat_class == "waist":
                out.update(size=first[0], size_class="waist", size_order=first[2], length=second[0])
            else:
                out.update(size="%s-%s" % (first[0], second[0]), size_class="range", size_order=first[2])
            return out
    out.update(size=token, size_class="other", size_order=ORDER_OTHER)
    return out


def is_sized(attr):
    """True when the item has a recognised size. Class "other" is not sized (it is listed instead)."""
    return attr["size"] is not None and attr["size_class"] != "other"


def normalise_gender(raw, category, attrs):
    """M, W, U, K or "" (unknown). Kids categories are always K."""
    if clean(category) in set(attrs["kids_categories"]):
        return "K"
    return attrs["gender_map"].get(_upper(raw), "")


def item_attributes(item, attrs):
    """The attribute fields for one item master row (from the attribute item master read)."""
    category = clean(item.get("ItemCategory"))
    size = normalise_size(item.get("StockSize"), category, attrs)
    colour = clean(item.get("StockColour"))
    if _upper(colour) in set(attrs["blank_values"]):
        colour = ""
    return {
        "category": category,
        "size": size["size"],
        "size_raw": size["size_raw"],
        "size_order": size["size_order"],
        "size_class": size["size_class"],
        "length": size["length"],
        "gender": normalise_gender(item.get("StockGender"), category, attrs),
        "colour": colour,
        "style_code": clean(item.get("ItemClass")),
        "style_name": clean(item.get("Desc2")),
    }


def brand_of(item):
    """The item's Item Brand, for the highlights, size gaps and size coverage. A blank one says so. Never the item
    type: that is often the supplier (#292 row 60)."""
    return clean(item.get("ItemBrand")) or BRAND_MISSING


def purchasing_brand_of(item):
    """#292 S4 (G2 V10-L1): the purchasing file's brand is ItemBrand only (owner rule), blank when the
    item master has none. The page's Buying brand is ItemBrand too, so an item's ordered, received
    and sold units sit under one brand."""
    return clean(item.get("ItemBrand"))


def group_of(item):
    """The item's ItemGroup from the item master ("" when unknown)."""
    return clean(item.get("ItemGroup"))


def excluded_codes(cfg):
    """The exclude_item_codes setting as an upper-case set (codes match without regard to case)."""
    return {clean(c).upper() for c in cfg["exclude_item_codes"]}


def section_of(group, cfg):
    """(section, cap key) of a highlight line: main groups share one section; every other group is
    its own capped section, so consignment lines never crowd out main-stock lines."""
    if group in set(cfg["highlights"]["main_groups"]):
        return MAIN_SECTION, MAIN_SECTION
    return OTHER_SECTION, "group:" + group


def share_units(sold):
    """Units used for a size share: a negative net (returns exceed sales in the window) counts as 0
    for the share only. The real net is still published beside it (G2 P-L6)."""
    return sold if sold > 0 else Decimal(0)


# ---------------------------------------------------------------------------------------------
# Channels and the sales file
# ---------------------------------------------------------------------------------------------


def resolve_channel(doc_type, location, debtor_channel, has_debtor, cfg):
    """The channel of one grouped ledger row. Rules, in order:

    1. a debtor DocType row whose debtor matched channel_by_debtor (done in SQL) -> that channel;
    2. channel_by_location[location][doc_type] -> that channel;
    3. a debtor DocType row with any other non-blank debtor -> debtor_default_channel;
    4. anything else -> "other" (shown and counted, never folded into a retail channel).
    """
    if debtor_channel in CHANNELS:
        return debtor_channel
    by_location = cfg["channel_by_location"].get(location, {}).get(doc_type)
    if by_location:
        return by_location
    if doc_type in DEBTOR_HEADER_TABLES and has_debtor and cfg["debtor_default_channel"]:
        return cfg["debtor_default_channel"]
    return OTHER


def build_sales(rows, cfg, is_non_stock, day0, last_day, is_excluded_item=None):
    """Aggregate the analysis read. Pure.

    Returns (sales, received, reconcile, counts):
      sales     {(item, location, day, channel): [sold, returned]}; sold = units out net of
                returns (a CN row or a positive sales row is a return), returned = units back;
      received  {(item, location, "YYYY-MM"): qty} from the receipt DocTypes (net);
      reconcile {(doc_type, location, "YYYY-MM"): [net_out, qty_in]} for the VM SQL check (AC3);
      counts    rows, units per channel, other rows, non-stock rows excluded, excluded items' rows.
    A DO later invoiced posts no second stock row, so OS, IV and DO all count with no double count.
    """
    sale_types = set(cfg["doc_types"]["sales"]) | set(cfg["doc_types"]["returns"])
    receipt_types = set(cfg["doc_types"]["receipts"])
    sales = {}
    received = {}
    reconcile = {}
    counts = {
        "groups_read": 0,
        "ledger_rows": 0,
        "non_stock_rows_excluded": 0,
        "excluded_item_rows": 0,
        "out_of_window_groups": 0,
        "unclassified_doc_type_groups": 0,
        "sold_units_by_channel": {c: 0 for c in CHANNELS},
        "returned_units_by_channel": {c: 0 for c in CHANNELS},
        "other_groups": 0,
        "receipt_units": 0,
    }
    sold_by_channel = {c: Decimal(0) for c in CHANNELS}
    returned_by_channel = {c: Decimal(0) for c in CHANNELS}
    receipt_units = Decimal(0)
    for r in rows:
        counts["groups_read"] += 1
        n_rows = int(r.get("LedgerRows") or 0)
        counts["ledger_rows"] += n_rows
        item = clean(r.get("ItemCode"))
        if is_non_stock(item):
            counts["non_stock_rows_excluded"] += n_rows
            continue
        if is_excluded_item is not None and is_excluded_item(item):
            counts["excluded_item_rows"] += n_rows
            continue
        day = as_day(r.get("DocDay"))
        if day < day0 or day > last_day:
            counts["out_of_window_groups"] += 1
            continue
        doc_type = clean(r.get("DocType"))
        location = clean(r.get("Location"))
        qty = to_dec(r.get("Qty"))
        qty_in = to_dec(r.get("QtyIn"))
        month = day.strftime("%Y-%m")
        if doc_type in receipt_types:
            key = (item, location, month)
            received[key] = received.get(key, Decimal(0)) + qty
            receipt_units += qty
        elif doc_type in sale_types:
            channel = resolve_channel(doc_type, location, clean(r.get("DebtorChannel")) or None,
                                      bool(r.get("HasDebtor")), cfg)
            if channel == OTHER:
                counts["other_groups"] += 1
            entry = sales.setdefault((item, location, day, channel), [Decimal(0), Decimal(0)])
            entry[0] -= qty
            entry[1] += qty_in
            sold_by_channel[channel] -= qty
            returned_by_channel[channel] += qty_in
        else:
            counts["unclassified_doc_type_groups"] += 1
            continue
        rec = reconcile.setdefault((doc_type, location, month), [Decimal(0), Decimal(0)])
        rec[0] -= qty
        rec[1] += qty_in
    sales = {k: v for k, v in sales.items() if v[0] != 0 or v[1] != 0}
    counts["sold_units_by_channel"] = {c: num(v) for c, v in sold_by_channel.items()}
    counts["returned_units_by_channel"] = {c: num(v) for c, v in returned_by_channel.items()}
    counts["receipt_units"] = num(receipt_units)
    return sales, received, reconcile, counts


def sales_payload(sales, reconcile, counts, header, day0, group_by_item=None):
    """The columnar sales file. Days are offsets from day0. Every row carries its item's group
    (an index into "groups")."""
    group_by_item = group_by_item or {}
    keys = sorted(sales, key=lambda k: (k[0], k[1], k[2], CHANNELS.index(k[3])))
    items = sorted({k[0] for k in keys})
    locations = sorted({k[1] for k in keys})
    item_pos = {c: n for n, c in enumerate(items)}
    loc_pos = {c: n for n, c in enumerate(locations)}
    groups = sorted({group_by_item.get(c, "") for c in items})
    group_pos = {g: n for n, g in enumerate(groups)}
    columns = {"item": [], "location": [], "day": [], "channel": [], "sold": [], "returned": [], "group": []}
    for key in keys:
        sold, returned = sales[key]
        columns["item"].append(item_pos[key[0]])
        columns["location"].append(loc_pos[key[1]])
        columns["day"].append((key[2] - day0).days)
        columns["channel"].append(CHANNELS.index(key[3]))
        columns["sold"].append(num(sold))
        columns["returned"].append(num(returned))
        columns["group"].append(group_pos[group_by_item.get(key[0], "")])
    payload = dict(header)
    payload.update(
        {
            "schema": SALES_SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "day0": day0.isoformat(),
            "sold_rule": "sold = units out net of returns; returned = units back (CN rows and positive sales rows)",
            "channels": list(CHANNELS),
            "items": items,
            "locations": locations,
            "groups": groups,
            "fields": ["item", "location", "day", "channel", "sold", "returned", "group"],
            "columns": columns,
            "reconcile_fields": ["doc_type", "location", "month", "net_out", "qty_in"],
            "reconcile": [
                [doc_type, location, month, num(v[0]), num(v[1])]
                for (doc_type, location, month), v in sorted(reconcile.items())
            ],
            "counts": dict(counts, rows=len(keys), items=len(items)),
        }
    )
    return payload


# ---------------------------------------------------------------------------------------------
# Stock state: zero intervals per item and pool, from the ledger already in memory
# ---------------------------------------------------------------------------------------------


def walk_groups(movements, last_day, groups, snapshot_day=None, first_days=None):
    """Run the ledger day by day for location groups. Pure.

    movements {day: {(item, uom, location): qty}} (the exporter's ledger); groups {gid: [locs]}.
    The close of a day sums every movement up to and including that day, from the first ledger
    row (the daily-close rule). Returns {(item, gid): state} with
      first_stock_day  first day the group close was > 0;
      intervals        [[from, to], ...] inclusive days with close <= 0 after first stock (the
                       last one may run to last_day);
      qty_now          close of last_day;
      at_snapshot      close of snapshot_day (or None when no snapshot_day).
    Days after last_day (future-dated rows) are never read.

    first_days {(item, gid): day} (#246 L8-A, the ex_adjust walk) fixes each key's first stock day
    instead of finding it: intervals count from that day, so a pool that held stock only through a
    removed adjustment still shows its zero days. Keys without a first day get no intervals.
    """
    of_loc = {}
    for gid, locs in groups.items():
        for loc in locs:
            of_loc.setdefault(loc, []).append(gid)
    starts = {}
    for key, first in (first_days or {}).items():
        if first is not None:
            starts.setdefault(first, []).append(key)
    totals = {}
    state = {}
    snapshot = None
    for day in sorted(d for d in set(movements) | set(starts) if d <= last_day):
        if snapshot_day is not None and snapshot is None and day > snapshot_day:
            snapshot = dict(totals)
        touched = set(starts.get(day, ()))
        for (item, _uom, loc), qty in movements.get(day, {}).items():
            for gid in of_loc.get(loc, ()):
                key = (item, gid)
                totals[key] = totals.get(key, Decimal(0)) + qty
                touched.add(key)
        for key in touched:
            total = totals.get(key, Decimal(0))
            st = state.setdefault(key, {"first_stock_day": None, "intervals": [], "zero_since": None})
            if first_days is not None:
                first = first_days.get(key)
                if first is None or day < first:
                    continue
                st["first_stock_day"] = first
                if total > 0:
                    if st["zero_since"] is not None:
                        st["intervals"].append([st["zero_since"], day - timedelta(days=1)])
                        st["zero_since"] = None
                elif st["zero_since"] is None:
                    st["zero_since"] = day
                continue
            if total > 0:
                if st["first_stock_day"] is None:
                    st["first_stock_day"] = day
                if st["zero_since"] is not None:
                    st["intervals"].append([st["zero_since"], day - timedelta(days=1)])
                    st["zero_since"] = None
            elif st["first_stock_day"] is not None and st["zero_since"] is None:
                st["zero_since"] = day
    if snapshot_day is not None and snapshot is None:
        snapshot = dict(totals)
    for key, st in state.items():
        since = st.pop("zero_since")
        if since is not None:
            # Still zero at the end: the interval runs to last_day.
            st["intervals"].append([since, last_day])
        st["qty_now"] = totals.get(key, Decimal(0))
        st["at_snapshot"] = None if snapshot is None else snapshot.get(key, Decimal(0))
    return state


def stock_state_payload(state, received_by_pool, pools, header, day0, last_day, group_by_item=None, ex=None):
    """The stock-state file: one row per item and pool that ever held stock or received any. Each
    row carries its item's group (an index into "groups").

    ex (#246 L8-A, analysis.adjustments on) = {"state": the ex_adjust walk, "adjust": adjust_by_pool}
    appends zero_intervals_ex_adjust, adjust_days and adjust_units to every row (schema_minor 2).
    Without it the file is exactly what it was before L8-A."""
    group_by_item = group_by_item or {}
    pool_ids = sorted(pools)
    keys = sorted(set(k for k, st in state.items() if st["first_stock_day"] is not None) | set(received_by_pool))
    items = sorted({k[0] for k in keys})
    item_pos = {c: n for n, c in enumerate(items)}
    groups = sorted({group_by_item.get(c, "") for c in items})
    group_pos = {g: n for n, g in enumerate(groups)}
    rows = []
    for item, pool in keys:
        st = state.get((item, pool))
        first = st["first_stock_day"] if st else None
        received = received_by_pool.get((item, pool), {})
        rows.append(
            [
                item_pos[item],
                pool_ids.index(pool),
                None if first is None else (first - day0).days,
                [[(a - day0).days, (b - day0).days] for a, b in (st["intervals"] if st else [])],
                num(st["qty_now"]) if st else 0,
                num(st["at_snapshot"]) if st and st["at_snapshot"] is not None else 0,
                {month: num(q) for month, q in sorted(received.items()) if q != 0},
                group_pos[group_by_item.get(item, "")],
            ]
        )
        if ex is not None:
            ex_st = ex["state"].get((item, pool))
            ex_iv = ex_st["intervals"] if ex_st else []
            days, units = ex["adjust"].get((item, pool), (0, Decimal(0)))
            rows[-1].extend([[[(a - day0).days, (b - day0).days] for a, b in ex_iv], days, num(units)])
    fields = ["item", "pool", "first_stock_day", "zero_intervals", "qty_now", "opening_at_golive", "received", "group"]
    # A closed interval ends the day before stock came back, so only an open one ends on last_day.
    counts = {"rows": len(rows), "items": len(items), "zero_now": sum(
        1 for k in keys if state.get(k) and state[k]["intervals"] and state[k]["intervals"][-1][1] == last_day)}
    payload = dict(header)
    payload.update(
        {
            "schema": STATE_SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "day0": day0.isoformat(),
            "interval_rule": "Days (offsets from day0, inclusive) whose pool close was zero or negative after the first day the pool held stock; closes sum from the first ledger row",
            "pools": [{"id": p, "locations": list(pools[p])} for p in pool_ids],
            "items": items,
            "groups": groups,
            "fields": fields,
            "rows": rows,
            "counts": counts,
        }
    )
    if ex is not None:
        width = len(fields)
        payload["schema_minor"] = 2
        payload["fields"] = fields + ["zero_intervals_ex_adjust", "adjust_days", "adjust_units"]
        if ex["remove_direction"] == "out_only":
            what = ("the units out of the stock adjustments of the removed kinds (%s) dated after golive_day "
                    "added back; their units in (stock a count found) stay, so these closes are never below "
                    "the real ones" % ", ".join(ex["remove_kinds"]))
            units = "their units out"
        else:
            what = ("the stock adjustments of the removed kinds (%s) dated after golive_day taken out"
                    % ", ".join(ex["remove_kinds"]))
            units = "their units in plus units out"
        payload["adjust_rule"] = (
            "zero_intervals_ex_adjust: the same days counted from the same first_stock_day, with the pool "
            "closes recomputed with %s; the opening (golive_day and before) always stays. adjust_days: days "
            "with such an adjustment taken out in the pool; adjust_units: %s" % (what, units))
        counts["zero_now_ex_adjust"] = sum(1 for r in rows if r[width] and r[width][-1][1] == (last_day - day0).days)
        counts["rows_with_adjust"] = sum(1 for r in rows if r[width + 1])
    return payload


def below_zero_by_place(movements, pools, last_day):
    """Units below zero per item and place at the close of last_day, over the places of the pools. Pure.

    A pool adds its places up, so stock at one place hides units below zero at another, and an item that no pool ever
    held has no row at all. Here every item and place below zero counts by itself (#292 row 138)."""
    places = {loc for locs in pools.values() for loc in locs}
    totals = {}
    for day, moves in movements.items():
        if day > last_day:
            continue
        for (item, _uom, loc), qty in moves.items():
            if loc in places:
                totals[(item, loc)] = totals.get((item, loc), Decimal(0)) + qty
    rows = [[item, loc, num(-qty)] for (item, loc), qty in sorted(totals.items()) if qty < 0]
    by_place = {}
    for item, loc, units in rows:
        entry = by_place.setdefault(loc, {"items": 0, "units": Decimal(0)})
        entry["items"] += 1
        entry["units"] += to_dec(units)
    return {
        "rule": "Units below zero at the close, per item and place, each place by itself; a pool's qty_now adds its places up first",
        "fields": ["item", "location", "units"],
        "rows": rows,
        "by_location": {loc: dict(e, units=num(e["units"])) for loc, e in sorted(by_place.items())},
    }


def received_by_pool(received, pools):
    """{(item, pool): {month: qty}} from {(item, location, month): qty}."""
    out = {}
    for (item, loc, month), qty in received.items():
        for pool, locs in pools.items():
            if loc in locs:
                months = out.setdefault((item, pool), {})
                months[month] = months.get(month, Decimal(0)) + qty
    return out


# ---------------------------------------------------------------------------------------------
# Placement: an item at zero at one location while another holds it
# ---------------------------------------------------------------------------------------------


def location_series(movements, locations, first_day, last_day):
    """{(item, location): [close per day first_day..last_day]} for keys that are ever non-zero."""
    n = (last_day - first_day).days + 1
    start = {}
    deltas = {}
    for day, moves in movements.items():
        if day > last_day:
            continue
        for (item, _uom, loc), qty in moves.items():
            if loc not in locations:
                continue
            key = (item, loc)
            if day < first_day:
                start[key] = start.get(key, Decimal(0)) + qty
            else:
                d = deltas.setdefault(key, {})
                offset = (day - first_day).days
                d[offset] = d.get(offset, Decimal(0)) + qty
    out = {}
    for key in set(start) | set(deltas):
        value = start.get(key, Decimal(0))
        changes = deltas.get(key, {})
        series = []
        for i in range(n):
            value += changes.get(i, Decimal(0))
            series.append(value)
        if any(v != 0 for v in series):
            out[key] = series
    return out


def build_placement(movements, cfg, sales, last_day, first_ledger_day):
    """Placement rows for the configured pairs over the last PLACEMENT_WINDOW_DAYS days. Pure.

    For each pair and each of its zero locations Z: a day counts when Z's close is zero or
    negative after the first day Z ever held the item, while the holder locations together hold
    at least placement.min_hold. Rows with no such day in the window are left out.
    """
    pairs = cfg["placement"]["pairs"]
    min_hold = Decimal(cfg["placement"]["min_hold"])
    if not pairs or first_ledger_day is None:
        return [], None
    first_day = max(first_ledger_day, last_day - timedelta(days=PLACEMENT_WINDOW_DAYS - 1))
    if first_day > last_day:
        return [], None
    n = (last_day - first_day).days + 1
    short_from = max(0, n - PLACEMENT_SHORT_DAYS)
    zero_locs = {z for p in pairs for z in p["zero_locations"]}
    holder_locs = {h for p in pairs for h in p["holder_locations"]}
    series = location_series(movements, zero_locs | holder_locs, first_day, last_day)
    first_stock = {
        (item, gid): st["first_stock_day"]
        for (item, gid), st in walk_groups(movements, last_day, {z: [z] for z in zero_locs}).items()
        if st["first_stock_day"] is not None
    }
    sold_90 = {}
    for (item, loc, day, _channel), (sold, _returned) in sales.items():
        if loc in zero_locs and first_day <= day <= last_day:
            sold_90[(item, loc)] = sold_90.get((item, loc), Decimal(0)) + sold
    zeros = [Decimal(0)] * n
    rows = []
    for pair in pairs:
        holders_by_item = {}
        for (item, loc), values in series.items():
            if loc in pair["holder_locations"]:
                acc = holders_by_item.setdefault(item, [Decimal(0)] * n)
                for i, v in enumerate(values):
                    acc[i] += v
        for item in sorted(holders_by_item):
            holder = holders_by_item[item]
            if max(holder) < min_hold:
                continue
            for z in pair["zero_locations"]:
                first = first_stock.get((item, z))
                if first is None:
                    continue
                zero = series.get((item, z), zeros)
                flags = [
                    zero[i] <= 0 and holder[i] >= min_hold and first_day + timedelta(days=i) > first
                    for i in range(n)
                ]
                days_90 = sum(flags)
                if not days_90:
                    continue
                rows.append(
                    {
                        "item": item,
                        "pair": pair["id"],
                        "zero_location": z,
                        "zero_qty_now": zero[-1],
                        "holder_qty_now": holder[-1],
                        "zero_days_30": sum(flags[short_from:]),
                        "zero_days_90": days_90,
                        "open_now": flags[-1],
                        "sold_at_zero_loc_90": sold_90.get((item, z), Decimal(0)),
                    }
                )
    rows.sort(key=lambda r: (r["pair"], not r["open_now"], -r["zero_days_90"], r["item"], r["zero_location"]))
    return rows, first_day


PLACEMENT_FIELDS = (
    "item", "pair", "zero_location", "zero_qty_now", "holder_qty_now", "zero_days_30", "zero_days_90", "open_now",
    "sold_at_zero_loc_90", "group",
)


def placement_payload(rows, cfg, header, window_from_day, group_by_item=None):
    group_by_item = group_by_item or {}
    items = sorted({r["item"] for r in rows})
    item_pos = {c: n for n, c in enumerate(items)}
    groups = sorted({group_by_item.get(c, "") for c in items})
    group_pos = {g: n for n, g in enumerate(groups)}
    pair_ids = [p["id"] for p in cfg["placement"]["pairs"]]
    out_rows = []
    for r in rows:
        out_rows.append(
            [
                item_pos[r["item"]], pair_ids.index(r["pair"]), r["zero_location"], num(r["zero_qty_now"]),
                num(r["holder_qty_now"]), r["zero_days_30"], r["zero_days_90"], bool(r["open_now"]),
                num(r["sold_at_zero_loc_90"]), group_pos[group_by_item.get(r["item"], "")],
            ]
        )
    payload = dict(header)
    payload.update(
        {
            "schema": PLACEMENT_SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "window_from": window_from_day.isoformat() if window_from_day else None,
            "window_days": PLACEMENT_WINDOW_DAYS,
            "short_window_days": PLACEMENT_SHORT_DAYS,
            "min_hold": cfg["placement"]["min_hold"],
            "rule": "A day counts when the zero location's close is <= 0 after it first held the item, while the holder locations together hold >= min_hold",
            "pairs": [
                {"id": p["id"], "label": p["label"], "zero_locations": list(p["zero_locations"]),
                 "holder_locations": list(p["holder_locations"])}
                for p in cfg["placement"]["pairs"]
            ],
            "items": items,
            "groups": groups,
            "fields": list(PLACEMENT_FIELDS),
            "rows": out_rows,
            "counts": {"rows": len(out_rows), "open_now": sum(1 for r in rows if r["open_now"])},
        }
    )
    return payload


# ---------------------------------------------------------------------------------------------
# Highlights: deterministic rules, each line with its rule id and inputs
# ---------------------------------------------------------------------------------------------


def _pct(part, whole):
    if not whole:
        return None
    return round(float(part) * 100.0 / float(whole), 1)


def build_highlights(cfg, attrs_by_item, items, state, received_pool, sales, placement_rows, last_day):
    """Rule lines per brand, top_n per rule and brand. Pure.

    Rules (design section 5.3):
      sold_out_early  first zero within sold_out_days of first stock, or sell-through >= pct;
      open_placement  a placement row that is open now with >= placement_min_sold units sold at
                      the zero location (0 lists every open row, demand rows first);
      size_drift      sold vs stocked size share differs by >= drift_pts with n >= drift_min_units
                      (per brand, category and gender; sized items only);
      slow_seller     pool stock > 0, no sale in slow_days, first stock more than slow_days ago.
    stocked = opening at go-live (if positive) + received in the pool. Sales count only the
    highlight channels; size drift uses the stock-take window when one is set.

    Every line carries the item's group and a section: "main" for highlights.main_groups, else
    "other". Each non-main group is capped and ranked on its own, so it never crowds out main
    stock. Size drift groups by section too. A size whose net sold is negative (returns exceed
    sales in the window) keeps its real net but counts as 0 for the shares and is flagged.
    """
    hl = cfg["highlights"]
    pool = hl["pool"]
    channels = set(hl["channels"])
    take = cfg["stock_take_day"]
    drift_from = date.fromisoformat(take) if take else None

    sold_by_item = {}
    sold_since_take = {}
    last_sale = {}
    for (item, _loc, day, channel), (sold, _ret) in sales.items():
        if channel not in channels:
            continue
        sold_by_item.setdefault(item, []).append((day, sold))
        if drift_from is None or day >= drift_from:
            sold_since_take[item] = sold_since_take.get(item, Decimal(0)) + sold
        if sold > 0 and (item not in last_sale or day > last_sale[item]):
            last_sale[item] = day

    def stocked(item):
        st = state.get((item, pool))
        opening = st["at_snapshot"] if st and st["at_snapshot"] is not None and st["at_snapshot"] > 0 else Decimal(0)
        return opening + sum(received_pool.get((item, pool), {}).values(), Decimal(0))

    lines = {rule: {} for rule in HIGHLIGHT_RULES}

    def add(rule, group, brand, item, rank, inputs):
        section, cap_key = section_of(group, cfg)
        lines[rule].setdefault((cap_key, brand), []).append((rank, item or "", section, group, inputs))

    for (item, gid), st in state.items():
        if gid != pool or st["first_stock_day"] is None:
            continue
        brand = brand_of(items.get(item, {}))
        group = group_of(items.get(item, {}))
        first = st["first_stock_day"]
        sold = sum((q for d, q in sold_by_item.get(item, []) if d >= first), Decimal(0))
        stock_in = stocked(item)
        first_zero = st["intervals"][0][0] if st["intervals"] else None
        days_to_zero = (first_zero - first).days if first_zero else None
        zero_days = sum((b - a).days + 1 for a, b in st["intervals"])
        st_pct = _pct(sold, stock_in) if stock_in > 0 else None
        early = days_to_zero is not None and days_to_zero <= hl["sold_out_days"]
        through = st_pct is not None and sold > 0 and st_pct >= hl["sell_through_pct"]
        if early or through:
            add("sold_out_early", group, brand, item, (-sold, item), {
                "first_stock_day": first.isoformat(),
                "first_zero_day": first_zero.isoformat() if first_zero else None,
                "days_to_zero": days_to_zero,
                "zero_days": zero_days,
                "sold": num(sold),
                "stocked": num(stock_in),
                "sell_through_pct": st_pct,
                "qty_now": num(st["qty_now"]),
            })
        slow_from = last_day - timedelta(days=hl["slow_days"])
        if st["qty_now"] > 0 and first <= slow_from and (item not in last_sale or last_sale[item] <= slow_from):
            add("slow_seller", group, brand, item, (-st["qty_now"], item), {
                "first_stock_day": first.isoformat(),
                "last_sale_day": last_sale[item].isoformat() if item in last_sale else None,
                "qty_now": num(st["qty_now"]),
            })

    # Demand first (G2 L5): most open rows have no sale at the zero location, and the top_n cap
    # must never drop a row with demand for one without. Rows under placement_min_sold are left
    # out (counted). 0 turns the filter off: every open row is listed, including rows whose net
    # sold is negative (returns exceed sales), after every demand row (G2 P-L2).
    min_sold = Decimal(hl["placement_min_sold"])
    below_min_sold = 0
    for r in placement_rows:
        if r["open_now"]:
            sold_90 = to_dec(r["sold_at_zero_loc_90"])
            if min_sold > 0 and sold_90 < min_sold:
                below_min_sold += 1
                continue
            brand = brand_of(items.get(r["item"], {}))
            group = group_of(items.get(r["item"], {}))
            rank = (sold_90 <= 0, -r["zero_days_30"], -r["zero_days_90"], -sold_90, r["item"], r["zero_location"])
            add("open_placement", group, brand, r["item"], rank, {
                "pair": r["pair"],
                "zero_location": r["zero_location"],
                "holder_qty_now": num(r["holder_qty_now"]),
                "zero_days_30": r["zero_days_30"],
                "zero_days_90": r["zero_days_90"],
                "sold_at_zero_loc_90": num(r["sold_at_zero_loc_90"]),
            })

    groups = {}
    for item, attr in attrs_by_item.items():
        if not is_sized(attr) or (item, pool) not in state:
            continue
        group = group_of(items.get(item, {}))
        cap_key = section_of(group, cfg)[1]
        key = (cap_key, brand_of(items.get(item, {})), attr["category"], attr["gender"])
        sizes = groups.setdefault(key, {"group": group, "sizes": {}})["sizes"]
        entry = sizes.setdefault(attr["size"], {"sold": Decimal(0), "stocked": Decimal(0), "order": attr["size_order"]})
        entry["sold"] += sold_since_take.get(item, Decimal(0))
        entry["stocked"] += stocked(item)
    for (_cap_key, brand, category, gender), entry in sorted(groups.items()):
        sizes = entry["sizes"]
        # Shares use max(net, 0) per size (G2 P-L6): a size whose returns exceed its sales in the
        # window never gets a negative share or pushes the other sizes above 100%.
        n_sold = sum((e["sold"] for e in sizes.values()), Decimal(0))
        n_share = sum((share_units(e["sold"]) for e in sizes.values()), Decimal(0))
        n_stocked = sum((e["stocked"] for e in sizes.values()), Decimal(0))
        if n_share < hl["drift_min_units"] or n_stocked <= 0:
            continue
        for size, e in sorted(sizes.items(), key=lambda kv: (kv[1]["order"], kv[0])):
            sold_share = _pct(share_units(e["sold"]), n_share)
            stocked_share = _pct(e["stocked"], n_stocked)
            diff = round(sold_share - stocked_share, 1)
            if abs(diff) >= hl["drift_pts"]:
                inputs = {
                    "category": category,
                    "gender": gender,
                    "size": size,
                    "window_from": take,
                    "sold": num(e["sold"]),
                    "sold_for_share": num(share_units(e["sold"])),
                    "sold_share_pct": sold_share,
                    "stocked": num(e["stocked"]),
                    "stocked_share_pct": stocked_share,
                    "diff_pts": diff,
                    "n_sold": num(n_sold),
                    "n_share_units": num(n_share),
                    "flags": [NET_RETURNS_FLAG] if e["sold"] < 0 else [],
                }
                add("size_drift", entry["group"], brand, None, (-abs(diff), category, gender, e["order"] or 0), inputs)

    out = []
    counts = {}
    for rule in HIGHLIGHT_RULES:
        total = 0
        truncated_brands = 0
        by_section = {MAIN_SECTION: 0, OTHER_SECTION: 0}
        # Main section first, then each other group, then brand: top_n applies per group section.
        for cap_key, brand in sorted(lines[rule], key=lambda k: (k[0] != MAIN_SECTION, k[0], k[1])):
            entries = sorted(lines[rule][(cap_key, brand)], key=lambda e: e[0])
            total += len(entries)
            if len(entries) > hl["top_n"]:
                truncated_brands += 1
            for _rank, item, section, group, inputs in entries[: hl["top_n"]]:
                by_section[section] += 1
                out.append({"rule": rule, "section": section, "group": group, "brand": brand,
                            "item": item or None, "inputs": inputs})
        counts[rule] = {"lines_before_cap": total, "brands_truncated": truncated_brands, "lines_by_section": by_section}
    counts["open_placement"]["open_below_min_sold"] = below_min_sold
    return out, counts


def highlights_payload(lines, counts, cfg, header):
    payload = dict(header)
    hl = cfg["highlights"]
    payload.update(
        {
            "schema": HIGHLIGHTS_SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "pool": hl["pool"],
            "channels": list(hl["channels"]),
            "main_groups": list(hl["main_groups"]),
            "sections": {
                MAIN_SECTION: "items whose group is one of main_groups",
                OTHER_SECTION: "every other group (for example consignment), capped and ranked per group",
            },
            "rules": {
                "sold_out_early": "first zero within %d days of first stock, or sell-through >= %d%%" % (hl["sold_out_days"], hl["sell_through_pct"]),
                "open_placement": (
                    "a placement row that is open now with >= %d sold at the zero location in the placement window; demand rows first" % hl["placement_min_sold"]
                    if hl["placement_min_sold"] > 0 else "every placement row that is open now; demand rows first"
                ),
                "size_drift": "sold vs stocked size share differs by >= %d pts with n >= %d sold; a size with a negative net (net returns in window) counts as 0 for the shares and is flagged" % (hl["drift_pts"], hl["drift_min_units"]),
                "slow_seller": "pool stock > 0, no sale in %d days, first stock more than %d days ago" % (hl["slow_days"], hl["slow_days"]),
            },
            "top_n_per_rule_and_brand": hl["top_n"],
            "top_n_scope": "per rule, brand and group section (main groups together, each other group alone)",
            "lines": lines,
            "counts": dict(counts, lines=len(lines)),
        }
    )
    return payload


# ---------------------------------------------------------------------------------------------
# Coverage and the whole build
# ---------------------------------------------------------------------------------------------


def exclude_movements(movements, is_excluded_item):
    """(movements without excluded items, number of movement keys left out). Pure; a copy."""
    kept = {}
    dropped = 0
    for day, moves in movements.items():
        day_kept = {}
        for key, qty in moves.items():
            if is_excluded_item(key[0]):
                dropped += 1
            else:
                day_kept[key] = qty
        if day_kept:
            kept[day] = day_kept
    return kept, dropped


def group_totals(attrs_by_item, items, sales, state, pools, cfg):
    """Per ItemGroup (excluded and non-stock items already left out): items, sold and returned
    units in the sales window (net sold can be negative), and units now per pool. A group with
    no stock take (consignment) can show a negative pool total; it is reported as it is."""
    main = set(cfg["highlights"]["main_groups"])
    out = {}

    def entry(group):
        return out.setdefault(group, {"main": group in main, "items": 0, "sales_rows": 0,
                                      "sold_units": Decimal(0), "returned_units": Decimal(0),
                                      "qty_now_by_pool": {p: Decimal(0) for p in sorted(pools)}})

    for code in attrs_by_item:
        entry(group_of(items.get(code, {})))["items"] += 1
    for (code, _loc, _day, _ch), (sold, returned) in sales.items():
        e = entry(group_of(items.get(code, {})))
        e["sales_rows"] += 1
        e["sold_units"] += sold
        e["returned_units"] += returned
    for (code, pool), st in state.items():
        if pool in pools:
            entry(group_of(items.get(code, {})))["qty_now_by_pool"][pool] += st["qty_now"]
    return {
        group: dict(v, sold_units=num(v["sold_units"]), returned_units=num(v["returned_units"]),
                    qty_now_by_pool={p: num(q) for p, q in v["qty_now_by_pool"].items()})
        for group, v in sorted(out.items())
    }


def size_coverage(attrs_by_item, items, sales):
    """Per brand: items, sized items, items with an unrecognised size (class "other", never
    counted as sized), sold units and sold units of sized items (AC5, G2 L4)."""
    sold = {}
    for (item, _loc, _day, _ch), (s, _r) in sales.items():
        sold[item] = sold.get(item, Decimal(0)) + s
    out = {}
    for item, attr in attrs_by_item.items():
        brand = brand_of(items.get(item, {}))
        entry = out.setdefault(brand, {"items": 0, "items_sized": 0, "items_size_other": 0,
                                       "sold_units": Decimal(0), "sold_units_sized": Decimal(0)})
        entry["items"] += 1
        sized = is_sized(attr)
        entry["items_sized"] += sized
        entry["items_size_other"] += attr["size_class"] == "other"
        entry["sold_units"] += sold.get(item, Decimal(0))
        if sized:
            entry["sold_units_sized"] += sold.get(item, Decimal(0))
    return {
        brand: dict(v, sold_units=num(v["sold_units"]), sold_units_sized=num(v["sold_units_sized"]))
        for brand, v in sorted(out.items())
    }


def attribute_counts(attrs_by_item, raw_genders):
    unrecognised = {}
    for attr in attrs_by_item.values():
        if attr["size_class"] == "other":
            unrecognised[attr["size"]] = unrecognised.get(attr["size"], 0) + 1
    unknown_gender = sum(1 for code, g in raw_genders.items() if g and not attrs_by_item[code]["gender"])
    top = sorted(unrecognised.items(), key=lambda kv: (-kv[1], kv[0]))
    return {
        "items": len(attrs_by_item),
        "items_sized": sum(1 for a in attrs_by_item.values() if is_sized(a)),
        "items_with_gender": sum(1 for a in attrs_by_item.values() if a["gender"]),
        "items_unknown_gender_value": unknown_gender,
        "unrecognised_size_items": sum(unrecognised.values()),
        "unrecognised_size_values": [[v, n] for v, n in top[:UNRECOGNISED_LIST_CAP]],
        "unrecognised_size_values_truncated": len(top) > UNRECOGNISED_LIST_CAP,
    }


def build_analysis(cfg, rows, movements, items, is_non_stock, first_ledger_day, last_day, header,
                   adjust_rows=None):
    """Every analysis payload from the analysis read and the ledger already in memory. Pure.

    Returns ({file name: payload}, manifest_parts). header carries job, run_id, as_of_local,
    timezone and built_from_close_day for every file. adjust_rows (the adjustment read) is
    required while analysis.adjustments is on and ignored while it is off.
    """
    adjust_on = adjustments_enabled(cfg)
    if adjust_on and adjust_rows is None:
        raise ValueError("analysis.adjustments is on but the adjustment read is missing")
    day0 = window_from(first_ledger_day, last_day, cfg)
    excluded = excluded_codes(cfg)

    def is_excluded_item(code):
        return clean(code).upper() in excluded

    sales, received, reconcile, sales_counts = build_sales(rows, cfg, is_non_stock, day0, last_day, is_excluded_item)
    # Excluded items (exclude_item_codes) leave the ledger before any state or placement walk.
    kept_moves, excluded_movements = exclude_movements(movements, is_excluded_item)
    pools = cfg["pools"]
    golive = date.fromisoformat(cfg["golive_day"])
    state = walk_groups(kept_moves, last_day, pools, snapshot_day=golive)
    rec_pool = received_by_pool(received, pools)
    placement_rows, placement_from = build_placement(kept_moves, cfg, sales, last_day, first_ledger_day)
    stock_codes = [code for code in items if not is_non_stock(code) and not is_excluded_item(code)]
    attrs_by_item = {code: item_attributes(items[code], cfg["attributes"]) for code in stock_codes}
    raw_genders = {code: clean(items[code].get("StockGender")) for code in stock_codes}
    lines, hl_counts = build_highlights(cfg, attrs_by_item, items, state, rec_pool, sales, placement_rows, last_day)
    group_by_item = {code: group_of(row) for code, row in items.items()}
    common = dict(header, quantity_rule=QUANTITY_RULE)
    below_zero = below_zero_by_place(kept_moves, pools, last_day)
    ex = adjust_counts = None
    if adjust_on:
        removed, moved, adjust_counts = build_adjustments(adjust_rows, cfg, is_non_stock, is_excluded_item, last_day)
        first_days = {key: st["first_stock_day"] for key, st in state.items()}
        ex_state = walk_groups(merged_moves(kept_moves, removed), last_day, pools, first_days=first_days)
        ex = {"state": ex_state, "adjust": adjust_by_pool(moved, pools), "remove_kinds": adjust_counts["remove_kinds"],
              "remove_direction": adjust_counts["remove_direction"]}
    payloads = {
        SALES_NAME: sales_payload(sales, reconcile, sales_counts, common, day0, group_by_item),
        STATE_NAME: dict(stock_state_payload(state, rec_pool, pools, common, day0, last_day, group_by_item, ex),
                         below_zero=below_zero),
        PLACEMENT_NAME: placement_payload(placement_rows, cfg, common, placement_from, group_by_item),
        HIGHLIGHTS_NAME: highlights_payload(lines, hl_counts, cfg, common),
    }
    other = {
        "groups": sales_counts["other_groups"],
        "sold_units": sales_counts["sold_units_by_channel"][OTHER],
    }
    parts = {
        "windows_hint": {
            "golive_day": cfg["golive_day"],
            "stock_take_day": cfg["stock_take_day"],
            "sales_from": day0.isoformat(),
            "sales_to": last_day.isoformat(),
            "placement_from": placement_from.isoformat() if placement_from else None,
        },
        "channels": list(CHANNELS),
        "sold_units_by_channel": sales_counts["sold_units_by_channel"],
        "other": other,
        "size_coverage": size_coverage(attrs_by_item, items, sales),
        "attributes": attribute_counts(attrs_by_item, raw_genders),
        "excluded_items": {
            # Counts only, never the codes themselves.
            "codes_configured": len(excluded),
            "items_in_master": sum(1 for code in items if is_excluded_item(code)),
            "analysis_rows_excluded": sales_counts["excluded_item_rows"],
            "ledger_movements_excluded": excluded_movements,
        },
        "main_groups": list(cfg["highlights"]["main_groups"]),
        "groups": group_totals(attrs_by_item, items, sales, state, pools, cfg),
        "settings_digest": settings_digest(cfg),
    }
    if adjust_on:
        parts["adjustments"] = adjust_counts
    return payloads, parts


def manifest_payload(header, files, parts):
    """files: [{name, schema, schema_version, sha256, bytes, counts}] in publish order."""
    payload = dict(header)
    payload.update(
        {
            "schema": MANIFEST_SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "quantity_rule": QUANTITY_RULE,
            "files": files,
        }
    )
    payload.update(parts)
    return payload


# ---------------------------------------------------------------------------------------------
# #292 S4: purchasing and vendors (analysis.purchasing.enabled, default off)
# ---------------------------------------------------------------------------------------------
#
# AutoCount facts this rests on (VM data check, 8 Nov 2026):
# * a GR line links to its PO through GRDTL.FromDocType = 'PO' and FromDocNo = PO.DocNo
#   (FromDocDtlKey is empty), so the link is made per document, inside SQL Server;
# * AutoCount keeps no supplier ETA (PODTL.DeliveryDate copies the PO date) and no PO status, so
#   "open" is ordered minus transferred on the PO line, with a stale-age flag;
# * lead days use the document (header) dates: GR date minus linked PO date;
# * consignment purchases are not stock documents and are not read here.
# The creditor code and the PO/GR numbers are only compared inside SQL Server; the vendor NAME
# is the only creditor field that comes back (owner Q1). No price, cost or amount is read.

PURCHASING_FILE = (PURCHASING_NAME, PURCHASING_SCHEMA)
NO_VENDOR_NAME = "(no vendor name)"
LEAD_QUANTILES = (("p25", 0.25), ("median", 0.5), ("p75", 0.75))

# One label per creditor: the largest name the creditor carries on its PO and GR headers, so the
# same supplier never shows as two vendors when its name was typed differently on one document.
_VENDOR_NAMES_SQL = (
    "    LEFT JOIN (\n"
    "        SELECT n.CreditorCode, MAX(n.CreditorName) AS VendorName\n"
    "        FROM (\n"
    "            SELECT CreditorCode, CreditorName FROM dbo.PO\n"
    "            UNION ALL\n"
    "            SELECT CreditorCode, CreditorName FROM dbo.GR\n"
    "        ) AS n\n"
    "        GROUP BY n.CreditorCode\n"
    "    ) AS vn ON vn.CreditorCode = h.CreditorCode\n"
)
_NOT_CANCELLED = "COALESCE(h.Cancelled, N'F') <> N'T'"
# A goods receipt line g that AutoCount carried over from an order line, matched by key. GRDTL.FromDocNo keeps an
# order's old number, so a renumbered order's receipt looks unlinked by number and would come off a second order too.
GR_FROM_ORDER = (
    "EXISTS (\n"
    "            SELECT 1 FROM dbo.DocTransfer AS t\n"
    "            WHERE t.FromDocType = N'PO' AND t.ToDocType = N'GR'\n"
    "                AND t.ToDocKey = g.DocKey AND t.ToDocDtlKey = g.DtlKey)"
)

PO_LINES_QUERY = (
    "SELECT s.ItemCode, s.VendorName, s.PoDay,\n"
    "    SUM(s.Qty) AS Ordered,\n"
    "    SUM(s.Transferred) AS Transferred,\n"
    "    SUM(CASE WHEN s.Qty > s.Transferred THEN s.Qty - s.Transferred ELSE 0 END) AS OpenQty,\n"
    "    SUM(CASE WHEN s.Qty > s.Transferred THEN 1 ELSE 0 END) AS OpenLines,\n"
    "    SUM(CASE WHEN s.Transferred > s.Qty THEN 1 ELSE 0 END) AS OverLines,\n"
    "    COUNT_BIG(*) AS PoLines\n"
    "FROM (\n"
    "    SELECT l.ItemCode, vn.VendorName, CAST(h.DocDate AS date) AS PoDay,\n"
    "        COALESCE(l.Qty, 0) AS Qty, COALESCE(l.TransferedQty, 0) AS Transferred\n"
    "    FROM dbo.PODTL AS l\n"
    "    JOIN dbo.PO AS h ON h.DocKey = l.DocKey\n"
    + _VENDOR_NAMES_SQL +
    "    WHERE l.ItemCode IS NOT NULL AND " + _NOT_CANCELLED + " AND h.DocDate < ?\n"
    ") AS s\n"
    "GROUP BY s.ItemCode, s.VendorName, s.PoDay"
)

GR_LINES_QUERY = (
    "SELECT s.ItemCode, s.VendorName, s.GrDay, s.Linked, s.LeadDays, s.FromOrder,\n"
    "    SUM(s.Qty) AS Received,\n"
    "    COUNT_BIG(*) AS GrLines\n"
    "FROM (\n"
    "    SELECT g.ItemCode, vn.VendorName, CAST(h.DocDate AS date) AS GrDay,\n"
    "        CASE WHEN po.PoDay IS NULL THEN 0 ELSE 1 END AS Linked,\n"
    "        DATEDIFF(day, po.PoDay, CAST(h.DocDate AS date)) AS LeadDays,\n"
    "        CASE WHEN " + GR_FROM_ORDER + " THEN 1 ELSE 0 END AS FromOrder,\n"
    "        COALESCE(g.Qty, 0) AS Qty\n"
    "    FROM dbo.GRDTL AS g\n"
    "    JOIN dbo.GR AS h ON h.DocKey = g.DocKey\n"
    + _VENDOR_NAMES_SQL +
    "    LEFT JOIN (\n"
    "        SELECT p.DocNo, MIN(CAST(p.DocDate AS date)) AS PoDay\n"
    "        FROM dbo.PO AS p\n"
    "        WHERE COALESCE(p.Cancelled, N'F') <> N'T'\n"
    "        GROUP BY p.DocNo\n"
    "    ) AS po ON g.FromDocType = N'PO' AND po.DocNo = g.FromDocNo\n"
    "    WHERE g.ItemCode IS NOT NULL AND " + _NOT_CANCELLED + " AND h.DocDate < ?\n"
    ") AS s\n"
    "GROUP BY s.ItemCode, s.VendorName, s.GrDay, s.Linked, s.LeadDays, s.FromOrder"
)

PO_FIELDS = (
    "item", "vendor", "po_day", "ordered", "transferred", "open", "lines", "open_lines", "over_lines", "age_days",
    "stale", "group", "arrived_unlinked",
)
GR_FIELDS = ("item", "vendor", "month", "received", "linked", "lines", "group")
LEAD_FIELDS = ("group", "vendor", "brand", "lines", "positive_lines", "le0_lines", "p25", "median", "p75", "max", "hist")
SIZE_FIELDS = ("group", "brand", "category", "gender", "size", "size_order", "size_class", "ordered", "received")
VENDOR_FIELDS = ("vendor", "brands", "items")


def purchasing_enabled(cfg):
    return bool(cfg["enabled"] and cfg["purchasing"]["enabled"])


def purchasing_queries():
    """{name: sql} for the purchasing read. Fixed text; one parameter each (the next midnight)."""
    return {"po_lines": PO_LINES_QUERY, "gr_lines": GR_LINES_QUERY}


def purchasing_params(last_day):
    return [last_day + timedelta(days=1)]


def lead_quantile(values, q):
    """Linear interpolation between closest ranks (sorted values, 0 <= q <= 1). The page uses
    the same rule, so its figures for any group mix match the file's."""
    if not values:
        return None
    pos = (len(values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return _round1(values[lo] + (values[hi] - values[lo]) * (pos - lo))


def _round1(value):
    """One decimal, halves away from zero (the page rounds the same way)."""
    return float(Decimal(repr(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def lead_stats(hist):
    """{lines, positive_lines, le0_lines, p25, median, p75, max} from {lead_days: lines}.
    Lines with a lead of 0 or less (GR dated on or before its PO) are counted apart and left out
    of the spread."""
    positive = []
    le0 = 0
    for lead, lines in sorted(hist.items()):
        if lead > 0:
            positive.extend([lead] * lines)
        else:
            le0 += lines
    out = {"lines": len(positive) + le0, "positive_lines": len(positive), "le0_lines": le0}
    for name, q in LEAD_QUANTILES:
        out[name] = lead_quantile(positive, q)
    out["max"] = positive[-1] if positive else None
    return out


def _pct1(part, whole):
    return round(float(part) * 100.0 / float(whole), 1) if whole else None


def take_off_arrived(po, arrived):
    """Take goods that arrived without an order link off the open units, so they never count as stock and as on order
    too (#292 row 138). The delivery tracker's rule: receipts oldest first, each to the oldest order of the same item
    and vendor, dated on or before the receipt, that is still open. What no order can take changes nothing.

    po {(item, vendor, order day): figures}: open goes down and arrived goes up by the same units.
    arrived [(receipt day, item, vendor, units)]."""
    orders = {}
    for (code, vendor, day), e in sorted(po.items(), key=lambda kv: kv[0][2]):
        orders.setdefault((code, vendor), []).append((day, e))
    for receipt_day, code, vendor, left in sorted(arrived):
        for order_day, e in orders.get((code, vendor), ()):
            take = min(left, e["open"])
            if order_day > receipt_day or take <= 0:
                continue
            e["open"] -= take
            e["arrived"] += take
            left -= take


def build_purchasing(cfg, po_rows, gr_rows, items, is_non_stock, last_day, header):
    """The purchasing payload and its manifest part from the two purchasing reads. Pure.

    po_rows: ItemCode, VendorName, PoDay, Ordered, Transferred, OpenQty, OpenLines, OverLines,
    PoLines (grouped per item, vendor and PO day). gr_rows: ItemCode, VendorName, GrDay, Linked,
    LeadDays, FromOrder, Received, GrLines (grouped per item, vendor, GR day, the two link flags and lead days).
    Non-stock items and exclude_item_codes items are left out and counted, as in the other files.
    """
    stale_days = cfg["purchasing"]["stale_days"]
    excluded = excluded_codes(cfg)
    counts = {"non_stock_lines_excluded": 0, "excluded_item_lines": 0, "rows_after_close_day": 0}

    def keep(code, lines):
        if is_non_stock(code):
            counts["non_stock_lines_excluded"] += lines
            return False
        if code.upper() in excluded:
            counts["excluded_item_lines"] += lines
            return False
        return True

    po = {}
    for r in po_rows:
        code = clean(r.get("ItemCode"))
        lines = int(r.get("PoLines") or 0)
        if not code or not keep(code, lines):
            continue
        day = as_day(r.get("PoDay"))
        if day > last_day:
            counts["rows_after_close_day"] += 1
            continue
        key = (code, clean(r.get("VendorName")) or NO_VENDOR_NAME, day)
        e = po.setdefault(key, {"ordered": Decimal(0), "transferred": Decimal(0), "open": Decimal(0),
                                "arrived": Decimal(0), "lines": 0, "open_lines": 0, "over_lines": 0})
        e["ordered"] += to_dec(r.get("Ordered"))
        e["transferred"] += to_dec(r.get("Transferred"))
        e["open"] += to_dec(r.get("OpenQty"))
        e["lines"] += lines
        e["open_lines"] += int(r.get("OpenLines") or 0)
        e["over_lines"] += int(r.get("OverLines") or 0)

    gr = {}
    arrived = []
    lead_hist = {}
    for r in gr_rows:
        code = clean(r.get("ItemCode"))
        lines = int(r.get("GrLines") or 0)
        if not code or not keep(code, lines):
            continue
        day = as_day(r.get("GrDay"))
        if day > last_day:
            counts["rows_after_close_day"] += 1
            continue
        vendor = clean(r.get("VendorName")) or NO_VENDOR_NAME
        linked = bool(r.get("Linked"))
        key = (code, vendor, day.strftime("%Y-%m"), linked)
        e = gr.setdefault(key, {"received": Decimal(0), "lines": 0})
        e["received"] += to_dec(r.get("Received"))
        e["lines"] += lines
        if not r["FromOrder"] and vendor != NO_VENDOR_NAME:
            arrived.append((day, code, vendor, to_dec(r.get("Received"))))
        if linked and r.get("LeadDays") is not None:
            item_row = items.get(code, {})
            hkey = (group_of(item_row), vendor, purchasing_brand_of(item_row))
            hist = lead_hist.setdefault(hkey, {})
            lead = int(r.get("LeadDays"))
            hist[lead] = hist.get(lead, 0) + lines

    take_off_arrived(po, arrived)

    codes = sorted({k[0] for k in po} | {k[0] for k in gr})
    item_pos = {c: n for n, c in enumerate(codes)}
    vendors = sorted({k[1] for k in po} | {k[1] for k in gr} | {k[1] for k in lead_hist})
    vendor_pos = {v: n for n, v in enumerate(vendors)}
    group_by_item = {c: group_of(items.get(c, {})) for c in codes}
    groups = sorted(set(group_by_item.values()) | {k[0] for k in lead_hist})
    group_pos = {g: n for n, g in enumerate(groups)}
    brands = sorted({purchasing_brand_of(items.get(c, {})) for c in codes})
    brand_pos = {b: n for n, b in enumerate(brands)}

    po_out = []
    tot = {"ordered": Decimal(0), "transferred": Decimal(0), "open": Decimal(0), "arrived": Decimal(0), "lines": 0,
           "open_lines": 0, "over_lines": 0, "stale_lines": 0, "stale_units": Decimal(0), "stale_rows": 0}
    rec_po = {}
    for (code, vendor, day), e in sorted(po.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0])):
        age = (last_day - day).days
        stale = e["open"] > 0 and age > stale_days
        po_out.append([
            item_pos[code], vendor_pos[vendor], day.isoformat(), num(e["ordered"]), num(e["transferred"]),
            num(e["open"]), e["lines"], e["open_lines"], e["over_lines"], age, stale, group_pos[group_by_item[code]],
            num(e["arrived"]),
        ])
        for k in ("ordered", "transferred", "open", "arrived", "lines", "open_lines", "over_lines"):
            tot[k] += e[k]
        if stale:
            tot["stale_lines"] += e["open_lines"]
            tot["stale_units"] += e["open"]
            tot["stale_rows"] += 1
        m = rec_po.setdefault(day.strftime("%Y-%m"), [0, Decimal(0), Decimal(0), Decimal(0), 0])
        m[0] += e["lines"]
        m[1] += e["ordered"]
        m[2] += e["transferred"]
        m[3] += e["open"] + e["arrived"]  # AutoCount's own open units, for the check against its books
        m[4] += e["open_lines"]

    gr_out = []
    gtot = {"lines": 0, "received": Decimal(0), "linked_lines": 0, "linked_units": Decimal(0)}
    rec_gr = {}
    for (code, vendor, month, linked), e in sorted(gr.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0], kv[0][3])):
        gr_out.append([item_pos[code], vendor_pos[vendor], month, num(e["received"]), linked, e["lines"],
                       group_pos[group_by_item[code]]])
        gtot["lines"] += e["lines"]
        gtot["received"] += e["received"]
        m = rec_gr.setdefault(month, [0, Decimal(0), 0, Decimal(0)])
        m[0] += e["lines"]
        m[1] += e["received"]
        if linked:
            gtot["linked_lines"] += e["lines"]
            gtot["linked_units"] += e["received"]
            m[2] += e["lines"]
            m[3] += e["received"]

    lead_out = []
    all_hist = {}
    for (group, vendor, brand), hist in sorted(lead_hist.items()):
        st = lead_stats(hist)
        lead_out.append([group_pos[group], vendor_pos[vendor], brand, st["lines"], st["positive_lines"],
                         st["le0_lines"], st["p25"], st["median"], st["p75"], st["max"],
                         [[lead, n] for lead, n in sorted(hist.items())]])
        for lead, n in hist.items():
            all_hist[lead] = all_hist.get(lead, 0) + n
    lead_all = lead_stats(all_hist)

    # Ordered vs received size split per group, brand, category, gender and size (sized items
    # only; the page puts sold beside it). Units of items with no recognised size are counted.
    attrs = cfg["attributes"]
    size_split = {}
    not_sized = {"ordered": Decimal(0), "received": Decimal(0)}

    def add_size(code, field, qty):
        attr = item_attributes(items.get(code, {}), attrs)
        if not is_sized(attr):
            not_sized[field] += qty
            return
        key = (group_by_item[code], purchasing_brand_of(items.get(code, {})), attr["category"], attr["gender"],
               attr["size"])
        e = size_split.setdefault(key, {"order": attr["size_order"], "class": attr["size_class"],
                                        "ordered": Decimal(0), "received": Decimal(0)})
        e[field] += qty

    for (code, _vendor, _day), e in po.items():
        add_size(code, "ordered", e["ordered"])
    for (code, _vendor, _month, _linked), e in gr.items():
        add_size(code, "received", e["received"])
    size_out = [
        [group_pos[g], b, c, gen, size, e["order"], e["class"], num(e["ordered"]), num(e["received"])]
        for (g, b, c, gen, size), e in sorted(size_split.items(), key=lambda kv: (kv[0][:4], kv[1]["order"] or 0, kv[0][4]))
    ]

    vendor_brands = {}
    vendor_items = {}
    for code, vendor, *_rest in list(po) + list(gr):
        vendor_brands.setdefault(vendor, set()).add(purchasing_brand_of(items.get(code, {})))
        vendor_items.setdefault(vendor, set()).add(code)
    vendor_out = [[v, sorted(vendor_brands.get(v, ())), len(vendor_items.get(v, ()))] for v in vendors]

    # The item shares count stock items of the item master only; PO or GR codes the master does not know are
    # counted apart, so a share can never pass 100%.
    stock_set = {c for c in items if not is_non_stock(c) and clean(c).upper() not in excluded}
    stock_items = len(stock_set)
    all_po = {k[0] for k in po}
    all_gr = {k[0] for k in gr}
    with_po = all_po & stock_set
    with_gr = all_gr & stock_set
    file_counts = {
        "po_rows": len(po_out),
        "po_lines": tot["lines"],
        "gr_rows": len(gr_out),
        "gr_lines": gtot["lines"],
        "items": len(codes),
        "vendors": len(vendors),
        "lead_rows": len(lead_out),
        "size_rows": len(size_out),
        "stale_lines": tot["stale_lines"],
        "unlinked_gr_lines": gtot["lines"] - gtot["linked_lines"],
    }
    file_counts.update(counts)
    payload = dict(header)
    payload.update({
        "schema": PURCHASING_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "quantity_rule": QUANTITY_RULE,
        "stale_days": stale_days,
        "rules": {
            "open": "open = ordered - transferred (received) on each PO line, never below 0, less arrived_unlinked; AutoCount keeps no PO status and no supplier ETA",
            "arrived_unlinked": "units that arrived on a goods receipt with no order link, taken off the oldest order of the same item and vendor that was open by then; open_lines and reconcile_po stay as AutoCount has them",
            "stale": "a PO line with open units whose PO date is more than %d days before the close day" % stale_days,
            "received": "goods received (GR lines) by GR month; consignment purchases are not stock documents and are not included",
            "linked": "a GR line copied from a PO (matched by document inside SQL; no document number is written)",
            "lead_days": "GR date minus the linked PO date (document dates), per GR line; lines with 0 or fewer days are counted apart and left out of the spread",
            "quantiles": "linear interpolation between closest ranks over the lines with a lead above 0",
            "vendor": "the creditor name only; creditor codes, document numbers and money fields are never read into this file",
            "brand": "the item master's ItemBrand only (blank when it has none), the same brand as the Buying page",
        },
        "vendors": vendors,
        "items": codes,
        "item_brand": [brand_pos[purchasing_brand_of(items.get(c, {}))] for c in codes],
        "brands": brands,
        "groups": groups,
        "po_fields": list(PO_FIELDS),
        "po_rows": po_out,
        "gr_fields": list(GR_FIELDS),
        "gr_rows": gr_out,
        "lead_fields": list(LEAD_FIELDS),
        "lead_rows": lead_out,
        "lead_all": lead_all,
        "size_fields": list(SIZE_FIELDS),
        "size_rows": size_out,
        "not_sized_units": {"ordered": num(not_sized["ordered"]), "received": num(not_sized["received"])},
        "vendor_fields": list(VENDOR_FIELDS),
        "vendor_rows": vendor_out,
        "reconcile_po_fields": ["month", "lines", "ordered", "transferred", "open", "open_lines"],
        "reconcile_po": [[m, v[0], num(v[1]), num(v[2]), num(v[3]), v[4]] for m, v in sorted(rec_po.items())],
        "reconcile_gr_fields": ["month", "lines", "received", "linked_lines", "linked_units"],
        "reconcile_gr": [[m, v[0], num(v[1]), v[2], num(v[3])] for m, v in sorted(rec_gr.items())],
        "counts": file_counts,
    })
    coverage = {
        "stale_days": stale_days,
        "vendors": len(vendors),
        "po_lines": tot["lines"],
        "ordered_units": num(tot["ordered"]),
        "transferred_units": num(tot["transferred"]),
        "open_units": num(tot["open"]),
        "arrived_unlinked_units": num(tot["arrived"]),
        "open_lines": tot["open_lines"],
        "stale_lines": tot["stale_lines"],
        "stale_units": num(tot["stale_units"]),
        "over_received_lines": tot["over_lines"],
        "gr_lines": gtot["lines"],
        "received_units": num(gtot["received"]),
        "gr_linked_lines": gtot["linked_lines"],
        "gr_linked_units": num(gtot["linked_units"]),
        "gr_unlinked_lines": gtot["lines"] - gtot["linked_lines"],
        "gr_unlinked_units": num(gtot["received"] - gtot["linked_units"]),
        "gr_link_rate_lines_pct": _pct1(gtot["linked_lines"], gtot["lines"]),
        "gr_link_rate_units_pct": _pct1(gtot["linked_units"], gtot["received"]),
        "lead_lines": lead_all["lines"],
        "lead_positive_lines": lead_all["positive_lines"],
        "lead_le0_lines": lead_all["le0_lines"],
        "lead_coverage_pct": _pct1(lead_all["lines"], gtot["lines"]),
        "stock_items": stock_items,
        "items_with_po": len(with_po),
        "items_with_po_pct": _pct1(len(with_po), stock_items),
        "items_with_gr": len(with_gr),
        "gr_items_with_po_pct": _pct1(len(with_gr & with_po), len(with_gr)),
        "codes_not_in_item_master": len((all_po | all_gr) - set(items)),
        "non_stock_lines_excluded": counts["non_stock_lines_excluded"],
        "excluded_item_lines": counts["excluded_item_lines"],
    }
    return payload, coverage
