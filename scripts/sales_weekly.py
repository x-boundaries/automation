"""Weekly and monthly sales-by-channel reports from the nightly AC2 sales files (#246 slice SW1, #292).

Runs on the server PC as the scheduled task \\XB\\XB-SalesWeekly (Monday 09:00, again hourly to
12:00). It only READS the files the nightly AC2 sales extract (S2) delivers through Google Drive
for desktop:

  finance folder:  last_run_status.json, latest_manifest.json, sales_margin_feed.json.gz when
                   the manifest lists it, else sales_margin_feed.json (the same feed; only
                   as_of_local, data_from, stores and each month's platform status are used, and
                   for SiteGiant's figures the marketplace orders; no cost or margin field is ever
                   read into an output)
  sales folder:    sales_lines_<YYYY-MM>.csv, every month listed in the manifest

For the monthly report only, also sales_item_days.json.gz (finance folder): each item's brand and its net
sales per day. That file holds cost; no cost field is read.

With the optional setting `marketplace_from_sitegiant`, Shopee and Lazada come from marketplace_net_sales.json (finance
folder), as on the Hub; with the optional block `targets`, the month's targets come from their Google Sheet through an
n8n reader. Neither can hold an email back: without them it goes out on AutoCount's figures or with "-", and says so.

It checks that the data is fresh and complete (freshness, run status, file hashes against the
manifest, and every channel's weekly and monthly totals against the S2 feed, to the cent). If any
check fails, no report is built for anyone: the week is "held" and, on the last attempt (from
12:00 on the Monday after the week), ONE held event is posted so n8n raises one operations alert.

When every check passes it builds one tier 2 `report` notice, All channels (with the optional setting
`channel_emails` true: Shopify, MG POS, JBM POS and Marketplace first, then All channels), and posts
each, one POST per notice, as an `xb.sales_weekly.v1` event to the loopback n8n webhook (Header Auth
secret from Windows Credential Manager). Python never sends email; n8n hands each notice to the
shared accounts notice sender.
A notice whose POST fails is retried on the next run; notices already accepted are not resent.

The monthly All channels report (`xb.sales_monthly.v1`) covers the month just closed. It goes with the weekly
report on the first Monday from the setting `monthly_from_day` (the 3rd), from the same read. It has its own
extra checks and its own place in the state file, so a fault in it never holds the weekly report.

Commands:
  check-settings --config FILE             validate the settings file only
  check --config FILE [--month YYYY-MM] [--write-event FILE]
                                           read and check, print the verdict; posts and records nothing
  run --config FILE [--month YYYY-MM]      the scheduled run; --month (last month only) does just that
                                           month's report, by hand, on any day
  recon --sales-folder DIR --week-end YYYY-MM-DD --shopify-orders FILE [--apps-script FILE]
        --adjustment-code CODE --out FILE   offline Shopify reconciliation (private report)

Exit codes: 0 done (sent, already sent, or held); 1 a POST failed or a report did not pass the
renderer check (retried next run); 2 settings invalid; 3 internal error (no detail printed).

Standard library only. Docs: docs/sales_weekly.md
"""

import argparse
import csv
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.request
import uuid
from collections import defaultdict, namedtuple
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from time import sleep as _sleep

import marketplace_order_sales as mos

REPO_ROOT = Path(__file__).resolve().parent.parent
SGT = timezone(timedelta(hours=8))

SETTINGS_SCHEMA = "xb.sales_weekly.settings.v1"
EVENT_SCHEMA = "xb.sales_weekly.v1"
MONTHLY_EVENT_SCHEMA = "xb.sales_monthly.v1"
STATE_SCHEMA = "xb.sales_weekly.state.v1"
RECORD_SCHEMA = "xb.sales_weekly.record.v1"
TARGETS_REQUEST_SCHEMA = "xb.sales_targets.request.v1"
TARGETS_ANSWER_SCHEMA = "xb.sales_targets.v1"
RECON_ORDERS_SCHEMA = "xb.shopify_orders_week.v1"
RECON_SCRIPT_SCHEMA = "xb.shopify_apps_script_week.v1"

STATUS_FILE = "last_run_status.json"
MANIFEST_FILE = "latest_manifest.json"
FEED_FILE = "sales_margin_feed.json"
# The same feed gzipped (#246 L8-B). Read first when the manifest lists it; the .json stays the
# fallback for runs that wrote only the .json.
FEED_GZ_FILE = FEED_FILE + ".gz"
# Per item and day, with each item's brand (docs/autocount2-automation/sales_margin_runbook.md).
ITEM_DAYS_FILE = "sales_item_days.json.gz"
ITEM_DAYS_SCHEMA = "xb.ac2.sales_item_days"
STATE_FILE = "sales_weekly_state.json"
SALES_CSV_RE = re.compile(r"^sales_lines_(\d{4}-\d{2})\.csv$")
SALES_LINE_FIELDS = (
    "doc_date", "doc_type", "doc_no", "order_id", "mp_order_id", "channel", "platform", "location", "outlet",
    "item_code", "item_description", "kind", "qty", "subtotal", "allocated_discount", "net_subtotal",
)
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ANSWER_BYTES = 16 * 1024 * 1024
R_MAX_CELL = 120  # the renderer's MAX_CELL (see R below)

# Channels as S2 writes them in sales_lines_<YYYY-MM>.csv. The first four are feed store views.
FEED_VIEWS = ("mg_pos", "jbm_pos", "shopify", "marketplace")
CHANNELS = FEED_VIEWS + ("other",)
PLATFORMS = ("Shopee", "Lazada")
LINE_KINDS = ("product", "discount", "fee")

# Sender kinds, in sending order: the summary last so it sits on top in the inbox.
KIND_SHOPIFY = "SALES_WEEKLY_SHOPIFY"
KIND_MG = "SALES_WEEKLY_MG"
KIND_JBM = "SALES_WEEKLY_JBM"
KIND_MARKETPLACE = "SALES_WEEKLY_MARKETPLACE"
KIND_ALL = "SALES_WEEKLY_ALL"
KINDS = (KIND_SHOPIFY, KIND_MG, KIND_JBM, KIND_MARKETPLACE, KIND_ALL)
# What a run builds and sends unless the `channel_emails` setting is true (owner decision INT-AUT292-010).
DEFAULT_KINDS = (KIND_ALL,)
KIND_MONTHLY = "SALES_MONTHLY_ALL"

# Hold codes (closed list; the n8n send workflow checks them).
HOLD_FILES_MISSING = "files_missing"
HOLD_UNREADABLE = "unreadable"
HOLD_RUN_FAILED = "run_failed"
HOLD_STALE = "stale_data"
HOLD_TIE_OUT = "tie_out"
HOLD_REPORT_INVALID = "report_invalid"
HOLD_CODES = (HOLD_FILES_MISSING, HOLD_UNREADABLE, HOLD_RUN_FAILED, HOLD_STALE, HOLD_TIE_OUT, HOLD_REPORT_INVALID)
# held_channel values: a channel, "files" (manifest, hashes, status), "state", "report" or "brands" (monthly).
HELD_CHANNELS = CHANNELS + ("files", "state", "report", "brands")

EXIT_OK = 0
EXIT_POST_FAILED = 1
EXIT_SETTINGS = 2
EXIT_INTERNAL = 3

ZERO = Decimal("0")
CENT = Decimal("0.01")
GST = Decimal("1.09")
RESTATED_MIN = Decimal("1.00")
FLAT_PCT = Decimal("1.0")
TOP_ROWS = 8
REFUND_ROWS = 24
MONTH_ROWS = 24
ITEM_CHARS = 60
STATE_WEEKS_KEPT = 12
STATE_MONTHS_KEPT = 13
MONTHLY_MONTHS = 12
MONTHLY_BRANDS = 20
# Letters from which a word in capitals is too wide for the brand table on a phone.
LONG_WORD = 9
NO_BRAND = "Brand missing in AutoCount"
# A scheduled run sends the monthly report on a Monday from `monthly_from_day` to this day, so a held month is
# tried again the next Monday, and a task first moved to this version late in a month sends no old report.
MONTHLY_FROM_DAY = 3
MONTHLY_LAST_DAY = 20

# --------------------------------------------------------------------------------------------- #
# Settings (default-deny: exact keys, every value checked)
# --------------------------------------------------------------------------------------------- #

SETTINGS_KEYS = {"schema", "finance_folder", "sales_folder", "record_dir", "max_data_age_hours",
                 "final_attempt_hour", "shopify_adjustment_item_codes", "send"}
# Optional, so a settings file written before the key existed stays valid. Missing means false and the 3rd.
OPTIONAL_SETTINGS_KEYS = {"channel_emails", "hub_page", "monthly_from_day", "marketplace_from_sitegiant", "targets"}
SEND_KEYS = {"enabled", "webhook_url", "auth_header_name", "secret_credential_target", "timeout_seconds"}
TARGETS_KEYS = SEND_KEYS - {"enabled"}
# The Hub's own page and nothing else: the one address that reaches a link of an email.
HUB_PAGE_RE = re.compile(r"https://claude\.ai/[A-Za-z0-9/_-]{1,120}")
HUB_WORDS = "See the details in the Hub"
# Loopback only: the request carries the webhook secret, so it must never leave this PC.
WEBHOOK_RE = re.compile(r"^http://(127\.0\.0\.1|localhost):[0-9]{2,5}/webhook/[A-Za-z0-9_-]{8,128}$")
HEADER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
RESERVED_HEADERS = ("content-type", "content-length", "host", "user-agent", "connection", "transfer-encoding")
CREDENTIAL_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}$")
ITEM_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,39}$")
PLACEHOLDER = "REPLACE"
USER_AGENT = "xb-sales-weekly/1"


class SettingsError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _require(condition, code):
    if not condition:
        raise SettingsError(code)


