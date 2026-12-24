/*
  #245 hourly stock balance export: owner-run live check. READ-ONLY.

  NOT RUN BY THE BUILD. The owner runs it once, off-peak, after an explicit OK (runbook step V3),
  with sqlcmd variable mode, for example:
      sqlcmd -S <instance> -E -d <book database> -v ExpectedDb="<book database>" -i stock_balance_hourly_live_check.readonly.template.sql

  SELECT and aggregates only. No item-level rows, no free-text columns, no cost columns, no
  writes, no database setting changes. dbo.ChangeLog is never read.
*/
SET NOCOUNT ON;

IF DB_NAME() <> N'$(ExpectedDb)'
BEGIN
    RAISERROR (N'Wrong database context: stopping before any read.', 16, 1);
    SET NOEXEC ON;
END;

SET LOCK_TIMEOUT 5000;
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;

-- 1. Row counts.
SELECT
    (SELECT COUNT_BIG(*) FROM dbo.ItemBatchBalQty) AS ItemBatchBalQtyRows,
    (SELECT COUNT_BIG(*) FROM dbo.Item) AS ItemRows,
    (SELECT COUNT_BIG(*) FROM dbo.StockDTL) AS StockDTLRows;

-- 2. Per location: rows, non-zero rows, negative rows, SUM(BalQty).
SELECT
    b.Location,
    COUNT_BIG(*) AS BalanceRows,
    SUM(CASE WHEN b.BalQty <> 0 THEN 1 ELSE 0 END) AS NonZeroRows,
    SUM(CASE WHEN b.BalQty < 0 THEN 1 ELSE 0 END) AS NegativeRows,
    SUM(b.BalQty) AS SumBalQty
FROM dbo.ItemBatchBalQty AS b
GROUP BY b.Location
ORDER BY b.Location;

-- 3. Ledger match per ItemCode, UOM, Location, BatchNo: SUM(StockDTL.Qty) vs stored BalQty.
WITH bal AS (
    SELECT ItemCode, UOM, Location, ISNULL(BatchNo, N'') AS BatchNo, ISNULL(BalQty, 0) AS BalQty
    FROM dbo.ItemBatchBalQty
),
led AS (
    SELECT ItemCode, UOM, Location, ISNULL(BatchNo, N'') AS BatchNo, SUM(Qty) AS LedgerQty
    FROM dbo.StockDTL
    GROUP BY ItemCode, UOM, Location, ISNULL(BatchNo, N'')
)
SELECT
    SUM(CASE WHEN bal.ItemCode IS NOT NULL AND led.ItemCode IS NOT NULL AND bal.BalQty = led.LedgerQty THEN 1 ELSE 0 END) AS MatchCount,
    SUM(CASE WHEN bal.ItemCode IS NOT NULL AND led.ItemCode IS NOT NULL AND bal.BalQty <> led.LedgerQty THEN 1 ELSE 0 END) AS MismatchCount,
    SUM(CASE WHEN led.ItemCode IS NULL THEN 1 ELSE 0 END) AS BalanceOnlyCount,
    SUM(CASE WHEN bal.ItemCode IS NULL THEN 1 ELSE 0 END) AS LedgerOnlyCount
FROM bal
FULL OUTER JOIN led
    ON led.ItemCode = bal.ItemCode
    AND led.UOM = bal.UOM
    AND led.Location = bal.Location
    AND led.BatchNo = bal.BatchNo;

-- 4. ChangeCount for the balance table (one index seek).
SELECT TableName, Counter
FROM dbo.ChangeCount
WHERE TableName = N'ItemBatchBalQty';

-- 5. Data and log size (MB).
SELECT
    type_desc AS FileType,
    CAST(SUM(CAST(size AS bigint)) * 8 / 1024.0 AS decimal(18, 1)) AS SizeMB
FROM sys.database_files
GROUP BY type_desc;

