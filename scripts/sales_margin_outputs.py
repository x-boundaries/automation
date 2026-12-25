"""Sales margin outputs: Kar Han's two monthly workbooks, the weekly store sales workbook,
the cost-free sales and deductions CSVs, the per-item, per-day finance file and the documents behind it.

The two monthly workbooks rebuild AutoCount's "Advanced Multi Dimensional" (AMD) report layout
from the line dataset, then add the Platform and Expense Type columns and the summary tabs in
the finance team's formula version:

- rows grouped by Order ID (text order), Item Description (case-insensitive), Date, Doc. No.;
- repeated group values left blank;
- a "<d/m/yyyy> Total" row in column C when one date of an item has two or more rows, and a
  "<description> Total" row in column B when an item has rows on two or more dates;
- an "<Order ID> Total" row (label in A and B) after every order, and "Grand Total" last.
"""

import csv
import re
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from sales_margin_model import ZERO, brand_label
from sales_margin_xlsx import Formula, Style, Workbook, column_letter

GREY_FILL = "F0F0F0"
NUM = "#,##0.00;\\-#,##0.00;\\-"
SHEET_FORMATS = (
    "General", "@", "[$-409]m/d/yyyy\\ h:mm", "@", "@", "@", "#,##0.00;\\-#,##0.00;0.00",
    "#,##0.00;\\-#,##0.00;0.00", "#,##0.00%", "#,##0.####;\\-#,##0.####;0.####", "@", "@",
)
SHEET_WIDTHS = (10.9, 60.8, 11.8, 9.9, 17.1, 10.8, 10.1, 7.8, 11.8, 10.9, 16, 34)
SHEET_HEADERS = (
    "Order ID", "Item Description", "Date", "Doc. No.", "UDF_Master_Mp Order Id", "Company Name",
    "Local SubTotal", "Local Profit", "Profit Margin (%)", "Local Total Cost", "Platform",
)
SALES_TYPE = "Sales (in margin file)"
TOTAL_TYPE = "Total row"

TITLE = Style(bold=True, size=13)
HEAD = Style(bold=True, fill=GREY_FILL, border=True, wrap=True)
NOTE = Style(italic=True, size=9, color="595959")
CHECK_NOTE = Style(italic=True, color="808080")


def month_labels(month):
    """'2026-10' -> ('Oct 26', 'Oct 2026', 'October')."""
    year, mon = int(month[:4]), int(month[5:7])
    names = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
             "October", "November", "December")
    full = names[mon - 1]
    return f"{full[:3]} {year % 100:02d}", f"{full[:3]} {year}", full


def workbook_names(month):
    short, _, _ = month_labels(month)
    return f"Mkp Margin {short} - with totals.xlsx", f"Mkp Expenses {short} - with platform.xlsx"


# ---------------------------------------------------------------------------------------------
# Report rows


def report_rows(docs, month, include_fees, platform_order):
    """Rebuild the AMD report rows for one accounting month.

    Returns a list of dicts: kind ('detail'|'date_total'|'item_total'|'order_total'|'grand'),
    the 11 report cells, and 'expense_type'.
    """
    grouped = defaultdict(lambda: {"subtotal": ZERO, "cost": ZERO})
    meta = {}
    for d in docs.values():
        if d.month != month:
            continue
        for line in d.lines:
            kind = d.kinds[line.seq]
            if kind == "fee" and not include_fees:
                continue
            key = (d.doc_no, line.item_code)
            grouped[key]["subtotal"] += line.subtotal
            grouped[key]["cost"] += line.cost
            meta[key] = (d, line.item_description, kind)
    orders = defaultdict(list)
    for key, sums in grouped.items():
        d, description, kind = meta[key]
        orders[d.order_id].append({
            "doc": d, "description": description, "kind": kind,
            "subtotal": sums["subtotal"], "cost": sums["cost"],
        })

    rows = []
    grand_sub = grand_cost = ZERO
    for order_id in sorted(orders):
        entries = sorted(
            orders[order_id],
            key=lambda e: (e["description"].casefold(), e["doc"].doc_date, e["doc"].doc_no),
        )
        platform = entries[0]["doc"].platform
        order_sub = order_cost = ZERO
        first_in_order = True
        by_item = defaultdict(list)
        item_order = []
        for e in entries:
            if e["description"] not in by_item:
                item_order.append(e["description"])
            by_item[e["description"]].append(e)
        for description in item_order:
            item_entries = by_item[description]
            dates = []
            by_date = defaultdict(list)
            for e in item_entries:
                if e["doc"].doc_date not in by_date:
                    dates.append(e["doc"].doc_date)
                by_date[e["doc"].doc_date].append(e)
            first_in_item = True
            item_sub = item_cost = ZERO
            for day in dates:
                first_in_date = True
                day_sub = day_cost = ZERO
                for e in by_date[day]:
                    d = e["doc"]
                    rows.append(_row(
                        "detail",
                        order_id if first_in_order else None,
                        description if first_in_item else None,
                        d.doc_date if first_in_date else None,
                        d.doc_no, d.mp_order_id, d.company_name, e["subtotal"], e["cost"], platform,
                        description if e["kind"] == "fee" else SALES_TYPE,
                    ))
                    first_in_order = first_in_item = first_in_date = False
                    day_sub += e["subtotal"]
                    day_cost += e["cost"]
                if len(by_date[day]) > 1:
                    label = f"{day.day}/{day.month}/{day.year} Total"
                    rows.append(_row("date_total", None, None, label, None, None, None, day_sub, day_cost,
                                     platform, TOTAL_TYPE))
                item_sub += day_sub
                item_cost += day_cost
            if len(dates) > 1:
                rows.append(_row("item_total", None, f"{description} Total", None, None, None, None, item_sub,
                                 item_cost, platform, TOTAL_TYPE))
            order_sub += item_sub
            order_cost += item_cost
        label = f"{order_id} Total"
        rows.append(_row("order_total", label, label, None, None, None, None, order_sub, order_cost, platform,
                         TOTAL_TYPE))
        grand_sub += order_sub
        grand_cost += order_cost
    rows.append(_row("grand", "Grand Total", None, None, None, None, None, grand_sub, grand_cost,
                     " & ".join(platform_order), TOTAL_TYPE))
    return rows