def _int_in(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _folder(value, code):
    _require(isinstance(value, str) and bool(value) and PLACEHOLDER not in value, code)
    _require(os.path.isabs(value) and not value.startswith("\\\\") and ".." not in Path(value).parts, code)
    return value


def _is_hub_page(value):
    return isinstance(value, str) and HUB_PAGE_RE.fullmatch(value) is not None and PLACEHOLDER not in value


def parse_send(send):
    """The checked `send` block, the same in every task that posts to n8n on this PC."""
    _require(isinstance(send, dict) and set(send) == SEND_KEYS, "settings_send_keys")
    _require(isinstance(send["enabled"], bool), "settings_send_enabled")
    _require(isinstance(send["webhook_url"], str) and WEBHOOK_RE.fullmatch(send["webhook_url"]) is not None
             and PLACEHOLDER not in send["webhook_url"], "settings_send_url_invalid")
    header = send["auth_header_name"]
    _require(isinstance(header, str) and HEADER_RE.fullmatch(header) is not None
             and header.lower() not in RESERVED_HEADERS, "settings_send_header_invalid")
    target = send["secret_credential_target"]
    _require(isinstance(target, str) and CREDENTIAL_TARGET_RE.fullmatch(target) is not None
             and PLACEHOLDER not in target, "settings_send_target_invalid")
    _require(_int_in(send["timeout_seconds"], 5, 30), "settings_send_timeout_invalid")
    return dict(send)


def parse_settings(raw):
    """Check every value; raise SettingsError with a closed code on the first problem."""
    _require(isinstance(raw, dict), "settings_not_object")
    _require(set(raw) - {"_comment"} - OPTIONAL_SETTINGS_KEYS == SETTINGS_KEYS, "settings_keys")
    _require(raw["schema"] == SETTINGS_SCHEMA, "settings_schema")
    s = {key: _folder(raw[key], "settings_%s_invalid" % key) for key in ("finance_folder", "sales_folder", "record_dir")}
    # The record holds the full reports (business figures): never inside the (public) repository clone.
    _require(not _inside_repo(s["record_dir"]), "settings_record_dir_inside_repo")
    _require(_int_in(raw["max_data_age_hours"], 6, 72), "settings_max_data_age_hours_invalid")
    _require(_int_in(raw["final_attempt_hour"], 9, 23), "settings_final_attempt_hour_invalid")
    s["max_data_age_hours"] = raw["max_data_age_hours"]
    s["final_attempt_hour"] = raw["final_attempt_hour"]
    codes = raw["shopify_adjustment_item_codes"]
    _require(isinstance(codes, list) and 1 <= len(codes) <= 10
             and all(isinstance(c, str) and ITEM_CODE_RE.fullmatch(c) and PLACEHOLDER not in c for c in codes),
             "settings_shopify_adjustment_item_codes_invalid")
    s["shopify_adjustment_item_codes"] = tuple(codes)
    channel_emails = raw.get("channel_emails", False)
    _require(isinstance(channel_emails, bool), "settings_channel_emails_invalid")
    s["kinds"] = KINDS if channel_emails else DEFAULT_KINDS
    s["monthly_from_day"] = raw.get("monthly_from_day", MONTHLY_FROM_DAY)
    # Up to the 14th: the first Monday from then is always on or before MONTHLY_LAST_DAY.
    _require(_int_in(s["monthly_from_day"], 2, 14), "settings_monthly_from_day_invalid")
    s["marketplace_from_sitegiant"] = raw.get("marketplace_from_sitegiant", False)
    _require(isinstance(s["marketplace_from_sitegiant"], bool), "settings_marketplace_from_sitegiant_invalid")
    # The Marketplace email splits AutoCount's own invoices, fees and vouchers: beside it, one week would have two figures.
    _require(not (s["marketplace_from_sitegiant"] and channel_emails), "settings_marketplace_from_sitegiant_with_channel_emails")
    s["hub_page"] = raw.get("hub_page")
    _require("hub_page" not in raw or _is_hub_page(s["hub_page"]), "settings_hub_page_invalid")
    s["targets"] = None
    if "targets" in raw:
        _require(isinstance(raw["targets"], dict) and set(raw["targets"]) == TARGETS_KEYS, "settings_targets_keys")
        s["targets"] = {k: v for k, v in parse_send(dict(raw["targets"], enabled=True)).items() if k != "enabled"}
    s["send"] = parse_send(raw["send"])
    return s


def load_settings(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        raise SettingsError("settings_unreadable") from None
    return parse_settings(raw)


# --------------------------------------------------------------------------------------------- #
# Small pure helpers: dates, money, text
# --------------------------------------------------------------------------------------------- #

def last_sunday(day):
    """The Sunday that ends the last complete Monday-Sunday week before `day`."""
    return day - timedelta(days=day.weekday() + 1)


def week_start(end):
    return end - timedelta(days=6)


def to_decimal(text):
    try:
        value = Decimal(text)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return value if value.is_finite() else None


def cents(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def feed_money(value):
    """A feed money number (float, 2 decimals) as Decimal cents; None when not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return cents(Decimal(repr(value)))


def money(value):
    """Table money: 2 decimals with thousands separators."""
    return "{:,.2f}".format(cents(value))


def money_whole(value):
    """A tile or title amount: S$ and whole dollars, the sign in front ("-S$420", brand guide)."""
    whole = value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return "{}S${:,.0f}".format("-" if whole < 0 else "", abs(whole))


def money_narrow(value):
    """Table money in whole dollars, for a table that must stay narrow. Never "-0"."""
    return "{:,.0f}".format(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP) + 0)


def money_short(value):
    """An amount above a column or beside a bar, three figures at most: "950", "3.1k", "66k", "1.2m"."""
    for step, unit in ((1, ""), (1000, "k"), (1000000, "m")):
        part = value / step
        # One decimal under 10, and none where it says nothing (3k); a million always has one, as the next step is far.
        places = "0.1" if step > 1 and abs(part) < Decimal("9.95") else "1"
        part = part.quantize(Decimal(places), rounding=ROUND_HALF_UP) + 0
        if abs(part) < 1000:
            break
    text = str(part)
    return (text[:-2] if unit == "k" and text.endswith(".0") else text) + unit


def money_sgd(value):
    """A sentence amount: S$ and cents, the sign in front ("-S$12.50")."""
    value = cents(value)
    return "{}S${:,.2f}".format("-" if value < 0 else "", abs(value))


def qty_text(value):
    value = Decimal(value)
    if value == value.to_integral_value():
        return "{:,.0f}".format(value)
    return "{:,.2f}".format(value)


def pct(this, prior):
    """Change in percent (1 decimal) or None when there is no meaningful base. Two negative
    figures (returns, discounts, fees) compare by size: -11 against -30 is -63.3%."""
    if prior is not None and prior < 0 and this <= 0:
        this, prior = -this, -prior
    if prior is None or prior <= 0:
        return None
    return ((this - prior) * 100 / prior).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def change_cell(this, prior):
    p = pct(this, prior)
    if p is None:
        return "new" if (prior == 0 and this > 0) else "-"
    # Under 0.05% either way rounds to zero: no sign (a tiny fall is Decimal("-0.0")).
    return "0.0%" if p == 0 else "{}{}%".format("+" if p > 0 else "", p)


def change_narrow(this, prior):
    """change_cell for a table that must stay narrow: no decimal from 100%, and nothing longer than 999%."""
    p = pct(this, prior)
    if p is None or abs(p) < 100:
        return change_cell(this, prior)
    whole = int(p.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return ">999%" if whole > 999 else "<-999%" if whole < -999 else "%+d%%" % whole


def change_delta(this, prior):
    """A KPI delta pill: must start with +, - or = (renderer DELTA_RE)."""
    p = pct(this, prior)
    if p is None:
        return "+ new" if (prior == 0 and this > 0) else "= no change"
    if abs(p) < FLAT_PCT:
        return "= flat"
    return "{}{}%".format("+" if p > 0 else "", p)


def change_tone(this, prior):
    p = pct(this, prior)
    if p is None:
        return "pos" if (prior == 0 and this > 0) else "none"
    if abs(p) < FLAT_PCT:
        return "none"
    return "pos" if p > 0 else "neg"


def ascii_text(value, limit):
    """Printable ASCII only (accents folded, symbols dropped), spaces collapsed, cut to `limit`."""
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(ch if 32 <= ord(ch) < 127 else (" " if ch.isspace() else "") for ch in text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 3].rstrip() + "..."
    return text


def day_label(d):
    return "{} {} {}".format(d.strftime("%a"), d.day, d.strftime("%b %Y"))


def short_day(d):
    return "{} {}".format(d.day, d.strftime("%b"))


def range_label(start, end):
    """A date range for a column head: "14 - 20 Dec", or "30 Nov - 6 Dec" across two months. The spaces let a phone
    break it in two lines beside a dash, never inside a date."""
    same = (start.year, start.month) == (end.year, end.month)
    return "%s - %s" % (start.day if same else short_day(start), short_day(end))


def ordinal(n):
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "{}{}".format(n, suffix)


def month_bounds(month):
    first = date(int(month[:4]), int(month[5:7]), 1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def month_before(day):
    """The calendar month before the one `day` is in, as YYYY-MM."""
    return (day.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def month_label(month):
    return month_bounds(month)[0].strftime("%b %Y")


def monthly_due(day, from_day):
    """The month a scheduled run on `day` also reports, or None. It goes by that week's Monday, so a run by
    hand later in the week does what Monday's run did."""
    monday = last_sunday(day) + timedelta(days=1)
    return month_before(monday) if from_day <= monday.day <= MONTHLY_LAST_DAY else None


def months_between(first, last):
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append("%04d-%02d" % (y, m))
        y, m = (y + (m == 12), m % 12 + 1)
    return out


def days_by_month(first, last):
    """[(month, how many of its days are from first to last, how many it has)]."""
    out = []
    for month in months_between(first, last):
        start, end = month_bounds(month)
        out.append((month, (min(last, end) - max(first, start)).days + 1, end.day))
    return out


# --------------------------------------------------------------------------------------------- #
# Figures from the sales lines (pure)
# --------------------------------------------------------------------------------------------- #

Line = namedtuple("Line", "doc_date doc_type doc_no mp_order_id channel platform item_code kind qty subtotal")


def figures(lines, start, end, adjustment_codes=()):
    """Every figure the reports use for one set of lines and one date range (ex-GST SGD).

    Same definitions as the S2 feed's store figures (scripts/sales_margin_outputs.py
    store_week_figures): fee lines are never sales; documents are the documents whose non-fee
    total is above 0; average = the total of those documents / their number.
    """
    sel = [l for l in lines if start <= l.doc_date <= end]
    nonfee = [l for l in sel if l.kind != "fee"]
    by_doc = defaultdict(lambda: ZERO)
    for l in nonfee:
        by_doc[(l.doc_type, l.doc_no)] += l.subtotal
    positive = [v for v in by_doc.values() if v > 0]

    def total(pred):
        return sum((l.subtotal for l in nonfee if pred(l)), ZERO)

    not_cn = [l for l in nonfee if l.doc_type != "CN"]
    f = {
        "net": sum((l.subtotal for l in nonfee), ZERO),
        "documents": len(positive),
        "returns_documents": sum(1 for v in by_doc.values() if v < 0),
        "average": (sum(positive, ZERO) / len(positive)) if positive else None,
        "units": sum((l.qty for l in nonfee if l.kind == "product"), ZERO),
        "fees": sum((l.subtotal for l in sel if l.kind == "fee"), ZERO),
        "qty_pos": total(lambda l: l.qty > 0),
        "qty_neg": total(lambda l: l.qty < 0),
        "qty_zero": total(lambda l: l.qty == 0),
        "neg_lines": sum(1 for l in nonfee if l.qty < 0),
        "sale_days": len({l.doc_date for l in nonfee}),
        "cn": total(lambda l: l.doc_type == "CN"),
        "cn_documents": len({l.doc_no for l in nonfee if l.doc_type == "CN"}),
        "goods": sum((l.subtotal for l in not_cn if l.kind == "product"), ZERO),
        "gross": sum((l.subtotal for l in not_cn if l.kind == "product" and l.qty > 0), ZERO),
        "other_invoice": sum((l.subtotal for l in not_cn if l.kind == "product" and l.qty <= 0), ZERO),
        "adjustments": sum((l.subtotal for l in not_cn if l.kind == "discount" and l.item_code in adjustment_codes), ZERO),
        "discounts": sum((l.subtotal for l in not_cn if l.kind == "discount" and l.item_code not in adjustment_codes), ZERO),
    }
    return f


# --------------------------------------------------------------------------------------------- #
# Reading the S2 files (read-only) and the all-or-nothing checks
# --------------------------------------------------------------------------------------------- #

class Hold(Exception):
    def __init__(self, code, channel=None):
        super().__init__(code)
        self.code = code
        self.channel = channel


# feed_months: the months whose store figures the lines were tied to. changed: {month: the feed's
# changed_since_final, unchecked} (monthly report only, so an odd value never holds the weekly one). months: the feed's
# months as read, for their marketplace orders (_autocount_orders checks them).
Snapshot = namedtuple("Snapshot", "as_of week_end data_from lines feed_weeks month_status feed_months changed months",
                      defaults=((), {}, ()))


def _read_bytes(path):
    try:
        if not path.is_file():
            raise Hold(HOLD_FILES_MISSING, "files")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise Hold(HOLD_UNREADABLE, "files")
        return path.read_bytes()
    except OSError:
        raise Hold(HOLD_FILES_MISSING, "files") from None


def read_feed(fin, finance_outputs):
    """(feed bytes as published, its manifest name). The .gz first when the manifest lists it,
    else the .json; the hash is checked against the manifest by the caller, on the bytes read."""
    name = FEED_GZ_FILE if isinstance(finance_outputs, dict) and FEED_GZ_FILE in finance_outputs else FEED_FILE
    return _read_bytes(fin / name), name


def feed_text(published, name):
    """The feed's JSON bytes: the .gz decompressed (bounded), the .json as is."""
    return gunzip(published) if name == FEED_GZ_FILE else published


def gunzip(published):
    """The decompressed bytes, bounded; Hold when damaged or too big."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(published)) as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except (OSError, EOFError):
        raise Hold(HOLD_UNREADABLE, "files") from None
    if len(data) > MAX_FILE_BYTES:
        raise Hold(HOLD_UNREADABLE, "files")
    return data


def _json(data):
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Hold(HOLD_UNREADABLE, "files") from None
    if not isinstance(value, dict):
        raise Hold(HOLD_UNREADABLE, "files")
    return value


def _as_of(value):
    if not isinstance(value, str):
        raise Hold(HOLD_UNREADABLE, "files")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise Hold(HOLD_UNREADABLE, "files") from None
    if parsed.tzinfo is not None:
        raise Hold(HOLD_UNREADABLE, "files")
    return parsed


def _parse_lines(data, month):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Hold(HOLD_UNREADABLE, "files") from None
    reader = csv.reader(io.StringIO(text, newline=""))
    header = next(reader, None)
    if tuple(header or ()) != SALES_LINE_FIELDS:
        raise Hold(HOLD_UNREADABLE, "files")
    idx = {name: i for i, name in enumerate(SALES_LINE_FIELDS)}
    lines = []
    for row in reader:
        if len(row) != len(SALES_LINE_FIELDS):
            raise Hold(HOLD_UNREADABLE, "files")
        try:
            day = date.fromisoformat(row[idx["doc_date"]])
        except ValueError:
            raise Hold(HOLD_UNREADABLE, "files") from None
        qty, subtotal = to_decimal(row[idx["qty"]]), to_decimal(row[idx["subtotal"]])
        channel, kind = row[idx["channel"]], row[idx["kind"]]
        if (qty is None or subtotal is None or channel not in CHANNELS or kind not in LINE_KINDS
                or day.strftime("%Y-%m") != month or not row[idx["doc_no"]] or not row[idx["doc_type"]]):
            raise Hold(HOLD_UNREADABLE, "files")
        lines.append(Line(day, row[idx["doc_type"]], row[idx["doc_no"]], row[idx["mp_order_id"]], channel,
                          row[idx["platform"]], row[idx["item_code"]], kind, qty, subtotal))
    return lines


def _view_ok(v):
    return (isinstance(v, dict) and feed_money(v.get("sales")) is not None
            and all(_int_in(v.get(k), 0, 10 ** 7) for k in ("documents", "returns_documents"))
            and isinstance(v.get("top_items"), list) and isinstance(v.get("top_brands"), list))


def _feed_rows(rows, key):
    if not isinstance(rows, list):
        raise Hold(HOLD_UNREADABLE, "files")
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get(key), str) or not isinstance(row.get("views"), dict)
                or not all(_view_ok(row["views"].get(v)) for v in FEED_VIEWS)):
            raise Hold(HOLD_UNREADABLE, "files")
    return rows


def _month_status(feed):
    months = feed.get("months")
    if not isinstance(months, list):
        raise Hold(HOLD_UNREADABLE, "files")
    out = {}
    for entry in months:
        if not isinstance(entry, dict) or not isinstance(entry.get("month"), str) or not isinstance(entry.get("status"), dict):
            raise Hold(HOLD_UNREADABLE, "files")
        states = {}
        for platform, st in entry["status"].items():
            if not isinstance(st, dict) or st.get("state") not in ("final", "provisional"):
                raise Hold(HOLD_UNREADABLE, "files")
            states[platform] = st["state"]
        out[entry["month"]] = states
    return out


def _tie(lines_by_channel, start, end, view):
    f = figures(lines_by_channel[view["name"]], start, end)
    return (cents(f["net"]) == feed_money(view["sales"]) and f["documents"] == view["documents"]
            and f["returns_documents"] == view["returns_documents"])


def read_snapshot(settings, now):
    """Read the S2 files and run every check. Returns a Snapshot or raises Hold(code, channel).

    `now` is local (Singapore) time without a zone, like the files' as_of_local.
    """
    fin, sales = Path(settings["finance_folder"]), Path(settings["sales_folder"])
    status = _json(_read_bytes(fin / STATUS_FILE))
    manifest = _json(_read_bytes(fin / MANIFEST_FILE))
    outputs = manifest.get("outputs")
    feed_bytes, feed_name = read_feed(fin, outputs.get("finance") if isinstance(outputs, dict) else None)
    feed = _json(feed_text(feed_bytes, feed_name))

    if status.get("status") != "success" or manifest.get("status") != "success":
        raise Hold(HOLD_RUN_FAILED, "files")
    stamps = [_as_of(x.get("as_of_local")) for x in (status, manifest, feed)]
    if len(set(stamps)) != 1:
        raise Hold(HOLD_STALE, "files")
    as_of = stamps[0]
    week_end = last_sunday(now.date())
    if (as_of < datetime.combine(week_end + timedelta(days=1), time(0, 0))
            or as_of > now + timedelta(minutes=10)
            or now - as_of > timedelta(hours=settings["max_data_age_hours"])):
        raise Hold(HOLD_STALE, "files")
    stores = feed.get("stores")
    if not isinstance(stores, dict):
        raise Hold(HOLD_UNREADABLE, "files")
    feed_weeks = _feed_rows(stores.get("weeks"), "week_end")
    feed_months = _feed_rows(stores.get("months"), "month")
    if not feed_weeks or feed_weeks[0]["week_end"] != week_end.isoformat():
        raise Hold(HOLD_STALE, "files")
    month_status = _month_status(feed)
    try:
        data_from = date.fromisoformat(feed.get("data_from"))
    except (TypeError, ValueError):
        raise Hold(HOLD_UNREADABLE, "files") from None

    outputs = manifest.get("outputs")
    months_meta = manifest.get("months")
    if (not isinstance(outputs, dict) or not isinstance(outputs.get("finance"), dict)
            or not isinstance(outputs.get("sales"), dict) or not isinstance(months_meta, dict)):
        raise Hold(HOLD_UNREADABLE, "files")
    if outputs["finance"].get(feed_name) != hashlib.sha256(feed_bytes).hexdigest():
        raise Hold(HOLD_TIE_OUT, "files")
    names = {}
    for name in outputs["sales"]:
        m = SALES_CSV_RE.match(name) if isinstance(name, str) else None
        if m:
            names[m.group(1)] = name
    for month in months_between(data_from, week_end):
        if month not in names:
            raise Hold(HOLD_FILES_MISSING, "files")

    lines_by_channel = {c: [] for c in CHANNELS}
    for month in sorted(names):
        data = _read_bytes(sales / names[month])
        if hashlib.sha256(data).hexdigest() != outputs["sales"][names[month]]:
            raise Hold(HOLD_TIE_OUT, "files")
        lines = _parse_lines(data, month)
        meta = months_meta.get(month)
        if not isinstance(meta, dict):
            raise Hold(HOLD_TIE_OUT, "files")
        total = meta.get("total")
        if total is not None:
            # A month read on this run: row count and SubTotal (fees included) as the manifest says.
            if (not isinstance(total, dict) or total.get("rows") != len(lines)
                    or to_decimal(str(total.get("subtotal"))) != sum((l.subtotal for l in lines), ZERO)):
                raise Hold(HOLD_TIE_OUT, "files")
        elif meta.get("source") != "kept":
            raise Hold(HOLD_TIE_OUT, "files")
        for l in lines:
            lines_by_channel[l.channel].append(l)

    # Every marketplace line names its platform, so Shopee + Lazada = the feed's marketplace.
    if any(l.platform not in PLATFORMS for l in lines_by_channel["marketplace"]):
        raise Hold(HOLD_TIE_OUT, "marketplace")
    for name in FEED_VIEWS:
        for row in feed_weeks:
            try:
                end = date.fromisoformat(row["week_end"])
            except ValueError:
                raise Hold(HOLD_UNREADABLE, "files") from None
            if not _tie(lines_by_channel, week_start(end), end, dict(row["views"][name], name=name)):
                raise Hold(HOLD_TIE_OUT, name)
        for row in feed_months:
            if not re.fullmatch(r"\d{4}-\d{2}", row["month"]):
                raise Hold(HOLD_UNREADABLE, "files")
            first, last = month_bounds(row["month"])
            if not _tie(lines_by_channel, first, last, dict(row["views"][name], name=name)):
                raise Hold(HOLD_TIE_OUT, name)
    return Snapshot(as_of, week_end, data_from, lines_by_channel, feed_weeks, month_status,
                    tuple(row["month"] for row in feed_months),
                    {entry["month"]: entry.get("changed_since_final") for entry in feed["months"]}, feed["months"])


def read_brand_months(settings, snap, months, market=None):
    """{month: {brand: net sales}} for `months`, from the per-item file of the same nightly run as `snap`.
    The key None holds what is on no item (discounts on a document without a product). Raises Hold unless every
    month and channel adds up to the checked sales lines to the cent. With `market` (MarketSales), Shopee and Lazada
    are its orders' items, so the brands add up to the By channel table there too."""
    fin = Path(settings["finance_folder"])
    manifest = _json(_read_bytes(fin / MANIFEST_FILE))
    outputs = manifest.get("outputs")
    listed = outputs.get("finance") if isinstance(outputs, dict) else None
    if not isinstance(listed, dict) or ITEM_DAYS_FILE not in listed:
        raise Hold(HOLD_FILES_MISSING, "files")
    published = _read_bytes(fin / ITEM_DAYS_FILE)
    if hashlib.sha256(published).hexdigest() != listed[ITEM_DAYS_FILE]:
        raise Hold(HOLD_TIE_OUT, "files")
    data = _json(gunzip(published))
    if {_as_of(manifest.get("as_of_local")), _as_of(data.get("as_of_local"))} != {snap.as_of}:
        raise Hold(HOLD_STALE, "files")
    try:
        by_brand, brand_of = _brand_cents(data, months)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        raise Hold(HOLD_UNREADABLE, "files") from None
    for month in months:
        nets = [figures(snap.lines[c], *month_bounds(month))["net"] for c in CHANNELS]
        if [cents(n) for n in nets] != [Decimal(sum(by_brand[(month, c)].values())).scaleb(-2) for c in CHANNELS]:
            raise Hold(HOLD_TIE_OUT, "brands")
    out = {}
    for month in months:
        total = defaultdict(int)
        parts = [by_brand[(month, c)] for c in CHANNELS if not (market and c == "marketplace")]
        if market:
            parts += [{code and brand_of.get(code, NO_BRAND): v} for code, v in market.by_item(*month_bounds(month)).items()]
        for part in parts:
            for brand, v in part.items():
                total[brand] += v
        out[month] = {brand: Decimal(v).scaleb(-2) for brand, v in total.items()}
    return out


def _whole(value, low=None):
    if isinstance(value, bool) or not isinstance(value, int) or (low is not None and value < low):
        raise ValueError
    return value


def _brand_cents(data, months):
    """({(month, channel): {brand: cents}}, {item code in capitals: brand}) from the per-item file. Columns are found by
    name; only the item's code and brand, a row's day, channel, item and net sale, and the unallocated discounts are read."""
    if data["schema"] != ITEM_DAYS_SCHEMA:
        raise ValueError
    channels = [c["name"] for c in data["channels"]]
    if not set(channels) <= set(CHANNELS):
        raise ValueError
    code_at, brand_at = (data["item_fields"].index(f) for f in ("code", "brand"))
    brands = [ascii_text(item[brand_at], ITEM_CHARS) or NO_BRAND for item in data["items"]]
    brand_of = {str(item[code_at]).strip().upper(): brand for item, brand in zip(data["items"], brands)}
    start = date.fromisoformat(data["data_from"])
    month_of_day = {(first + timedelta(days=n) - start).days: month for month in months
                    for first, last in (month_bounds(month),) for n in range((last - first).days + 1)}
    by_brand = defaultdict(lambda: defaultdict(int))

    def add(month, channel, brand, amount):
        by_brand[(month, channels[_whole(channel, 0)])][brand] += _whole(amount)

    day_at, channel_at, item_at, net_at = (data["row_fields"].index(f) for f in ("day", "channel", "item", "net_sale"))
    for row in data["rows"]:
        month = month_of_day.get(_whole(row[day_at], 0))
        brand = brands[_whole(row[item_at], 0)]
        if month:
            add(month, row[channel_at], brand, row[net_at])
    month_at, channel_at, off_item_at = (data["unallocated_fields"].index(f) for f in ("month", "channel", "discounts"))
    for row in data["unallocated"]:
        if row[month_at] in months:
            add(row[month_at], row[channel_at], None, row[off_item_at])
    return by_brand, brand_of


# --------------------------------------------------------------------------------------------- #
# Two optional sources. A fault in either never holds an email: it is a word in the run record and a line in the email.
# --------------------------------------------------------------------------------------------- #

def _in_cents(value):
    return int(cents(value).scaleb(2))


def _autocount_orders(snap):
    """The marketplace documents from the feed's orders, which the Hub reads too, once every platform and month of them adds
    up to the checked sales lines to the cent."""
    lines, off = mos.autocount_lines(snap.months), defaultdict(int)
    for l in lines:
        off[l.platform, l.day.strftime("%Y-%m")] += l.cents
    for l in snap.lines["marketplace"]:
        off[l.platform, l.doc_date.strftime("%Y-%m")] -= 0 if l.kind == "fee" else _in_cents(l.subtotal)
    if any(off.values()):
        raise mos.Unusable("refused", "the feed's orders do not add up to the sales lines")
    return lines


def read_market(settings, snap):
    """(MarketSales, None), or (None, "missing", "absent" or "refused") when the file cannot be used: all of Shopee and
    Lazada then stays AutoCount's, as on the Hub. The file is not in the nightly manifest; it has checks of its own.
    "refused" also when the file is good but the feed's orders do not add up to the sales lines (_autocount_orders)."""
    path = Path(settings["finance_folder"]) / mos.FILE
    if not path.exists():
        return None, "missing"
    try:
        block = mos.read(json.loads(_read_bytes(path).decode("utf-8")))
        last = snap.as_of.date() - timedelta(days=1)  # the day AutoCount was read is not over
        return mos.MarketSales(block, _autocount_orders(snap), snap.data_from, last), None
    except mos.Unusable as problem:
        return None, problem.code
    except (Hold, ValueError, RecursionError, KeyError, IndexError, TypeError, AttributeError, OverflowError):
        return None, "refused"


TARGET_CHANNELS = ("MG store", "Shopify", "MG store + Shopify", "JBM store", "Shopee", "Lazada", "Shopee + Lazada",
                   "Wholesale and other")
# A target for two channels together stands in for theirs in the month's total.
TOGETHER = {"MG store + Shopify": ("MG store", "Shopify"), "Shopee + Lazada": ("Shopee", "Lazada")}
# The channels that add up to the total.
TOTAL_CHANNELS = tuple(c for c in TARGET_CHANNELS if not any(c in two for two in TOGETHER.values()))
TARGET_NONE = "none"  # typed or saved in a row: the target was taken away
TARGET_MONEY_RE = re.compile(r"([0-9]{1,3}(,[0-9]{3})+|[0-9]+)(\.[0-9]{1,2})?")
TARGET_MAX = Decimal(10_000_000)
TARGET_YEARS = range(2026, 2100)
TARGET_TRIES = 2
CLOCK_MINUTES = 10  # how old the reader's answer may be, clocks included
READER_REASON_RE = re.compile(r"[A-Z][A-Z_]{2,59}")


class TargetBook:
    """The sales targets by month, from the rows of the targets Sheet: the newest usable row of a month and channel counts.

    The rules are those of the Hub's page (read, cents and monthTotal in dashboards/hub/hub_targets.js); tests/test_sales_weekly.py
    runs both on the same rows. rows: [sheet row, year, month, channel, target, before]; `problem` says why there are none."""

    def __init__(self, rows=(), problem=None):
        self.problem, self.bad_rows, self._now = problem, [], {}
        for number, *cells in rows:
            year, month, channel, target, before = (cell or "" for cell in cells)
            when = (int(year) if re.fullmatch(r"[0-9]{4}", year) else 0, int(month) if re.fullmatch(r"[0-9]{1,2}", month) else 0)
            if (when[0] not in TARGET_YEARS or not 1 <= when[1] <= 12 or channel not in TARGET_CHANNELS
                    or not self._usable(target) or not self._usable(before)):
                self.bad_rows.append(number)
                continue
            self._now["%04d-%02d" % when, channel] = self._money(target)

    @staticmethod
    def _money(text):
        return None if text.strip() == TARGET_NONE else Decimal(text.strip().replace(",", ""))

    @classmethod
    def _usable(cls, text):
        t = text.strip()
        return t == TARGET_NONE or (TARGET_MONEY_RE.fullmatch(t) is not None and cls._money(t) <= TARGET_MAX)

    def of(self, month, channel):
        """The target in dollars as typed, or None."""
        return self._now.get((month, channel))

    def typed(self, month):
        """Whether any channel has a target for the month."""
        return any(self.of(month, c) is not None for c in TARGET_CHANNELS)

    def _worth(self, month, channel):
        """of(), and for two channels without a target together: theirs added up, when both have one."""
        parts = [self.of(month, channel)]
        if parts == [None] and channel in TOGETHER:
            parts = [self.of(month, c) for c in TOGETHER[channel]]
        return None if None in parts else sum(parts, ZERO)

    def total(self, month):
        """The month's target, or None unless every channel has one, its own or together with another."""
        parts = [self._worth(month, c) for c in TOTAL_CHANNELS]
        return None if None in parts else sum(parts, ZERO)

    def over(self, first, last, channel=None):
        """The target of the days from first to last (without a channel: of all of them) as an exact Fraction: each
        month's target shared evenly over its days, so a whole month has its own target. None when a month these days
        touch has no target."""
        out = Fraction(0)
        for month, days, of_days in days_by_month(first, last):
            target = self._for(month, channel)
            if target is None:
                return None
            out += Fraction(target) * days / of_days
        return out

    def _for(self, month, channel):
        return self._worth(month, channel) if channel else self.total(month)

    def missing(self, first, last, channel=None):
        """The months over() has no target for, among those these days touch."""
        return [m for m in months_between(first, last) if self._for(m, channel) is None]

    def together(self, first, last):
        """The pairs of TOGETHER with a target typed for a month these days touch."""
        return [both for both in TOGETHER if any(self.of(m, both) is not None for m in months_between(first, last))]


def fetch_answer(url, headers, body, timeout):
    """POST once: no proxy, no redirect, no retry. (status, body); raises OSError when there is no answer."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RefuseRedirect())
    request = urllib.request.Request(url, data=body, method="POST", headers=dict(headers))
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        data = response.read(MAX_ANSWER_BYTES + 1)
    if len(data) > MAX_ANSWER_BYTES:
        raise OSError("answer too large")
    return response.status, data


def _target_rows(status, data, run_id, now):
    """(rows, None) of the reader's answer to exactly this run, or (None, a closed word)."""
    try:
        answer = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        answer = None
    if status != 200:
        reason = answer.get("reason") if isinstance(answer, dict) else None
        return None, reason if isinstance(reason, str) and READER_REASON_RE.fullmatch(reason) else "status_%d" % status
    if (not isinstance(answer, dict) or set(answer) != {"ok", "schema", "run_id", "read_at", "rows"} or answer["ok"] is not True
            or answer["schema"] != TARGETS_ANSWER_SCHEMA or answer["run_id"] != run_id or not isinstance(answer["rows"], list)):
        return None, "wrong_answer"
    at = 1
    for row in answer["rows"]:
        if (not isinstance(row, list) or len(row) != 6 or not _int_in(row[0], at + 1, 10 ** 7)
                or not all(cell is None or isinstance(cell, str) for cell in row[1:])):
            return None, "wrong_answer"
        at = row[0]
    try:
        read_at = datetime.fromisoformat(answer["read_at"].replace("Z", "+00:00")).astimezone(SGT).replace(tzinfo=None)
    except (AttributeError, TypeError, ValueError):
        return None, "old_answer"
    return (answer["rows"], None) if abs(read_at - now) <= timedelta(minutes=CLOCK_MINUTES) else (None, "old_answer")


def read_targets(hook, run_id, now, *, fetcher=fetch_answer, cred_reader=None, wait=_sleep):
    """The TargetBook, through the n8n reader (n8n-workflows/sales_targets_read.workflow.json). Two tries of at most
    `timeout_seconds` each, so about a minute at the most. Never raises: a fault gives a book without targets."""
    try:
        secret = (cred_reader or read_credential_secret)(hook["secret_credential_target"])
    except Exception:  # noqa: BLE001 - any credential failure is one closed word
        return TargetBook(problem="secret_unavailable")
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, hook["auth_header_name"]: secret}
    body = json.dumps({"schema": TARGETS_REQUEST_SCHEMA, "run_id": run_id}).encode("ascii")
    problem = None
    for attempt in range(TARGET_TRIES):
        if attempt:
            wait(1)
        try:
            rows, problem = _target_rows(*fetcher(hook["webhook_url"], headers, body, hook["timeout_seconds"]), run_id, now)
            if not problem:
                return TargetBook(rows)
        except (OSError, http.client.HTTPException):
            problem = "no_answer"
        except Exception:  # noqa: BLE001 - never hold an email over its targets
            problem = "unexpected"
    return TargetBook(problem=problem)


class Extras(namedtuple("Extras", "targets market market_problem hub_page", defaults=(None, None, None, None))):
    """What the optional settings bring to one run; all None when they are off.

    targets: TargetBook. market: MarketSales. market_problem: why that is missing although the setting is on.
    hub_page: the address behind the button of the two All channels emails."""

    __slots__ = ()

    def words(self):
        """For the run record and the summary: closed words and sheet row numbers, never a figure."""
        out = {}
        if self.market or self.market_problem:
            out["shopee_lazada"] = self.market_problem or "sitegiant"
        if self.targets:
            out["targets"] = self.targets.problem or "read"
            if self.targets.bad_rows:
                out["targets_bad_rows"] = self.targets.bad_rows
        return out


NO_EXTRAS = Extras()


# --------------------------------------------------------------------------------------------- #
# Report building (pure): one tier 2 `report` notice per kind
# --------------------------------------------------------------------------------------------- #

def _col(label, align="right"):
    return {"label": label, "align": align}


def _table(heading, columns, rows, intro=None):
    section = {"heading": heading, "kind": "table", "columns": columns, "rows": rows}
    if intro:
        section["intro"] = intro
    return section


def _bullets(heading, texts):
    # A bullet is one table cell: at most 120 characters (the templates stay well under it).
    return {"heading": heading, "kind": "bullets", "columns": [],
            "rows": [{"cells": [ascii_text(t, R_MAX_CELL)]} for t in texts[:5]]}


def _figure_row(label, this, prior, style=None, fmt=money, change=change_cell):
    row = {"cells": [label, fmt(this), fmt(prior), change(this, prior)]}
    if style:
        row["style"] = style
    return row


def _bar(value, top):
    if top <= 0 or value <= 0:
        return 0
    return max(0, min(100, int((value * 100 / top).quantize(Decimal("1"), rounding=ROUND_HALF_UP))))


class ReportContext:
    """Read-only view of one checked snapshot: figure lookups for the builders."""

    def __init__(self, snap, adjustment_codes, shown, extras=NO_EXTRAS):
        self.snap = snap
        self.extras = extras
        self.adj = adjustment_codes
        self.shown = shown  # {kind: net shown last week (Decimal) or None}
        self.end = snap.week_end
        self.start = week_start(snap.week_end)
        self.prior_end = snap.week_end - timedelta(days=7)

    def lines(self, channel, platform=None):
        lines = self.snap.lines[channel]
        return [l for l in lines if l.platform == platform] if platform else lines

    def net(self, channel, platform, first, last):
        """Net sales of a channel, or of one marketplace platform, from first to last."""
        if channel == "marketplace" and self.extras.market:
            return Decimal(self.extras.market.net(platform, first, last)).scaleb(-2)
        return figures(self.lines(channel, platform), first, last)["net"]

    def week(self, channel, end=None, platform=None):
        end = end or self.end
        return figures(self.lines(channel, platform), week_start(end), end, self.adj)

    def prior(self, channel, platform=None):
        return self.week(channel, self.prior_end, platform)

    def trend_ends(self):
        ends = []
        end = self.end
        while len(ends) < 8 and week_start(end) >= self.snap.data_from:
            ends.append(end)
            end -= timedelta(days=7)
        return ends  # newest first

    def months(self):
        months = months_between(self.snap.data_from, self.end)[-MONTH_ROWS:]
        out = []
        for m in months:
            first, last = month_bounds(m)
            out.append((m, max(first, self.snap.data_from), min(last, self.end), last > self.end))
        return out

    def month_net(self, channels, first, last):
        return sum((figures(self.lines(c), first, last)["net"] for c in channels), ZERO)

    def top(self, view, key):
        return self.snap.feed_weeks[0]["views"][view][key][:TOP_ROWS]

    def provisional(self, months):
        flagged = []
        for m in months:
            states = self.snap.month_status.get(m, {})
            if self.extras.market:
                states = self.extras.market.states(m, states)
            for platform, state in sorted(states.items()):
                if state == "provisional":
                    flagged.append("%s %s" % (platform, month_bounds(m)[0].strftime("%b %Y")))
        return flagged

    def week_months(self):
        return sorted({self.start.strftime("%Y-%m"), self.end.strftime("%Y-%m")})

    def restated(self, kind, prior_net):
        shown = self.shown.get(kind)
        if shown is None or abs(prior_net - shown) < RESTATED_MIN:
            return None
        why = "later documents reached AutoCount"
        if self.extras.market or self.extras.market_problem:
            why = "newer AutoCount or SiteGiant figures"
        return "Last week's figure was revised from %s to %s after %s." % (money_sgd(shown), money_sgd(prior_net), why)

    def when(self):
        return "week to %s" % short_day(self.end)

    def period(self):
        return "Week to %s - S$ ex-GST - %s - compared with the week to %s" % (
            day_label(self.end), self.source(), short_day(self.prior_end))

    def source(self):
        return "AutoCount, Shopee and Lazada from SiteGiant" if self.extras.market else "AutoCount"

    def basis(self):
        """The small print of the two All channels emails: which figures are whose."""
        if not self.extras.market:
            return "Ex-GST, AutoCount, all channels"
        return "Ex-GST, all channels; Shopee and Lazada from SiteGiant, read on %s, the rest from AutoCount" % (
            short_day(self.extras.market.read_on))

    def source_facts(self, months):
        """The lines on what the optional sources could not give for the shown months (oldest first)."""
        facts, market = [], self.extras.market
        if self.extras.market_problem:
            facts.append("SiteGiant's figures could not be read this time, so Shopee and Lazada are from AutoCount.")
        if market:
            late = (self.snap.as_of.date() - market.read_on).days > SITEGIANT_LATE_DAYS
            start = "SiteGiant's file of %s is late. " if late else ""
            start = (start + ("Not in it" if late else "Not in SiteGiant's file of %s yet")) % short_day(market.read_on)
            first = month_bounds(months[0])[0]
            facts += ["%s is from %s, because SiteGiant does not have that month." % (month_label(month), " and ".join(files))
                      for month, files in market.own_files(first, self.end)]
            missing = _not_in_file(market, first, self.end)
            if missing:
                facts.append(_listed(start + ", so from AutoCount: %s.", missing))
            elif late:
                facts.append("SiteGiant's file of %s is late." % short_day(market.read_on))
        if self.extras.targets and self.extras.targets.problem:
            facts.append(TARGETS_UNREAD + ', so the target columns show "-".')
        return facts

    def read_at(self):
        """When S2 read AutoCount, from the files' as_of_local (never a fixed time)."""
        a = self.snap.as_of
        return "as read at %s on %s %d %s" % (a.strftime("%H:%M"), a.strftime("%a"), a.day, a.strftime("%b"))

    def title(self, name, this, prior):
        """The outcome in plain words with the period (G2 L1): the report title and the subject tail.
        "Shopify week to 6 Dec: S$12,341 net sales, +8.1%"; "JBM store week to 6 Dec: no sales"."""
        when = "%s %s" % (name, self.when())
        if this["net"] == 0 and not this["documents"]:
            return when + ": no sales"
        change = change_cell(this["net"], prior["net"])
        return "%s: %s net sales%s" % (when, money_whole(this["net"]), "" if change == "-" else ", " + change)

    def note(self, basis):
        """The report's one small-print line (G2 L2): the basis, the real read time and the definitions doc."""
        return "%s, %s. Definitions: %s" % (basis, self.read_at(), DEFINITIONS)


class MonthReportContext(ReportContext):
    """The same lookups for one closed month against the month before."""

    def __init__(self, snap, month, shown, extras=NO_EXTRAS):
        super().__init__(snap, (), {KIND_MONTHLY: shown}, extras)
        self.month = month
        self.start, self.end = month_bounds(month)
        self.prior_month = month_before(self.start)

    def when(self):
        return month_label(self.month)

    def period(self):
        return "%s - S$ ex-GST - %s - compared with %s" % (month_label(self.month), self.source(), month_label(self.prior_month))

    def restated(self, kind, prior_net):
        shown = self.shown.get(kind)
        if shown is None or abs(prior_net - shown) < RESTATED_MIN:
            return None
        return "%s was revised from %s to %s since last month's email." % (
            month_label(self.prior_month), money_sgd(shown), money_sgd(prior_net))

    def changed_later(self, months):
        """["Oct 2026 (3)"]: months the nightly job no longer re-reads, with documents changed in AutoCount since."""
        found = []
        for m in months:
            entry = self.snap.changed.get(m)
            if entry is None:
                continue
            if not isinstance(entry, dict) or not _int_in(entry.get("documents"), 0, 10 ** 7):
                raise Hold(HOLD_UNREADABLE, "files")
            if entry["documents"]:
                found.append("%s (%d)" % (month_label(m), entry["documents"]))
        return found


def _trend_section(ctx, channels, heading="Last 8 weeks"):
    ends = ctx.trend_ends()
    nets = [sum((ctx.week(c, e)["net"] for c in channels), ZERO) for e in ends]
    docs = [sum(ctx.week(c, e)["documents"] for c in channels) for e in ends]
    top = max(nets) if nets else ZERO
    rows = []
    for i, e in enumerate(ends):
        prior = nets[i + 1] if i + 1 < len(nets) else None
        row = {"cells": [short_day(e), money(nets[i]), str(docs[i]), change_cell(nets[i], prior) if prior is not None else "-"],
               "bar": _bar(nets[i], top)}
        if i == 0:
            row["style"] = "band_navy"
        rows.append(row)
    return _table(heading, [_col("Week to", "left"), _col("Net sales"), _col("Docs"), _col("Change")], rows,
                  intro="Newest first; the bar shows each week against the largest.")


def _month_section(ctx, channels, provisional_marks=False):
    """Newest first; each month's change is against the month before it."""
    rows, prev = [], None
    for m, first, last, partial in ctx.months():
        f = [figures(ctx.lines(c), first, last) for c in channels]
        net = sum((x["net"] for x in f), ZERO)
        docs = sum(x["documents"] for x in f)
        label = month_bounds(m)[0].strftime("%b %Y")
        if partial:
            label = "%s (to %s)" % (month_bounds(m)[0].strftime("%b"), ordinal(last.day))
        row = {"cells": [label, money(net), str(docs), "part month" if partial else
                         (change_cell(net, prev) if prev is not None else "-")]}
        if partial:
            row["style"] = "muted"
        if provisional_marks and ctx.provisional([m]):
            row["tag"] = "provisional"
        rows.append(row)
        prev = net
    return _table("Month by month since %s" % month_bounds(ctx.months()[0][0])[0].strftime("%b %Y"),
                  [_col("Month", "left"), _col("Net sales"), _col("Docs"), _col("Change")], rows[::-1])


def _top_section(ctx, view, key, heading, label_key, empty):
    entries = ctx.top(view, key)
    rows = []
    for e in entries:
        name = ascii_text(e.get(label_key) or "", ITEM_CHARS) or "(no description)"
        sales, units = feed_money(e.get("sales")), e.get("units")
        if sales is None or isinstance(units, bool) or not isinstance(units, (int, float)):
            raise Hold(HOLD_UNREADABLE, "files")
        rows.append({"cells": [name, qty_text(Decimal(repr(units))), money(sales)], "style": "item"})
    if not rows:
        rows = [{"cells": [empty, "", ""], "style": "muted"}]
    return _table(heading, [_col("Item" if key == "top_items" else "Brand", "left"), _col("Qty"), _col("Net (S$)")], rows)


def _kpi(label, value, this=None, prior=None, tone=None, note=None):
    k = {"label": label, "value": value, "tone": tone or "none"}
    if this is not None and prior is not None:
        k["delta"] = change_delta(this, prior)
        k["tone"] = tone or change_tone(this, prior)
    if note:
        k["note"] = note
    return k


# Table-first reports (email tables E5, decision 2A): an INFO status, one small-print note naming the
# definitions doc, and an "Also this week" list only for facts the tiles and tables do not already show.
STATUS = "INFO"
DEFINITIONS = "sales_weekly.md"
ALSO = "Also this week"
NOT_FINAL = "Not final yet and may change: %s."
TARGETS_UNREAD = "The sales targets could not be read this time"
SITEGIANT_LATE_DAYS = 8  # read once a week: late from the ninth day after, as in the Hub and the daily health check


def _listed(sentence, items):
    """`sentence` with the items, as many as fit one bullet, then "and N more"."""
    text = sentence % ", ".join(items)
    for n in range(len(items) - 1, 0, -1):
        if len(text) <= R_MAX_CELL:
            break
        text = sentence % ("%s and %d more" % (", ".join(items[:n]), len(items) - n))
    return text


def _not_in_file(market, first, last):
    """["12 orders of Dec 2026", "all of Aug 2026"], newest first: what Shopee and Lazada sold that SiteGiant's file does not
    hold, so AutoCount's figure counts."""
    missing, out = market.missing(first, last), []
    for month in sorted({m for m, _ in missing}, reverse=True):
        held = [p for p in PLATFORMS if (month, p) in market.held]
        orders = sum(missing.get((month, p), (0,))[0] for p in held)
        if orders:
            out.append("%d %s of %s" % (orders, "order" if orders == 1 else "orders", month_label(month)))
        whole = [p for p in PLATFORMS if p not in held and (month, p) in missing]
        if whole:
            out.append("all %sof %s" % ("" if not held else whole[0] + " ", month_label(month)))
    return out


def _also(facts, heading=ALSO):
    """The "Also this week" (or month) bullets, or no section when the tables already show everything."""
    return [_bullets(heading, facts)] if facts else []


def build_store(ctx, kind, view, name):
    this, prior = ctx.week(view), ctx.prior(view)
    no_sale_days = 7 - this["sale_days"]
    rows = [
        _figure_row("Sales before returns", this["qty_pos"], prior["qty_pos"]),
        _figure_row("Returns", this["qty_neg"], prior["qty_neg"]),
    ]
    if this["qty_zero"] != 0 or prior["qty_zero"] != 0:
        rows.append(_figure_row("Other adjustments", this["qty_zero"], prior["qty_zero"]))
    rows += [
        _figure_row("Net sales", this["net"], prior["net"], style="total"),
        _figure_row("Receipts", Decimal(this["documents"]), Decimal(prior["documents"]), fmt=qty_text),
        {"cells": ["Average sale", money(this["average"]) if this["average"] is not None else "-",
                   money(prior["average"]) if prior["average"] is not None else "-",
                   change_cell(this["average"] or ZERO, prior["average"] or ZERO)]},
        _figure_row("Units", this["units"], prior["units"], fmt=qty_text),
        {"cells": ["Days with no sale", str(no_sale_days), str(7 - prior["sale_days"]), "-"]},
    ]
    if kind == KIND_MG:
        kpi4 = _kpi("Units", qty_text(this["units"]), this["units"], prior["units"])
    else:
        kpi4 = _kpi("Days with a sale", str(this["sale_days"]), tone="none")
    kpis = [
        _kpi("Net sales", money_whole(this["net"]), this["net"], prior["net"]),
        _kpi("Receipts", str(this["documents"]), Decimal(this["documents"]), Decimal(prior["documents"])),
        _kpi("Average sale", money_whole(this["average"]) if this["average"] is not None else "no sales",
             this["average"] or ZERO, prior["average"] or ZERO),
        kpi4,
    ]
    also = [x for x in (ctx.restated(kind, prior["net"]),) if x]
    if this["documents"] == 0 and this["net"] == 0:
        headline = "No %s sales in the week to %s." % (name, day_label(ctx.end))
    else:
        headline = "%s net sales %s, %s on the prior week, on %d receipts." % (
            name, money_sgd(this["net"]), change_cell(this["net"], prior["net"]), this["documents"])
    report = {
        "title": ctx.title(name, this, prior),
        "status": STATUS,
        "period": ctx.period(),
        "headline": headline,
        "kpis": kpis,
        "sections": [
            _table("This week against last week", [_col("Figure", "left"), _col("This week"), _col("Prior week"),
                                                   _col("Change")], rows),
            _trend_section(ctx, [view]),
            _month_section(ctx, [view]),
            _top_section(ctx, view, "top_items", "Top items this week", "description",
                         "No %s sales this week" % name),
            _top_section(ctx, view, "top_brands", "Top brands this week", "brand", "No %s sales this week" % name),
        ] + _also(also),
        "notes": [ctx.note("Ex-GST, AutoCount till receipts")],
    }
    return report, this["net"]


def shopify_refund_rows(ctx):
    """Credit notes and invoice adjustments dated in the week, by order name (no document numbers)."""
    lines = ctx.lines("shopify")
    adj_any, cn_any = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
    for l in lines:
        if l.kind == "discount" and l.doc_type != "CN" and l.item_code in ctx.adj:
            adj_any[l.mp_order_id] += l.subtotal
        if l.doc_type == "CN":
            cn_any[l.mp_order_id] += l.subtotal

    def double(order):
        if not order:  # lines without an order name never pair up with each other
            return False
        return (adj_any[order] != 0 and cn_any[order] != 0
                and abs(abs(adj_any[order]) - abs(cn_any[order])) <= Decimal("0.05"))

    entries = defaultdict(lambda: ZERO)
    for l in lines:
        if not (ctx.start <= l.doc_date <= ctx.end):
            continue
        if l.doc_type == "CN":
            entries[(l.doc_date, l.mp_order_id, "cn")] += l.subtotal
        elif l.kind == "discount" and l.item_code in ctx.adj:
            entries[(l.doc_date, l.mp_order_id, "adj")] += l.subtotal
    rows, flagged = [], set()
    for (day, order, kind), amount in sorted(entries.items()):
        label = "Refund (credit note)" if kind == "cn" else "Adjustment on invoice"
        is_double = double(order)
        if is_double:
            label += " - also adjusted on invoice" if kind == "cn" else " - credit note also issued"
            flagged.add(order)
        row = {"cells": [ascii_text(order, 30) or "(no order ref)", short_day(day), label, money(amount)]}
        if is_double:
            row["style"] = "band_amber"
        rows.append(row)
    return rows, flagged


def build_shopify(ctx):
    this, prior = ctx.week("shopify"), ctx.prior("shopify")

    def receipts(f):
        return f["net"] + f["fees"]

    def aov(f):
        return (receipts(f) / f["documents"]) if f["documents"] else None

    rows = [
        _figure_row("Gross sales", this["gross"], prior["gross"]),
        _figure_row("Discounts", this["discounts"], prior["discounts"]),
    ]
    if this["adjustments"] != 0 or prior["adjustments"] != 0:
        rows.append(_figure_row("Adjustments on invoices", this["adjustments"], prior["adjustments"]))
    if this["other_invoice"] != 0 or prior["other_invoice"] != 0:
        rows.append(_figure_row("Other invoice lines", this["other_invoice"], prior["other_invoice"]))
    rows += [
        _figure_row("Refunds (credit notes)", this["cn"], prior["cn"]),
        _figure_row("Net sales", this["net"], prior["net"], style="total"),
        _figure_row("Shipping", this["fees"], prior["fees"]),
        _figure_row("Net receipts", receipts(this), receipts(prior), style="total"),
        _figure_row("Orders", Decimal(this["documents"]), Decimal(prior["documents"]), fmt=qty_text),
        {"cells": ["Average order", money(aov(this)) if aov(this) is not None else "-",
                   money(aov(prior)) if aov(prior) is not None else "-",
                   change_cell(aov(this) or ZERO, aov(prior) or ZERO)]},
    ]
    refund_rows, flagged = shopify_refund_rows(ctx)
    if len(refund_rows) > REFUND_ROWS:
        more = len(refund_rows) - REFUND_ROWS
        refund_rows = refund_rows[:REFUND_ROWS] + [{"cells": ["and %d more" % more, "", "", ""], "style": "muted"}]
    if not refund_rows:
        refund_rows = [{"cells": ["No refunds or adjustments this week", "", "", ""], "style": "muted"}]
    kpis = [
        _kpi("Net sales", money_whole(this["net"]), this["net"], prior["net"]),
        _kpi("Orders", str(this["documents"]), Decimal(this["documents"]), Decimal(prior["documents"])),
        _kpi("Average order", money_whole(aov(this)) if aov(this) is not None else "no orders",
             aov(this) or ZERO, aov(prior) or ZERO),
        _kpi("Refunds", money_whole(-this["cn"]), tone="none",
             note="%d credit note(s) this week" % this["cn_documents"]),
    ]
    also = []
    if flagged:
        also.append("%d order(s) have an invoice adjustment and a credit note for the same amount "
                    "(possible double count, with finance)." % len(flagged))
    also += [x for x in (ctx.restated(KIND_SHOPIFY, prior["net"]),) if x]
    headline = "Shopify net sales %s, %s on the prior week, on %d orders." % (
        money_sgd(this["net"]), change_cell(this["net"], prior["net"]), this["documents"])
    report = {
        "title": ctx.title("Shopify", this, prior),
        "status": STATUS,
        "period": ctx.period(),
        "headline": headline,
        "kpis": kpis,
        "sections": [
            _table("This week against last week", [_col("Figure", "left"), _col("This week"), _col("Prior week"),
                                                   _col("Change")], rows),
            _trend_section(ctx, ["shopify"]),
            _month_section(ctx, ["shopify"]),
            _top_section(ctx, "shopify", "top_items", "Top items this week", "description", "No Shopify sales this week"),
            _table("Refunds and adjustments this week",
                   [_col("Order", "left"), _col("Date", "left"), _col("Type", "left"), _col("S$")], refund_rows),
        ] + _also(also),
        "notes": [ctx.note("Ex-GST, AutoCount basis (refunds on the credit-note day)")],
    }
    return report, this["net"]


def build_marketplace(ctx):
    this, prior = ctx.week("marketplace"), ctx.prior("marketplace")
    rows = [
        _figure_row("Sales before vouchers", this["goods"], prior["goods"]),
        _figure_row("Vouchers and discounts", this["discounts"] + this["adjustments"],
                    prior["discounts"] + prior["adjustments"]),
        _figure_row("Returns (credit notes)", this["cn"], prior["cn"]),
        _figure_row("Net sales", this["net"], prior["net"], style="total"),
        _figure_row("Platform fees", this["fees"], prior["fees"]),
        _figure_row("After fees", this["net"] + this["fees"], prior["net"] + prior["fees"], style="total"),
        _figure_row("Orders", Decimal(this["documents"]), Decimal(prior["documents"]), fmt=qty_text),
        {"cells": ["Average order", money(this["average"]) if this["average"] is not None else "-",
                   money(prior["average"]) if prior["average"] is not None else "-",
                   change_cell(this["average"] or ZERO, prior["average"] or ZERO)]},
    ]
    per = {p: ctx.week("marketplace", platform=p) for p in PLATFORMS}
    by_platform = [
        {"cells": ["Net sales"] + [money(per[p]["net"]) for p in PLATFORMS] + [money(this["net"])], "style": "total"},
        {"cells": ["Orders"] + [str(per[p]["documents"]) for p in PLATFORMS] + [str(this["documents"])]},
        {"cells": ["Returns"] + [money(per[p]["cn"]) for p in PLATFORMS] + [money(this["cn"])]},
        {"cells": ["Platform fees"] + [money(per[p]["fees"]) for p in PLATFORMS] + [money(this["fees"])]},
    ]
    kpis = [
        _kpi("Net sales", money_whole(this["net"]), this["net"], prior["net"]),
        _kpi("Orders", str(this["documents"]), Decimal(this["documents"]), Decimal(prior["documents"])),
        _kpi("Average order", money_whole(this["average"]) if this["average"] is not None else "no orders",
             this["average"] or ZERO, prior["average"] or ZERO),
        _kpi("Platform fees", money_whole(-this["fees"]), tone="none", note="Deductions, not in net sales"),
    ]
    also = [x for x in (ctx.restated(KIND_MARKETPLACE, prior["net"]),) if x]
    provisional = ctx.provisional(ctx.week_months())
    if provisional:
        also.append("Still provisional and may change: %s." % ", ".join(provisional))
    headline = "Shopee and Lazada net sales %s, %s on the prior week, on %d orders." % (
        money_sgd(this["net"]), change_cell(this["net"], prior["net"]), this["documents"])
    report = {
        "title": ctx.title("Shopee and Lazada", this, prior),
        "status": STATUS,
        "period": ctx.period(),
        "headline": headline,
        "kpis": kpis,
        "sections": [
            _table("This week against last week", [_col("Figure", "left"), _col("This week"), _col("Prior week"),
                                                   _col("Change")], rows),
            _trend_section(ctx, ["marketplace"]),
            _month_section(ctx, ["marketplace"], provisional_marks=True),
            _top_section(ctx, "marketplace", "top_items", "Top items this week", "description",
                         "No marketplace sales this week"),
            _table("By platform this week", [_col("Figure", "left")] + [_col(p) for p in PLATFORMS] + [_col("Total")],
                   by_platform),
        ] + _also(also),
        "notes": [ctx.note("Ex-GST, AutoCount basis; provisional months can still change")],
    }
    return report, this["net"]


ALL_ROWS = (("MG POS", "mg_pos", None), ("JBM POS", "jbm_pos", None), ("Shopify", "shopify", None),
            ("Shopee", "marketplace", "Shopee"), ("Lazada", "marketplace", "Lazada"),
            ("Other / wholesale", "other", None))
STORES = ("mg_pos", "jbm_pos")
ONLINE = ("shopify", "marketplace")


def _all_nets(ctx, first, last):
    """{ALL_ROWS label: net sales from first to last}."""
    return {label: ctx.net(c, p, first, last) for label, c, p in ALL_ROWS}


def _split(nets):
    """(stores, online, all) of {ALL_ROWS label: net}; all also holds Other / wholesale."""
    def part(channels):
        return sum((nets[label] for label, c, _ in ALL_ROWS if c in channels), ZERO)
    return part(STORES), part(ONLINE), sum(nets.values(), ZERO)


# The two channels the targets page names in another way than these emails do.
TARGET_NAME = {"MG POS": "MG store", "JBM POS": "JBM store", "Other / wholesale": "Wholesale and other"}
CHANNEL_OF = {label: TARGET_NAME.get(label, label) for label, _, _ in ALL_ROWS}
WHOLE_DOLLARS = "Whole dollars, so rows may not add up exactly to the Total."


def _channel_section(ctx, this, prior, this_label, prior_label, target_label):
    """The By channel table of the two All channels emails. With the setting `targets` on it also has the target of the
    shown days and the share of it, "-" where none is typed; a target typed for two channels together has a row of its
    own above the Total. Its six columns fit a phone in whole dollars only."""
    book = ctx.extras.targets

    def row(label, names, channel, style=None):
        nets = [sum((side[name] for name in names), ZERO) for side in (this, prior)]
        if not book:
            return _figure_row(label, *nets, style=style)
        out = _figure_row(label, *nets, style=style, fmt=money_narrow, change=change_narrow)
        target = book.over(ctx.start, ctx.end, channel)
        out["cells"][2:2] = ["-", "-"] if target is None else [money_narrow(_decimal(target)), _percent_of(nets[0], target)]
        return out

    rows = [row(label, [label], channel) for label, channel in CHANNEL_OF.items()]
    rows += [row(name, names, both, "muted") for name, names, both in _with_target(ctx) if len(names) > 1] if book else []
    rows.append(row("Total", list(CHANNEL_OF), None, "total"))
    targets = [_col(target_label), _col("Of target")] if book else []
    return _table("By channel", [_col("Channel", "left"), _col(this_label), *targets, _col(prior_label), _col("Change")], rows,
                  intro=WHOLE_DOLLARS if book else None)


def _with_target(ctx):
    """[(name, its ALL_ROWS labels, its channel in the TargetBook)]: every channel once, two with one target as one."""
    pair_of = {c: both for both in ctx.extras.targets.together(ctx.start, ctx.end) for c in TOGETHER[both]}
    names = {}
    for label, channel in CHANNEL_OF.items():
        names.setdefault(pair_of.get(channel, channel), []).append(label)
    return [(" + ".join(labels), labels, channel) for channel, labels in names.items()]


def _week_target_line(ctx, table):
    """[the lines for under the weekly By channel table]: how a week's target is made, when one is shown, and for a week
    in two months which channels have a target in only one of them, so none for the week (row 216)."""
    book = ctx.extras.targets
    if not book:
        return []
    lines = []
    if any(row["cells"][2] != "-" for row in table["rows"]):
        parts = ["%d of %d in %s" % (days, of_days, month_label(month)[:3])
                 for month, days, of_days in days_by_month(ctx.start, ctx.end)]
        lines.append("Week target: the month's target shared evenly over its days (%s)." % ", ".join(parts))
    missing = {name: book.missing(ctx.start, ctx.end, channel) for name, _, channel in _with_target(ctx)}
    months = months_between(ctx.start, ctx.end)
    for month in months if len(months) > 1 else ():
        names = [name for name, without in missing.items() if without == [month]]
        if names:
            lines.append("No week target where none is typed for %s: %s." % (month_label(month), ", ".join(names)))
    return [_bullets("", lines)] if lines else []


def _decimal(value):
    """A Fraction to round: 28 digits, so what lies on a half stays on it and nothing else gets there."""
    return Decimal(value.numerator) / value.denominator


def _percent_of(part, whole):
    if whole <= 0:
        return "-"
    share = _decimal(Fraction(part) * 100 / Fraction(whole))
    return "%s%%" % (share.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) + 0)  # + 0: never "-0.0%"


def _all_kpis(this, prior):
    (stores, online, total), (prior_stores, prior_online, prior_total) = _split(this), _split(prior)
    return [
        _kpi("All channels", money_whole(total), total, prior_total),
        _kpi("Stores (MG + JBM)", money_whole(stores), stores, prior_stores),
        _kpi("Online (Shopify + marketplace)", money_whole(online), online, prior_online),
        _kpi("Online share", _percent_of(online, total), tone="none"),
    ]


def _all_documents(ctx):
    """All channels has no document count of its own: a period with net 0 but sales on both sides is not "no sales"."""
    return sum(figures(ctx.lines(c), ctx.start, ctx.end)["documents"] for c in CHANNELS)


# The drawing of the two All channels emails, the scoreboard: `board` in their report. The sender draws the email from
# it and makes the plain text part from the tables, which keep every figure to the cent. A reader finds the rest on the Hub.
BOARD_COLOUR = {"MG POS": "mg", "JBM POS": "jbm", "Shopify": "shopify", "Shopee": "shopee", "Lazada": "lazada",
                "Other / wholesale": "other"}
BOARD_BRANDS = 5


def _dollars(value):
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _bar_row(name, net, colour, fmt=money_whole):
    return {"name": name, "figure": fmt(net), "value": _dollars(net), "colour": colour}


def _share_of_target(part, target):
    """_percent_of, and nothing longer than 999%: a target typed too low must not push the amounts off a phone (row 215)."""
    said = _percent_of(part, target)
    share = Decimal(said[:-1])  # as rounded: 999.95% would be written 1000.0%
    return ">999%" if share >= 1000 else "<-999%" if share <= -1000 else said


def _against_target(ctx, net, channel=None):
    """{"target": amount and share} of a channel (none: of all of them), or {"missing": why there is none}: a target that
    is not there must never read as zero or as a miss. {} without the setting or when the Sheet could not be read."""
    book = ctx.extras.targets
    if not book or book.problem:
        return {}
    without = book.missing(ctx.start, ctx.end, channel)
    if without:
        said = "No target for %s"
        if channel is None:
            untyped = [m for m in without if not book.typed(m)]
            said = "No target typed for %s" if untyped else "No total target: not every channel has one for %s"
            without = untyped or without
        return {"missing": said % " and ".join(map(month_label, without))}
    target = book.over(ctx.start, ctx.end, channel)
    if _dollars(_decimal(target)) <= 0:
        return {"missing": "Target is S$0"}
    return {"target": {"amount": money_whole(_decimal(target)), "share": _share_of_target(net, target)}}


def _channel_charts(ctx, this, prior, moving):
    """The channels against their targets and where the sales came from; without a target to draw, the sales as bars."""
    def tagged(row, names):
        return dict(row, tag="not final") if set(names) & set(moving) else row

    if ctx.extras.targets and not ctx.extras.targets.problem:
        rows = []
        for name, labels, channel in _with_target(ctx):
            net, before = (sum((side[label] for label in labels), ZERO) for side in (this, prior))
            rows.append(tagged({"name": name, "amount": money_whole(net), "change": change_narrow(net, before),
                                "parts": [{"colour": BOARD_COLOUR[label], "value": _dollars(this[label])} for label in labels],
                                **_against_target(ctx, net, channel)}, labels))
        if any("target" in row for row in rows):
            charts = [{"kind": "targets", "heading": "Channels against target", "rows": rows}]
            total, sold = sum(this.values(), ZERO), [label for label in this if _dollars(this[label]) > 0]
            if sold:
                split = [{"name": label, "colour": BOARD_COLOUR[label], "value": _dollars(this[label])} for label in sold]
                if min(this.values()) >= 0:  # beside returns the shares would add up to more than all of it
                    for row in split:
                        share = _dollars(this[row["name"]] * 100 / total)
                        row["share"] = "%d%%" % share if share else "<1%"
                charts.append({"kind": "split", "heading": "Where sales came from", "rows": split})
            return charts
    ranked = sorted(this, key=lambda label: -this[label])  # stable: equal ones keep the usual order
    return [{"kind": "bars", "heading": "Where sales came from", "rows": [
        tagged(dict(_bar_row(label, this[label], BOARD_COLOUR[label]), change=change_narrow(this[label], prior[label])), [label])
        for label in ranked]}]


def _board(ctx, name, against, this, prior, charts, facts):
    """`facts` are the report's "Also" lines: those the Hub does not tell go under the drawing too."""
    total, prior_total = (sum(side.values(), ZERO) for side in (this, prior))
    may_change = ctx.provisional(ctx.week_months())
    moving = [p for p in PLATFORMS if any(text.startswith(p + " ") for text in may_change)]
    basis = "Before GST. Shopee and Lazada from SiteGiant, the rest from AutoCount." if ctx.extras.market else "Before GST, from AutoCount."
    if moving:
        basis += " %s can still change." % " and ".join(moving)
    board = {
        "name": name,
        "total": {"amount": money_whole(total), "change": change_narrow(total, prior_total), "against": against,
                  **_against_target(ctx, total)},
        "charts": _channel_charts(ctx, this, prior, moving) + charts,
        "notes": [basis] + [TARGETS_UNREAD + "." if fact.startswith(TARGETS_UNREAD) else fact
                            for fact in facts if not fact.startswith(NOT_FINAL.split("%")[0])],
    }
    if ctx.extras.hub_page:
        board["link"] = ctx.extras.hub_page
    return board


def build_all(ctx):
    this, prior = _all_nets(ctx, ctx.start, ctx.end), _all_nets(ctx, week_start(ctx.prior_end), ctx.prior_end)
    total, prior_total = _split(this)[2], _split(prior)[2]
    by_channel = _channel_section(ctx, this, prior, range_label(ctx.start, ctx.end),
                                  range_label(week_start(ctx.prior_end), ctx.prior_end), "Week target")
    ends = ctx.trend_ends()
    trend = [_split(_all_nets(ctx, week_start(e), e)) for e in ends]
    trend_rows = []
    for i, e in enumerate(ends):
        row = {"cells": [short_day(e)] + [money(v) for v in trend[i]]}
        if i == 0:
            row["style"] = "band_navy"
        trend_rows.append(row)
    month_rows = []
    for m, first, last, partial in ctx.months()[::-1]:
        label = "%s (to %s)" % (first.strftime("%b"), ordinal(last.day)) if partial else month_label(m)
        row = {"cells": [label] + [money(v) for v in _split(_all_nets(ctx, first, last))]}
        if partial:
            row["style"] = "muted"
        month_rows.append(row)
    share_rows = [{"cells": [label, _percent_of(this[label], total), money(this[label])]} for label, _, _ in ALL_ROWS]
    headline = "All channels net sales %s, %s on the prior week." % (money_sgd(total), change_cell(total, prior_total))
    also = [x for x in (ctx.restated(KIND_ALL, prior_total),) if x]
    # Two facts the Shopify and Marketplace emails tell: said here too, as those emails are normally off.
    _, flagged = shopify_refund_rows(ctx)
    if flagged:
        also.append("%d Shopify order(s) may have a refund counted twice (credit note and invoice adjustment, "
                    "same amount)." % len(flagged))
    shown_months = [m for m, _, _, _ in ctx.months()]
    provisional = ctx.provisional(shown_months)
    if provisional:
        also.append(_listed(NOT_FINAL, provisional))
    also += ctx.source_facts(shown_months)
    columns = {"kind": "columns", "heading": "Last 8 weeks",
               "key": [{"name": n, "colour": c} for n, c in (("Stores", "mg"), ("Online", "shopify"), ("Wholesale", "other"))],
               "rows": [{"name": short_day(e), "figure": money_short(all_), "parts": [_dollars(v) for v in (stores, online, all_ - stores - online)]}
                        for e, (stores, online, all_) in zip(ends[::-1], trend[::-1])]}
    report = {
        "title": ctx.title("All channels", {"net": total, "documents": _all_documents(ctx)}, {"net": prior_total}),
        "status": STATUS,
        "period": ctx.period(),
        "headline": headline,
        "board": _board(ctx, "Week to %s" % short_day(ctx.end), "last week", this, prior, [columns], also),
        "kpis": _all_kpis(this, prior),
        "sections": [
            by_channel, *_week_target_line(ctx, by_channel),
            _table("Last 8 weeks", [_col("Week to", "left"), _col("Stores"), _col("Online"), _col("All")], trend_rows,
                   intro="Newest first."),
            _table("Month by month since %s" % month_label(ctx.months()[0][0]),
                   [_col("Month", "left"), _col("Stores"), _col("Online"), _col("All")], month_rows),
            _table("Share of sales this week", [_col("Channel", "left"), _col("Share"), _col("Net (S$)")], share_rows),
        ] + _also(also),
        "notes": [ctx.note(ctx.basis())],
    }
    return report, total


def _closed_months(ctx):
    """[(month, (stores, online, all))], up to 12 closed months, newest first. AutoCount 2 starts in Aug 2026; older AC1
    sales have no channel and are never added in."""
    return [(m, _split(_all_nets(ctx, first, last))) for m, first, last, _ in ctx.months()[-MONTHLY_MONTHS:]][::-1]


def _monthly_months_section(ctx, months):
    alls = [split[2] for _, split in months]
    rows = [{"cells": [month_label(m)] + [money(v) for v in split]} for m, split in months]
    rows[0]["style"] = "band_navy"
    intro = "Newest first. %s ranks %s of %d." % (
        month_label(ctx.month), ordinal(1 + sum(1 for v in alls if v > alls[0])), len(alls))
    heading = "Last 12 months"
    if len(months) < MONTHLY_MONTHS:
        since = ctx.snap.data_from
        full = month_before(date(since.year + 1, since.month, 1))
        heading = "Month by month since %s" % since.strftime("%b %Y")
        intro += " 12 months from the %s report." % month_label(full)
    return _table(heading, [_col("Month", "left"), _col("Stores"), _col("Online"), _col("All")], rows, intro=intro)


def brand_label(brand):
    """The brand as shown. A name in capitals with a long word goes to title case, or that one word makes the
    table wider than a phone. Short names stay as they are: they may be initials."""
    if not brand.isupper() or max(map(len, brand.split())) < LONG_WORD:
        return brand
    return re.sub(r"[A-Z0-9]+('S\b)?", lambda word: word.group().capitalize(), brand)


def _ranked_brands(ctx, brands):
    """({brand: (net this month, net the month before)}, the brands that sold, largest first). None: not on an item."""
    this, prior = brands[ctx.month], brands[ctx.prior_month]
    pairs = {b: (this.get(b, ZERO), prior.get(b, ZERO)) for b in set(this) | set(prior)}
    return pairs, sorted((b for b, nets in pairs.items() if b is not None and any(nets)),
                         key=lambda b: (-pairs[b][0], -pairs[b][1], b))


def _brand_section(ctx, pairs, ranked):
    """The month's top brands, the rest in one row and the Total, which equals By channel's. Whole dollars and
    brand_label keep it within a phone's 360 px (measured with six-figure amounts; docs/sales_weekly.md)."""
    off_item = pairs.get(None, (ZERO, ZERO))
    rest = ranked[MONTHLY_BRANDS:]

    def total(names):
        return [sum((pairs[b][i] for b in names), ZERO) for i in (0, 1)]

    def row(label, nets, style=None):
        return _figure_row(label, *nets, style=style, fmt=money_narrow, change=change_narrow)

    rows = [row(brand_label(b), pairs[b]) for b in ranked[:MONTHLY_BRANDS]]
    if rest:
        rows.append(row("Other brands (%d)" % len(rest), total(rest), "muted"))
    if any(off_item):
        rows.append(row("Not on an item (discounts)", off_item, "muted"))
    rows.append(row("Total", [a + b for a, b in zip(total(ranked), off_item)], "total"))
    return _table("By brand", [_col("Brand", "left"), _col(month_label(ctx.month)), _col(month_label(ctx.prior_month)),
                               _col("Change")], rows, intro=WHOLE_DOLLARS)


def build_monthly(ctx, brands):
    this = _all_nets(ctx, ctx.start, ctx.end)
    prior = _all_nets(ctx, *month_bounds(ctx.prior_month))
    total, prior_total = _split(this)[2], _split(prior)[2]
    label, prior_label = month_label(ctx.month), month_label(ctx.prior_month)
    # Beside the target columns a month has no room for its year on a phone; the title and the period line name it.
    heads = [name[:3] if ctx.extras.targets else name for name in (label, prior_label)]
    shown_months = [m for m, _, _, _ in ctx.months()[-MONTHLY_MONTHS:]]
    also = [x for x in (ctx.restated(KIND_MONTHLY, prior_total),) if x]
    provisional = ctx.provisional(shown_months)
    if provisional:
        also.append(_listed(NOT_FINAL, provisional))
    changed = ctx.changed_later(shown_months)
    if changed:
        also.append(_listed("Documents changed in AutoCount later and not in these figures: %s.", changed))
    also += ctx.source_facts(shown_months)
    months, (pairs, ranked) = _closed_months(ctx), _ranked_brands(ctx, brands)
    charts = [{"kind": "bars", "heading": "Last 12 months" if len(months) == MONTHLY_MONTHS else "Month by month",
               "rows": [_bar_row(month_label(m), split[2], "all" if m == ctx.month else "pale", money_short) for m, split in months]}]
    top = [b for b in ranked if pairs[b][0] > 0][:BOARD_BRANDS]
    if top:
        charts.append({"kind": "bars", "heading": "Top brands", "rows": [
            dict(_bar_row(ascii_text(brand_label(b), R["MAX_LABEL"]), pairs[b][0], "all", money_short), change=change_narrow(*pairs[b])) for b in top]})
    report = {
        "title": ctx.title("All channels", {"net": total, "documents": _all_documents(ctx)}, {"net": prior_total}),
        "status": STATUS,
        "period": ctx.period(),
        "board": _board(ctx, ctx.start.strftime("%B %Y"), month_bounds(ctx.prior_month)[0].strftime("%B"), this, prior, charts, also),
        "headline": "All channels net sales %s, %s on %s." % (money_sgd(total), change_cell(total, prior_total), prior_label),
        "kpis": _all_kpis(this, prior),
        "sections": [
            _channel_section(ctx, this, prior, *heads, "Month target"),
            _monthly_months_section(ctx, months),
            _brand_section(ctx, pairs, ranked),
        ] + _also(also, "Also this month"),
        "notes": [ctx.note(ctx.basis())],
    }
    return report, total


def report_lines(report):
    """The text-only fallback (`lines`): headline, KPIs, the first section and the notes."""
    out = [report["headline"]]
    for k in report["kpis"]:
        out.append("%s: %s%s" % (k["label"], k["value"], (" (%s)" % k["delta"]) if "delta" in k else ""))
    first = report["sections"][0]
    out.append("## %s" % first["heading"])
    labels = [c["label"] for c in first["columns"]]
    for row in first["rows"]:
        out.append("- " + "; ".join("%s %s" % (labels[i], v) if i else v for i, v in enumerate(row["cells"]) if v))
    for section in report["sections"][1:]:
        if section["kind"] == "bullets":
            out += ["## %s" % section["heading"]] if section["heading"] else []
            out += ["- " + r["cells"][0] for r in section["rows"]]
    out.append("## Notes")
    out += ["- " + n for n in report["notes"]]
    if "link" in report.get("board", {}):
        out.append("- %s: %s" % (HUB_WORDS, report["board"]["link"]))
    return [ascii_text(line, 300) for line in out][:40]


BUILDERS = {
    KIND_SHOPIFY: build_shopify,
    KIND_MG: lambda ctx: build_store(ctx, KIND_MG, "mg_pos", "MG store"),
    KIND_JBM: lambda ctx: build_store(ctx, KIND_JBM, "jbm_pos", "JBM store"),
    KIND_MARKETPLACE: build_marketplace,
    KIND_ALL: build_all,
}


def build_notices(snap, adjustment_codes, shown, kinds=DEFAULT_KINDS, extras=NO_EXTRAS):
    """[(kind, notice, net shown)] for `kinds`, in that (sending) order. Pure: no clock, no I/O."""
    ctx = ReportContext(snap, adjustment_codes, shown, extras)
    out = []
    for kind in kinds:
        report, net = BUILDERS[kind](ctx)
        out.append((kind, _notice(kind, "week:%s" % snap.week_end.isoformat(), report), net))
    return out


def build_monthly_notice(snap, month, brands, shown, extras=NO_EXTRAS):
    """(notice, net shown) of the monthly report. `brands` as read_brand_months gives them; `shown` is the net
    last month's email showed for the month before, or None. Pure."""
    report, net = build_monthly(MonthReportContext(snap, month, shown, extras), brands)
    return _notice(KIND_MONTHLY, "month:%s" % month, report), net


def _notice(kind, ref, report):
    # The subject tail is the report's title (decision 1A: the subject states the outcome), so the
    # sender's subject reads "[XB sales] Weekly sales <title>".
    return {"kind": kind, "ref": ref, "short": report["title"], "lines": report_lines(report), "report": report}


# --------------------------------------------------------------------------------------------- #
# Renderer contract check: a Python copy of xbReportProblem (n8n-workflows/shared/xb_email_render.js,
# block "report-check", with the table-first fields of email tables E1) and the sender's kind/ref/short/lines
# rules (docs/accounts_notice_email.md). The server PC task has no Node runtime; RendererParityTests in
# tests/test_sales_weekly.py pins this copy to the shared renderer.
# --------------------------------------------------------------------------------------------- #

R = {
    "KEYS": {"headline", "kpis", "next", "notes", "period", "sections", "status", "title"},
    "REQUIRED": {"headline", "kpis", "notes", "period", "sections", "title"},
    "KPI_KEYS": {"delta", "label", "note", "tone", "value"}, "KPI_REQUIRED": {"label", "tone", "value"},
    "SECTION_KEYS": {"columns", "heading", "intro", "kind", "rows"}, "SECTION_REQUIRED": {"columns", "heading", "kind", "rows"},
    "COLUMN_KEYS": {"align", "badge", "label"}, "COLUMN_REQUIRED": {"align", "label"},
    "ROW_KEYS": {"bar", "cells", "style", "sub", "tag", "tones"},
    "KINDS": ("table", "bullets"), "TONES": ("none", "pos", "neg"),
    "CELL_TONES": ("none", "pos", "neg", "muted", "warn"),
    "STYLES": ("none", "item", "muted", "total", "band_red", "band_amber", "band_navy"), "ALIGNS": ("left", "right"),
    "STATUSES": ("FAIL", "WARN", "OK", "TO DO", "INFO"),
    "BADGES": ("FAIL", "WARN", "OK", "TO DO", "INFO", "CHECK", "WAITING"),
    "MAX_KPIS": 4, "MAX_SECTIONS": 6, "MAX_COLUMNS": 6, "MAX_ROWS": 25, "MAX_NOTES": 4, "MAX_NOTES_STATUS": 2,
    "MAX_TEXT": 200, "MAX_CELL": 120, "MAX_LABEL": 60, "MAX_TAG": 40, "MAX_JSON": 60000,
}
DELTA_RE = re.compile(r"^[+=-][\x20-\x7E]{0,39}$")
ASCII_RE = re.compile(r"^[\x20-\x7E]*$")
REF_RE = re.compile(r"^[A-Za-z0-9_:.+-]{1,80}$")


def _text_ok(v, limit, need_text):
    return isinstance(v, str) and ASCII_RE.fullmatch(v) is not None and len(v) <= limit and (not need_text or v.strip() != "")


def report_problem(report):
    """'' when the report fits the tier 2 contract, else the renderer's code."""
    try:
        size = len(json.dumps(report, separators=(",", ":"), ensure_ascii=False))
    except (TypeError, ValueError):
        return "NOTICE_REPORT_TYPE"
    if not isinstance(report, dict):
        return "NOTICE_REPORT_TYPE"
    if size > R["MAX_JSON"]:
        return "NOTICE_REPORT_LIMIT"
    if not set(report) <= R["KEYS"] or not R["REQUIRED"] <= set(report):
        return "NOTICE_REPORT_KEYS"
    if not all(isinstance(report[k], str) for k in ("title", "period", "headline", "status", "next") if k in report):
        return "NOTICE_REPORT_TYPE"
    if not (_text_ok(report["title"], R["MAX_TEXT"], True) and _text_ok(report["period"], R["MAX_TEXT"], False)
            and _text_ok(report["headline"], R["MAX_TEXT"], True)
            and ("next" not in report or _text_ok(report["next"], R["MAX_TEXT"], True))):
        return "NOTICE_REPORT_TEXT"
    # A report with a status is table-first: at most 2 notes (small print) and headings may be blank.
    table_first = "status" in report
    if table_first and report["status"] not in R["STATUSES"]:
        return "NOTICE_REPORT_VALUE"
    if not all(isinstance(report[k], list) for k in ("kpis", "sections", "notes")):
        return "NOTICE_REPORT_TYPE"
    if (len(report["kpis"]) > R["MAX_KPIS"] or not 1 <= len(report["sections"]) <= R["MAX_SECTIONS"]
            or len(report["notes"]) > R["MAX_NOTES_STATUS" if table_first else "MAX_NOTES"]):
        return "NOTICE_REPORT_LIMIT"
    for kpi in report["kpis"]:
        if not isinstance(kpi, dict):
            return "NOTICE_REPORT_TYPE"
        if not set(kpi) <= R["KPI_KEYS"] or not R["KPI_REQUIRED"] <= set(kpi):
            return "NOTICE_REPORT_KEYS"
        if not all(isinstance(v, str) for v in kpi.values()):
            return "NOTICE_REPORT_TYPE"
        if not (_text_ok(kpi["label"], R["MAX_LABEL"], True) and _text_ok(kpi["value"], R["MAX_LABEL"], True)):
            return "NOTICE_REPORT_TEXT"
        if "note" in kpi and not _text_ok(kpi["note"], R["MAX_CELL"], True):
            return "NOTICE_REPORT_TEXT"
        if kpi["tone"] not in R["TONES"] or ("delta" in kpi and not DELTA_RE.fullmatch(kpi["delta"])):
            return "NOTICE_REPORT_VALUE"
    for note in report["notes"]:
        if not isinstance(note, str):
            return "NOTICE_REPORT_TYPE"
        if not _text_ok(note, R["MAX_TEXT"], True):
            return "NOTICE_REPORT_TEXT"
    for section in report["sections"]:
        if not isinstance(section, dict):
            return "NOTICE_REPORT_TYPE"
        if not set(section) <= R["SECTION_KEYS"] or not R["SECTION_REQUIRED"] <= set(section):
            return "NOTICE_REPORT_KEYS"
        if not isinstance(section["heading"], str) or not isinstance(section["kind"], str) or (
                "intro" in section and not isinstance(section["intro"], str)):
            return "NOTICE_REPORT_TYPE"
        if not _text_ok(section["heading"], R["MAX_CELL"], not table_first):
            return "NOTICE_REPORT_TEXT"
        if "intro" in section and not _text_ok(section["intro"], R["MAX_TEXT"], True):
            return "NOTICE_REPORT_TEXT"
        if section["kind"] not in R["KINDS"]:
            return "NOTICE_REPORT_VALUE"
        if not isinstance(section["columns"], list) or not isinstance(section["rows"], list):
            return "NOTICE_REPORT_TYPE"
        if len(section["columns"]) > R["MAX_COLUMNS"] or not 1 <= len(section["rows"]) <= R["MAX_ROWS"]:
            return "NOTICE_REPORT_LIMIT"
        width = len(section["columns"]) if section["kind"] == "table" else 1
        if (width < 1) if section["kind"] == "table" else (len(section["columns"]) != 0):
            return "NOTICE_REPORT_VALUE"
        for column in section["columns"]:
            if not isinstance(column, dict):
                return "NOTICE_REPORT_TYPE"
            if not set(column) <= R["COLUMN_KEYS"] or not R["COLUMN_REQUIRED"] <= set(column):
                return "NOTICE_REPORT_KEYS"
            if (not isinstance(column["label"], str) or not isinstance(column["align"], str)
                    or ("badge" in column and not isinstance(column["badge"], bool))):
                return "NOTICE_REPORT_TYPE"
            if not _text_ok(column["label"], R["MAX_LABEL"], True):
                return "NOTICE_REPORT_TEXT"
            if column["align"] not in R["ALIGNS"]:
                return "NOTICE_REPORT_VALUE"
        for row in section["rows"]:
            if not isinstance(row, dict):
                return "NOTICE_REPORT_TYPE"
            if not set(row) <= R["ROW_KEYS"] or "cells" not in row:
                return "NOTICE_REPORT_KEYS"
            if not isinstance(row["cells"], list) or ("tones" in row and not isinstance(row["tones"], list)):
                return "NOTICE_REPORT_TYPE"
            if not all(isinstance(c, str) for c in row["cells"]):
                return "NOTICE_REPORT_TYPE"
            if any(k in row and not isinstance(row[k], str) for k in ("sub", "tag", "style")):
                return "NOTICE_REPORT_TYPE"
            if "bar" in row and (isinstance(row["bar"], bool) or not isinstance(row["bar"], (int, float))):
                return "NOTICE_REPORT_TYPE"
            if len(row["cells"]) != width:
                return "NOTICE_REPORT_VALUE"
            if not all(_text_ok(c, R["MAX_CELL"], False) for c in row["cells"]) or row["cells"][0].strip() == "":
                return "NOTICE_REPORT_TEXT"
            if "sub" in row and not _text_ok(row["sub"], R["MAX_TEXT"], True):
                return "NOTICE_REPORT_TEXT"
            if "tag" in row and not _text_ok(row["tag"], R["MAX_TAG"], True):
                return "NOTICE_REPORT_TEXT"
            if "style" in row and row["style"] not in R["STYLES"]:
                return "NOTICE_REPORT_VALUE"
            if "bar" in row and (not isinstance(row["bar"], int) or not 0 <= row["bar"] <= 100 or section["kind"] != "table"):
                return "NOTICE_REPORT_VALUE"
            if "tones" in row and (len(row["tones"]) != width or not all(t in R["CELL_TONES"] for t in row["tones"])):
                return "NOTICE_REPORT_VALUE"
            # A badge column holds status words only (or nothing).
            if any(c.get("badge") is True and row["cells"][i] not in ("",) + R["BADGES"]
                   for i, c in enumerate(section["columns"])):
                return "NOTICE_REPORT_VALUE"
    return ""


# `board`, the drawing of an All channels email: a Python copy of XB_BOARD and xbBoardProblem (block "board-check" of the shared
# renderer), pinned by RendererParityTests. A shape names its keys ("?": may be left out) and what stands there: a word of
# BOARD_LEAVES, another shape, or [shape or word, fewest, most] for a list. A chart's shape goes by its kind.
BOARD_SHAPES = {
    "board": {"name": "label", "total": "total", "charts": ["chart", 1, 4], "notes": ["line", 1, 6], "link?": "link"},
    "total": {"amount": "label", "change": "label", "against": "label", "target?": "target", "missing?": "line"},
    "target": {"amount": "label", "share": "percent"},
    "chart targets": {"kind": "label", "heading": "label", "rows": ["channel", 1, 6]},
    "chart split": {"kind": "label", "heading": "label", "rows": ["slice", 1, 6]},
    "chart columns": {"kind": "label", "heading": "label", "key": ["key", 1, 3], "rows": ["column", 1, 8]},
    "chart bars": {"kind": "label", "heading": "label", "rows": ["bar", 1, 12]},
    "channel": {"name": "label", "amount": "label", "change": "label", "parts": ["part", 1, 2], "target?": "target",
                "missing?": "line", "tag?": "label"},
    "part": {"colour": "colour", "value": "whole"},
    "slice": {"name": "label", "colour": "colour", "value": "whole", "share?": "label"},
    "key": {"name": "label", "colour": "colour"},
    "column": {"name": "label", "figure": "label", "parts": ["whole", 1, 3]},
    "bar": {"name": "label", "figure": "label", "value": "whole", "colour": "colour", "change?": "label", "tag?": "label"},
}
BOARD_COLOURS = ("mg", "jbm", "shopify", "shopee", "lazada", "other", "all", "pale")
BOARD_PERCENT_RE = re.compile(r">999%|<-999%|-?[0-9]{1,3}\.[0-9]%")
BOARD_MAX_WHOLE = 10 ** 9
BOARD_TEXT = {"label": R["MAX_LABEL"], "line": R["MAX_TEXT"]}


def board_problem(value, shape="board"):
    """'' when the drawing fits BOARD_SHAPES, else the same codes as report_problem."""
    if isinstance(shape, list):
        of, fewest, most = shape
        if not isinstance(value, list):
            return "NOTICE_REPORT_TYPE"
        if not fewest <= len(value) <= most:
            return "NOTICE_REPORT_LIMIT"
        return next(filter(None, (board_problem(v, of) for v in value)), "")
    if shape == "whole":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "NOTICE_REPORT_TYPE"
        return "" if abs(value) <= BOARD_MAX_WHOLE and value == int(value) else "NOTICE_REPORT_VALUE"
    if shape in BOARD_TEXT or shape in ("percent", "colour", "link"):
        if not isinstance(value, str):
            return "NOTICE_REPORT_TYPE"
        if shape in BOARD_TEXT:
            return "" if _text_ok(value, BOARD_TEXT[shape], True) else "NOTICE_REPORT_TEXT"
        good = value in BOARD_COLOURS if shape == "colour" else (HUB_PAGE_RE if shape == "link" else BOARD_PERCENT_RE).fullmatch(value)
        return "" if good else "NOTICE_REPORT_VALUE"
    if not isinstance(value, dict):
        return "NOTICE_REPORT_TYPE"
    if shape == "chart":
        if not isinstance(value.get("kind"), str):
            return "NOTICE_REPORT_KEYS" if "kind" not in value else "NOTICE_REPORT_TYPE"
        shape = "chart " + value["kind"]
        if shape not in BOARD_SHAPES:
            return "NOTICE_REPORT_VALUE"
    keys = {name.rstrip("?"): of for name, of in BOARD_SHAPES[shape].items()}
    if not set(value) <= set(keys) or any(name not in value for name in BOARD_SHAPES[shape] if not name.endswith("?")):
        return "NOTICE_REPORT_KEYS"
    for name, of in keys.items():
        problem = board_problem(value[name], of) if name in value else ""
        if problem:
            return problem
    # A target or the reason why there is none, never both.
    if "target" in value and "missing" in value:
        return "NOTICE_REPORT_VALUE"
    if shape == "chart columns" and any(len(row["parts"]) != len(value["key"]) for row in value["rows"]):
        return "NOTICE_REPORT_VALUE"
    return ""


def notice_report_problem(report):
    """report_problem, for a report that may also hold a `board`: an older sender refuses that key, and so the email."""
    if not isinstance(report, dict) or "board" not in report:
        return report_problem(report)
    return report_problem({k: v for k, v in report.items() if k != "board"}) or board_problem(report["board"])


def notice_problem(notice, kinds=KINDS + (KIND_MONTHLY,)):
    """'' when the notice fits the sender's input rules, else a closed code."""
    if set(notice) != {"kind", "ref", "short", "lines", "report"}:
        return "NOTICE_KEYS"
    if notice["kind"] not in kinds:
        return "NOTICE_KIND"
    if not isinstance(notice["ref"], str) or not REF_RE.fullmatch(notice["ref"]):
        return "NOTICE_REF"
    if not _text_ok(notice["short"], 100, True) or len(notice["short"]) < 1:
        return "NOTICE_SHORT"
    lines = notice["lines"]
    if (not isinstance(lines, list) or not 1 <= len(lines) <= 40
            or not all(_text_ok(l, 300, False) for l in lines) or len("\n".join(lines)) > 6000):
        return "NOTICE_LINES"
    return notice_report_problem(notice["report"])


# --------------------------------------------------------------------------------------------- #
# Posting (loopback only, Header Auth secret from Windows Credential Manager)
# --------------------------------------------------------------------------------------------- #

class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - urllib hook
        return None


def post_event(url, headers, body, timeout):
    """POST once: no proxy, no redirect, no retry. Returns the HTTP status; raises OSError when
    there is no answer. The response body is never read."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RefuseRedirect())
    request = urllib.request.Request(url, data=body, method="POST", headers=dict(headers))
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code
    with response:
        return response.status


class CredentialUnavailable(Exception):
    pass


def read_credential_secret(target):
    """The generic credential's secret from Windows Credential Manager (CredReadW). Only the value
    is returned; it is never printed, logged or written."""
    if os.name != "nt":
        raise CredentialUnavailable()
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME), ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    cred_read = advapi32.CredReadW
    cred_read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
    cred_read.restype = wintypes.BOOL
    cred_free = advapi32.CredFree
    cred_free.argtypes = [ctypes.c_void_p]
    pointer = ctypes.POINTER(CREDENTIALW)()
    if not cred_read(target, 1, 0, ctypes.byref(pointer)):  # 1: CRED_TYPE_GENERIC
        raise CredentialUnavailable()
    try:
        blob = ctypes.string_at(pointer.contents.CredentialBlob, pointer.contents.CredentialBlobSize)
    finally:
        cred_free(pointer)
    try:
        secret = blob.decode("utf-16-le")
    except UnicodeDecodeError:
        raise CredentialUnavailable() from None
    if not secret:
        raise CredentialUnavailable()
    return secret


def post_result(send, event, user_agent, *, poster=post_event, cred_reader=read_credential_secret):
    """POST one event with the `send` settings: 'posted' or a closed failure code. Never raises."""
    try:
        secret = cred_reader(send["secret_credential_target"])
    except Exception:  # noqa: BLE001 - any credential failure is one closed code
        return "secret_unavailable"
    headers = {"Content-Type": "application/json", "User-Agent": user_agent, send["auth_header_name"]: secret}
    body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode("ascii")
    try:
        status = poster(send["webhook_url"], headers, body, send["timeout_seconds"])
    except OSError:
        return "no_answer"
    except Exception:  # noqa: BLE001 - never fail the task over the POST
        return "post_error"
    return "posted" if isinstance(status, int) and 200 <= status < 300 else "http_status"


# On Windows another process (a sync client, the virus scanner, the search indexer) can hold a file
# for a moment, and os.replace onto it then fails with PermissionError. Retry a few times, 1.5 s in all.
REPLACE_TRIES = 5
REPLACE_WAIT_SECONDS = (0.1, 0.2, 0.4, 0.8)


def _replace_retrying(temp, path):
    """os.replace, retried only on PermissionError; the last failure (or any other error) raises."""
    for wait in REPLACE_WAIT_SECONDS[:REPLACE_TRIES - 1]:
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            _sleep(wait)
    os.replace(temp, path)


def _write_json_atomic(path, value):
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=".sales_weekly_", suffix=".tmp", dir=str(folder))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=1, sort_keys=True)
            stream.write("\n")
        _replace_retrying(temp, str(path))
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------------------------- #
# The run: owner of the state file, the record and the posts
# --------------------------------------------------------------------------------------------- #

class StateUnreadable(Exception):
    pass


class WeeklyEdition:
    """The report of the week to `week_end`: its place in the state file, its event fields and its build."""

    bucket, kept = "weeks", STATE_WEEKS_KEPT
    schema, name, field, run_prefix = EVENT_SCHEMA, "sales_weekly", "week_end", "sw"

    def __init__(self, settings, week_end):
        self.settings = settings
        self.week_end = week_end
        self.key = week_end.isoformat()
        self.kinds = settings["kinds"]

    def build(self, snap, state, extras):
        """[(kind, notice, net shown)] or Hold."""
        prior = state["weeks"].get((self.week_end - timedelta(days=7)).isoformat(), {}).get("sent", {})
        shown = {kind: _shown(prior, kind) for kind in KINDS}
        return build_notices(snap, self.settings["shopify_adjustment_item_codes"], shown, self.kinds, extras)


class MonthlyEdition:
    """The report of one closed month (YYYY-MM), with the checks only it needs."""

    bucket, kept = "months", STATE_MONTHS_KEPT
    schema, name, field, run_prefix = MONTHLY_EVENT_SCHEMA, "sales_monthly", "month", "sm"
    kinds = (KIND_MONTHLY,)

    def __init__(self, settings, month):
        self.settings = settings
        self.key = month
        self.prior = month_before(month_bounds(month)[0])

    def build(self, snap, state, extras):
        if snap.as_of.date() <= month_bounds(self.key)[1]:
            raise Hold(HOLD_STALE, "files")  # read before the month ended
        if not {self.key, self.prior} <= set(snap.feed_months):
            raise Hold(HOLD_FILES_MISSING, "files")  # a month nothing tied to the feed
        brands = read_brand_months(self.settings, snap, (self.prior, self.key), extras.market)
        shown = _shown(state.get("months", {}).get(self.prior, {}).get("sent", {}), KIND_MONTHLY)
        notice, net = build_monthly_notice(snap, self.key, brands, shown, extras)
        return [(KIND_MONTHLY, notice, net)]


def _shown(sent, kind):
    """The net an earlier email showed (from the state file), or None."""
    return to_decimal(str(sent[kind].get("net"))) if kind in sent else None


class SalesWeeklyRun:
    """One scheduled (or by-hand) run. Owns the state file (what was sent or alerted per week and month), the
    records and the POSTs. It reads and checks the files once, then for the weekly report and, when due, the
    monthly one: build, post each unsent kind, mark it sent only after a 2xx answer, save the state after every
    accepted POST. With `month` it does only that month's report, due or not."""

    def __init__(self, settings, now, *, reader=read_snapshot, poster=post_event,
                 cred_reader=read_credential_secret, targets_fetcher=fetch_answer, run_id=None, month=None):
        self.settings = settings
        self.now = now  # local Singapore time, no zone
        self.reader = reader
        self.poster = poster
        self.cred_reader = cred_reader
        self.targets_fetcher = targets_fetcher
        self.run_id = run_id or "sw-%s-%s" % (now.strftime("%Y%m%dT%H%M%S"), uuid.uuid4().hex[:6])
        self.week_end = last_sunday(now.date())
        self.record_dir = Path(settings["record_dir"])
        self._read = None  # (Snapshot or None, Hold or None) once read
        self._extras = None  # Extras once read
        self.weekly = WeeklyEdition(settings, self.week_end)
        if month:
            self.editions = [MonthlyEdition(settings, month)]
        else:
            due = monthly_due(now.date(), settings["monthly_from_day"])
            self.editions = [self.weekly] + ([MonthlyEdition(settings, due)] if due else [])

    # -- state ------------------------------------------------------------------------------
    def load_state(self):
        path = self.record_dir / STATE_FILE
        if not path.exists():
            return {"schema": STATE_SCHEMA, "weeks": {}}
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise StateUnreadable() from None
        if not isinstance(state, dict) or state.get("schema") != STATE_SCHEMA:
            raise StateUnreadable()
        # `months` is absent in a file from before the monthly report.
        for slots in (state.get("weeks"), state.get("months", {})):
            if not isinstance(slots, dict) or not all(
                    isinstance(slot, dict) and isinstance(slot.get("sent"), dict)
                    and isinstance(slot.get("held_posted"), list) for slot in slots.values()):
                raise StateUnreadable()
        return state

    def save_state(self, state):
        for edition in (WeeklyEdition, MonthlyEdition):
            slots = state.get(edition.bucket, {})
            for old in sorted(slots)[:-edition.kept]:
                del slots[old]
        _write_json_atomic(self.record_dir / STATE_FILE, state)

    # -- events -----------------------------------------------------------------------------
    def event(self, outcome, notices=(), hold=None, edition=None):
        edition = edition or self.weekly
        return {
            # One run id for the whole run; its first two letters name the report.
            "schema": edition.schema, "event": edition.name, "run_id": edition.run_prefix + self.run_id[2:],
            edition.field: edition.key, "outcome": outcome,
            "hold_code": hold.code if hold else None, "held_channel": hold.channel if hold else None,
            "notices": list(notices),
        }

    def final_attempt(self):
        cutoff = datetime.combine(self.week_end + timedelta(days=1), time(self.settings["final_attempt_hour"], 0))
        return self.now >= cutoff

    def post(self, event):
        return post_result(self.settings["send"], event, USER_AGENT, poster=self.poster, cred_reader=self.cred_reader)

    # -- verdict ----------------------------------------------------------------------------
    def snapshot(self):
        """The checked files, read once for the whole run; the same Hold again when the read failed."""
        if self._read is None:
            try:
                self._read = (self.reader(self.settings, self.now), None)
            except Hold as hold:
                self._read = (None, hold)
        snap, hold = self._read
        if hold:
            raise hold
        return snap

    def extras(self, snap):
        """The optional sources, read once for the whole run and only when a report is being built."""
        if self._extras is None:
            hook, market = self.settings["targets"], (None, None)
            targets = read_targets(hook, self.run_id, self.now, fetcher=self.targets_fetcher,
                                   cred_reader=self.cred_reader) if hook else None
            if self.settings["marketplace_from_sitegiant"]:
                market = read_market(self.settings, snap)
            self._extras = Extras(targets, *market, self.settings["hub_page"])
        return self._extras

    def with_sources(self, summary):
        """`summary` (or a record) with the words of the optional sources, when there are any."""
        words = self._extras.words() if self._extras else None
        return dict(summary, sources=words) if words else summary

    def verdict(self, edition, state):
        """(notices, hold): the edition's checked notices, or None and the Hold."""
        try:
            snap = self.snapshot()
            built = edition.build(snap, state, self.extras(snap))
        except Hold as hold:
            return None, hold
        for kind, notice, _ in built:
            if notice_problem(notice):
                return None, Hold(HOLD_REPORT_INVALID, "report")
        return built, None

    def _join(self, results):
        """One summary for the run: the first report's, with the monthly one inside it when both ran."""
        summary = self.with_sources(results[0])
        if len(results) > 1:
            summary["monthly"] = results[1]
        return summary

    def check(self):
        """Read and check only: no POST, no state or record write. Returns the summary and the first report's
        event (None when held)."""
        try:
            state, unreadable = self.load_state(), None
        except StateUnreadable:
            state, unreadable = None, Hold(HOLD_UNREADABLE, "state")
        results, events = [], []
        for edition in self.editions:
            built, hold = (None, unreadable) if unreadable else self.verdict(edition, state)
            results.append({edition.field: edition.key, "outcome": "held" if hold else "send",
                            "hold_code": hold.code if hold else None, "held_channel": hold.channel if hold else None,
                            "notices": [{"kind": k, "ref": n["ref"], "short": n["short"]} for k, n, _ in built or ()]})
            events.append(None if hold else self.event("send", [n for _, n, _ in built], edition=edition))
        return self._join(results), events[0]

    def run(self):
        """(exit code, summary). The summary carries codes and kinds only, never figures."""
        try:
            state = self.load_state()
        except StateUnreadable:
            # Never overwrite a state file we cannot read: it may hold what was already sent. One alert covers
            # the run, as the monthly report would only repeat it.
            edition, hold = self.editions[0], Hold(HOLD_UNREADABLE, "state")
            summary = self._summary(edition)
            summary.update(outcome="held", hold_code=hold.code, held_channel=hold.channel)
            if self.final_attempt() and self.settings["send"]["enabled"]:
                result = self.post(self.event("held", hold=hold, edition=edition))
                summary["held_post"] = result
                return (EXIT_OK if result == "posted" else EXIT_POST_FAILED), summary
            return EXIT_OK, summary
        done = [self.deliver(edition, state) for edition in self.editions]
        return max(code for code, _ in done), self._join([summary for _, summary in done])

    def _summary(self, edition):
        return {edition.field: edition.key, "outcome": None, "hold_code": None, "held_channel": None,
                "sent": [], "failed": [], "final_attempt": self.final_attempt()}

    def deliver(self, edition, state):
        """Build and post one report: (exit code, summary)."""
        summary = self._summary(edition)
        slot = state.get(edition.bucket, {}).get(edition.key) or {"sent": {}, "held_posted": []}
        if all(kind in slot["sent"] for kind in edition.kinds):
            summary["outcome"] = "already_sent"
            return EXIT_OK, summary
        state.setdefault(edition.bucket, {})[edition.key] = slot

        built, hold = self.verdict(edition, state)
        record = {"schema": RECORD_SCHEMA, edition.field: edition.key, "run_id": self.run_id,
                  "run_at": self.now.isoformat(), "outcome": None, "hold_code": None, "held_channel": None,
                  "posts": [], "notices": []}
        exit_code = EXIT_OK
        if hold:
            summary.update(outcome="held", hold_code=hold.code, held_channel=hold.channel)
            record.update(outcome="held", hold_code=hold.code, held_channel=hold.channel)
            if self.final_attempt() and self.settings["send"]["enabled"] and hold.code not in slot["held_posted"]:
                result = self.post(self.event("held", hold=hold, edition=edition))
                record["posts"].append({"post": "held", "result": result})
                summary["held_post"] = result
                if result == "posted":
                    slot["held_posted"].append(hold.code)
                else:
                    exit_code = EXIT_POST_FAILED
            if hold.code == HOLD_REPORT_INVALID:
                exit_code = EXIT_POST_FAILED
        else:
            summary["outcome"] = "send"
            record.update(outcome="send", notices=[n for _, n, _ in built])
            for kind, notice, net in built:
                if kind in slot["sent"]:
                    continue
                if not self.settings["send"]["enabled"]:
                    record["posts"].append({"post": kind, "result": "send_disabled"})
                    continue
                result = self.post(self.event("send", [notice], edition=edition))
                record["posts"].append({"post": kind, "result": result})
                if result == "posted":
                    slot["sent"][kind] = {"at": self.now.isoformat(), "net": str(cents(net))}
                    summary["sent"].append(kind)
                    self.save_state(state)
                else:
                    summary["failed"].append(kind)
                    exit_code = EXIT_POST_FAILED
        self.save_state(state)
        _write_json_atomic(self.record_dir / ("%s_%s.json" % (edition.name, edition.key)), self.with_sources(record))
        return exit_code, summary


# --------------------------------------------------------------------------------------------- #
# Offline Shopify reconciliation (addendum section 4): AutoCount (S2) against Shopify's own orders
# and, optionally, the Apps Script weekly figures. Private output only.
# --------------------------------------------------------------------------------------------- #

class ReconInputError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


ORDERS_TOP = {"schema", "week_end", "orders"}
ORDER_REQUIRED = {"name", "created_at_sgt", "subtotal", "total_tax", "shipping"}
ORDER_OPTIONAL = {"cancelled", "edited", "refunds"}
REFUND_KEYS = {"created_at_sgt", "amount"}
SCRIPT_FIGURES = ("orders", "gross_sales", "discounts", "refunds", "net_sales", "shipping", "net_receipts")
ORDER_NAME_RE = re.compile(r"^#?[A-Za-z0-9-]{1,30}$")
MONEY_RE = re.compile(r"^-?\d{1,9}(\.\d{1,2})?$")
TOL = Decimal("0.05")
BUCKETS = {
    "R1": "Refund counted twice in AutoCount (invoice adjustment + credit note, same amount)",
    "R2": "Refund or credit-note timing (refund and credit note in different weeks)",
    "R3": "Order edited after creation (invoice holds the edited order)",
    "R5": "Zero-rated order (Shopify tax 0)",
    "R6": "Cancelled before invoicing (never in AutoCount)",
    "R8": "Rounding (cents)",
    "U": "Unexplained",
}


def _recon_money(value, code):
    if isinstance(value, bool):
        raise ReconInputError(code)
    if isinstance(value, (int, float)):
        value = repr(value) if isinstance(value, float) else str(value)
    if not isinstance(value, str) or not MONEY_RE.fullmatch(value):
        raise ReconInputError(code)
    return Decimal(value)


def _recon_day(value, code):
    if not isinstance(value, str):
        raise ReconInputError(code)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ReconInputError(code) from None
    if parsed.tzinfo is not None:
        raise ReconInputError(code)
    return parsed.date()


def parse_shopify_orders(raw, week_end):
    """Default-deny reader: exact keys at every level, so no customer field can come in."""
    if not isinstance(raw, dict) or set(raw) != ORDERS_TOP or raw["schema"] != RECON_ORDERS_SCHEMA:
        raise ReconInputError("recon_input_keys")
    if raw["week_end"] != week_end.isoformat() or not isinstance(raw["orders"], list):
        raise ReconInputError("recon_input_week")
    orders = {}
    for o in raw["orders"]:
        if not isinstance(o, dict) or not ORDER_REQUIRED <= set(o) or not set(o) <= ORDER_REQUIRED | ORDER_OPTIONAL:
            raise ReconInputError("recon_input_keys")
        name = o["name"]
        if not isinstance(name, str) or not ORDER_NAME_RE.fullmatch(name) or name in orders:
            raise ReconInputError("recon_input_order_name")
        for flag in ("cancelled", "edited"):
            if flag in o and not isinstance(o[flag], bool):
                raise ReconInputError("recon_input_flag")
        refunds = o.get("refunds", [])
        if not isinstance(refunds, list):
            raise ReconInputError("recon_input_keys")
        parsed_refunds = []
        for r in refunds:
            if not isinstance(r, dict) or set(r) != REFUND_KEYS:
                raise ReconInputError("recon_input_keys")
            parsed_refunds.append((_recon_day(r["created_at_sgt"], "recon_input_date"),
                                   _recon_money(r["amount"], "recon_input_money")))
        orders[name] = {
            "created": _recon_day(o["created_at_sgt"], "recon_input_date"),
            "subtotal": _recon_money(o["subtotal"], "recon_input_money"),
            "tax": _recon_money(o["total_tax"], "recon_input_money"),
            "shipping": _recon_money(o["shipping"], "recon_input_money"),
            "cancelled": o.get("cancelled", False), "edited": o.get("edited", False), "refunds": parsed_refunds,
        }
    return orders


def parse_apps_script(raw, week_end):
    if (not isinstance(raw, dict) or not {"schema", "week_end"} <= set(raw)
            or not set(raw) <= {"schema", "week_end"} | set(SCRIPT_FIGURES) or raw["schema"] != RECON_SCRIPT_SCHEMA):
        raise ReconInputError("recon_script_keys")
    if raw["week_end"] != week_end.isoformat():
        raise ReconInputError("recon_script_week")
    return {k: _recon_money(raw[k], "recon_script_money") for k in SCRIPT_FIGURES if k in raw}


def _ex(amount, tax):
    return amount if tax == 0 else cents(amount / GST)


def reconcile(lines, orders, week_end, adjustment_codes, script=None):
    """Week-level and per-order reconciliation. Every AutoCount - Shopify difference lands in one
    bucket; the buckets add up to the whole difference by construction."""
    start = week_start(week_end)
    in_week = [l for l in lines if start <= l.doc_date <= week_end]
    core, adj, cn_week = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
    cn_any, adj_any, cn_dates = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO), defaultdict(set)
    invoiced_any = set()
    for l in lines:
        if l.doc_type == "CN":
            cn_any[l.mp_order_id] += l.subtotal
            cn_dates[l.mp_order_id].add(l.doc_date)
        else:
            invoiced_any.add(l.mp_order_id)
            if l.kind == "discount" and l.item_code in adjustment_codes:
                adj_any[l.mp_order_id] += l.subtotal
    for l in in_week:
        if l.doc_type == "CN":
            cn_week[l.mp_order_id] += l.subtotal
        elif l.kind == "discount" and l.item_code in adjustment_codes:
            adj[l.mp_order_id] += l.subtotal
        else:
            core[l.mp_order_id] += l.subtotal
    ac_invoiced = {o for o in core if o and core[o] > 0}
    # R6: cancelled in Shopify and never invoiced in any month read. Its sale and its refund both land in R6.
    r6 = {n for n, o in orders.items() if o["cancelled"] and n not in invoiced_any}
    # A cancelled order counts only if it was paid (has a refund): the refund then nets it out, as on the
    # AutoCount side (invoice + credit note). A cancelled order with no refund was never a sale.
    sh_week = {n: o for n, o in orders.items() if start <= o["created"] <= week_end
               and (not o["cancelled"] or any(amount != 0 for _, amount in o["refunds"]))}
    sh_order = {n: _ex(o["subtotal"] + o["shipping"], o["tax"]) for n, o in sh_week.items()}
    sh_ref = {}
    for n, o in orders.items():
        for day, amount in o["refunds"]:
            if start <= day <= week_end:
                sh_ref[n] = sh_ref.get(n, ZERO) + _ex(amount, o["tax"])
    components = []

    def add(order, part, bucket, amount, note=""):
        if amount != 0 or bucket != "match":
            components.append({"order": order, "part": part, "bucket": bucket, "amount": amount, "note": note})

    core, adj, cn_week = dict(core), dict(adj), dict(cn_week)  # plain dicts: membership tests below stay true
    for order in sorted(set(core) | set(sh_week) | set(adj)):
        if order == "":
            add("(no order ref)", "invoice", "U", core.get(order, ZERO) + adj.get(order, ZERO),
                "AutoCount lines without an order name")
            continue
        diff = core.get(order, ZERO) - sh_order.get(order, ZERO)
        if order in sh_week and order in core:
            if abs(diff) <= TOL:
                add(order, "invoice", "R8" if diff else "match", diff)
            elif sh_week[order]["tax"] == 0:
                add(order, "invoice", "R5", diff, "Shopify tax 0; AutoCount divides by 1.09")
            elif sh_week[order]["edited"]:
                add(order, "invoice", "R3", diff)
            else:
                add(order, "invoice", "U", diff, "invoice differs from the Shopify order")
        elif order in sh_week and order in r6:
            # Only the part Shopify refunded (in any week) pairs off with its refund as R6. A part Shopify
            # kept (for example a cancellation fee) never reached AutoCount, so it is unexplained.
            refunded = sum((_ex(amount, sh_week[order]["tax"]) for _, amount in sh_week[order]["refunds"]), ZERO)
            if abs(diff + refunded) <= TOL:
                add(order, "invoice", "R6", diff, "cancelled in Shopify before invoicing")
            else:
                add(order, "invoice", "R6", -refunded, "cancelled in Shopify before invoicing (refunded part)")
                add(order, "invoice", "U", diff + refunded, "kept by Shopify after cancelling, never in AutoCount")
        elif order in sh_week:
            note = "invoiced in another week" if order in invoiced_any else "no AutoCount invoice yet"
            add(order, "invoice", "U", diff, note)
        elif order in core:
            o = orders.get(order)
            note = ("cancelled in Shopify" if o and o["cancelled"] else
                    "order created in another week" if o else "order not in the Shopify file")
            add(order, "invoice", "U", diff, note)
        if adj.get(order):
            matched = cn_any[order] != 0 and abs(abs(adj[order]) - abs(cn_any[order])) <= TOL
            add(order, "adjustment", "R1" if matched else "R3", adj[order],
                "credit note for the same amount" if matched else "invoice adjustment without a matching credit note")
    for order in sorted(set(cn_week) | set(sh_ref)):
        diff = cn_week.get(order, ZERO) + sh_ref.get(order, ZERO)
        if order in cn_week and order in sh_ref:
            add(order, "refund", "R8" if abs(diff) <= TOL and diff else ("match" if not diff else "U"), diff,
                "" if abs(diff) <= TOL else "credit note differs from the Shopify refund")
        elif order in sh_ref and order in r6:
            add(order, "refund", "R6", diff, "refund of an order cancelled before invoicing")
        elif order in sh_ref:
            later = sorted(d for d in cn_dates[order] if d > week_end)
            add(order, "refund", "R2", diff, "credit note on %s" % later[0].isoformat() if later else "no credit note yet")
        else:
            refunded = any(d < start or d > week_end for d, _ in orders.get(order, {}).get("refunds", []))
            add(order, "refund", "R2" if refunded else "U", diff,
                "Shopify refund in another week" if refunded else "credit note without a Shopify refund")

    ac_total = sum((l.subtotal for l in in_week), ZERO)
    sh_total = sum(sh_order.values(), ZERO) - sum(sh_ref.values(), ZERO)
    buckets = defaultdict(lambda: ZERO)
    for c in components:
        if c["bucket"] != "match":
            buckets[c["bucket"]] += c["amount"]
    unexplained = buckets.get("U", ZERO)
    limit = max(Decimal("10"), cents(abs(sh_total) * Decimal("0.005")))
    missing = sorted(set(sh_week) - ac_invoiced - r6)
    extra = sorted(ac_invoiced - set(sh_week))
    result = {
        "week_end": week_end.isoformat(),
        "autocount_net_receipts": ac_total, "shopify_net_receipts": sh_total, "difference": ac_total - sh_total,
        "orders": {"autocount": len(ac_invoiced), "shopify": len(sh_week), "missing_in_autocount": missing,
                   "cancelled_before_invoicing": sorted(set(sh_week) & r6),
                   "not_in_shopify_week": extra, "ok": not missing and not extra},
        "buckets": dict(buckets), "components": components, "unexplained": unexplained,
        "unexplained_limit": limit, "unexplained_ok": abs(unexplained) <= limit,
    }
    if script is not None:
        f = figures(lines, start, week_end, adjustment_codes)
        ac = {"orders": Decimal(f["documents"]), "gross_sales": f["gross"],
              "discounts": f["discounts"] + f["adjustments"], "refunds": f["cn"], "net_sales": f["net"],
              "shipping": f["fees"], "net_receipts": f["net"] + f["fees"]}
        rows = {k: {"apps_script": script[k], "autocount": ac[k], "difference": ac[k] - script[k]} for k in script}
        explained = sum((v for k, v in buckets.items() if k != "U"), ZERO)
        r4 = (ac["shipping"] - script["shipping"]) if "shipping" in script else ZERO
        remainder = None
        if "net_receipts" in script:
            remainder = ac["net_receipts"] - script["net_receipts"] - explained - r4
        b_limit = max(Decimal("25"), cents(abs(script.get("net_receipts", ZERO)) * Decimal("0.01")))
        result["apps_script"] = {
            "rows": rows, "r4_shipping_basis": r4, "remainder": remainder, "limit": b_limit,
            "r9_apps_script_only": (remainder - unexplained) if remainder is not None else None,
            "ok": remainder is not None and abs(remainder) <= b_limit,
        }
    result["verdict"] = "PASS" if (result["orders"]["ok"] and result["unexplained_ok"]
                                   and result.get("apps_script", {}).get("ok", True)) else "FLAG"
    return result