-- 6. Columns the item index reads (#245 dashboard v2). Run before pulling that code onto the VM:
--    a NULL means the column is missing and the export would fail as source_error.
SELECT
    COL_LENGTH(N'dbo.Item', N'ItemGroup') AS ItemGroupLength,
    COL_LENGTH(N'dbo.Item', N'ItemBrand') AS ItemBrandLength,
    COL_LENGTH(N'dbo.ItemUOM', N'BarCode') AS BarCodeLength,
    COL_LENGTH(N'dbo.ItemUOM', N'ReOLevel') AS ReOLevelLength,
    COL_LENGTH(N'dbo.ItemUOM', N'MinQty') AS MinQtyLength;

-- 7. Columns the #292 S2 analysis reads (attribute item master read + analysis read). Run before
--    setting analysis.enabled to true: a NULL means the column is missing. The item master read
--    would then fail the hourly run as source_error, and the analysis read would fail as
--    analysis_read_failed.
SELECT
    COL_LENGTH(N'dbo.Item', N'ItemCategory') AS ItemCategoryLength,
    COL_LENGTH(N'dbo.Item', N'ItemClass') AS ItemClassLength,
    COL_LENGTH(N'dbo.Item', N'Desc2') AS Desc2Length,
    COL_LENGTH(N'dbo.Item', N'UDF_StockSize') AS StockSizeLength,
    COL_LENGTH(N'dbo.Item', N'UDF_StockGender') AS StockGenderLength,
    COL_LENGTH(N'dbo.Item', N'UDF_StockColour') AS StockColourLength,
    COL_LENGTH(N'dbo.StockDTL', N'DocType') AS DocTypeLength,
    COL_LENGTH(N'dbo.StockDTL', N'DocKey') AS DocKeyLength,
    COL_LENGTH(N'dbo.IV', N'DocKey') AS IVDocKeyLength,
    COL_LENGTH(N'dbo.IV', N'DebtorCode') AS IVDebtorLength,
    COL_LENGTH(N'dbo.CN', N'DocKey') AS CNDocKeyLength,
    COL_LENGTH(N'dbo.CN', N'DebtorCode') AS CNDebtorLength,
    COL_LENGTH(N'dbo.DO', N'DocKey') AS DODocKeyLength,
    COL_LENGTH(N'dbo.DO', N'DebtorCode') AS DODebtorLength;

-- 8. #292 S2 AC3 reconciliation: units per DocType, location and month for stock-controlled
--    items, to compare with the "reconcile" rows of analysis_sales_daily.json.gz
--    (net_out = -SUM(Qty), qty_in = SUM of positive Qty). Totals only; no item, debtor or
--    document column. Months before the file's day0 are outside the file's window.
--    AutoCount's placeholder item is left out, as analysis.exclude_item_codes does (default
--    ["Default Item"]); if the VM settings list more codes, add each to the NOT IN list.
SELECT
    d.DocType,
    d.Location,
    CONVERT(char(7), d.DocDate, 126) AS DocMonth,
    -SUM(d.Qty) AS NetOut,
    SUM(CASE WHEN d.Qty > 0 THEN d.Qty ELSE 0 END) AS QtyIn
FROM dbo.StockDTL AS d
JOIN dbo.Item AS i ON i.ItemCode = d.ItemCode
WHERE d.DocType IN (N'OS', N'IV', N'DO', N'CN', N'GR', N'PI')
    AND i.StockControl <> N'F'
    AND d.ItemCode NOT IN (N'Default Item')
    AND d.DocDate < CAST(GETDATE() AS date)
GROUP BY d.DocType, d.Location, CONVERT(char(7), d.DocDate, 126)
ORDER BY d.DocType, d.Location, DocMonth;

