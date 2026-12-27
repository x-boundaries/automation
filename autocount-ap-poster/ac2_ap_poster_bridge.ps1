# #117 G1-AP2: AutoCount child bridge of the AP poster, one operation per
# process. Started only by autocount-ap-poster/xb_ap_poster.py. Protected
# values arrive only on stdin or in this process's own environment; stdout
# carries one JSON line; vendor messages never leave the process (only
# fixed codes and the .NET exception type name).
#
# Operations:
#   probe   read only, no login: sha256 of the pinned assemblies and the SDK
#           members this bridge needs (transfer, save, cancel, details), and
#           whether each has a shape this bridge can call.
#   post    one Purchase Invoice transferred from Purchase Consignment (PG) or
#           goods receipt (GR) lines: AddNew, header, PartialTransfer per line,
#           a check of the transferred lines BEFORE saving, a claim file, then
#           Save. A GR post also carries the bill's figures: currency, rate and
#           the GST tick go in with the header, freight is an added line, and
#           tax and total must be the bill's before anything is saved.
#   cancel  cancel one Purchase Invoice this poster made.
#   smoke   read only: the real session path up to PurchaseInvoiceCommand.Create
#           (pins, login, book check, Create), then the transfer and save
#           overloads a post would call, found by reflection. No AddNew, no
#           Save, no claim. Stdin: {"assembly_pins": {...}}.
#   preview test book only: a post's own steps (AddNew, header, PartialTransfer
#           per line, the check) with no claim and no Save; the document is
#           dropped. Reports the transferred rows (item code by its last 3
#           characters, numbers, source columns filled) and the check's
#           answer. Stdin: {"assembly_pins": {...}, "payload": {...post payload}}.
# Every error answer names the last step reached ("step"); one that is not a
# fixed code also gives the .NET type name and the script line that threw
# ("at": file name and line number only). transfer_result_mismatch names the
# field and plan line that differ (check_field, check_problem, check_line) or
# the row counts (rows_found, rows_expected), never values.
# Session sources, chosen before stdin is read:
#   synthetic: -SessionFactory returning a binding marked
#     XbApPosterSyntheticFake whose Command is not an AutoCount type (tests).
#   real: -TargetBook AED_TESTINGAPI, or AED_XBOUNDARIES only with -LiveOk;
#     assembly pins match; login through the reviewed member-gateway adapter
#     as the poster's own AutoCount user (never sa); DB_NAME() equals the book.
# post and cancel need a fence id bound to the stdin payload digest, an
# unexpired deadline (self-terminating watchdog) and an exclusive claim file
# created immediately before Save or CancelDocument. An existing claim exits 3.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet("probe", "post", "cancel", "smoke", "preview")][string]$Operation,
    [switch]$EnableProductionAdapter,
    [string]$FenceId,
    [string]$ClaimDirectory,
    [string]$WriteDeadlineUtc,
    [string]$TargetBook,
    [switch]$LiveOk,
    [string]$AcRoot = "C:\Program Files\AutoCount\Accounting 2.2",
    [scriptblock]$SessionFactory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
# The login adapter, the pins, the fence gate and the error codes, shared with the item probe.
. (Join-Path $PSScriptRoot "ac2_bridge_common.ps1")

$script:XbApTestBook = "AED_TESTINGAPI"
$script:XbApLiveBook = "AED_XBOUNDARIES"
$script:XbApAssemblies = @("AutoCount.dll", "AutoCount.Invoicing.dll", "AutoCount.Purchase.dll")
$script:XbApPiCommandType = "AutoCount.Invoicing.Purchase.PurchaseInvoice.PurchaseInvoiceCommand"
$script:XbApPiType = "AutoCount.Invoicing.Purchase.PurchaseInvoice.PurchaseInvoice"
# Must equal Poster.post_payload / _handle_undo in xb_ap_poster.py.
$script:XbApPostKeys = @("book", "creditor_code", "doc_date", "supplier_invoice_no", "ref_no2", "description", "from_doc_type", "lines")
# A stock bill (from_doc_type GR) also carries BillFigures.record() of xb_ap_poster.py.
$script:XbApFiguresKeys = @("currency", "rate", "inclusive", "tax_code", "tax_total", "total", "limit", "charges")
$script:XbApChargeKeys = @("item_code", "uom", "amount")
# The pc_* names mean the source document, whatever its kind.
$script:XbApLineKeys = @("pc_doc_key", "pc_doc_no", "pc_dtl_key", "item_code", "uom", "qty", "unit_price")
$script:XbApCancelKeys = @("book", "doc_key", "doc_no", "ref_no2")
# Must equal MAX_LINES in xb_ap_poster.py.
$script:XbApMaxLines = 400
# Must equal MAX_CHARGES there.
$script:XbApMaxCharges = 20
# AutoCount 2.2's TransferFrom name of each source document the bridge may take lines from.
$script:XbApTransferFromNames = @{ PG = "PurchaseConsignment"; GR = "GoodsReceiveNote" }
$script:XbApProbeMethods = @("Create", "AddNew", "Edit", "View", "CancelDocument", "Save", "PartialTransfer", "FullTransfer", "AddPartialTransferRow", "SetPartialTransfer")
$script:XbApProbeProperties = @("DataTableMaster", "DataTableDetail", "DocNo", "DocKey", "DocDate", "CreditorCode", "SupplierInvoiceNo", "RefNo2", "Description")
# The PI has no public RefNo2 property in 2.2.29.41: the marker lives in this column of the master row.
$script:XbApMarkerColumn = "RefNo2"
# The detail columns the pre-save check reads.
$script:XbApCheckColumns = @("ItemCode", "Qty", "UnitPrice", "FromDocType", "FromDocNo", "FromDocDtlKey")
# What a stock bill sets on the header and on an added charge line (names read on AutoCount 2.2.29.41, step L0 of #197),
# and the master row columns that hold what AutoCount made of it.
$script:XbApFigureProperties = @("CurrencyCode", "CurrencyRate", "InclusiveTax")
$script:XbApChargeProperties = @("ItemCode", "UOM", "Qty", "UnitPrice", "TaxCode")
$script:XbApFigureColumns = @("CurrencyCode", "CurrencyRate", "InclusiveTax", "Tax", "FinalTotal")

function Assert-XbApBook {
    # The test book always; the live book only with -LiveOk (the poster sets
    # it only when the settings say live_ok). Anything else is refused.
    param([AllowNull()][AllowEmptyString()][string]$Book)
    if (Test-XbApOrdinal $Book $script:XbApTestBook) { return }
    if ((Test-XbApOrdinal $Book $script:XbApLiveBook) -and $LiveOk) { return }
    throw "target_book_not_allowed"
}

function Get-XbApParamRole {
    # Maps an SDK parameter name to the value the bridge supplies. Names, not
    # positions: an overload with any unknown parameter is never called.
    param([Parameter(Mandatory)][string]$Name)
    $n = $Name.ToLowerInvariant()
    if ($n -match '^foc(qty)?$') { return "foc_qty" }
    if ($n -match '^transferfrom$|^(from|source)?doc(ument)?type$') { return "from_doc_type" }
    if ($n -match '^(from|source)?(doc)?(dtl|detail)key$') { return "dtl_key" }
    if ($n -match '^(from|source)?dockey$') { return "doc_key" }
    if ($n -match '^(transferfrom|from|source)?docno$') { return "doc_no" }
    if ($n -match '^itemcode$') { return "item_code" }
    if ($n -match '^uom$') { return "uom" }
    if ($n -match '^(transfer(ed)?)?qty$|^quantity$') { return "qty" }
    if ($n -match '^(login)?user(id|name)?$') { return "user_id" }
    return $null
}