def _row(kind, a, b, c, doc_no, mp_order_id, company, subtotal, cost, platform, expense_type):
    profit = subtotal - cost
    margin = float(profit / subtotal) if subtotal else 0
    return {
        "kind": kind,
        "cells": [a, b, c, doc_no, mp_order_id, company, float(subtotal), float(profit), margin, float(cost),
                  platform],
        "expense_type": expense_type,
        "subtotal": subtotal,
        "profit": profit,
        "cost": cost,
        "platform": platform,
    }


def _write_data_sheet(ws, rows, with_expense_type):
    headers = list(SHEET_HEADERS) + (["Expense Type"] if with_expense_type else [])
    for col, header in enumerate(headers, 1):
        ws.set(1, col, header, Style(fill=GREY_FILL, number_format=SHEET_FORMATS[col - 1]))
        ws.width(col, SHEET_WIDTHS[col - 1])
    for r, row in enumerate(rows, 2):
        cells = list(row["cells"]) + ([row["expense_type"]] if with_expense_type else [])
        bold = row["kind"] != "detail"
        for col, value in enumerate(cells, 1):
            ws.set(r, col, value, Style(bold=bold, number_format=SHEET_FORMATS[col - 1]))
    return len(rows) + 1  # last row number


def _order_totals(rows, platforms):
    out = {p: {"orders": 0, "subtotal": ZERO, "cost": ZERO, "profit": ZERO} for p in platforms}
    for row in rows:
        if row["kind"] == "order_total" and row["platform"] in out:
            t = out[row["platform"]]
            t["orders"] += 1
            t["subtotal"] += row["subtotal"]
            t["cost"] += row["cost"]
            t["profit"] += row["profit"]
    return out


# ---------------------------------------------------------------------------------------------
# Workbooks


