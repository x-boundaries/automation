"""One-off AC1 sales history builds: units for the Buying tab (#292), money for finance (#246).

Reads the AutoCount 1 (AC1) monthly profit-margin report exports (one ``YYYY-MM.xlsx`` per
month) and writes one of two history files the dashboard can show as its own series:

* default (units): ``ac1_sales_monthly.json.gz`` + ``ac1_sales_monthly_manifest.json``,
  item x month units sold (as exported, net of returns), for the stock folder.
* ``--money``: ``ac1_sales_monthly_money.json.gz`` + ``ac1_sales_monthly_money_manifest.json``,
  item x month units, Subtotal and Total Cost, plus each item's AC1 Item Type (brand) and Item
  Group (category). Money is for the finance folder only: the money build refuses an output
  folder that holds stock-folder files, and the units build never reads a money column.

Scope (owner decisions, 30 Dec 2026): the files are named "Old AutoCount, all sales in the
report". The exports have no location, day or channel column, so which shop or channel a sale is
from cannot be confirmed: never say it, and never set these sales beside a shop or a channel. No
order, season or size split starts from them. Stock-based views stay AC2-only. Each month comes
from one source: AC1 up to ``--last-month`` (default 2026-07), AC2 from the month after.

Privacy contract: the units build reads only two columns of a data row, A (Item Code) and G
(Sold Qty). The money build reads A, D (Item Group), E (Item Type), G, H (Subtotal), I (Total
Cost) and J (Profit, a cross-check only). Neither ever reads the description columns (B, C), UOM
(F) or the ratio and average columns (K-N): those cells are skipped while parsing, and the
shared-strings table is read in a second pass that keeps only the strings the header row and the
read text columns point to. Error messages name the file, row and column, never a cell value.

This is not part of the AC2 exporter. It never opens a database, never writes to the AC2
archive, the daily closes or the analysis files, and never touches Drive. Stdlib only.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
import xml.etree.ElementTree as ET

DATA_NAME = "ac1_sales_monthly.json.gz"
MANIFEST_NAME = "ac1_sales_monthly_manifest.json"
DATA_SCHEMA = "xb.ac1.sales_monthly"
MANIFEST_SCHEMA = "xb.ac1.sales_monthly_manifest"
SCHEMA_VERSION = 1
LABEL = "Old AutoCount, all sales in the report"  # the Hub and the data guide use this one name
DEFAULT_LAST_MONTH = "2026-07"
DEFAULT_PARTIAL_MONTHS = ("2025-01",)
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = REPO_ROOT / "autocount_outputs" / "ac1_history"

MONEY_DATA_NAME = "ac1_sales_monthly_money.json.gz"
MONEY_MANIFEST_NAME = "ac1_sales_monthly_money_manifest.json"
MONEY_DATA_SCHEMA = "xb.ac1.sales_monthly_money"
MONEY_MANIFEST_SCHEMA = "xb.ac1.sales_monthly_money_manifest"
DEFAULT_MONEY_OUT_DIR = REPO_ROOT / "autocount_outputs" / "ac1_history_money"
# Files that mark the stock folder (AC2 Stock Balance) or the units build's own output. The money
# build refuses a folder holding any of them, so cost and margin never land beside stock files.
STOCK_FOLDER_MARKERS = ("ac1_sales_monthly.json.gz", "stock_item_index.json.gz",
                        "stock_balance_latest.csv", "stock_dashboard_feed.json.gz",
                        "analysis_manifest.json")

# The AC1 "Profit Margin" report layout, row 1. The whole header must match so a file with a
# different layout (where column G might not be Sold Qty) is refused, not misread.
EXPECTED_HEADER = (
    "Item Code", "Description", "Desc 2", "Item Group", "Item Type", "UOM", "Sold Qty",
    "Subtotal", "Total Cost", "Profit", "Margin(%)", "Markup(%)", "Average Subtotal",
    "Average Total Cost",
)
CODE_COL = 1      # A
GROUP_COL = 4     # D Item Group (category)
TYPE_COL = 5      # E Item Type (brand)
QTY_COL = 7       # G
SUBTOTAL_COL = 8  # H
COST_COL = 9      # I
PROFIT_COL = 10   # J
UNITS_COLS = (CODE_COL, QTY_COL)
MONEY_COLS = (CODE_COL, GROUP_COL, TYPE_COL, QTY_COL, SUBTOTAL_COL, COST_COL, PROFIT_COL)
# The exports hold binary-float artefacts (12.3000000000001), and Total Cost carries real
# fractions of a cent (up to 4 decimals). Rows keep Subtotal to the cent and Total Cost to 4
# decimals, so month totals equal the report's own total row; totals are given to the cent. A
# total row or a Profit cell may differ from the unrounded sum by at most MONEY_TOLERANCE, or the
# build stops.
CENT = Decimal("0.01")
COST_STEP = Decimal("0.0001")
MONEY_TOLERANCE = Decimal("0.01")
# Month files match without regard to case (2026-05.XLSX is the same month). A name that starts
# like a month file but is not one (2026-05 (1).xlsx, 2026-05.xls, 2026-13.xlsx) stops the build
# instead of becoming a silent gap (G2 #296 L3).
MONTH_FILE_RE = re.compile(r"^(\d{4})-(\d{2})\.xlsx$", re.IGNORECASE)
NEAR_MISS_RE = re.compile(r"^[0-9]{4}-[0-9]{1,2}(?![0-9])")
# A last row labelled as a total in column A is the report's grand total, not an item (L1).
TOTAL_LABEL_RE = re.compile(r"^(GRAND\s+)?TOTAL\s*:?$", re.IGNORECASE)
MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_M = "{%s}" % NS_MAIN


class BuildError(Exception):
    """A validation failure. The message never contains a cell value."""


def _col_index(ref):
    letters = re.match(r"[A-Z]+", ref or "")
    if not letters:
        raise BuildError("cell without a reference")
    n = 0
    for ch in letters.group(0):
        n = n * 26 + ord(ch) - 64
    return n


def _col_letter(n):
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _first_sheet_path(z):
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    sheets = wb.find(_M + "sheets")
    if sheets is None or len(sheets) != 1:
        raise BuildError("expected exactly one sheet")
    rid = sheets[0].get("{%s}id" % NS_REL)
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    for rel in rels.findall("{%s}Relationship" % NS_PKG_REL):
        if rel.get("Id") == rid:
            target = rel.get("Target").lstrip("/")
            return target if target.startswith("xl/") else "xl/" + target
    raise BuildError("sheet relationship not found")


def _shared_strings(z, wanted):
    """Second pass: resolve only the shared-string indices in ``wanted``; drop the rest."""
    found = {}
    if not wanted:
        return found
    try:
        handle = z.open("xl/sharedStrings.xml")
    except KeyError:
        raise BuildError("shared strings table missing")
    idx = -1
    with handle:
        for event, elem in ET.iterparse(handle, events=("end",)):
            if elem.tag == _M + "si":
                idx += 1
                if idx in wanted:
                    found[idx] = "".join(t.text or "" for t in elem.iter(_M + "t"))
                elem.clear()
    missing = wanted - set(found)
    if missing:
        raise BuildError("shared string index out of range")
    return found


def read_month_file(path, money=False):
    """Return (rows, info) for one monthly export.

    Units (default): rows are (code, qty) with code trimmed and upper-cased, qty an int.
    Money: rows are (code, qty, group, type, subtotal, cost); group and type are the trimmed AC1
    Item Group and Item Type ("" when blank); subtotal and cost are unrounded Decimals.
    info: item_rows, total_rows_skipped, total_row_checked (money: also the total row's figures).
    """
    name = Path(path).name
    read_cols = MONEY_COLS if money else UNITS_COLS
    text_cols = (CODE_COL, GROUP_COL, TYPE_COL) if money else (CODE_COL,)
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise BuildError("%s: not a readable xlsx file" % name)
    with z:
        try:
            sheet_path = _first_sheet_path(z)
            raw_rows = []  # (row number, {col: (kind, raw)}) for the header + the read columns
            with z.open(sheet_path) as handle:
                for event, elem in ET.iterparse(handle, events=("end",)):
                    if elem.tag != _M + "row":
                        continue
                    rnum = int(elem.get("r"))  # a row without "r" -> TypeError, handled below
                    keep_all = not raw_rows  # the first row is the header: keep every label
                    cells = {}
                    for c in elem.findall(_M + "c"):
                        col = _col_index(c.get("r"))
                        if not keep_all and col not in read_cols:
                            continue  # columns outside this build's contract are never read
                        t = c.get("t")
                        if t == "inlineStr":
                            cells[col] = ("str", "".join(x.text or "" for x in c.iter(_M + "t")))
                            continue
                        v = c.find(_M + "v")
                        if v is None or v.text is None:
                            continue
                        if t == "s":
                            cells[col] = ("sst", int(v.text))
                        elif t in ("str", "e", "b"):
                            cells[col] = ("str" if t == "str" else "bad", v.text)
                        else:
                            cells[col] = ("num", v.text)
                    if cells:
                        raw_rows.append((rnum, cells))
                    elem.clear()
        except BuildError as exc:
            raise BuildError("%s: %s" % (name, exc))
        except (KeyError, ET.ParseError, ValueError, TypeError, OverflowError):
            raise BuildError("%s: unreadable workbook structure" % name)
        if not raw_rows:
            raise BuildError("%s: empty sheet" % name)
        wanted = set()
        for rnum, cells in raw_rows:
            for col, (kind, raw) in cells.items():
                if kind == "sst" and (rnum == raw_rows[0][0] or col in text_cols):
                    wanted.add(raw)
        try:
            sst = _shared_strings(z, wanted)
        except BuildError as exc:
            raise BuildError("%s: %s" % (name, exc))
        except ET.ParseError:
            raise BuildError("%s: unreadable shared strings" % name)

    def text(kind, raw):
        if kind == "sst":
            return sst[raw]
        if kind == "str":
            return raw
        return None

    hrow, hcells = raw_rows[0]
    header = tuple(
        (text(*hcells[i]) or "").strip() if i in hcells else ""
        for i in range(1, max(hcells) + 1)
    )
    if hrow != 1 or header != EXPECTED_HEADER:
        raise BuildError("%s: header row is not the AC1 profit-margin layout" % name)

    def number(cells, col, where, whole=False):
        if col not in cells or cells[col][0] != "num":
            raise BuildError("%s: column %s is not a number" % (where, _col_letter(col)))
        try:
            value = Decimal(cells[col][1])
        except InvalidOperation:
            raise BuildError("%s: column %s is not a number" % (where, _col_letter(col)))
        if whole and (not value.is_finite() or value != value.to_integral_value()):
            raise BuildError("%s: column %s is not a whole number" % (where, _col_letter(col)))
        if not value.is_finite():
            raise BuildError("%s: column %s is not a finite number" % (where, _col_letter(col)))
        return value

    def sold_qty(cells, where):
        return int(number(cells, QTY_COL, where, whole=True))

    def label(cells, col, where):
        if col not in cells:
            return ""  # a blank Item Group or Item Type stays blank, never guessed
        kind, raw = cells[col]
        if kind not in ("sst", "str"):
            raise BuildError("%s: column %s is not text" % (where, _col_letter(col)))
        return text(kind, raw).strip()

    def money_figures(cells, where):
        subtotal = number(cells, SUBTOTAL_COL, where)
        cost = number(cells, COST_COL, where)
        profit = number(cells, PROFIT_COL, where)
        if abs(profit - (subtotal - cost)) > MONEY_TOLERANCE:
            raise BuildError("%s: Profit is not Subtotal minus Total Cost (columns H-J)" % where)
        return subtotal, cost

    def item_row(code, cells, where):
        qty = sold_qty(cells, where)
        if not money:
            return (code, qty)
        subtotal, cost = money_figures(cells, where)
        return (code, qty, label(cells, GROUP_COL, where), label(cells, TYPE_COL, where),
                subtotal, cost)

    def total_line(cells, where):
        qty = sold_qty(cells, where)
        return (qty,) + (money_figures(cells, where) if money else ())

    rows, seen = [], set()
    data_rows = raw_rows[1:]
    total_rows = 0
    total = None
    for pos, (rnum, cells) in enumerate(data_rows):
        where = "%s row %d" % (name, rnum)
        last = pos == len(data_rows) - 1
        if CODE_COL not in cells:
            if not last:
                raise BuildError("%s: row without an item code before the last row" % where)
            total_rows += 1  # the report's grand-total line
            total = total_line(cells, where + " (total row)")
            continue
        kind, raw = cells[CODE_COL]
        if kind not in ("sst", "str"):
            raise BuildError("%s: column A is not text" % where)
        code = text(kind, raw).strip().upper()
        if not code:
            raise BuildError("%s: blank item code" % where)
        if last and TOTAL_LABEL_RE.match(code):
            total_rows += 1  # a grand-total line labelled in column A (G2 #296 L1)
            total = total_line(cells, where + " (total row)")
            continue
        if code in seen:
            raise BuildError("%s: item code repeated in the month" % where)
        seen.add(code)
        rows.append(item_row(code, cells, where))
    info = {"item_rows": len(rows), "total_rows_skipped": total_rows,
            "total_row_checked": total is not None}
    if total is None:
        if money:
            # Money must tie to the report's own total, so a file without one is refused.
            raise BuildError("%s: no grand-total row to check the money columns against" % name)
        return rows, info
    # The grand total must equal the sum of the item rows, so a misread row cannot pass (L1).
    if total[0] != sum(r[1] for r in rows):
        raise BuildError("%s: item rows do not add up to the total row (column %s)"
                         % (name, _col_letter(QTY_COL)))
    if money:
        for i, col in ((1, SUBTOTAL_COL), (2, COST_COL)):
            if abs(total[i] - sum(r[i + 3] for r in rows)) > MONEY_TOLERANCE:
                raise BuildError("%s: item rows do not add up to the total row (column %s)"
                                 % (name, _col_letter(col)))
        info["total_row"] = {"sold": total[0], "subtotal": _cents(total[1]),
                             "cost": _cents(total[2])}
    return rows, info


def _cents(value):
    """A Decimal rounded half-up to the cent, as a JSON number."""
    return float(value.quantize(CENT, rounding=ROUND_HALF_UP))


def load_item_index(path):
    """Return (set of AC2 item codes, info) from the exporter's stock_item_index.json.gz."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            doc = json.load(fh)
        fields = doc["item_fields"]
        ci = fields.index("code")
        codes = {str(it[ci] or "").strip().upper() for it in doc["items"]}
    except (OSError, ValueError, KeyError, TypeError, EOFError):
        raise BuildError("item index unreadable or not the expected schema")
    codes.discard("")
    return codes, {"as_of_local": doc.get("as_of_local"), "items": len(codes),
                   "sha256": _sha256_file(path)}


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _month_seq(first, last):
    y, m = int(first[:4]), int(first[5:])
    out = []
    while "%04d-%02d" % (y, m) <= last:
        out.append("%04d-%02d" % (y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _next_month(month):
    y, m = int(month[:4]), int(month[5:])
    return "%04d-%02d" % ((y + 1, 1) if m == 12 else (y, m + 1))


def _valid_month(text):
    m = MONTH_RE.match(text or "")
    return bool(m) and 1 <= int(m.group(2)) <= 12


def _discover(ac1_dir, item_index_path, last_month, partial_months):
    """Check the settings, read the item index and pick one file per month up to last_month.

    One source per month: a month after last_month belongs to AC2 and its AC1 file is excluded
    (listed); two files for one month stop the build.
    """
    if not _valid_month(last_month):
        raise BuildError("--last-month must be YYYY-MM")
    for pm in partial_months:
        if not _valid_month(pm):
            raise BuildError("--partial-months entries must be YYYY-MM")
    ac1_dir = Path(ac1_dir)
    if not ac1_dir.is_dir():
        raise BuildError("AC1 folder not found")
    ac2_codes, index_info = load_item_index(item_index_path)

    month_files, ignored, after_cutover = {}, [], []
    for entry in sorted(ac1_dir.iterdir()):
        if not entry.is_file():
            continue
        m = MONTH_FILE_RE.match(entry.name)
        if not m or not 1 <= int(m.group(2)) <= 12:
            if NEAR_MISS_RE.match(entry.name):
                # Looks like a month file but is not one: stop rather than leave a silent gap.
                raise BuildError("%s: looks like a month file but is not named YYYY-MM.xlsx" % entry.name)
            ignored.append(entry.name)
            continue
        month = "%s-%s" % (m.group(1), m.group(2))
        if month > last_month:
            after_cutover.append(entry.name)
            continue
        if month in month_files:
            raise BuildError("%s: a second file for the same month" % entry.name)
        month_files[month] = entry
    if not month_files:
        raise BuildError("no YYYY-MM.xlsx month files at or before the last month")

    months = sorted(month_files)
    # Gaps run up to --last-month, so a missing final month is a marked gap before
    # ac2_from_month, never an unmarked hole (G2 #296 L2).
    gaps = [mo for mo in _month_seq(months[0], last_month) if mo not in month_files]
    flagged = sorted(pm for pm in set(partial_months) if pm in month_files)
    return {"ac2_codes": ac2_codes, "index_info": index_info, "month_files": month_files,
            "months": months, "gaps": gaps, "partial": flagged, "ignored": ignored,
            "after_cutover": after_cutover}


def _manifest_base(schema, found, last_month, partial_months, built_at, sources, counts):
    months = found["months"]
    return {
        "schema": schema,
        "schema_version": SCHEMA_VERSION,
        "built_at": built_at or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "label": LABEL,
        "last_month_setting": last_month,
        "partial_months_setting": sorted(set(partial_months)),
        "first_month": months[0],
        "last_month": months[-1],
        "ac2_from_month": _next_month(last_month),
        "gaps": found["gaps"],
        "partial_months": found["partial"],
        "source_files": sources,
        "files_after_last_month_excluded": found["after_cutover"],
        "files_ignored": found["ignored"],
        "item_index": found["index_info"],
        "counts": counts,
    }


def build(ac1_dir, item_index_path, last_month=DEFAULT_LAST_MONTH,
          partial_months=DEFAULT_PARTIAL_MONTHS, built_at=None):
    """Units build. Return (data_doc, manifest_doc_without_data_hash); reads inputs only."""
    found = _discover(ac1_dir, item_index_path, last_month, partial_months)
    months, month_files = found["months"], found["month_files"]
    item_ix, items = {}, []
    col_item, col_month, col_sold = [], [], []
    month_units, month_items, sources = [], [], []
    zero_rows = negative_rows = 0
    for mi, month in enumerate(months):
        path = month_files[month]
        rows, info = read_month_file(path)
        units = 0
        for code, qty in rows:
            if code not in item_ix:
                item_ix[code] = len(items)
                items.append(code)
            col_item.append(item_ix[code])
            col_month.append(mi)
            col_sold.append(qty)
            units += qty
            zero_rows += qty == 0
            negative_rows += qty < 0
        month_units.append(units)
        month_items.append(len(rows))
        sources.append({"name": path.name, "month": month, "sha256": _sha256_file(path),
                        "bytes": path.stat().st_size, **info})

    mapped = [code in found["ac2_codes"] for code in items]
    unit_by_item = [0] * len(items)
    for i, q in zip(col_item, col_sold):
        unit_by_item[i] += q
    counts = {
        "months": len(months),
        "gap_months": len(found["gaps"]),
        "rows": len(col_item),
        "items": len(items),
        "mapped_items": sum(mapped),
        "unmapped_items": len(items) - sum(mapped),
        "units": sum(col_sold),
        "unmapped_units": sum(u for u, ok in zip(unit_by_item, mapped) if not ok),
        "zero_rows": zero_rows,
        "negative_rows": negative_rows,
    }
    data = {
        "schema": DATA_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "label": LABEL,
        "scope": "AC1 profit-margin report exports; all AC1 locations and channels the report "
                 "covered, combined; no location, day or channel split",
        "sold_rule": "Sold Qty as exported (treated as units net of returns); negative kept",
        "use": "questions about past sales only; no order, season or size split starts from it",
        "first_month": months[0],
        "last_month": months[-1],
        "ac2_from_month": _next_month(last_month),
        "months": months,
        "gaps": found["gaps"],
        "partial_months": found["partial"],
        "items": items,
        "item_mapped": mapped,
        "fields": ["item", "month", "sold"],
        "columns": {"item": col_item, "month": col_month, "sold": col_sold},
        "month_units": month_units,
        "month_items": month_items,
        "counts": counts,
    }
    manifest = _manifest_base(MANIFEST_SCHEMA, found, last_month, partial_months, built_at,
                              sources, counts)
    manifest["columns_read"] = ["A Item Code", "G Sold Qty"]
    return data, manifest


def _dictionary(values):
    """Sorted list of the distinct non-blank values, and value -> index (blank -> None)."""
    names = sorted({v for v in values if v})
    ix = {v: i for i, v in enumerate(names)}
    ix[""] = None
    return names, ix


def build_money(ac1_dir, item_index_path, last_month=DEFAULT_LAST_MONTH,
                partial_months=DEFAULT_PARTIAL_MONTHS, built_at=None):
    """Money build (#246). Return (data_doc, manifest_doc_without_data_hash); reads inputs only.

    Each row keeps Subtotal to the cent and Total Cost to 4 decimals (half-up, which only drops
    binary-float artefacts). Month, year and file totals are exact sums of those rows, given to
    the cent. Each source file also keeps the report's own total row and the difference from the
    month totals (0.00 when the export is consistent).
    """
    found = _discover(ac1_dir, item_index_path, last_month, partial_months)
    months, month_files = found["months"], found["month_files"]
    item_ix, items, item_group, item_type = {}, [], [], []
    type_seen, group_seen = {}, {}
    col_item, col_month, col_sold, col_sub, col_cost = [], [], [], [], []
    month_units, month_items, month_sub, month_cost, sources = [], [], [], [], []
    zero_rows = negative_rows = 0
    for mi, month in enumerate(months):
        path = month_files[month]
        rows, info = read_month_file(path, money=True)
        units, sub_sum, cost_sum = 0, Decimal(0), Decimal(0)
        for code, qty, group, itype, subtotal, cost in rows:
            if code not in item_ix:
                item_ix[code] = len(items)
                items.append(code)
                item_group.append(group)
                item_type.append(itype)
            i = item_ix[code]
            # An item keeps its latest month's group and type; earlier values are counted below.
            group_seen.setdefault(i, set()).add(group)
            type_seen.setdefault(i, set()).add(itype)
            item_group[i], item_type[i] = group, itype
            sub_c = subtotal.quantize(CENT, rounding=ROUND_HALF_UP)
            cost_c = cost.quantize(COST_STEP, rounding=ROUND_HALF_UP)
            col_item.append(i)
            col_month.append(mi)
            col_sold.append(qty)
            col_sub.append(float(sub_c))
            col_cost.append(float(cost_c))
            units += qty
            sub_sum += sub_c
            cost_sum += cost_c
            zero_rows += qty == 0
            negative_rows += qty < 0
        month_units.append(units)
        month_items.append(len(rows))
        month_sub.append(sub_sum)
        month_cost.append(cost_sum)
        tr = info["total_row"]
        info["rounding_diff"] = {
            "subtotal": _cents(sub_sum - Decimal(str(tr["subtotal"]))),
            "cost": _cents(cost_sum - Decimal(str(tr["cost"]))),
        }
        sources.append({"name": path.name, "month": month, "sha256": _sha256_file(path),
                        "bytes": path.stat().st_size, **info})

    groups, group_ix = _dictionary(item_group)
    types, type_ix = _dictionary(item_type)
    mapped = [code in found["ac2_codes"] for code in items]
    unmapped_sub = sum((Decimal(repr(v)) for i, v in zip(col_item, col_sub) if not mapped[i]),
                       Decimal(0))
    years = {}
    for mi, month in enumerate(months):
        y = years.setdefault(month[:4], {"year": month[:4], "months": 0, "sold": 0,
                                         "subtotal": Decimal(0), "cost": Decimal(0)})
        y["months"] += 1
        y["sold"] += month_units[mi]
        y["subtotal"] += month_sub[mi]
        y["cost"] += month_cost[mi]
    year_totals = [dict(y, subtotal=_cents(y["subtotal"]), cost=_cents(y["cost"]))
                   for _, y in sorted(years.items())]
    total_sub = sum(month_sub, Decimal(0))
    total_cost = sum(month_cost, Decimal(0))
    counts = {
        "months": len(months),
        "gap_months": len(found["gaps"]),
        "rows": len(col_item),
        "items": len(items),
        "mapped_items": sum(mapped),
        "unmapped_items": len(items) - sum(mapped),
        "units": sum(col_sold),
        "subtotal": _cents(total_sub),
        "cost": _cents(total_cost),
        "unmapped_subtotal": _cents(unmapped_sub),
        "zero_rows": zero_rows,
        "negative_rows": negative_rows,
        "items_without_type": sum(1 for t in item_type if not t),
        "items_without_group": sum(1 for g in item_group if not g),
        "items_type_changed": sum(1 for s in type_seen.values() if len(s) > 1),
        "items_group_changed": sum(1 for s in group_seen.values() if len(s) > 1),
    }
    data = {
        "schema": MONEY_DATA_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "label": LABEL,
        "scope": "AC1 profit-margin report exports; all AC1 locations and channels the report "
                 "covered, combined; no location, day, customer or channel split. Which channels "
                 "the report covered is not confirmed",
        "sold_rule": "Sold Qty as exported (treated as units net of returns); negative kept",
        "money_rule": "Subtotal (to the cent) and Total Cost (to 4 decimals) as exported, SGD; "
                      "month and year totals to the cent equal the report's total rows; the "
                      "export does not state whether Subtotal includes GST. Margin = "
                      "(subtotal - cost) / subtotal; profit is not stored",
        "brand_rule": "type = the AC1 Item Type (brand); group = the AC1 Item Group (category); "
                      "each item keeps its latest month's value; blank = null",
        "use": "sales and units by month and brand, with no cost or margin to be given from it "
               "(INT-AUT292-072); its own series, never added into AC2 channel totals; finance "
               "folder only",
        "first_month": months[0],
        "last_month": months[-1],
        "ac2_from_month": _next_month(last_month),
        "months": months,
        "gaps": found["gaps"],
        "partial_months": found["partial"],
        "items": items,
        "item_mapped": mapped,
        "groups": groups,
        "types": types,
        "item_group": [group_ix[g] for g in item_group],
        "item_type": [type_ix[t] for t in item_type],
        "fields": ["item", "month", "sold", "subtotal", "cost"],
        "columns": {"item": col_item, "month": col_month, "sold": col_sold,
                    "subtotal": col_sub, "cost": col_cost},
        "month_units": month_units,
        "month_subtotal": [_cents(v) for v in month_sub],
        "month_cost": [_cents(v) for v in month_cost],
        "month_items": month_items,
        "year_totals": year_totals,
        "counts": counts,
    }
    manifest = _manifest_base(MONEY_MANIFEST_SCHEMA, found, last_month, partial_months,
                              built_at, sources, counts)
    manifest["columns_read"] = ["A Item Code", "D Item Group", "E Item Type", "G Sold Qty",
                                "H Subtotal", "I Total Cost", "J Profit (check only)"]
    manifest["year_totals"] = year_totals
    return data, manifest


def encode_data(data):
    """Deterministic gzip bytes (fixed header time, sorted keys, compact JSON)."""
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0, compresslevel=9) as gz:
        gz.write(raw)
    return buf.getvalue()


def _check_out_dir(out_dir, ac1_dir, money=False):
    out_dir = Path(out_dir).resolve()
    ac1 = Path(ac1_dir).resolve()
    if out_dir == ac1 or ac1 in out_dir.parents:
        raise BuildError("output folder must not be inside the AC1 folder")
    if (out_dir / "last_run_status.json").exists():
        raise BuildError("output folder looks like the AC2 exporter archive; use a separate folder")
    if money and any((out_dir / marker).exists() for marker in STOCK_FOLDER_MARKERS):
        # Cost and margin must never sit beside stock files, which are shared more widely.
        raise BuildError("output folder holds stock files; money goes to its own folder")
    return out_dir


def _write_atomic(path, payload):
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        with open(tmp, "rb") as fh:
            if fh.read() != payload:
                raise BuildError("write verification failed")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_outputs(out_dir, ac1_dir, data, manifest, money=False):
    data_name, schema, manifest_name = (
        (MONEY_DATA_NAME, MONEY_DATA_SCHEMA, MONEY_MANIFEST_NAME) if money
        else (DATA_NAME, DATA_SCHEMA, MANIFEST_NAME))
    out_dir = _check_out_dir(out_dir, ac1_dir, money)
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = encode_data(data)
    manifest = dict(manifest)
    manifest["data_file"] = {"name": data_name, "schema": schema,
                             "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}
    _write_atomic(out_dir / data_name, payload)
    mbytes = (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    _write_atomic(out_dir / manifest_name, mbytes)  # manifest last
    return out_dir, manifest


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Build the AC1 sales history: units (#292), or with --money units, "
                    "Subtotal and Total Cost for the finance folder (#246).")
    p.add_argument("--ac1-dir", required=True, help="folder holding the AC1 YYYY-MM.xlsx exports")
    p.add_argument("--item-index", required=True,
                   help="the AC2 exporter's stock_item_index.json.gz (read only, for mapping flags)")
    p.add_argument("--money", action="store_true",
                   help="build ac1_sales_monthly_money.json.gz (cost and margin: finance folder only)")
    p.add_argument("--out-dir", default=None,
                   help="output folder (default: autocount_outputs/ac1_history, or "
                        "autocount_outputs/ac1_history_money with --money, in this clone)")
    p.add_argument("--last-month", default=DEFAULT_LAST_MONTH,
                   help="last month taken from AC1, YYYY-MM; AC2 covers the months after it")
    p.add_argument("--partial-months", default=",".join(DEFAULT_PARTIAL_MONTHS),
                   help="comma-separated YYYY-MM months to flag as partial exports ('' for none)")
    args = p.parse_args(argv)
    partial = tuple(x.strip() for x in args.partial_months.split(",") if x.strip())
    out_arg = args.out_dir or str(DEFAULT_MONEY_OUT_DIR if args.money else DEFAULT_OUT_DIR)
    names = (MONEY_DATA_NAME, MONEY_MANIFEST_NAME) if args.money else (DATA_NAME, MANIFEST_NAME)
    try:
        builder = build_money if args.money else build
        data, manifest = builder(args.ac1_dir, args.item_index, args.last_month, partial)
        out_dir, manifest = write_outputs(out_arg, args.ac1_dir, data, manifest, args.money)
    except BuildError as exc:
        print("FAILED: %s" % exc, file=sys.stderr)
        return 2
    except (TypeError, OverflowError, ValueError) as exc:
        # Last guard (G2 #296 L4): still exit 2 with nothing new written, and no cell value shown.
        print("FAILED: unexpected input (%s)" % type(exc).__name__, file=sys.stderr)
        return 2
    c = manifest["counts"]
    print("OK: wrote %s and %s to %s" % (names[0], names[1], out_dir))
    print("months %s..%s (%d), gaps %s, partial %s, AC2 from %s" % (
        manifest["first_month"], manifest["last_month"], c["months"], manifest["gaps"] or "none",
        manifest["partial_months"] or "none", manifest["ac2_from_month"]))
    print("items %d (mapped %d, unmapped %d), rows %d, ignored files %d, after last month %d" % (
        c["items"], c["mapped_items"], c["unmapped_items"], c["rows"],
        len(manifest["files_ignored"]), len(manifest["files_after_last_month_excluded"])))
    if args.money:
        for y in manifest["year_totals"]:
            print("year %s (%d months): sold %d, subtotal %.2f, cost %.2f" % (
                y["year"], y["months"], y["sold"], y["subtotal"], y["cost"]))
    print("data sha256 %s" % manifest["data_file"]["sha256"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