-- 9. Columns the #292 S4 purchasing reads use. Run before setting analysis.purchasing.enabled to
--    true: a NULL means the column is missing and the purchasing reads would fail as
--    purchasing_read_failed (the buying files would still publish). The second query must show
--    a character type (char, nchar, varchar or nvarchar) for both Cancelled columns: the reads
--    compare them with N'T'. The third query counts documents per Cancelled value in each table
--    (counts only): expect 'F' and 'T' (NULL is read as not cancelled); any other value means
--    the 'T' convention does not hold, so stop and do not switch purchasing on.
SELECT
    COL_LENGTH(N'dbo.PO', N'DocKey') AS PODocKeyLength,
    COL_LENGTH(N'dbo.PO', N'DocNo') AS PODocNoLength,
    COL_LENGTH(N'dbo.PO', N'DocDate') AS PODocDateLength,
    COL_LENGTH(N'dbo.PO', N'CreditorCode') AS POCreditorCodeLength,
    COL_LENGTH(N'dbo.PO', N'CreditorName') AS POCreditorNameLength,
    COL_LENGTH(N'dbo.PO', N'Cancelled') AS POCancelledLength,
    COL_LENGTH(N'dbo.PODTL', N'DocKey') AS PODTLDocKeyLength,
    COL_LENGTH(N'dbo.PODTL', N'ItemCode') AS PODTLItemCodeLength,
    COL_LENGTH(N'dbo.PODTL', N'Qty') AS PODTLQtyLength,
    COL_LENGTH(N'dbo.PODTL', N'TransferedQty') AS PODTLTransferedQtyLength,
    COL_LENGTH(N'dbo.GR', N'DocKey') AS GRDocKeyLength,
    COL_LENGTH(N'dbo.GR', N'DocDate') AS GRDocDateLength,
    COL_LENGTH(N'dbo.GR', N'CreditorCode') AS GRCreditorCodeLength,
    COL_LENGTH(N'dbo.GR', N'CreditorName') AS GRCreditorNameLength,
    COL_LENGTH(N'dbo.GR', N'Cancelled') AS GRCancelledLength,
    COL_LENGTH(N'dbo.GRDTL', N'DocKey') AS GRDTLDocKeyLength,
    COL_LENGTH(N'dbo.GRDTL', N'ItemCode') AS GRDTLItemCodeLength,
    COL_LENGTH(N'dbo.GRDTL', N'Qty') AS GRDTLQtyLength,
    COL_LENGTH(N'dbo.GRDTL', N'FromDocType') AS GRDTLFromDocTypeLength,
    COL_LENGTH(N'dbo.GRDTL', N'FromDocNo') AS GRDTLFromDocNoLength;

SELECT TABLE_NAME, DATA_TYPE
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = N'dbo' AND COLUMN_NAME = N'Cancelled' AND TABLE_NAME IN (N'PO', N'GR')
ORDER BY TABLE_NAME;

SELECT N'PO' AS TableName, h.Cancelled, COUNT_BIG(*) AS Documents
FROM dbo.PO AS h
GROUP BY h.Cancelled
UNION ALL
SELECT N'GR' AS TableName, h.Cancelled, COUNT_BIG(*) AS Documents
FROM dbo.GR AS h
GROUP BY h.Cancelled
ORDER BY TableName, Cancelled;

-- 10. #292 S4 AC3 reconciliation: totals per month to compare with "reconcile_po" and
--     "reconcile_gr" in analysis_purchasing.json.gz, and the stale count with the manifest's
--     purchasing.stale_lines. Totals only: no item, creditor, document number, price or amount
--     column. Same filters as the exporter: cancelled documents out; items marked
--     not stock-controlled out (an item missing from the master is kept); placeholder out (add any
--     other analysis.exclude_item_codes to the NOT IN lists).
--     10a. PO lines per PO month: ordered, transferred (received), open (never below 0).
SELECT
    CONVERT(char(7), h.DocDate, 126) AS PoMonth,
    COUNT_BIG(*) AS Lines,
    SUM(COALESCE(l.Qty, 0)) AS Ordered,
    SUM(COALESCE(l.TransferedQty, 0)) AS Transferred,
    SUM(CASE WHEN COALESCE(l.Qty, 0) > COALESCE(l.TransferedQty, 0)
             THEN COALESCE(l.Qty, 0) - COALESCE(l.TransferedQty, 0) ELSE 0 END) AS OpenQty,
    SUM(CASE WHEN COALESCE(l.Qty, 0) > COALESCE(l.TransferedQty, 0) THEN 1 ELSE 0 END) AS OpenLines
FROM dbo.PODTL AS l
JOIN dbo.PO AS h ON h.DocKey = l.DocKey
LEFT JOIN dbo.Item AS i ON i.ItemCode = l.ItemCode
WHERE l.ItemCode IS NOT NULL
    AND COALESCE(h.Cancelled, N'F') <> N'T'
    AND COALESCE(i.StockControl, N'T') <> N'F'
    AND l.ItemCode NOT IN (N'Default Item')
    AND h.DocDate < CAST(GETDATE() AS date)
GROUP BY CONVERT(char(7), h.DocDate, 126)
ORDER BY PoMonth;