def margin_workbook(path, docs, month, platforms, cost_note=""):
    """'Mkp Margin <Mon YY> - with totals.xlsx': Summary tab + the margin view (no fee lines)."""
    rows = report_rows(docs, month, include_fees=False, platform_order=platforms)
    wb = Workbook()
    s = wb.add_sheet("Summary")
    ws = wb.add_sheet("Sheet")
    last = _write_data_sheet(ws, rows, with_expense_type=False)
    totals = _order_totals(rows, platforms)
    _, long_label, _ = month_labels(month)
    plat_col = column_letter(11)

    def rng(col):
        return f"Sheet!${col}$2:${col}${last}"

    s.set(1, 1, f"Marketplace margin summary - {long_label}", TITLE)
    for j, h in enumerate(("Platform", "No. of orders", "Local SubTotal", "Local Total Cost", "Local Profit",
                           "Profit Margin (%)"), 1):
        s.set(3, j, h, HEAD)
    body = Style(border=True, number_format=NUM)
    count_fmt = Style(border=True, number_format="#,##0")
    pct = Style(border=True, number_format="0.00%")
    r = 4
    for p in platforms:
        t = totals[p]
        crit = f'{rng("A")},"* Total",{rng(plat_col)},"{p}"'
        s.set(r, 1, p, body)
        s.set(r, 2, Formula(f"COUNTIFS({crit})", t["orders"]), count_fmt)
        s.set(r, 3, Formula(f"SUMIFS({rng('G')},{crit})", float(t["subtotal"])), body)
        s.set(r, 4, Formula(f"SUMIFS({rng('J')},{crit})", float(t["cost"])), body)
        s.set(r, 5, Formula(f"SUMIFS({rng('H')},{crit})", float(t["profit"])), body)
        s.set(r, 6, Formula(f"IF(C{r}=0,0,E{r}/C{r})", _div(t["profit"], t["subtotal"])), pct)
        r += 1
    first, whole = 4, r
    all_sub = sum((totals[p]["subtotal"] for p in platforms), ZERO)
    all_cost = sum((totals[p]["cost"] for p in platforms), ZERO)
    all_profit = sum((totals[p]["profit"] for p in platforms), ZERO)
    bold_body = Style(bold=True, border=True, number_format=NUM)
    s.set(whole, 1, "Whole month", bold_body)
    s.set(whole, 2, Formula(f"SUM(B{first}:B{whole - 1})", sum(totals[p]["orders"] for p in platforms)),
          Style(bold=True, border=True, number_format="#,##0"))
    for col, value in (("C", all_sub), ("D", all_cost), ("E", all_profit)):
        s.set(whole, ord(col) - 64, Formula(f"SUM({col}{first}:{col}{whole - 1})", float(value)), bold_body)
    s.set(whole, 6, Formula(f"IF(C{whole}=0,0,E{whole}/C{whole})", _div(all_profit, all_sub)),
          Style(bold=True, border=True, number_format="0.00%"))
    check = whole + 1
    s.set(check, 1, "Check vs Grand Total (should be 0)", Style(italic=True, color="808080", border=True))
    for col, src in (("C", "G"), ("D", "J"), ("E", "H")):
        s.set(check, ord(col) - 64, Formula(f"ROUND({col}{whole}-Sheet!{src}{last},2)", 0), body)
    s.set(check + 2, 1, "Margin = Local Profit / Local SubTotal. Platform from the customer account "
                        "(Company Name).", NOTE)
    s.set(check + 3, 1, "Includes credit notes (CN- returns/refunds) dated in the month. Marketplace fees are "
                        "NOT deducted - see the expenses file.", NOTE)
    if cost_note:
        s.set(check + 4, 1, cost_note, NOTE)
    s.width(1, 34)
    for col in range(2, 7):
        s.width(col, 16)
    wb.save(path)
    return {"rows": rows, "totals": totals, "last_row": last}