function ConvertTo-XbApArgument {
    # Returns @($true, value) or @($false) when the value cannot fit the type.
    param([Parameter(Mandatory)][Type]$Type, $Value)
    if ($Type.IsEnum) {
        $names = [Enum]::GetNames($Type)
        foreach ($candidate in @($Value)) {
            foreach ($name in $names) {
                if ([string]::Equals($name, [string]$candidate, [StringComparison]::OrdinalIgnoreCase)) { return @($true, [Enum]::Parse($Type, $name)) }
            }
        }
        return @($false)
    }
    $first = @($Value)[0]
    switch ($Type.FullName) {
        "System.String" { return @($true, [string]$first) }
        "System.Int64" { return @($true, [long]$first) }
        "System.Int32" { return @($true, [int]$first) }
        "System.Decimal" { return @($true, [decimal]$first) }
    }
    return @($false)
}

function Resolve-XbApCall {
    # The single public overload named $Name whose parameters map one to one
    # onto EXACTLY the supplied roles (each converts; none missing, none
    # left over). An overload with an unknown parameter, or one that would
    # leave a supplied value unused (for example PartialTransfer without the
    # PC line key, or CancelDocument by number when the key is given), is
    # never called. None or several -> $null.
    param([Parameter(Mandatory)][Type]$Type, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][hashtable]$Values, [switch]$Static)
    $flags = [System.Reflection.BindingFlags]::Public -bor ($(if ($Static) { [System.Reflection.BindingFlags]::Static } else { [System.Reflection.BindingFlags]::Instance }))
    $found = @()
    foreach ($method in $Type.GetMethods($flags)) {
        if ($method.Name -cne $Name) { continue }
        $parameters = $method.GetParameters()
        if ($parameters.Count -ne $Values.Count) { continue }
        $callArgs = @()
        $used = @{}
        $ok = $true
        foreach ($parameter in $parameters) {
            $role = Get-XbApParamRole -Name $parameter.Name
            if ($null -eq $role -or -not $Values.ContainsKey($role) -or $used.ContainsKey($role)) { $ok = $false; break }
            $converted = ConvertTo-XbApArgument -Type $parameter.ParameterType -Value $Values[$role]
            if (-not $converted[0]) { $ok = $false; break }
            $used[$role] = $true
            $callArgs += , $converted[1]
        }
        if ($ok) { $found += , @{ Method = $method; Arguments = $callArgs } }
    }
    if ($found.Count -ne 1) { return $null }
    return $found[0]
}

# The values each SDK call is given. Shared by the real calls and the probe,
# so the probe proves the very overloads a post or cancel will use.
function Get-XbApTransferValues {
    param([Parameter(Mandatory)]$Line, [Parameter(Mandatory)][string]$FromDocType)
    return @{ from_doc_type = $script:XbApTransferFromNames[$FromDocType]; doc_no = [string]$Line.pc_doc_no; item_code = [string]$Line.item_code
        uom = [string]$Line.uom; qty = [decimal]$Line.qty; foc_qty = [decimal]0; dtl_key = [long]$Line.pc_dtl_key }
}

function Get-XbApCommandCancelValues {
    param([Parameter(Mandatory)][long]$DocKey, [Parameter(Mandatory)][string]$UserId)
    return @{ doc_key = $DocKey; user_id = $UserId }
}

function Get-XbApEditValues {
    param([Parameter(Mandatory)][long]$DocKey)
    return @{ doc_key = $DocKey }
}

function Get-XbApDocumentCancelValues {
    param([Parameter(Mandatory)][string]$UserId)
    return @{ user_id = $UserId }
}

function Get-XbApMasterRow {
    # The PI's master row (DataTableMaster, one live row) holding the marker column.
    param([Parameter(Mandatory)]$Doc)
    $property = $Doc.GetType().GetProperty("DataTableMaster")
    if ($null -eq $property) { throw "sdk_surface_master_unknown" }
    $table = $property.GetValue($Doc, $null)
    if ($table -isnot [System.Data.DataTable] -or -not $table.Columns.Contains($script:XbApMarkerColumn)) { throw "sdk_surface_master_unknown" }
    $rows = @($table.Rows | Where-Object { $_.RowState -ne [System.Data.DataRowState]::Deleted })
    if ($rows.Count -ne 1) { throw "sdk_surface_master_unknown" }
    return $rows[0]
}

function Get-XbApMarker {
    param([Parameter(Mandatory)]$Doc)
    $value = (Get-XbApMasterRow -Doc $Doc)[$script:XbApMarkerColumn]
    if ($value -is [System.DBNull]) { return "" }
    return [string]$value
}

# Fixed hint names for an AutoCount refusal, each set when its pattern is in
# the vendor message. Only these names leave the bridge, never the message:
# VM proof r10 refused at Save with a bare AutoCount.AppException, and the
# cause (a supplier invoice number a cancelled PI still holds) was inferred.
$script:XbApRefusalHints = [ordered]@{
    supplier_invoice_no = 'supplier\s*inv(oice)?\.?\s*no|supplier\s+invoice'
    duplicate           = 'duplicat|already\s+(exist|used|been\s+used|in\s+use)|\bexists\b'
    cancelled           = 'cancel'
    period_closed       = 'period|closed|locked'
    access_right        = 'access\s*right|permission|not\s+authori|unauthori'
    credit_limit        = 'credit\s*limit|overdue'
    quantity            = '\bqty\b|quantity|transfer'
    stock               = 'stock|negative'
    date                = '\bdate\b'
}

function ConvertFrom-XbApCell {
    # A detail cell's value, or $null when it is empty (DBNull): an empty cell
    # is a mismatch, never a cast failure with no name.
    param([AllowNull()]$Value)
    if ($null -eq $Value -or $Value -is [System.DBNull]) { return $null }
    return $Value
}

function Test-XbApEmptyCell {
    param([AllowNull()]$Value)
    $value = ConvertFrom-XbApCell $Value
    return ($null -eq $value -or ($value -is [string] -and [string]::IsNullOrWhiteSpace($value)))
}

function ConvertTo-XbApLong {
    # A cell as a whole number, or $null when it is empty or not one.
    param([AllowNull()]$Value)
    $value = ConvertFrom-XbApCell $Value
    if ($null -eq $value) { return $null }
    try { return [long]$value } catch { return $null }
}

function ConvertTo-XbApDecimal {
    param([AllowNull()]$Value)
    $value = ConvertFrom-XbApCell $Value
    if ($null -eq $value) { return $null }
    try { return [System.Convert]::ToDecimal($value, [System.Globalization.CultureInfo]::InvariantCulture) } catch { return $null }
}