--     10b. GR lines per GR month: received, and the part copied from a (not cancelled) PO.
SELECT
    CONVERT(char(7), h.DocDate, 126) AS GrMonth,
    COUNT_BIG(*) AS Lines,
    SUM(COALESCE(g.Qty, 0)) AS Received,
    SUM(CASE WHEN po.DocNo IS NULL THEN 0 ELSE 1 END) AS LinkedLines,
    SUM(CASE WHEN po.DocNo IS NULL THEN 0 ELSE COALESCE(g.Qty, 0) END) AS LinkedUnits
FROM dbo.GRDTL AS g
JOIN dbo.GR AS h ON h.DocKey = g.DocKey
LEFT JOIN dbo.Item AS i ON i.ItemCode = g.ItemCode
LEFT JOIN (
    SELECT DISTINCT p.DocNo FROM dbo.PO AS p WHERE COALESCE(p.Cancelled, N'F') <> N'T'
) AS po ON g.FromDocType = N'PO' AND po.DocNo = g.FromDocNo
WHERE g.ItemCode IS NOT NULL
    AND COALESCE(h.Cancelled, N'F') <> N'T'
    AND COALESCE(i.StockControl, N'T') <> N'F'
    AND g.ItemCode NOT IN (N'Default Item')
    AND h.DocDate < CAST(GETDATE() AS date)
GROUP BY CONVERT(char(7), h.DocDate, 126)
ORDER BY GrMonth;