def expenses_workbook(path, docs, month, platforms, margin_totals, cost_note=""):
    """'Mkp Expenses <Mon YY> - with platform.xlsx': Expense Summary + all lines with Expense Type."""
    rows = report_rows(docs, month, include_fees=True, platform_order=platforms)
    wb = Workbook()
    s = wb.add_sheet("Expense Summary")
    ws = wb.add_sheet("Sheet")
    last = _write_data_sheet(ws, rows, with_expense_type=True)
    short, long_label, full_month = month_labels(month)
    margin_name = f"Mkp Margin {short}"

    def rng(col):
        return f"Sheet!${col}$2:${col}${last}"

    fee_sums = defaultdict(lambda: defaultdict(lambda: ZERO))
    for row in rows:
        if row["kind"] == "detail" and row["expense_type"] != SALES_TYPE:
            fee_sums[row["expense_type"]][row["platform"]] += row["subtotal"]
    profit_after = _order_totals(rows, platforms)
    n = len(platforms)
    pcols = [column_letter(2 + i) for i in range(n)]
    tcol = column_letter(2 + n)

    s.set(1, 1, f"Marketplace expenses summary - {long_label}", TITLE)
    s.set(2, 1, "Negative = cost to us, positive = rebate/credit received. Expense lines = the marketplace fee "
                "items (not in the Mkp Margin file).", NOTE)
    for j, h in enumerate(["Expense item"] + list(platforms) + ["Total"], 1):
        s.set(4, j, h, HEAD)
    body = Style(border=True, number_format=NUM)
    label = Style(border=True)
    names = sorted(fee_sums, key=lambda k: (sum(fee_sums[k].values(), ZERO), k))
    r = 5
    for name in names:
        s.set(r, 1, name, label)
        for col, p in zip(pcols, platforms):
            s.set(r, ord(col) - 64, Formula(
                f'SUMIFS({rng("G")},{rng("L")},$A{r},{rng("K")},"{p}")', float(fee_sums[name][p])), body)
        s.set(r, n + 2, Formula("+".join(f"{c}{r}" for c in pcols), float(sum(fee_sums[name].values(), ZERO))),
              body)
        r += 1
    first, total_row = 5, r
    head_bold = Style(bold=True, fill=GREY_FILL, border=True, number_format=NUM)
    s.set(total_row, 1, "Total expenses (net)", Style(bold=True, fill=GREY_FILL, border=True))
    fee_tot = {p: sum((fee_sums[k][p] for k in names), ZERO) for p in platforms}
    for i, col in enumerate(pcols + [tcol]):
        value = fee_tot[platforms[i]] if i < n else sum(fee_tot.values(), ZERO)
        formula = f"SUM({col}{first}:{col}{total_row - 1})" if names else "0"
        s.set(total_row, i + 2, Formula(formula, float(value)), head_bold)

    k = total_row + 2
    s.set(k, 1, "Margin before vs after fees", Style(bold=True, size=12))
    for j, h in enumerate([""] + list(platforms) + ["Whole month"], 1):
        s.set(k + 1, j, h, HEAD)
    labels = (
        f"Sales - Local SubTotal (from {margin_name})", f"Profit before fees (from {margin_name})",
        "Margin before fees", "Total expenses (net)", "Expenses as % of sales", "Profit after fees",
        "Margin after fees",
    )
    R = [k + 2 + i for i in range(len(labels))]
    for i, text in enumerate(labels):
        s.set(R[i], 1, text, Style(bold=i == 6, fill=GREY_FILL if i == 6 else "", border=True))
    blue = Style(border=True, number_format=NUM, color="0000FF")
    pct = Style(border=True, number_format="0.00%")
    bold_pct = Style(bold=True, fill=GREY_FILL, border=True, number_format="0.00%")
    values = {}
    for col, p in zip(pcols, platforms):
        sales = margin_totals[p]["subtotal"].quantize(Decimal("0.01"))
        profit = margin_totals[p]["profit"].quantize(Decimal("0.000001"))
        after = profit_after[p]["profit"]
        values[col] = (sales, profit, fee_tot[p], after)
        s.set(R[0], ord(col) - 64, float(sales), blue)
        s.set(R[1], ord(col) - 64, float(profit), blue)
        s.set(R[3], ord(col) - 64, Formula(f"{col}{total_row}", float(fee_tot[p])), body)
        crit = f'{rng("A")},"* Total",{rng("K")},"{p}"'
        s.set(R[5], ord(col) - 64, Formula(f"SUMIFS({rng('H')},{crit})", float(after)), body)
    whole = tuple(sum((values[c][i] for c in pcols), ZERO) for i in range(4))
    values[tcol] = whole
    for i in (0, 1, 3, 5):
        idx = {0: 0, 1: 1, 3: 2, 5: 3}[i]
        s.set(R[i], n + 2, Formula("+".join(f"{c}{R[i]}" for c in pcols), float(whole[idx])), body)
    for col in pcols + [tcol]:
        sales, profit, fees, after = values[col]
        c = ord(col) - 64
        s.set(R[2], c, Formula(f"IF({col}{R[0]}=0,0,{col}{R[1]}/{col}{R[0]})", _div(profit, sales)), pct)
        s.set(R[4], c, Formula(f"IF({col}{R[0]}=0,0,-{col}{R[3]}/{col}{R[0]})", _div(-fees, sales)), pct)
        s.set(R[6], c, Formula(f"IF({col}{R[0]}=0,0,{col}{R[5]}/{col}{R[0]})", _div(after, sales)), bold_pct)
        s.set(R[6] + 1, c, Formula(f"ROUND({col}{R[1]}+{col}{R[3]}-{col}{R[5]},2)",
                                   float(round(profit + fees - after, 2))))
    s.set(R[6] + 1, 1, "Check: profit before fees + expenses - profit after fees (should be 0)", CHECK_NOTE)
    s.set(R[6] + 3, 1, f"Blue figures come from the {margin_name} Summary tab. Margin = profit / sales "
                       "(Local SubTotal before fees).", NOTE)
    s.set(R[6] + 4, 1, f"Figures include credit notes (CN-) dated in {full_month}, so reversed fees on returns "
                       "appear as positive amounts.", NOTE)
    if cost_note:
        s.set(R[6] + 5, 1, cost_note, NOTE)
    s.width(1, 52)
    for i in range(n + 1):
        s.width(i + 2, 16)
    wb.save(path)
    return {"rows": rows, "fee_items": {k: dict(v) for k, v in fee_sums.items()}, "last_row": last,
            "profit_after": profit_after}


def _div(a, b):
    return float(Decimal(a) / Decimal(b)) if b else 0


# ---------------------------------------------------------------------------------------------
# Weekly store sales (no cost) and the sales / deductions CSVs (no cost)