function Get-XbApDetailTable {
    param([Parameter(Mandatory)]$Doc, [AllowEmptyCollection()][string[]]$AlsoNeeded = @())
    $property = $Doc.GetType().GetProperty("DataTableDetail")
    if ($null -eq $property) { throw "sdk_surface_detail_unknown" }
    $table = $property.GetValue($Doc, $null)
    if ($table -isnot [System.Data.DataTable]) { throw "sdk_surface_detail_unknown" }
    foreach ($column in $script:XbApCheckColumns + $AlsoNeeded) {
        if (-not $table.Columns.Contains($column)) { throw "sdk_surface_detail_unknown" }
    }
    return , $table
}

function Get-XbApDetailRows {
    param([Parameter(Mandatory)][System.Data.DataTable]$Table)
    $rows = @()
    foreach ($row in $Table.Rows) {
        if ($row.RowState -eq [System.Data.DataRowState]::Deleted) { continue }
        $rows += , $row
    }
    return , $rows
}

function Get-XbApFigures {
    # The figures of a stock bill, or $null for a consignment invoice.
    param([Parameter(Mandatory)]$Request)
    $property = $Request.PSObject.Properties["figures"]
    if ($null -eq $property) { return $null }
    return $property.Value
}

function Get-XbApFigureValues {
    # What AutoCount has in the master row for a stock bill: text, and numbers as text.
    param([Parameter(Mandatory)]$Doc)
    $master = Get-XbApMasterRow -Doc $Doc
    $values = [ordered]@{}
    foreach ($column in $script:XbApFigureColumns) {
        if (-not $master.Table.Columns.Contains($column)) { throw "sdk_surface_figures_unknown" }
        $cell = ConvertFrom-XbApCell $master[$column]
        if ($column -ceq "CurrencyCode" -or $column -ceq "InclusiveTax") { $values[$column] = $(if ($null -eq $cell) { $null } else { ([string]$cell).Trim() }) }
        else { $values[$column] = Get-XbApNumberText $cell }
    }
    return $values
}

function Get-XbApFigureProblem {
    # The first way AutoCount's own currency, rate, GST tick, tax or total differ from the bill's, or $null.
    # Without a tax code the tax must be exactly nothing; else tax and total may be off by the rounding limit.
    param([Parameter(Mandatory)]$Values, [Parameter(Mandatory)]$Figures)
    $limit = [decimal]$Figures.limit
    $taxLimit = $(if ([string]$Figures.tax_code -ceq "") { [decimal]0 } else { $limit })
    $wrong = [ordered]@{
        CurrencyCode = { $Values["CurrencyCode"] -cne [string]$Figures.currency }
        CurrencyRate = { [decimal]$Values["CurrencyRate"] -ne [decimal]$Figures.rate }
        InclusiveTax = { $Values["InclusiveTax"] -cne $(if ($Figures.inclusive) { "T" } else { "F" }) }
        Tax          = { [Math]::Abs([decimal]$Values["Tax"] - [decimal]$Figures.tax_total) -gt $taxLimit }
        FinalTotal   = { [Math]::Abs([decimal]$Values["FinalTotal"] - [decimal]$Figures.total) -gt $limit }
    }
    foreach ($field in $wrong.Keys) {
        if ($null -eq $Values[$field]) { return [ordered]@{ check_field = $field; check_problem = "empty" } }
        if (& $wrong[$field]) { return [ordered]@{ check_field = $field; check_problem = "differs" } }
    }
    return $null
}

function Test-XbApSameText {
    # An empty cell and "" are the same.
    param([AllowNull()]$Cell, [AllowEmptyString()][string]$Text)
    $have = $(if (Test-XbApEmptyCell $Cell) { "" } else { ([string]$Cell).Trim() })
    return [string]::Equals($have, $Text.Trim(), [StringComparison]::OrdinalIgnoreCase)
}

function Get-XbApChargeProblem {
    # The first way an added charge line differs from the plan, or $null. It must come from no document.
    param([Parameter(Mandatory)]$Row, [Parameter(Mandatory)]$Charge, [Parameter(Mandatory)]$Figures, [Parameter(Mandatory)][string]$At)
    $wrong = $null
    if (-not (Test-XbApEmptyCell $Row["FromDocType"])) { $wrong = "FromDocType" }
    elseif (-not (Test-XbApSameText $Row["ItemCode"] ([string]$Charge.item_code))) { $wrong = "ItemCode" }
    elseif (-not (Test-XbApSameText $Row["UOM"] ([string]$Charge.uom))) { $wrong = "UOM" }
    elseif ((ConvertTo-XbApDecimal $Row["Qty"]) -ne [decimal]1) { $wrong = "Qty" }
    elseif ((ConvertTo-XbApDecimal $Row["UnitPrice"]) -ne [decimal]$Charge.amount) { $wrong = "UnitPrice" }
    elseif (-not (Test-XbApSameText $Row["TaxCode"] ([string]$Figures.tax_code))) { $wrong = "TaxCode" }
    if ($null -eq $wrong) { return $null }
    return [ordered]@{ check_field = $wrong; check_problem = "differs"; check_line = $At }
}

function Get-XbApTransferProblem {
    # The first way the transferred rows differ from the plan, or $null:
    # the field, the problem and the plan line (from 1), or the row counts.
    # Names and numbers only, never values. Each PartialTransfer adds one row,
    # so row N answers plan line N: it must come from the planned document (doc
    # no and type) with the planned item, quantity and price; a stock bill's line
    # also has its tax code, and its charge lines follow. AutoCount 2.2 leaves
    # FromDocDtlKey empty before Save (VM proof r8), so an empty key is allowed
    # here; a key that is there must be the planned PC line. After Save the
    # poster proves each PI line's PC line by SQL (its FromDocDtlKey, and the
    # PC line's TransferedQty grown by exactly the planned quantity).
    # Lines are checked before the row count, so an extra row still shows
    # that every planned line arrived.
    param([Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Rows, [Parameter(Mandatory)]$Request)
    $lines = @($Request.lines)
    $figures = Get-XbApFigures -Request $Request
    $charges = @($(if ($null -ne $figures) { $figures.charges }))
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $line = $lines[$i]
        $at = [string]($i + 1)
        if ($i -ge $Rows.Count) { break }
        $row = $Rows[$i]
        foreach ($field in @("ItemCode", "Qty", "UnitPrice", "FromDocType", "FromDocNo")) {
            if (Test-XbApEmptyCell $row[$field]) { return [ordered]@{ check_field = $field; check_problem = "empty"; check_line = $at } }
        }
        if (([string]$row["FromDocType"]).Trim() -cne [string]$Request.from_doc_type) { return [ordered]@{ check_field = "FromDocType"; check_problem = "differs"; check_line = $at } }
        if (-not [string]::Equals(([string]$row["FromDocNo"]).Trim(), ([string]$line.pc_doc_no).Trim(), [StringComparison]::OrdinalIgnoreCase)) {
            return [ordered]@{ check_field = "FromDocNo"; check_problem = "differs"; check_line = $at }
        }
        if (-not (Test-XbApEmptyCell $row["FromDocDtlKey"])) {
            $key = ConvertTo-XbApLong $row["FromDocDtlKey"]
            if ($null -eq $key) { return [ordered]@{ check_field = "FromDocDtlKey"; check_problem = "unreadable"; check_line = $at } }
            if ($key -ne [long]$line.pc_dtl_key) { return [ordered]@{ check_field = "FromDocDtlKey"; check_problem = "differs"; check_line = $at } }
        }
        if (-not [string]::Equals(([string]$row["ItemCode"]).Trim(), ([string]$line.item_code).Trim(), [StringComparison]::OrdinalIgnoreCase)) {
            return [ordered]@{ check_field = "ItemCode"; check_problem = "differs"; check_line = $at }
        }
        $qty = ConvertTo-XbApDecimal $row["Qty"]
        if ($null -eq $qty) { return [ordered]@{ check_field = "Qty"; check_problem = "unreadable"; check_line = $at } }
        if ($qty -ne [decimal]$line.qty) { return [ordered]@{ check_field = "Qty"; check_problem = "differs"; check_line = $at } }
        $price = ConvertTo-XbApDecimal $row["UnitPrice"]
        if ($null -eq $price) { return [ordered]@{ check_field = "UnitPrice"; check_problem = "unreadable"; check_line = $at } }
        if ([Math]::Abs($price - [decimal]$line.unit_price) -gt [decimal]"0.01") { return [ordered]@{ check_field = "UnitPrice"; check_problem = "differs"; check_line = $at } }
        if ($null -ne $figures -and -not (Test-XbApSameText $row["TaxCode"] ([string]$figures.tax_code))) {
            return [ordered]@{ check_field = "TaxCode"; check_problem = "differs"; check_line = $at }
        }
    }
    for ($i = 0; $i -lt $charges.Count; $i++) {
        $n = $lines.Count + $i
        if ($n -ge $Rows.Count) { break }
        $problem = Get-XbApChargeProblem -Row $Rows[$n] -Charge $charges[$i] -Figures $figures -At ([string]($n + 1))
        if ($null -ne $problem) { return $problem }
    }
    if ($Rows.Count -ne $lines.Count + $charges.Count) {
        return [ordered]@{ check_field = "row_count"; check_problem = "differs"; rows_found = [string]$Rows.Count; rows_expected = [string]($lines.Count + $charges.Count) }
    }
    return $null
}