def recon_markdown(r):
    out = ["# Shopify reconciliation, week to %s" % r["week_end"], "",
           "PRIVATE: order names and amounts. Verdict: **%s**" % r["verdict"], "",
           "| Figure | SGD ex-GST |", "|---|---|",
           "| AutoCount net receipts (net sales + shipping) | %s |" % money(r["autocount_net_receipts"]),
           "| Shopify net receipts (orders created in the week + shipping - refunds in the week) | %s |" % money(r["shopify_net_receipts"]),
           "| Difference (AutoCount - Shopify) | %s |" % money(r["difference"]),
           "| Unexplained (limit %s) | %s |" % (money(r["unexplained_limit"]), money(r["unexplained"])), "",
           "Orders: AutoCount %d, Shopify %d. Missing in AutoCount: %s. Not in the Shopify week: %s. "
           "Cancelled before invoicing (R6): %s." % (
               r["orders"]["autocount"], r["orders"]["shopify"], ", ".join(r["orders"]["missing_in_autocount"]) or "none",
               ", ".join(r["orders"]["not_in_shopify_week"]) or "none",
               ", ".join(r["orders"]["cancelled_before_invoicing"]) or "none"), "",
           "## Buckets", "", "| Code | What | SGD |", "|---|---|---|"]
    for code in sorted(r["buckets"]):
        out.append("| %s | %s | %s |" % (code, BUCKETS[code], money(r["buckets"][code])))
    out += ["", "## By order", "", "| Order | Part | Bucket | SGD | Note |", "|---|---|---|---|---|"]
    for c in r["components"]:
        out.append("| %s | %s | %s | %s | %s |" % (c["order"], c["part"], c["bucket"], money(c["amount"]), c["note"]))
    if "apps_script" in r:
        b = r["apps_script"]
        out += ["", "## Against the Apps Script email (week level)", "",
                "| Figure | Apps Script | AutoCount | Difference |", "|---|---|---|---|"]
        for k, v in b["rows"].items():
            out.append("| %s | %s | %s | %s |" % (k, money(v["apps_script"]), money(v["autocount"]), money(v["difference"])))
        out += ["", "R4 shipping GST basis: %s. Remainder after R1-R8: %s (limit %s). Named R9 (Apps Script only): %s." % (
            money(b["r4_shipping_basis"]), money(b["remainder"]) if b["remainder"] is not None else "n/a",
            money(b["limit"]), money(b["r9_apps_script_only"]) if b["r9_apps_script_only"] is not None else "n/a")]
    return "\n".join(out) + "\n"