--     10c. Stale PO lines: open units and a PO date more than 60 days before yesterday (use the
--     VM's analysis.purchasing.stale_days if it is not 60).
SELECT
    COUNT_BIG(*) AS StaleLines,
    SUM(COALESCE(l.Qty, 0) - COALESCE(l.TransferedQty, 0)) AS StaleUnits
FROM dbo.PODTL AS l
JOIN dbo.PO AS h ON h.DocKey = l.DocKey
LEFT JOIN dbo.Item AS i ON i.ItemCode = l.ItemCode
WHERE l.ItemCode IS NOT NULL
    AND COALESCE(h.Cancelled, N'F') <> N'T'
    AND COALESCE(i.StockControl, N'T') <> N'F'
    AND l.ItemCode NOT IN (N'Default Item')
    AND h.DocDate < CAST(GETDATE() AS date)
    AND COALESCE(l.Qty, 0) > COALESCE(l.TransferedQty, 0)
    AND DATEDIFF(day, CAST(h.DocDate AS date), DATEADD(day, -1, CAST(GETDATE() AS date))) > 60;

-- 11. #246 L8-A stock adjustments. Run before setting analysis.adjustments.enabled to true.
--     11a. Columns the adjustment read uses: a NULL means the column is missing and the analysis
--     read would fail as analysis_read_failed.
SELECT
    COL_LENGTH(N'dbo.StockDTL', N'DocType') AS StockDTLDocTypeLength,
    COL_LENGTH(N'dbo.StockDTL', N'DocKey') AS StockDTLDocKeyLength,
    COL_LENGTH(N'dbo.ADJ', N'DocKey') AS ADJDocKeyLength,
    COL_LENGTH(N'dbo.ADJ', N'Description') AS ADJDescriptionLength,
    COL_LENGTH(N'dbo.StockTake', N'ToAdjDocKey') AS StockTakeToAdjDocKeyLength;

--     11b. Totals per kind, to compare with the analysis manifest's "adjustments.kinds" after the
--     first build (ledger_rows, units_in, units_out). Same rule as the exporter: SA rows after
--     golive_day (2026-07-31) and before today; stock items only; placeholder out. The patterns are
--     the default settings: use the VM's analysis.adjustments values if they differ. Totals only:
--     no item, description or document number comes back.
SELECT
    k.AdjustKind,
    COUNT_BIG(*) AS LedgerRows,
    SUM(CASE WHEN k.Qty > 0 THEN k.Qty ELSE 0 END) AS UnitsIn,
    SUM(CASE WHEN k.Qty < 0 THEN 0 - k.Qty ELSE 0 END) AS UnitsOut
FROM (
    SELECT d.Qty,
        CASE
            WHEN EXISTS (SELECT 1 FROM dbo.StockTake AS t WHERE t.ToAdjDocKey = d.DocKey) THEN N'stock_take'
            WHEN UPPER(h.Description) LIKE N'POSTED FROM STOCK TAKE%' THEN N'stock_take'
            WHEN UPPER(h.Description) LIKE N'%STAFF PURCHASE%' THEN N'staff_purchase'
            ELSE N'correction'
        END AS AdjustKind
    FROM dbo.StockDTL AS d
    LEFT JOIN dbo.ADJ AS h ON h.DocKey = d.DocKey
    LEFT JOIN dbo.Item AS i ON i.ItemCode = d.ItemCode
    WHERE d.DocType = N'SA'
        AND d.DocDate >= '2026-08-01' AND d.DocDate < CAST(GETDATE() AS date)
        AND COALESCE(i.StockControl, N'T') <> N'F'
        AND d.ItemCode NOT IN (N'Default Item')
) AS k
GROUP BY k.AdjustKind
ORDER BY k.AdjustKind;

-- 12. #197 S1 consignment and stock issue months. Run before setting analysis.consignment.enabled
--     to true, and again after a month closes. Totals only: no item, creditor, document number or
--     issue text comes back.
--     12a. Columns the reads use: a NULL means the column is missing and the consignment read would
--     fail as consignment_read_failed (the buying files still publish).
SELECT
    COL_LENGTH(N'dbo.PurchaseConsignment', N'DocKey') AS PCDocKeyLength,
    COL_LENGTH(N'dbo.PurchaseConsignment', N'CreditorCode') AS PCCreditorCodeLength,
    COL_LENGTH(N'dbo.PurchaseConsignment', N'CreditorName') AS PCCreditorNameLength,
    COL_LENGTH(N'dbo.PurchaseConsignment', N'Cancelled') AS PCCancelledLength,
    COL_LENGTH(N'dbo.PurchaseConsignmentDTL', N'DocKey') AS PCLineDocKeyLength,
    COL_LENGTH(N'dbo.PurchaseConsignmentDTL', N'ItemCode') AS PCLineItemCodeLength,
    COL_LENGTH(N'dbo.ISS', N'DocKey') AS ISSDocKeyLength,
    COL_LENGTH(N'dbo.ISS', N'Description') AS ISSDescriptionLength,
    COL_LENGTH(N'dbo.ISS', N'Cancelled') AS ISSCancelledLength,
    COL_LENGTH(N'dbo.StockDTL', N'ItemCode') AS StockDTLItemCodeLength,
    COL_LENGTH(N'dbo.StockDTL', N'Location') AS StockDTLLocationLength,
    COL_LENGTH(N'dbo.StockDTL', N'DocDate') AS StockDTLDocDateLength,
    COL_LENGTH(N'dbo.StockDTL', N'DocType') AS StockDTLDocTypeLength,
    COL_LENGTH(N'dbo.StockDTL', N'DocKey') AS StockDTLDocKeyLength,
    COL_LENGTH(N'dbo.StockDTL', N'Qty') AS StockDTLQtyLength;

--     12b. The Cancelled values of both headers: T is cancelled, anything else is live.
SELECT N'PurchaseConsignment' AS TableName, h.Cancelled, COUNT_BIG(*) AS Documents
FROM dbo.PurchaseConsignment AS h
GROUP BY h.Cancelled
UNION ALL
SELECT N'ISS', h.Cancelled, COUNT_BIG(*)
FROM dbo.ISS AS h
GROUP BY h.Cancelled;

--     12c. Consignment units per month and DocType: items of the consignment group, or on a Purchase
--     Consignment that is not cancelled. For one month, UnitsOut minus UnitsIn of OS, IV, DO and CN
--     together is sold, and of SI is issued. Compare them with the month file's vendor rows plus its
--     to_fix rows (not the not_consignment ones) plus its own_stock rows of that month: this query knows
--     only what is consignment now. Use the VM's groups, doc_types and exclude_item_codes if they differ.
SELECT
    CONVERT(char(7), d.DocDate, 126) AS StockMonth,
    d.DocType,
    COUNT_BIG(*) AS LedgerRows,
    SUM(CASE WHEN d.Qty < 0 THEN 0 - d.Qty ELSE 0 END) AS UnitsOut,
    SUM(CASE WHEN d.Qty > 0 THEN d.Qty ELSE 0 END) AS UnitsIn
FROM dbo.StockDTL AS d
LEFT JOIN dbo.ISS AS s ON d.DocType = N'SI' AND s.DocKey = d.DocKey
LEFT JOIN dbo.Item AS i ON i.ItemCode = d.ItemCode
WHERE d.DocType IN (N'OS', N'IV', N'DO', N'CN', N'SI', N'SA')
    AND COALESCE(s.Cancelled, N'F') <> N'T'
    AND d.DocDate >= '2026-12-01' AND d.DocDate < CAST(GETDATE() AS date)
    AND d.ItemCode NOT IN (N'Default Item')
    AND (i.ItemGroup IN (N'CSGN') OR EXISTS (
        SELECT 1 FROM dbo.PurchaseConsignmentDTL AS l
        JOIN dbo.PurchaseConsignment AS p ON p.DocKey = l.DocKey
        WHERE l.ItemCode = d.ItemCode AND COALESCE(p.Cancelled, N'F') <> N'T'))
GROUP BY CONVERT(char(7), d.DocDate, 126), d.DocType
ORDER BY StockMonth, d.DocType;

--     12d. Stock issues per month, every item: compare with the stock issue file's counts (documents
--     and units).
SELECT
    CONVERT(char(7), d.DocDate, 126) AS IssueMonth,
    COUNT(DISTINCT d.DocKey) AS Documents,
    0 - SUM(d.Qty) AS Units