def store_week_figures(lines, kinds, shares, week_start, week_end, top_n, brands=None):
    """Sales figures for one store view and one Monday-Sunday week. Cost never appears.

    `brands` is {item code: (brand, source)} (sales_margin_model.item_brands); without it each
    line's own brand rule is used.

    Fee lines are left out: they are marketplace deductions, not sales, so the marketplace row
    shows the same sales as the finance workbooks (net of vouchers, before fees). Discount and
    adjustment lines stay in the total but are never items: each item shows its net sale after
    its share of its document's discounts (`shares`, from share_discounts).
    """
    sel = [l for l in lines if week_start <= l.doc_date <= week_end and kinds[l.seq] != "fee"]
    sales = sum((l.subtotal for l in sel), ZERO)
    by_doc = defaultdict(lambda: ZERO)
    for l in sel:
        by_doc[(l.doc_type, l.doc_no)] += l.subtotal
    sale_docs = [v for v in by_doc.values() if v > 0]
    units = sum((l.qty for l in sel if kinds[l.seq] == "product"), ZERO)
    items, by_brand = defaultdict(lambda: [ZERO, ZERO]), defaultdict(lambda: [ZERO, ZERO])
    for l in sel:
        if kinds[l.seq] != "product":
            continue
        brand = brands[l.item_code][0] if brands else brand_label(l.item_brand)[0]
        for bucket, key in ((items, (l.item_code, l.item_description)), (by_brand, brand)):
            bucket[key][0] += l.subtotal + shares[l.seq]
            bucket[key][1] += l.qty
    top_items = sorted(items.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top_n]
    top_brands = sorted(by_brand.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top_n]
    return {
        "sales": sales,
        "documents": len(sale_docs),
        "returns_documents": sum(1 for v in by_doc.values() if v < 0),
        "units": units,
        "average_basket": (sum(sale_docs, ZERO) / len(sale_docs)) if sale_docs else None,
        "top_items": [{"item_code": k[0], "description": k[1], "sales": v[0], "units": v[1]} for k, v in top_items],
        "top_brands": [{"brand": k, "sales": v[0], "units": v[1]} for k, v in top_brands],
    }


def store_week_workbook(path, week_end, stores):
    """stores: [(label, this_week, previous_week or None, same_week_last_year or None)]."""
    wb = Workbook()
    s = wb.add_sheet("Summary")
    s.set(1, 1, f"Store sales - week ending {week_end.strftime('%d %b %Y')} (Monday to Sunday, ex-GST)", TITLE)
    s.set(2, 1, "Sales after till discounts and returns. No cost or margin in this file.", NOTE)
    heads = ("Store", "Sales", "Documents", "Returns", "Units", "Average basket", "Previous week", "Change",
             "Same week last year", "Change")
    for j, h in enumerate(heads, 1):
        s.set(4, j, h, HEAD)
    money = Style(border=True, number_format=NUM)
    count = Style(border=True, number_format="#,##0")
    pct = Style(border=True, number_format="0.0%")
    text = Style(border=True)
    r = 5
    for label, this, prev, last_year in stores:
        s.set(r, 1, label, text)
        s.set(r, 2, float(this["sales"]), money)
        s.set(r, 3, this["documents"], count)
        s.set(r, 4, this["returns_documents"], count)
        s.set(r, 5, float(this["units"]), count)
        s.set(r, 6, float(this["average_basket"]) if this["average_basket"] is not None else "n/a", money)
        for col, other in ((7, prev), (9, last_year)):
            if other is None:
                s.set(r, col, "n/a", text)
                s.set(r, col + 1, "n/a", text)
            else:
                s.set(r, col, float(other["sales"]), money)
                change = _div(this["sales"] - other["sales"], other["sales"]) if other["sales"] else "n/a"
                s.set(r, col + 1, change, pct if change != "n/a" else text)
        r += 1
    r += 1
    for label, this, _, _ in stores:
        s.set(r, 1, f"{label}: top items", Style(bold=True, size=12))
        r += 1
        for j, h in enumerate(("Item", "Description", "Sales", "Units"), 1):
            s.set(r, j, h, HEAD)
        r += 1
        for item in this["top_items"]:
            s.set(r, 1, item["item_code"], text)
            s.set(r, 2, item["description"], text)
            s.set(r, 3, float(item["sales"]), money)
            s.set(r, 4, float(item["units"]), count)
            r += 1
        r += 1
        s.set(r, 1, f"{label}: top brands", Style(bold=True, size=12))
        r += 1
        for j, h in enumerate(("Brand", "Sales", "Units"), 1):
            s.set(r, j, h, HEAD)
        r += 1
        for brand in this["top_brands"]:
            s.set(r, 1, brand["brand"], text)
            s.set(r, 2, float(brand["sales"]), money)
            s.set(r, 3, float(brand["units"]), count)
            r += 1
        r += 1
    s.width(1, 28)
    s.width(2, 44)
    for col in range(3, 11):
        s.width(col, 14)
    wb.save(path)