function New-XbApMismatchError {
    param([Parameter(Mandatory)]$Problem)
    $err = [System.Exception]::new("transfer_result_mismatch")
    $err.Data["xb_check"] = $Problem
    return $err
}

function Get-XbApNumberText {
    param([AllowNull()]$Value)
    $number = ConvertTo-XbApDecimal $Value
    if ($null -eq $number) { return $null }
    return $number.ToString("0.############", [System.Globalization.CultureInfo]::InvariantCulture)
}

function Get-XbApRowSummary {
    # What the preview may show of each transferred row: the item code's last
    # 3 characters, numbers, the source type when it is a short code, which
    # plan line it belongs to, which checked cells are empty and which source
    # columns (names from Get-XbApSourceColumns) are filled. At most XbApMaxLines rows.
    param([Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Rows, [Parameter(Mandatory)]$Request, [AllowEmptyCollection()][string[]]$SourceColumns = @())
    $lines = @($Request.lines)
    $out = @()
    $index = 0
    foreach ($row in $Rows) {
        $index++
        if ($index -gt $script:XbApMaxLines) { break }
        $item = $(if (Test-XbApEmptyCell $row["ItemCode"]) { "" } else { ([string]$row["ItemCode"]).Trim() })
        $type = $(if (Test-XbApEmptyCell $row["FromDocType"]) { $null } else { ([string]$row["FromDocType"]).Trim() })
        if ($null -ne $type -and $type -cnotmatch '^[A-Za-z]{1,8}$') { $type = "other" }
        $key = ConvertTo-XbApLong $row["FromDocDtlKey"]
        $line = $null
        for ($i = 0; $i -lt $lines.Count; $i++) { if ($null -ne $key -and $key -eq [long]$lines[$i].pc_dtl_key) { $line = $i + 1; break } }
        $out += , [ordered]@{
            row = $index
            item_last3 = $(if ($item.Length -gt 3) { $item.Substring($item.Length - 3) } else { $item })
            qty = (Get-XbApNumberText $row["Qty"]); unit_price = (Get-XbApNumberText $row["UnitPrice"])
            from_doc_type = $type; from_doc_dtl_key = $(if ($null -eq $key) { $null } else { [string]$key }); plan_line = $line
            empty = @($script:XbApCheckColumns | Where-Object { Test-XbApEmptyCell $row[$_] })
            filled = @($SourceColumns | Where-Object { -not (Test-XbApEmptyCell $row[$_]) })
            numbers = (Get-XbApSourceNumbers -Row $row -SourceColumns $SourceColumns)
        }
    }
    return , $out
}

function Get-XbApSourceNumbers {
    # The value of each filled source column whose cell is a number (keys and
    # quantities), so the preview shows where AutoCount keeps the PC line link
    # before Save (VM proof r8: FromDocDtlKey is empty then). Numbers only.
    param([Parameter(Mandatory)]$Row, [AllowEmptyCollection()][string[]]$SourceColumns = @())
    $numbers = [ordered]@{}
    foreach ($column in $SourceColumns) {
        $value = ConvertFrom-XbApCell $Row[$column]
        if ($null -eq $value) { continue }
        $code = [System.Type]::GetTypeCode($value.GetType())
        if ($code -ge [System.TypeCode]::SByte -and $code -le [System.TypeCode]::Decimal) { $numbers[$column] = Get-XbApNumberText $value }
    }
    return $numbers
}

function Get-XbApSourceColumns {
    # Detail column names that may hold where a row came from (names only).
    param([Parameter(Mandatory)][System.Data.DataTable]$Table)
    return , @($Table.Columns | ForEach-Object { $_.ColumnName } | Where-Object { $_ -cmatch '^[A-Za-z0-9_]{1,64}$' -and $_ -match 'from|src|source|transfer|dtl|key' } | Select-Object -First 40)
}

function Set-XbApHeader {
    param([Parameter(Mandatory)]$Doc, [Parameter(Mandatory)]$Request)
    Write-XbApStep -Name "PurchaseInvoice.SetHeader"
    try {
        $Doc.CreditorCode = [string]$Request.creditor_code
        $Doc.DocDate = [datetime]::ParseExact([string]$Request.doc_date, "yyyy-MM-dd", [System.Globalization.CultureInfo]::InvariantCulture)
        $Doc.SupplierInvoiceNo = [string]$Request.supplier_invoice_no
        $Doc.Description = [string]$Request.description
        $figures = Get-XbApFigures -Request $Request
        if ($null -ne $figures) {
            # After the supplier and the date, which bring their own; the rate after the currency, for the same reason.
            $Doc.CurrencyCode = [string]$figures.currency
            $Doc.CurrencyRate = [decimal]$figures.rate
            $Doc.InclusiveTax = [bool]$figures.inclusive
        }
    }
    catch { throw (New-XbApVendorError -Exception $_.Exception -Stage "before_save" -CallName "PurchaseInvoice.SetHeader") }
    $master = Get-XbApMasterRow -Doc $Doc
    try { $master[$script:XbApMarkerColumn] = [string]$Request.ref_no2 }
    catch { throw (New-XbApVendorError -Exception $_.Exception -Stage "before_save" -CallName "PurchaseInvoice.SetMarker") }
}

function Assert-XbApHeader {
    param([Parameter(Mandatory)]$Doc, [Parameter(Mandatory)]$Request)
    if (-not (Test-XbApOrdinal ([string]$Doc.CreditorCode) ([string]$Request.creditor_code)) -or
        -not (Test-XbApOrdinal ([string]$Doc.SupplierInvoiceNo) ([string]$Request.supplier_invoice_no)) -or
        -not (Test-XbApOrdinal (Get-XbApMarker -Doc $Doc) ([string]$Request.ref_no2))) {
        throw "transfer_changed_header"
    }
}

function Add-XbApCharge {
    # One added line for freight or another charge. The item brings its own unit, price and tax code, so the
    # bill's values are set after it; the tax code only when it is not already right.
    param([Parameter(Mandatory)]$Doc, [Parameter(Mandatory)]$Charge, [Parameter(Mandatory)]$Figures)
    $add = $Doc.GetType().GetMethod("AddDetail", [Type[]]@())
    if ($null -eq $add) { throw "sdk_surface_charge_unknown" }
    $detail = Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoice.AddDetail" -VendorBlock { $add.Invoke($Doc, [object[]]@()) }
    if ($null -eq $detail) { throw "sdk_surface_charge_unknown" }
    $rows = Get-XbApDetailRows -Table (Get-XbApDetailTable -Doc $Doc -AlsoNeeded @("UOM", "TaxCode"))
    if ($rows.Count -eq 0) { throw "sdk_surface_charge_unknown" }
    $row = $rows[$rows.Count - 1]
    [void](Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoice.SetCharge" -VendorBlock {
            $detail.ItemCode = [string]$Charge.item_code
            $detail.UOM = [string]$Charge.uom
            $detail.Qty = [decimal]1
            $detail.UnitPrice = [decimal]$Charge.amount
            if (-not (Test-XbApSameText $row["TaxCode"] ([string]$Figures.tax_code))) { $detail.TaxCode = [string]$Figures.tax_code }
        })
}