FROM dbo.StockDTL AS d
LEFT JOIN dbo.ISS AS s ON s.DocKey = d.DocKey
WHERE d.DocType = N'SI'
    AND COALESCE(s.Cancelled, N'F') <> N'T'
    AND d.DocDate >= '2026-12-01' AND d.DocDate < CAST(GETDATE() AS date)
GROUP BY CONVERT(char(7), d.DocDate, 126)
ORDER BY IssueMonth;

-- 13. #292 row 20 hourly purchase order file. Run before setting purchase_orders.enabled to true, and
--     again beside the first run. Totals only: no order, item, vendor, document number or price comes back.
--     13a. Columns the reads use: a NULL means the column is missing and the read would fail as
--     po_read_failed (the hourly stock files still publish).
SELECT
    COL_LENGTH(N'dbo.PO', N'DocKey') AS PODocKeyLength,
    COL_LENGTH(N'dbo.PO', N'DocNo') AS PODocNoLength,
    COL_LENGTH(N'dbo.PO', N'DocDate') AS PODocDateLength,
    COL_LENGTH(N'dbo.PO', N'CreditorCode') AS POCreditorCodeLength,
    COL_LENGTH(N'dbo.PO', N'CreditorName') AS POCreditorNameLength,
    COL_LENGTH(N'dbo.PO', N'Cancelled') AS POCancelledLength,
    COL_LENGTH(N'dbo.PODTL', N'DocKey') AS PODTLDocKeyLength,
    COL_LENGTH(N'dbo.PODTL', N'DtlKey') AS PODTLDtlKeyLength,
    COL_LENGTH(N'dbo.PODTL', N'ItemCode') AS PODTLItemCodeLength,
    COL_LENGTH(N'dbo.PODTL', N'Qty') AS PODTLQtyLength,
    COL_LENGTH(N'dbo.PODTL', N'TransferedQty') AS PODTLTransferedQtyLength,
    COL_LENGTH(N'dbo.GR', N'DocKey') AS GRDocKeyLength,
    COL_LENGTH(N'dbo.GR', N'DocDate') AS GRDocDateLength,
    COL_LENGTH(N'dbo.GR', N'CreditorCode') AS GRCreditorCodeLength,
    COL_LENGTH(N'dbo.GR', N'CreditorName') AS GRCreditorNameLength,
    COL_LENGTH(N'dbo.GR', N'Cancelled') AS GRCancelledLength,
    COL_LENGTH(N'dbo.GRDTL', N'DocKey') AS GRDTLDocKeyLength,
    COL_LENGTH(N'dbo.GRDTL', N'DtlKey') AS GRDTLDtlKeyLength,
    COL_LENGTH(N'dbo.GRDTL', N'ItemCode') AS GRDTLItemCodeLength,
    COL_LENGTH(N'dbo.GRDTL', N'Qty') AS GRDTLQtyLength,
    COL_LENGTH(N'dbo.PI', N'DocKey') AS PIDocKeyLength,
    COL_LENGTH(N'dbo.PI', N'DocDate') AS PIDocDateLength,
    COL_LENGTH(N'dbo.PI', N'Cancelled') AS PICancelledLength,
    COL_LENGTH(N'dbo.DocTransfer', N'FromDocType') AS DocTransferFromDocTypeLength,
    COL_LENGTH(N'dbo.DocTransfer', N'FromDocKey') AS DocTransferFromDocKeyLength,
    COL_LENGTH(N'dbo.DocTransfer', N'FromDocDtlKey') AS DocTransferFromDocDtlKeyLength,
    COL_LENGTH(N'dbo.DocTransfer', N'ToDocType') AS DocTransferToDocTypeLength,
    COL_LENGTH(N'dbo.DocTransfer', N'ToDocKey') AS DocTransferToDocKeyLength,
    COL_LENGTH(N'dbo.DocTransfer', N'ToDocDtlKey') AS DocTransferToDocDtlKeyLength,
    COL_LENGTH(N'dbo.DocTransfer', N'Qty') AS DocTransferQtyLength;