SALES_LINE_FIELDS = (
    "doc_date", "doc_type", "doc_no", "order_id", "mp_order_id", "channel", "platform", "location", "outlet",
    "item_code", "item_description", "kind", "qty", "subtotal", "allocated_discount", "net_subtotal",
)
DEDUCTION_FIELDS = (
    "doc_date", "doc_type", "doc_no", "order_id", "mp_order_id", "channel", "platform", "location", "kind", "item_code",
    "name", "amount",
)


def write_csv(path, fieldnames, rows, safe_row):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(safe_row(row, fieldnames))


# ---------------------------------------------------------------------------------------------
# Per-item, per-day finance file (cost: finance folder only)

ITEM_DAYS_SCHEMA = "xb.ac2.sales_item_days"
ITEM_DAYS_VERSION = 1
ITEM_DAYS_NAME = "sales_item_days.json.gz"
ITEM_FIELDS = ("code", "description", "category", "brand", "group")
# customer_group (appended, #246 L8-B): index into the file's customer_groups list for rows of a
# channel the customer groups split (wholesale, key accounts ...), else null. Readers read by name.
ROW_FIELDS = ("day", "channel", "item", "units", "gross", "discount", "net_sale", "cost", "fees",
              "giveaway_units", "returned_units", "returned_sales", "customer_group")
# other_charges (appended, #520 S3b): fee-coded lines off the marketplace (today Shopify shipping), per month
# and channel: neither sales nor fees. Readers read by name.
UNALLOCATED_FIELDS = ("month", "channel", "discounts", "fees", "customer_group", "other_charges")
ITEM_DAYS_BASIS = (
    "Ex-GST. Sales after shared vouchers and discounts. Credit notes and till returns negative. "
    "A till receipt counts on the day it was rung, or on AutoCount's day when it was rung in another month. "
    "Cost = AutoCount stock cost, with goods from overseas suppliers at the supplier's full price. "
    "Fees = marketplace fees, shared over marketplace items only (other channels' own fees are not in "
    "AutoCount). Other charges = fee-coded lines on other channels, such as Shopify shipping: not sales and not fees"
)
_ONE = Decimal("1")
_NONE = ((), "")


def to_cents(value):
    """Decimal money -> whole cents, half away from zero (as the feed's money())."""
    return int((Decimal(value) * 100).quantize(_ONE, rounding=ROUND_HALF_UP))


def _number(value):
    """Units: a whole number when whole, else a float."""
    return int(value) if value == value.to_integral_value() else float(value)


def _row_sums():
    return {k: ZERO for k in ("units", "gross", "discount", "fees", "giveaway_units", "returned_units",
                              "returned_sales")}


def line_cost_cents(lines, kinds, channel_of, allocation, group_of=None, group_names=()):
    """{seq: cost in whole cents} of every product line, for the per-item file and the order lines alike.

    Rounded with a running total per month, channel and platform, in the per-item file's row order: a line is
    within a cent of its own cost, and any set of whole rows adds up to that file.
    """
    platform_of = {r.line.seq: r.doc.platform for r in allocation.products}
    group_index = {name: i for i, name in enumerate(group_names)}
    group_of = group_of or {}
    totals = defaultdict(list)
    for l in lines:
        if kinds[l.seq] == "product":
            totals[(l.month, channel_of[l.seq], platform_of.get(l.seq, ""))].append(l)
    out = {}
    for group in totals.values():
        running, done = ZERO, 0
        for l in sorted(group, key=lambda l: (l.doc_date, l.item_code, group_index.get(group_of.get(l.seq), -1), l.seq)):
            running += l.cost
            now = to_cents(running)
            out[l.seq] = now - done
            done = now
    return out