function Assert-XbApFigures {
    # Must fit BillFigures.record() of xb_ap_poster.py.
    param([AllowNull()]$Figures)
    $bad = "post_request_invalid"
    [void](ConvertTo-XbApRecord -Raw $Figures -Names $script:XbApFiguresKeys -Code $bad)
    if ($Figures.currency -cnotmatch '^[A-Z]{3}$' -or $Figures.inclusive -isnot [bool]) { throw $bad }
    if ($Figures.tax_code -isnot [string] -or @("", "TX") -cnotcontains $Figures.tax_code) { throw $bad }
    if ([string]$Figures.rate -cnotmatch '^[0-9]{1,6}(\.[0-9]{1,12})?$' -or [decimal]$Figures.rate -le 0) { throw $bad }
    foreach ($name in @("tax_total", "total", "limit")) { if ([string]$Figures.$name -cnotmatch '^[0-9]{1,12}(\.[0-9]{1,2})?$') { throw $bad } }
    if ([decimal]$Figures.total -le 0 -or [decimal]$Figures.limit -gt 5) { throw $bad }
    $charges = @($Figures.charges)
    if ($charges.Count -gt $script:XbApMaxCharges) { throw $bad }
    foreach ($charge in $charges) {
        [void](ConvertTo-XbApRecord -Raw $charge -Names $script:XbApChargeKeys -Code $bad)
        if ($charge.item_code -isnot [string] -or $charge.item_code -cnotmatch '^\S(.{0,28}\S)?$') { throw $bad }
        if ($charge.uom -isnot [string] -or $charge.uom -cnotmatch '^\S(.{0,28}\S)?$') { throw $bad }
        if ([string]$charge.amount -cnotmatch '^[0-9]{1,12}(\.[0-9]{1,2})?$' -or [decimal]$charge.amount -le 0) { throw $bad }
    }
}

function ConvertTo-XbApPostPayload {
    # A post's exact keys: a stock bill has its figures, a consignment invoice has none.
    param([AllowNull()]$Raw)
    $names = $script:XbApPostKeys
    if ($Raw -is [System.Management.Automation.PSCustomObject] -and $null -ne $Raw.PSObject.Properties["from_doc_type"] -and [string]$Raw.from_doc_type -ceq "GR") { $names += "figures" }
    return ConvertTo-XbApRecord -Raw $Raw -Names $names -Code "post_request_invalid"
}

function Assert-XbApPostRequest {
    param([Parameter(Mandatory)]$Request)
    Assert-XbApBook -Book ([string]$Request.book)
    if ($null -eq $SessionFactory -and -not (Test-XbApOrdinal ([string]$Request.book) $TargetBook)) { throw "payload_book_mismatch" }
    if (@($script:XbApTransferFromNames.Keys) -cnotcontains [string]$Request.from_doc_type) { throw "post_request_invalid" }
    if ([string]$Request.from_doc_type -ceq "GR") { Assert-XbApFigures -Figures (Get-XbApFigures -Request $Request) }
    if ([string]$Request.ref_no2 -cnotmatch '^AUTO-[0-9A-F]{12}$') { throw "post_request_invalid" }
    if ([string]$Request.doc_date -cnotmatch '^[0-9]{4}-[0-9]{2}-[0-9]{2}$') { throw "post_request_invalid" }
    $lines = @($Request.lines)
    if ($lines.Count -lt 1 -or $lines.Count -gt $script:XbApMaxLines) { throw "post_request_invalid" }
    foreach ($line in $lines) {
        [void](ConvertTo-XbApRecord -Raw $line -Names $script:XbApLineKeys -Code "post_request_invalid")
        if ([string]$line.qty -cnotmatch '^[0-9]{1,9}(\.[0-9]{1,4})?$' -or [decimal]$line.qty -le 0) { throw "post_request_invalid" }
        if ([string]$line.unit_price -cnotmatch '^[0-9]{1,9}(\.[0-9]{1,6})?$') { throw "post_request_invalid" }
        if ($line.uom -isnot [string] -or $line.uom -cnotmatch '^\S(.{0,28}\S)?$') { throw "post_request_invalid" }
        if ($line.pc_doc_no -isnot [string] -or [string]::IsNullOrWhiteSpace($line.pc_doc_no)) { throw "post_request_invalid" }
    }
}

function Invoke-XbApTransferLines {
    # A post's steps before the check: AddNew, header and marker, then one
    # PartialTransfer per plan line, then one added line per charge of a stock
    # bill. Nothing is saved here.
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request)
    $command = $Session.Command
    $doc = Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoiceCommand.AddNew" -VendorBlock { $command.AddNew() }
    Set-XbApHeader -Doc $doc -Request $Request
    $docType = $doc.GetType()
    foreach ($line in @($Request.lines)) {
        Write-XbApStep -Name "Bridge.TransferShape"
        $call = Resolve-XbApCall -Type $docType -Name "PartialTransfer" -Values (Get-XbApTransferValues -Line $line -FromDocType ([string]$Request.from_doc_type))
        if ($null -eq $call) { throw "sdk_surface_transfer_unknown" }
        [void](Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoice.PartialTransfer" -VendorBlock { $call.Method.Invoke($doc, [object[]]$call.Arguments) })
    }
    $figures = Get-XbApFigures -Request $Request
    if ($null -ne $figures) { foreach ($charge in @($figures.charges)) { Add-XbApCharge -Doc $doc -Charge $charge -Figures $figures } }
    return , $doc  # never unrolled, whatever the document type implements
}