def read_recon_lines(folder, week_end):
    """Shopify-channel lines from the sales CSVs of the week's months and the month before
    (for invoice adjustments and credit notes just outside the week)."""
    start = week_start(week_end)
    first = (start.replace(day=1) - timedelta(days=1)).replace(day=1)
    lines = []
    for month in months_between(first, week_end + timedelta(days=31)):
        path = Path(folder) / ("sales_lines_%s.csv" % month)
        if path.is_file():
            lines += [l for l in _parse_lines(_read_bytes(path), month) if l.channel == "shopify"]
    return lines


def _inside_repo(path):
    try:
        Path(path).resolve().relative_to(REPO_ROOT)
        return True
    except ValueError:
        return False


def run_recon(args):
    try:
        week_end = date.fromisoformat(args.week_end)
    except ValueError:
        return {"ok": False, "code": "recon_week_end"}, EXIT_SETTINGS
    if week_end.weekday() != 6:
        return {"ok": False, "code": "recon_week_end"}, EXIT_SETTINGS
    if _inside_repo(args.out):
        # The report holds order names and amounts: never inside the (public) repository clone.
        return {"ok": False, "code": "recon_out_inside_repo"}, EXIT_SETTINGS
    codes = tuple(args.adjustment_code)
    if not codes or not all(ITEM_CODE_RE.fullmatch(c) for c in codes):
        return {"ok": False, "code": "recon_adjustment_code"}, EXIT_SETTINGS
    try:
        orders = parse_shopify_orders(json.loads(Path(args.shopify_orders).read_text(encoding="utf-8")), week_end)
        script = None
        if args.apps_script:
            script = parse_apps_script(json.loads(Path(args.apps_script).read_text(encoding="utf-8")), week_end)
    except ReconInputError as exc:
        return {"ok": False, "code": exc.code}, EXIT_SETTINGS
    except (OSError, ValueError):
        return {"ok": False, "code": "recon_input_unreadable"}, EXIT_SETTINGS
    try:
        lines = read_recon_lines(args.sales_folder, week_end)
    except Hold as hold:
        return {"ok": False, "code": "recon_sales_%s" % hold.code}, EXIT_SETTINGS
    result = reconcile(lines, orders, week_end, codes, script)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(recon_markdown(result), encoding="utf-8")
    return {"ok": True, "week_end": week_end.isoformat(), "verdict": result["verdict"],
            "orders_ok": result["orders"]["ok"], "unexplained_ok": result["unexplained_ok"],
            "apps_script_ok": result.get("apps_script", {}).get("ok")}, EXIT_OK