def item_day_rows(lines, kinds, channel_of, shares, allocation, market_channel, channels, data_from,
                  brands=None, group_of=None, group_names=()):
    """One row per day x channel x item (x customer group) of product lines, with every voucher
    and fee inside it.

    - Marketplace products take their allocated voucher and fee shares. A share that came from a
      later document with no products (a fee-only document) is dated on that document's day, so
      each month ties to the feed.
    - Other channels take their document's discount share (fees are never shared there).
    - Deductions on no product go to `unallocated` per month and channel. A fee line off the
      marketplace is never a marketplace fee: it goes to that channel's `other_charges` (#520 S3b).
    - Cost is rounded to cents by `line_cost_cents`, so the rows add up to the rounded month total.
    - Returned units and sales come from lines with a negative quantity (credit notes, till
      returns), positive; `units` and `net_sale` stay net.
    - `group_of` is {seq: customer group name or None}; `group_names` the file's group list. A
      row's customer_group is that group's index, or None outside the split channels.
    - `brands` is {item code: (brand, source)}: the item's brand by the one brand rule.
    Returns (items, rows, unallocated) in the file's list shapes (money in integer cents).
    """
    channel_index = {name: i for i, name in enumerate(channels)}
    group_index = {name: i for i, name in enumerate(group_names)}
    group_of = group_of or {}

    def group_at(l):
        name = group_of.get(l.seq)
        return None if name is None else group_index[name]

    def sort_key(key):
        return key[:3] + (-1 if key[3] is None else key[3],)
    results = {r.line.seq: r for r in allocation.products}
    sums = defaultdict(_row_sums)
    cost_of = line_cost_cents(lines, kinds, channel_of, allocation, group_of, group_names)
    cost_cents = defaultdict(int)
    unallocated = defaultdict(lambda: [ZERO, ZERO, ZERO])  # (month, channel, group) -> [discounts, fees, other]
    latest, latest_attr = {}, {}
    for l in lines:
        kind, channel = kinds[l.seq], channel_of[l.seq]
        if kind != "product":
            if channel != market_channel:
                bucket = unallocated[(l.month, channel, group_at(l))]
                if kind == "fee":
                    bucket[2] += l.subtotal
                else:  # a discount line: whatever share_discounts could not give to a product
                    bucket[0] += l.subtotal + shares[l.seq]
            continue
        order = (l.doc_date, l.seq)
        if l.item_code not in latest or order > latest[l.item_code][0]:
            latest[l.item_code] = (order, l)
        for attr in ("item_category", "item_brand"):
            value = getattr(l, attr)
            if value and order > latest_attr.get((l.item_code, attr), _NONE)[0]:
                latest_attr[(l.item_code, attr)] = (order, value)
        key = ((l.doc_date - data_from).days, channel_index[channel], l.item_code, group_at(l))
        if channel == market_channel:
            result = results[l.seq]
            discount, fees = result.discount_share, result.fee_share
            for late_doc, d_share, f_share in result.late_parts:
                discount -= d_share
                fees -= f_share
                late = sums[((late_doc.doc_date - data_from).days, key[1], l.item_code, key[3])]
                late["discount"] += d_share
                late["fees"] += f_share
        else:
            discount, fees = shares[l.seq], ZERO
        row = sums[key]
        row["units"] += l.qty
        row["gross"] += l.subtotal
        row["discount"] += discount
        row["fees"] += fees
        if l.subtotal == 0:
            row["giveaway_units"] += l.qty
        if l.qty < 0:
            row["returned_units"] -= l.qty
            row["returned_sales"] -= l.subtotal + discount
        cost_cents[key] += cost_of[l.seq]
    for u in allocation.unallocated:
        bucket = unallocated[(u["month"], market_channel, None)]
        bucket[0] += u["discounts"]
        bucket[1] += u["fees"]

    kept = []
    for key in sorted(sums, key=sort_key):
        v = sums[key]
        money = [to_cents(v["gross"]), to_cents(v["discount"]), to_cents(v["gross"] + v["discount"]),
                 cost_cents[key], to_cents(v["fees"])]
        units = [v["units"], v["giveaway_units"], v["returned_units"]]
        returned_sales = to_cents(v["returned_sales"])
        if any(money) or any(units) or returned_sales:
            kept.append((key, units, money, returned_sales))
    codes = sorted({key[2] for key, *_ in kept})
    item_index = {code: i for i, code in enumerate(codes)}
    items = []
    for code in codes:
        line = latest[code][1]
        brand = brands[code][0] if brands else latest_attr.get((code, "item_brand"), _NONE)[1]
        items.append([code, line.item_description, latest_attr.get((code, "item_category"), _NONE)[1],
                      brand, line.item_group])
    rows = [[key[0], key[1], item_index[key[2]], _number(units[0]), *money, _number(units[1]), _number(units[2]),
             returned_sales, key[3]] for key, units, money, returned_sales in kept]
    unalloc = [[month, channel_index[channel], to_cents(d), to_cents(f), grp, to_cents(o)]
               for (month, channel, grp), (d, f, o) in sorted(
                   unallocated.items(),
                   key=lambda kv: (kv[0][0], channel_index[kv[0][1]], -1 if kv[0][2] is None else kv[0][2]))
               if to_cents(d) or to_cents(f) or to_cents(o)]
    return items, rows, unalloc