function Get-XbApCheck {
    # The document as it stands before Save: its detail table and rows, a stock bill's figures, and the first problem.
    param([Parameter(Mandatory)]$Doc, [Parameter(Mandatory)]$Request)
    $figures = Get-XbApFigures -Request $Request
    $table = Get-XbApDetailTable -Doc $Doc -AlsoNeeded @($(if ($null -ne $figures) { "UOM"; "TaxCode" }))
    $rows = Get-XbApDetailRows -Table $table
    $values = $(if ($null -eq $figures) { $null } else { Get-XbApFigureValues -Doc $Doc })
    $problem = Get-XbApTransferProblem -Rows $rows -Request $Request
    if ($null -eq $problem -and $null -ne $figures) { $problem = Get-XbApFigureProblem -Values $values -Figures $figures }
    return [pscustomobject]@{ Table = $table; Rows = $rows; Figures = $values; Problem = $problem }
}

function Invoke-XbApTransferPreview {
    # Test book only (gated by the caller): a post's own steps and check with
    # no claim and no Save. The unsaved document is dropped with the process.
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request)
    $doc = Invoke-XbApTransferLines -Session $Session -Request $Request
    Write-XbApStep -Name "Bridge.CheckTransfer"
    $headerOk = $true
    try { Assert-XbApHeader -Doc $doc -Request $Request } catch { $headerOk = $false }
    $check = Get-XbApCheck -Doc $doc -Request $Request
    $sourceColumns = Get-XbApSourceColumns -Table $check.Table
    $figures = Get-XbApFigures -Request $Request
    $expected = @($Request.lines).Count + @($(if ($null -ne $figures) { $figures.charges })).Count
    Write-XbApStep -Name "Bridge.PreviewDone"
    $out = [ordered]@{ ok = ($headerOk -and $null -eq $check.Problem); header_ok = $headerOk; problem = $check.Problem; rows_expected = $expected
        rows_found = $check.Rows.Count; source_columns = $sourceColumns; rows = (Get-XbApRowSummary -Rows $check.Rows -Request $Request -SourceColumns $sourceColumns) }
    if ($null -ne $figures) { $out["figures"] = $check.Figures }
    return $out
}

function Invoke-XbApPost {
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request, [Parameter(Mandatory)][string]$ClaimPath)
    $doc = Invoke-XbApTransferLines -Session $Session -Request $Request
    $docType = $doc.GetType()
    # Nothing is saved unless the lines, and a stock bill's figures, are the plan's.
    Write-XbApStep -Name "Bridge.CheckTransfer"
    Assert-XbApHeader -Doc $doc -Request $Request
    $check = Get-XbApCheck -Doc $doc -Request $Request
    if ($null -ne $check.Problem) { throw (New-XbApMismatchError -Problem $check.Problem) }
    $save = $docType.GetMethod("Save", [Type[]]@())
    if ($null -eq $save) { throw "sdk_surface_save_unknown" }
    New-XbApClaim -ClaimPath $ClaimPath
    [void](Invoke-XbApVendor -Stage "save" -CallName "PurchaseInvoice.Save" -VendorBlock { $save.Invoke($doc, [object[]]@()) })
    return [ordered]@{ ok = $true; doc_no = [string]$doc.DocNo; doc_key = [long]$doc.DocKey }
}

function Invoke-XbApCancel {
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request, [Parameter(Mandatory)][string]$ClaimPath)
    $command = $Session.Command
    $call = Resolve-XbApCall -Type $command.GetType() -Name "CancelDocument" -Values (Get-XbApCommandCancelValues -DocKey ([long]$Request.doc_key) -UserId ([string]$Session.UserId))
    if ($null -ne $call) {
        New-XbApClaim -ClaimPath $ClaimPath
        [void](Invoke-XbApVendor -Stage "save" -CallName "PurchaseInvoiceCommand.CancelDocument" -VendorBlock { $call.Method.Invoke($command, [object[]]$call.Arguments) })
        return [ordered]@{ ok = $true; route = "command" }
    }
    $edit = Resolve-XbApCall -Type $command.GetType() -Name "Edit" -Values (Get-XbApEditValues -DocKey ([long]$Request.doc_key))
    if ($null -eq $edit) { throw "sdk_surface_cancel_unknown" }
    $doc = Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoiceCommand.Edit" -VendorBlock { $edit.Method.Invoke($command, [object[]]$edit.Arguments) }
    if ($null -eq $doc) { throw "cancel_pi_not_found" }
    if (-not (Test-XbApOrdinal (Get-XbApMarker -Doc $doc) ([string]$Request.ref_no2)) -or -not (Test-XbApOrdinal ([string]$doc.DocNo) ([string]$Request.doc_no))) { throw "cancel_not_our_pi" }
    $docCancel = Resolve-XbApCall -Type $doc.GetType() -Name "CancelDocument" -Values (Get-XbApDocumentCancelValues -UserId ([string]$Session.UserId))
    $save = $doc.GetType().GetMethod("Save", [Type[]]@())
    if ($null -eq $docCancel -or $null -eq $save) { throw "sdk_surface_cancel_unknown" }
    New-XbApClaim -ClaimPath $ClaimPath
    [void](Invoke-XbApVendor -Stage "save" -CallName "PurchaseInvoice.CancelDocument" -VendorBlock { $docCancel.Method.Invoke($doc, [object[]]$docCancel.Arguments) })
    [void](Invoke-XbApVendor -Stage "save" -CallName "PurchaseInvoice.Save" -VendorBlock { $save.Invoke($doc, [object[]]@()) })
    return [ordered]@{ ok = $true; route = "document" }
}

function Assert-XbApNotAutoCount {
    param([AllowNull()]$Value)
    if ($null -eq $Value) { return }
    if ($Value.GetType().Assembly.GetName().Name -like "AutoCount*") { throw "real_autocount_object_refused" }
}

function New-XbApSession {
    param($Pins)
    if ($null -ne $SessionFactory) {
        $bindings = @(& $SessionFactory)
        if ($bindings.Count -ne 1 -or $null -eq $bindings[0]) { throw "synthetic_session_binding_invalid" }
        $binding = $bindings[0]
        if ((Get-XbAutoCountBindingValue -Binding $binding -Name "XbApPosterSyntheticFake") -ne $true) { throw "synthetic_session_marker_missing" }
        $command = Get-XbAutoCountBindingValue -Binding $binding -Name "Command"
        Assert-XbApNotAutoCount -Value $command
        return [pscustomobject]@{ Command = $command; UserId = [string](Get-XbAutoCountBindingValue -Binding $binding -Name "UserId") }
    }
    $real = Connect-XbApReviewedSession -Root $AcRoot -Book $TargetBook -Pins $Pins
    [void][System.Reflection.Assembly]::LoadFrom((Join-Path $AcRoot "AutoCount.Purchase.dll"))
    Write-XbApStep -Name "Bridge.CommandType"
    $commandType = Find-XbApType -Name $script:XbApPiCommandType
    if ($null -eq $commandType) { throw "sdk_surface_command_unknown" }
    $create = Find-XbAutoCountPublicStaticMethodByTypes -Type $commandType -Name "Create" -ParameterTypeNames @("AutoCount.Authentication.UserSession", "AutoCount.Data.DBSetting")
    if ($null -eq $create) { throw "sdk_surface_command_unknown" }
    $command = Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoiceCommand.Create" -VendorBlock { $create.Invoke($null, @($real.UserSession, $real.DBSetting)) }
    return [pscustomobject]@{ Command = $command; UserId = $real.UserId }
}