--     13b. Cancelled values of purchase invoices (step 9 covers PO and GR): T is cancelled.
SELECT N'PI' AS TableName, h.Cancelled, COUNT_BIG(*) AS Documents
FROM dbo.PI AS h
GROUP BY h.Cancelled;

--     13c. AutoCount's received count against the linked receipts and invoices, over every live order line.
--     DifferentLines must be 0: the file trusts TransferedQty and takes only dates from the links.
SELECT
    COUNT_BIG(*) AS OrderLines,
    SUM(COALESCE(l.TransferedQty, 0)) AS ReceivedUnits,
    SUM(COALESCE(x.Units, 0)) AS LinkedUnits,
    SUM(CASE WHEN COALESCE(l.TransferedQty, 0) <> COALESCE(x.Units, 0) THEN 1 ELSE 0 END) AS DifferentLines
FROM dbo.PODTL AS l
JOIN dbo.PO AS h ON h.DocKey = l.DocKey
LEFT JOIN (
    SELECT t.FromDocDtlKey, SUM(t.Qty) AS Units
    FROM dbo.DocTransfer AS t
    WHERE t.FromDocType = N'PO' AND t.ToDocType IN (N'GR', N'PI')
    GROUP BY t.FromDocDtlKey
) AS x ON x.FromDocDtlKey = l.DtlKey
WHERE l.ItemCode IS NOT NULL AND COALESCE(h.Cancelled, N'F') <> N'T';

--     13d. Orders with units still to come: compare OpenOrders and OpenUnits with "open_orders" and
--     "open_units" in purchase_orders_manifest.json. Same filters as the exporter (add any other
--     analysis.exclude_item_codes to the NOT IN list). Units are summed per order and item, as in the file.
SELECT
    COUNT(DISTINCT s.DocKey) AS OpenOrders,
    COUNT_BIG(*) AS OpenOrderItems,
    SUM(s.Ordered - s.Received) AS OpenUnits
FROM (
    SELECT l.DocKey, SUM(COALESCE(l.Qty, 0)) AS Ordered, SUM(COALESCE(l.TransferedQty, 0)) AS Received
    FROM dbo.PODTL AS l
    JOIN dbo.PO AS h ON h.DocKey = l.DocKey
    LEFT JOIN dbo.Item AS i ON i.ItemCode = l.ItemCode
    WHERE l.ItemCode IS NOT NULL
        AND COALESCE(h.Cancelled, N'F') <> N'T'
        AND COALESCE(i.StockControl, N'T') <> N'F'
        AND l.ItemCode NOT IN (N'Default Item')
    GROUP BY l.DocKey, l.ItemCode
) AS s
WHERE s.Ordered > s.Received;

--     13e. Receipt lines with no order link, over the whole book. The file keeps those dated on or after
--     its oldest open order, so its "unlinked_units" is this number or lower.
SELECT
    COUNT_BIG(*) AS UnlinkedLines,
    SUM(COALESCE(g.Qty, 0)) AS UnlinkedUnits
FROM dbo.GRDTL AS g
JOIN dbo.GR AS h ON h.DocKey = g.DocKey
WHERE g.ItemCode IS NOT NULL
    AND COALESCE(h.Cancelled, N'F') <> N'T'
    AND NOT EXISTS (
        SELECT 1 FROM dbo.DocTransfer AS t
        WHERE t.FromDocType = N'PO' AND t.ToDocType = N'GR'
            AND t.ToDocKey = g.DocKey AND t.ToDocDtlKey = g.DtlKey);

SET NOEXEC OFF;