def item_days_month_totals(rows, unallocated, data_from):
    """{(month, channel index): {sales, discounts, cost, fees, other_charges}} in cents: rows + unallocated."""
    out = defaultdict(lambda: {"sales": 0, "discounts": 0, "cost": 0, "fees": 0, "other_charges": 0})
    for r in rows:
        t = out[((data_from + timedelta(days=r[0])).strftime("%Y-%m"), r[1])]
        t["sales"] += r[6]
        t["discounts"] += r[5]
        t["cost"] += r[7]
        t["fees"] += r[8]
    at = {name: i for i, name in enumerate(UNALLOCATED_FIELDS)}
    for u in unallocated:
        t = out[(u[at["month"]], u[at["channel"]])]
        t["sales"] += u[at["discounts"]]
        t["discounts"] += u[at["discounts"]]
        t["fees"] += u[at["fees"]]
        t["other_charges"] += u[at["other_charges"]]
    return out


# ---------------------------------------------------------------------------------------------
# The documents behind the per-item file, off the marketplace (cost: finance folder only)

ORDER_LINES_SCHEMA = "xb.ac2.sales_order_lines"
ORDER_LINES_VERSION = 1
ORDER_LINES_NAME = "sales_order_lines.json.gz"
SHOPIFY_CHANNEL = "shopify"  # the settings' view of this name, as the extract's newest-invoice check
SHOPIFY_ORDER_RE = re.compile(r"#[0-9]{1,10}")
DOCUMENT_FIELDS = ("day", "channel", "doc_type", "doc_no", "shopify_order", "customer_group", "lines")
LINE_FIELDS = ("item", "units", "gross", "discount", "net_sale", "cost")
ORDER_LINES_BASIS = (
    "Every document off the marketplace, on its own day; a till receipt on the day it was rung. Money as in sales_item_days: ex-GST, credit notes and till "
    "returns negative, gross = before discounts, net sale = after the document's shared discounts, cost = AutoCount "
    "stock cost with goods from overseas suppliers at the supplier's full price. Shipping and discounts on no item "
    "are left out"
)


def order_documents(lines, kinds, channel_of, shares, allocation, market_channel, channels, data_from,
                    group_of=None, group_names=()):
    """One entry per document of every channel but the marketplace, with one line per item code.

    Nothing a person can type about a customer is carried: no name, code or description, and the Shopify order
    number only when it is one. Returns (item codes, documents, Shopify documents with something else in that field).
    """
    channel_index = {name: i for i, name in enumerate(channels)}
    group_index = {name: i for i, name in enumerate(group_names)}
    group_of = group_of or {}
    cost_of = line_cost_cents(lines, kinds, channel_of, allocation, group_of, group_names)
    heads, sums = {}, defaultdict(lambda: defaultdict(lambda: [ZERO, ZERO, ZERO, 0]))
    for l in lines:
        channel = channel_of[l.seq]
        if channel == market_channel:
            continue
        key = ((l.doc_date - data_from).days, channel_index[channel], l.doc_type, l.doc_no)
        heads.setdefault(key, l)
        if kinds[l.seq] == "product":
            item = sums[key][l.item_code]
            for i, value in enumerate((l.qty, l.subtotal, shares[l.seq], cost_of[l.seq])):
                item[i] += value
    codes = sorted({code for items in sums.values() for code in items})
    item_index = {code: i for i, code in enumerate(codes)}
    documents, odd_numbers = [], 0
    for key, head in sorted(heads.items()):
        order = head.mp_order_id if channel_of[head.seq] == SHOPIFY_CHANNEL else ""
        if order and not SHOPIFY_ORDER_RE.fullmatch(order):
            order, odd_numbers = "", odd_numbers + 1
        documents.append([*key, order, group_index.get(group_of.get(head.seq)), [
            [item_index[code], _number(units), to_cents(gross), to_cents(discount), to_cents(gross + discount), cost]
            for code, (units, gross, discount, cost) in sorted(sums[key].items())]])
    return codes, documents, odd_numbers


def order_lines_difference(codes, documents, items, rows, market_index):
    """Where the documents and the per-item file's rows first differ, as (day, channel index, item code), else None.

    Compared per day, channel, item and customer group: units, gross, discount, net sale and cost."""
    at = {name: i for i, name in enumerate(ROW_FIELDS)}
    figures = [at[name] for name in LINE_FIELDS[1:]]
    left = defaultdict(lambda: [ZERO] * len(figures))
    for r in rows:
        if r[at["channel"]] != market_index:
            key = (r[at["day"]], r[at["channel"]], items[r[at["item"]]][0], r[at["customer_group"]])
            left[key] = [Decimal(str(r[i])) for i in figures]
    for day, channel, _, _, _, group, lines in documents:
        for item, *values in lines:
            key = (day, channel, codes[item], group)
            left[key] = [have - Decimal(str(value)) for have, value in zip(left[key], values)]
    return min((key[:3] for key, rest in left.items() if any(rest)), default=None)