function New-XbApSampleLine {
    # Values of the right types for finding overloads; never sent to AutoCount.
    return [pscustomobject]@{ pc_doc_no = "PC-PROBE"; item_code = "ITEM"; uom = "UNIT"; qty = "1"; pc_dtl_key = 1 }
}

function Invoke-XbApSessionSmoke {
    # Read only: the session a post uses, up to PurchaseInvoiceCommand.Create,
    # then the PartialTransfer and Save overloads a post would call, found by
    # reflection on the PI type after login. No AddNew, no Save, no claim.
    param($Pins)
    $session = New-XbApSession -Pins $Pins
    Write-XbApStep -Name "Bridge.SmokeShapes"
    $piType = Find-XbApType -Name $script:XbApPiType
    $transfer = $(if ($null -eq $piType) { $null } else { Resolve-XbApCall -Type $piType -Name "PartialTransfer" -Values (Get-XbApTransferValues -Line (New-XbApSampleLine) -FromDocType "PG") })
    $save = $(if ($null -eq $piType) { $null } else { $piType.GetMethod("Save", [Type[]]@()) })
    $hasCommand = ($null -ne $session.Command)
    return [ordered]@{ ok = [bool]($hasCommand -and $null -ne $transfer -and $null -ne $save); command = $hasCommand; transfer = ($null -ne $transfer); save = ($null -ne $save) }
}