# --------------------------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------------------------- #

def local_now():
    return datetime.now(SGT).replace(tzinfo=None, microsecond=0)


def _print(value):
    print(json.dumps(value, separators=(",", ":"), sort_keys=True))


def main(argv=None, *, now=None, **hooks):
    parser = argparse.ArgumentParser(description="Weekly and monthly sales-by-channel reports (#246 SW1, #292).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check-settings", "check", "run"):
        p = sub.add_parser(name)
        p.add_argument("--config", required=True)
        if name != "check-settings":
            p.add_argument("--month", help="only the monthly report of this month (YYYY-MM, last month)")
        if name == "check":
            p.add_argument("--write-event", help="write the built event (with the reports) to this private file")
    r = sub.add_parser("recon")
    r.add_argument("--sales-folder", required=True)
    r.add_argument("--week-end", required=True)
    r.add_argument("--shopify-orders", required=True)
    r.add_argument("--apps-script")
    r.add_argument("--adjustment-code", action="append", default=[])
    r.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    if args.command == "recon":
        summary, code = run_recon(args)
        _print(summary)
        return code
    try:
        settings = load_settings(args.config)
    except SettingsError as exc:
        _print({"ok": False, "code": exc.code})
        return EXIT_SETTINGS
    if args.command == "check-settings":
        _print({"ok": True})
        return EXIT_OK
    now = now or local_now()
    if args.month is not None and args.month != month_before(now.date()):
        _print({"ok": False, "code": "month_not_last_month"})
        return EXIT_SETTINGS
    job = SalesWeeklyRun(settings, now, month=args.month, **hooks)
    try:
        if args.command == "check":
            summary, event = job.check()
            if args.write_event and event is not None:
                if _inside_repo(args.write_event):
                    _print({"ok": False, "code": "event_out_inside_repo"})
                    return EXIT_SETTINGS
                _write_json_atomic(Path(args.write_event), event)
            _print(summary)
            return EXIT_OK
        code, summary = job.run()
    except Exception:  # noqa: BLE001 - one closed code, no traceback or path in the task log
        _print({"ok": False, "code": "internal_error"})
        return EXIT_INTERNAL
    _print(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