function Test-XbApDependencies {
    # Read only: loads every assembly the AutoCount assemblies reference, the
    # way a post would (through the bridge's resolver), following only those
    # that come from the AutoCount folder. Reports each one that will not load
    # by name, HRESULT and exception types; no messages, no paths.
    param([Parameter(Mandatory)][string]$Root, [int]$Limit = 400)
    $prefix = $Root.TrimEnd('\') + '\'
    $seen = @{}
    $queue = [System.Collections.Generic.Queue[object]]::new()
    foreach ($assembly in [System.AppDomain]::CurrentDomain.GetAssemblies()) {
        $seen[$assembly.GetName().Name] = $true
        if (-not $assembly.IsDynamic -and $assembly.Location.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { $queue.Enqueue($assembly) }
    }
    $checked = 0
    $failed = @()
    while ($queue.Count -gt 0 -and $checked -lt $Limit) {
        foreach ($reference in $queue.Dequeue().GetReferencedAssemblies()) {
            if ($seen.ContainsKey($reference.Name)) { continue }
            $seen[$reference.Name] = $true
            $checked++
            try {
                $loaded = [System.Reflection.Assembly]::Load($reference)
                if (-not $loaded.IsDynamic -and $loaded.Location.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { $queue.Enqueue($loaded) }
            }
            catch {
                $detail = Get-XbApLoadDetail -Exception $_.Exception
                if ($null -eq $detail) { $detail = [ordered]@{ load_exception_type = (Get-XbApInnerException -Exception $_.Exception).GetType().FullName } }
                $detail["requested"] = Get-XbApAssemblyLabel -FileName $reference.FullName
                if ($failed.Count -lt 20) { $failed += , $detail }
            }
        }
    }
    return [ordered]@{ checked = $checked; failed = $failed; complete = ($queue.Count -eq 0) }
}

function Get-XbApStockSupport {
    # What a stock bill needs on top of a consignment invoice: the receipt as a source, the header figures and an added line.
    param([Parameter(Mandatory)][Type]$PiType, [Parameter(Mandatory)]$SampleLine)
    $canSet = { param($Type, $Name) $property = $Type.GetProperty($Name); $null -ne $property -and $null -ne $property.GetSetMethod() }
    $transfer = Resolve-XbApCall -Type $PiType -Name "PartialTransfer" -Values (Get-XbApTransferValues -Line $SampleLine -FromDocType "GR")
    $header = @($script:XbApFigureProperties | Where-Object { -not (& $canSet $PiType $_) })
    $add = $PiType.GetMethod("AddDetail", [Type[]]@())
    $charge = $(if ($null -eq $add) { , @("AddDetail") } else { , @($script:XbApChargeProperties | Where-Object { -not (& $canSet $add.ReturnType $_) }) })
    return [ordered]@{ supported = ($null -ne $transfer -and $header.Count -eq 0 -and $charge.Count -eq 0)
        transfer_from = $(if ($null -eq $transfer) { $null } else { [string]$transfer.Arguments[0] }); header_missing = $header; charge_line_missing = $charge }
}

function Invoke-XbApProbe {
    # Read only: loads the assemblies (no login, no database) and reports.
    $root = [System.IO.Path]::GetFullPath($AcRoot)
    $hashes = [ordered]@{}
    foreach ($name in $script:XbApAssemblies) {
        if (-not [System.IO.File]::Exists([System.IO.Path]::Combine($root, $name))) { throw "autocount_assembly_missing" }
    }
    # The same resolver a post or cancel uses.
    Register-XbApAssemblyResolver -Root $root
    foreach ($name in $script:XbApAssemblies) {
        $path = [System.IO.Path]::Combine($root, $name)
        $hashes[$name] = Get-XbApSha256Hex -Path $path
        [void][System.Reflection.Assembly]::LoadFrom($path)
    }
    $report = [ordered]@{ ok = $true; assembly_sha256 = $hashes; types = [ordered]@{} }
    $shapes = [ordered]@{}
    # The exact overload or property each shape resolved to (null = none, or ambiguous).
    $resolved = [ordered]@{}
    $sampleLine = New-XbApSampleLine
    $note = {
        param([string]$Shape, $Call)
        $shapes[$Shape] = ($null -ne $Call)
        $resolved[$Shape] = $(if ($null -eq $Call) { $null } elseif ($Call -is [System.Reflection.MethodInfo]) { Get-XbApMethodText -Method $Call } else { Get-XbApMethodText -Method $Call.Method })
    }
    foreach ($typeName in @($script:XbApPiCommandType, $script:XbApPiType)) {
        $type = Find-XbApType -Name $typeName
        if ($null -eq $type) { $report.types[$typeName] = "type_not_found"; continue }
        $chain = @()
        for ($b = $type; $null -ne $b; $b = $b.BaseType) { $chain += $b.FullName }
        $methods = @()
        try {
            $flags = [System.Reflection.BindingFlags]::Public -bor [System.Reflection.BindingFlags]::Instance -bor [System.Reflection.BindingFlags]::Static -bor [System.Reflection.BindingFlags]::FlattenHierarchy
            foreach ($m in $type.GetMethods($flags)) { if ($script:XbApProbeMethods -ccontains $m.Name) { $methods += Get-XbApMethodText -Method $m } }
        }
        catch { $methods += "methods_unreadable" }
        $props = @($script:XbApProbeProperties | Where-Object { $null -ne $type.GetProperty($_) })
        $report.types[$typeName] = [ordered]@{ base_chain = $chain; methods = @($methods | Sort-Object); properties = $props }
        if ($typeName -ceq $script:XbApPiType) {
            $transfer = Resolve-XbApCall -Type $type -Name "PartialTransfer" -Values (Get-XbApTransferValues -Line $sampleLine -FromDocType "PG")
            & $note "transfer" $transfer
            # The enum value the transfer passes as its first argument.
            $resolved["transfer_from"] = $(if ($null -eq $transfer) { $null } else { [string]$transfer.Arguments[0] })
            $report["stock"] = Get-XbApStockSupport -PiType $type -SampleLine $sampleLine
            & $note "save" $type.GetMethod("Save", [Type[]]@())
            foreach ($tableName in @("DataTableDetail", "DataTableMaster")) {
                $property = $type.GetProperty($tableName)
                $shape = $(if ($tableName -ceq "DataTableDetail") { "details" } else { "master" })
                $ok = ($null -ne $property -and $property.PropertyType -eq [System.Data.DataTable])
                $shapes[$shape] = $ok
                $resolved[$shape] = $(if ($ok) { "{0}.{1} : System.Data.DataTable" -f $property.DeclaringType.Name, $property.Name } else { $null })
            }
            # Present only when a public RefNo2 property exists; the bridge uses the master row column either way.
            $resolved["refno2_property"] = $(if ($null -ne $type.GetProperty("RefNo2")) { "RefNo2" } else { $null })
            & $note "document_cancel" (Resolve-XbApCall -Type $type -Name "CancelDocument" -Values (Get-XbApDocumentCancelValues -UserId "x"))
        }
        else {
            & $note "create" (Find-XbAutoCountPublicStaticMethodByTypes -Type $type -Name "Create" -ParameterTypeNames @("AutoCount.Authentication.UserSession", "AutoCount.Data.DBSetting"))
            & $note "command_cancel" (Resolve-XbApCall -Type $type -Name "CancelDocument" -Values (Get-XbApCommandCancelValues -DocKey 1 -UserId "x"))
            & $note "edit" (Resolve-XbApCall -Type $type -Name "Edit" -Values (Get-XbApEditValues -DocKey 1))
        }
    }
    $report["shapes"] = $shapes
    $report["resolved"] = $resolved
    $report["dependencies"] = Test-XbApDependencies -Root $root
    $report["supported"] = [bool]($shapes.Contains("transfer") -and $shapes["transfer"] -and $shapes["save"] -and $shapes["details"] -and $shapes["master"] -and
        $shapes["create"] -and ($shapes["command_cancel"] -or ($shapes["edit"] -and $shapes["document_cancel"])))
    return $report
}

$exitCode = 1
$watchdog = $null
try {
    if ($Operation -ceq "probe") {
        Write-XbApResult -Value (Invoke-XbApProbe)
        exit 0
    }
    if ($Operation -ceq "smoke") {
        # The real session only: no synthetic factory, a book the bridge allows.
        if ($null -ne $SessionFactory -or [string]::IsNullOrEmpty($TargetBook)) { throw "autocount_real_bridge_disabled" }
        Assert-XbApBook -Book $TargetBook
        $line = [Console]::In.ReadLine()
        if ([string]::IsNullOrWhiteSpace($line)) { throw "bridge_input_missing" }
        try { $raw = $line | ConvertFrom-Json } catch { throw "bridge_request_invalid" }
        $request = ConvertTo-XbApRecord -Raw $raw -Names @("assembly_pins") -Code "bridge_request_invalid"
        Write-XbApResult -Value (Invoke-XbApSessionSmoke -Pins $request.assembly_pins)
        exit 0
    }
    if ($Operation -ceq "preview") {
        # The test book only (never -LiveOk), or a synthetic session in tests.
        if ($null -ne $SessionFactory -and -not [string]::IsNullOrEmpty($TargetBook)) { throw "synthetic_session_with_target_book" }
        if ($null -eq $SessionFactory) {
            if ([string]::IsNullOrEmpty($TargetBook)) { throw "autocount_real_bridge_disabled" }
            if ($LiveOk -or -not (Test-XbApOrdinal $TargetBook $script:XbApTestBook)) { throw "preview_test_book_only" }
        }
        $line = [Console]::In.ReadLine()
        if ([string]::IsNullOrWhiteSpace($line)) { throw "bridge_input_missing" }
        try { $raw = $line | ConvertFrom-Json } catch { throw "bridge_request_invalid" }
        $request = ConvertTo-XbApRecord -Raw $raw -Names @("assembly_pins", "payload") -Code "bridge_request_invalid"
        $payload = ConvertTo-XbApPostPayload -Raw $request.payload
        Assert-XbApPostRequest -Request $payload
        if (-not (Test-XbApOrdinal ([string]$payload.book) $script:XbApTestBook)) { throw "preview_test_book_only" }
        $session = New-XbApSession -Pins $request.assembly_pins
        Write-XbApResult -Value (Invoke-XbApTransferPreview -Session $session -Request $payload)
        exit 0
    }
    if (-not $EnableProductionAdapter) { throw "autocount_adapter_disabled" }
    if ($null -eq $SessionFactory -and [string]::IsNullOrEmpty($TargetBook)) { throw "autocount_real_bridge_disabled" }
    if ($null -ne $SessionFactory -and -not [string]::IsNullOrEmpty($TargetBook)) { throw "synthetic_session_with_target_book" }
    if ($null -eq $SessionFactory) { Assert-XbApBook -Book $TargetBook }
    Assert-XbApClaimGate -Fence $FenceId -Directory $ClaimDirectory
    $watchdog = Start-XbApWatchdog -DeadlineUtc $WriteDeadlineUtc

    $request = Read-XbApFencedRequest -Fence $FenceId
    $claimPath = Join-Path $ClaimDirectory ($FenceId + ".claim")
    if ($Operation -ceq "post") {
        $payload = ConvertTo-XbApPostPayload -Raw $request.Payload
        Assert-XbApPostRequest -Request $payload
        $session = New-XbApSession -Pins $request.Pins
        $result = Invoke-XbApPost -Session $session -Request $payload -ClaimPath $claimPath
    }
    else {
        $payload = ConvertTo-XbApRecord -Raw $request.Payload -Names $script:XbApCancelKeys -Code "cancel_request_invalid"
        Assert-XbApBook -Book ([string]$payload.book)
        if ($null -eq $SessionFactory -and -not (Test-XbApOrdinal ([string]$payload.book) $TargetBook)) { throw "payload_book_mismatch" }
        if ([string]$payload.ref_no2 -cnotmatch '^AUTO-[0-9A-F]{12}$') { throw "cancel_request_invalid" }
        $session = New-XbApSession -Pins $request.Pins
        $result = Invoke-XbApCancel -Session $session -Request $payload -ClaimPath $claimPath
    }
    Write-XbApResult -Value $result
    $exitCode = 0
}
catch {
    $out = Get-XbApErrorAnswer -Record $_
    if ($out.error -eq "fence_already_claimed") { $exitCode = 3 }
    Write-XbApResult -Value $out
}
finally {
    if ($null -ne $watchdog) { $watchdog.Dispose() }
}
exit $exitCode
