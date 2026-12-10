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
#   post    one Purchase Invoice transferred from Purchase Consignment (PG)
#           lines: AddNew, header, PartialTransfer per line, a check of the
#           transferred lines BEFORE saving, a claim file, then Save.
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
. (Join-Path $PSScriptRoot "..\scripts\ac2_member_gateway_autocount_adapter.ps1")

$script:XbApTestBook = "AED_TESTINGAPI"
$script:XbApLiveBook = "AED_XBOUNDARIES"
$script:XbApAssemblies = @("AutoCount.dll", "AutoCount.Invoicing.dll", "AutoCount.Purchase.dll")
$script:XbApPiCommandType = "AutoCount.Invoicing.Purchase.PurchaseInvoice.PurchaseInvoiceCommand"
$script:XbApPiType = "AutoCount.Invoicing.Purchase.PurchaseInvoice.PurchaseInvoice"
# Must equal Poster.post_payload / _handle_undo in xb_ap_poster.py.
$script:XbApRequestKeys = @("fence_id", "payload_canonical", "payload_digest", "digest_salt", "assembly_pins")
$script:XbApPostKeys = @("book", "creditor_code", "doc_date", "supplier_invoice_no", "ref_no2", "description", "from_doc_type", "lines")
$script:XbApLineKeys = @("pc_doc_key", "pc_doc_no", "pc_dtl_key", "item_code", "uom", "qty", "unit_price")
$script:XbApCancelKeys = @("book", "doc_key", "doc_no", "ref_no2")
# AutoCount 2.2's TransferFrom enum names the Purchase Consignment "PurchaseConsignment".
$script:XbApFromDocTypeNames = @("PurchaseConsignment")
$script:XbApProbeMethods = @("Create", "AddNew", "Edit", "View", "CancelDocument", "Save", "PartialTransfer", "FullTransfer", "AddPartialTransferRow", "SetPartialTransfer")
$script:XbApProbeProperties = @("DataTableMaster", "DataTableDetail", "DocNo", "DocKey", "DocDate", "CreditorCode", "SupplierInvoiceNo", "RefNo2", "Description")
# The PI has no public RefNo2 property in 2.2.29.41: the marker lives in this column of the master row.
$script:XbApMarkerColumn = "RefNo2"
# The detail columns the pre-save check reads.
$script:XbApCheckColumns = @("ItemCode", "Qty", "UnitPrice", "FromDocType", "FromDocNo", "FromDocDtlKey")
# The last step named on stderr; every error answer repeats it.
$script:XbApLastStep = $null

function Write-XbApResult {
    param([Parameter(Mandatory)]$Value)
    [Console]::Out.WriteLine(($Value | ConvertTo-Json -Compress -Depth 6))
}

function ConvertTo-XbApCode {
    # Only bounded codes leave the process; vendor messages never do.
    param([AllowNull()][string]$Message)
    if ($Message -cmatch '^[a-z0-9_]{1,64}$') { return $Message }
    return "bridge_failed"
}

function Test-XbApOrdinal {
    param([AllowNull()][AllowEmptyString()][string]$A, [AllowNull()][AllowEmptyString()][string]$B)
    return [string]::Equals($A, $B, [StringComparison]::Ordinal)
}

function Assert-XbApBook {
    # The test book always; the live book only with -LiveOk (the poster sets
    # it only when the settings say live_ok). Anything else is refused.
    param([AllowNull()][AllowEmptyString()][string]$Book)
    if (Test-XbApOrdinal $Book $script:XbApTestBook) { return }
    if ((Test-XbApOrdinal $Book $script:XbApLiveBook) -and $LiveOk) { return }
    throw "target_book_not_allowed"
}

function Get-XbApSha256Hex {
    param([Parameter(Mandatory)][string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return (($sha.ComputeHash([System.IO.File]::ReadAllBytes($Path)) | ForEach-Object { $_.ToString("x2") }) -join "") }
    finally { $sha.Dispose() }
}

function Assert-XbApAssemblyPins {
    # Writes run only on the AutoCount build the test-book proof qualified.
    param([Parameter(Mandatory)][string]$Root, $Pins)
    if ($null -eq $Pins) { throw "autocount_build_not_qualified" }
    foreach ($name in $script:XbApAssemblies) {
        $property = $Pins.PSObject.Properties[$name]
        if ($null -eq $property -or $property.Value -isnot [string]) { throw "autocount_build_not_qualified" }
        $path = Join-Path $Root $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "autocount_build_not_qualified" }
        if ((Get-XbApSha256Hex -Path $path) -cne [string]$property.Value) { throw "autocount_build_not_qualified" }
    }
}

function ConvertTo-XbApRecord {
    # Exactly the named keys, nothing more or less.
    param($Raw, [Parameter(Mandatory)][string[]]$Names, [Parameter(Mandatory)][string]$Code)
    if ($null -eq $Raw -or $Raw -isnot [System.Management.Automation.PSCustomObject]) { throw $Code }
    $have = @($Raw.PSObject.Properties | ForEach-Object { $_.Name })
    if ($have.Count -ne $Names.Count) { throw $Code }
    foreach ($name in $Names) { if ($have -cnotcontains $name) { throw $Code } }
    return $Raw
}

function Get-XbApPayloadDigest {
    param([Parameter(Mandatory)][string]$Salt, [Parameter(Mandatory)][string]$PayloadCanonical)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Salt + ":" + $PayloadCanonical)
        return "sha256:" + (-join ($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString("x2") }))
    }
    finally { $sha.Dispose() }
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
    param([Parameter(Mandatory)]$Line)
    return @{ from_doc_type = $script:XbApFromDocTypeNames; doc_no = [string]$Line.pc_doc_no; item_code = [string]$Line.item_code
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

function Register-XbApAssemblyResolver {
    # One resolver for the probe and the real session: any version of a name
    # the AutoCount folder holds is served from that folder (as AutoCount's own
    # binding redirects would in Accounting.exe; powershell.exe has none).
    # Compiled, never a PowerShell scriptblock. A scriptblock handler (ours in
    # 912fa43, or the member adapter's) needs PowerShell's own resources; once
    # AutoCount's login has set a UI culture other than PowerShell's neutral
    # one, that lookup probes a satellite that does not exist, the failed bind
    # runs the handler again, and the process dies of a stack overflow
    # (0xC00000FD, VM proof r5; the same failure as the member sync's E5).
    # So this handler: re-pins the neutral UI culture on every resolve (the
    # adapter's handler, still registered during login, runs after it), never
    # re-enters on a thread, returns null at once for a name the folder does
    # not hold, and never throws. A CefSharp.* name missing from the folder
    # itself is looked for in its x64\ or x86\ subfolder, for this process's
    # CPU type (CefSharp.Core.Runtime on the VM); nothing outside the folder.
    param([Parameter(Mandatory)][string]$Root)
    if ($null -eq ("XbApPoster.AssemblyResolver" -as [type])) {
        try {
            Add-Type -TypeDefinition @'
using System;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Threading;
namespace XbApPoster {
    public static class AssemblyResolver {
        static string folder;
        static CultureInfo neutral;
        [ThreadStatic] static bool busy;
        public static string Folder { get { return folder; } }
        public static void Install(string root, CultureInfo culture) {
            if (folder != null) {
                if (!string.Equals(folder, root, StringComparison.OrdinalIgnoreCase)) { throw new InvalidOperationException("resolver_root_mismatch"); }
                return;
            }
            neutral = culture;
            folder = root;
            CultureInfo.DefaultThreadCurrentUICulture = culture;
            Thread.CurrentThread.CurrentUICulture = culture;
            AppDomain.CurrentDomain.AssemblyResolve += Resolve;
        }
        static Assembly Resolve(object sender, ResolveEventArgs args) {
            if (busy) { return null; }
            busy = true;
            try {
                if (!Thread.CurrentThread.CurrentUICulture.Equals(neutral)) { Thread.CurrentThread.CurrentUICulture = neutral; }
                string name = new AssemblyName(args.Name).Name;
                if (string.IsNullOrEmpty(name) || name.EndsWith(".resources", StringComparison.OrdinalIgnoreCase) || name.IndexOfAny(new char[] { '\\', '/', ':' }) >= 0) { return null; }
                string candidate = Path.Combine(folder, name + ".dll");
                if (!File.Exists(candidate) && name.StartsWith("CefSharp.", StringComparison.OrdinalIgnoreCase)) {
                    // CefSharp keeps its per-CPU assemblies (CefSharp.Core.Runtime) in x64\ or x86\;
                    // Accounting.exe picks the one for its own CPU type at start-up, as this does.
                    candidate = Path.Combine(Path.Combine(folder, Environment.Is64BitProcess ? "x64" : "x86"), name + ".dll");
                }
                if (!File.Exists(candidate)) { return null; }
                return Assembly.LoadFrom(candidate);
            }
            catch (Exception) { return null; }
            finally { busy = false; }
        }
    }
}
'@
        }
        catch { throw "assembly_resolver_unavailable" }
    }
    $neutral = [System.Management.Automation.PSObject].Assembly.GetCustomAttributes([System.Resources.NeutralResourcesLanguageAttribute], $false) | Select-Object -First 1
    if ($null -eq $neutral -or [string]::IsNullOrWhiteSpace($neutral.CultureName)) { throw "assembly_resolver_unavailable" }
    [XbApPoster.AssemblyResolver]::Install([System.IO.Path]::GetFullPath($Root), [System.Globalization.CultureInfo]::GetCultureInfo($neutral.CultureName))
}

function Get-XbApAssemblyLabel {
    # An assembly name and version, or a bare file name: never a folder path
    # (it could hold a Windows user name).
    param([AllowNull()][string]$FileName)
    if ([string]::IsNullOrWhiteSpace($FileName)) { return $null }
    $label = $null
    if ($FileName.IndexOfAny([char[]]@('\', '/', ':')) -lt 0) {
        try {
            $parsed = [System.Reflection.AssemblyName]::new($FileName)
            $label = $parsed.Name + $(if ($null -ne $parsed.Version) { ", Version=" + $parsed.Version } else { "" })
        }
        catch { $label = $null }
    }
    if ($null -eq $label) {
        $label = [System.IO.Path]::GetFileName(($FileName -replace '^file:/+', '').Replace('/', '\'))
    }
    if ($label -cmatch '^[A-Za-z0-9_][A-Za-z0-9_.,= -]{0,159}$') { return $label }
    return "unreadable"
}

function Get-XbApLoadDetail {
    # For an assembly that would not load: which one, its HRESULT and the type
    # of what stopped it. Names and numbers only, never the message text.
    param([Parameter(Mandatory)][System.Exception]$Exception)
    for ($e = $Exception; $null -ne $e; $e = $e.InnerException) {
        if ($e -is [System.IO.FileLoadException] -or $e -is [System.IO.FileNotFoundException] -or $e -is [System.BadImageFormatException]) {
            $detail = [ordered]@{ load_exception_type = $e.GetType().FullName; assembly = (Get-XbApAssemblyLabel -FileName $e.FileName); hresult = ("0x{0:X8}" -f $e.HResult) }
            if ($null -ne $e.InnerException) { $detail["inner_exception_type"] = $e.InnerException.GetType().FullName }
            return $detail
        }
    }
    return $null
}

function Get-XbApInnerException {
    param([Parameter(Mandatory)][System.Exception]$Exception)
    $current = $Exception
    while ($null -ne $current.InnerException -and ($current -is [System.Reflection.TargetInvocationException] -or
            $current -is [System.Management.Automation.MethodInvocationException] -or $current -is [System.Management.Automation.RuntimeException])) {
        $current = $current.InnerException
    }
    return $current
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

function Get-XbApRefusalHints {
    # The hint names whose pattern matches, comma-separated in a fixed order, or $null.
    param([AllowNull()][AllowEmptyString()][string]$Message)
    if ([string]::IsNullOrWhiteSpace($Message)) { return $null }
    $found = @($script:XbApRefusalHints.Keys | Where-Object { $Message -match $script:XbApRefusalHints[$_] })
    if ($found.Count -eq 0) { return "none" }
    return ($found -join ",")
}

function New-XbApVendorError {
    # A vendor exception becomes a fixed code, the call that threw and the
    # type name only (plus the assembly detail when a load failed, and for an
    # AutoCount refusal the fixed hint names its message matched).
    param([Parameter(Mandatory)][System.Exception]$Exception, [Parameter(Mandatory)][string]$Stage, [Parameter(Mandatory)][string]$CallName)
    $inner = Get-XbApInnerException -Exception $Exception
    $typeName = $inner.GetType().FullName
    $code = "ac2_call_failed"
    if ($typeName -like "AutoCount*") {
        $code = "ac2_refused_other"
        if ($typeName -match 'Duplicate') { $code = "ac2_refused_duplicate" }
        elseif ($typeName -match 'OverTransfer|QtyLessThanTransfered') { $code = "ac2_refused_over_transfer" }
        elseif ($typeName -match 'NotAllowToCancel|NotAllowCancel|CannotCancel') { $code = "ac2_refused_cancel" }
        elseif ($typeName -match 'AccessRight|Permission|NoRight|Unauthori') { $code = "ac2_refused_no_access_right" }
        elseif ($typeName -match 'IsCancelled') { $code = "ac2_refused_source_cancelled" }
    }
    $err = [System.Exception]::new($code)
    $err.Data["xb_stage"] = $Stage
    $err.Data["xb_exception_type"] = $typeName
    $err.Data["xb_call"] = $CallName
    if ($code -like "ac2_refused_*") {
        $hints = Get-XbApRefusalHints -Message $inner.Message
        if ($null -ne $hints) { $err.Data["xb_refusal_hints"] = $hints }
    }
    $load = Get-XbApLoadDetail -Exception $Exception
    if ($null -ne $load) { $err.Data["xb_load"] = $load }
    return $err
}

function Write-XbApStep {
    # One fixed name per line on stderr, written before each step, so a crash
    # that leaves no answer (a stack overflow kills the process) still shows
    # how far the bridge got. Names only, never values.
    param([Parameter(Mandatory)][string]$Name)
    $script:XbApLastStep = $Name
    [Console]::Error.WriteLine("XBSTEP " + $Name)
    [Console]::Error.Flush()
}

function Get-XbApErrorPlace {
    # Where an unexpected error was thrown: the script's file name and line
    # number, never its folder (it could hold a Windows user name).
    # The first frame of the script stack trace ("at <function>, <file>: line
    # <n>"), not InvocationInfo: that names the outermost call in this file.
    param([Parameter(Mandatory)]$Record)
    $top = ([string]$Record.ScriptStackTrace -split "`r?`n")[0]
    if ($top -notmatch ', (.+): line ([0-9]{1,6})$') { return $null }
    try { $place = [System.IO.Path]::GetFileName($Matches[1]) + ":" + $Matches[2] } catch { return $null }
    if ($place -cmatch '^[A-Za-z0-9_.-]{1,64}:[0-9]{1,6}$') { return $place }
    return $null
}

function ConvertFrom-XbApCell {
    # A detail cell's value, or $null when it is empty (DBNull): an empty cell
    # is a mismatch, never a cast failure with no name.
    param([AllowNull()]$Value)
    if ($null -eq $Value -or $Value -is [System.DBNull]) { return $null }
    return $Value
}

function Invoke-XbApVendor {
    param([Parameter(Mandatory)][scriptblock]$VendorBlock, [Parameter(Mandatory)][string]$Stage, [Parameter(Mandatory)][string]$CallName)
    Write-XbApStep -Name $CallName
    try { return (& $VendorBlock) }
    catch {
        $exception = $_.Exception
        if ($exception.Data.Contains("xb_stage")) { throw }
        throw (New-XbApVendorError -Exception $exception -Stage $Stage -CallName $CallName)
    }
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
    param([Parameter(Mandatory)]$Doc)
    $property = $Doc.GetType().GetProperty("DataTableDetail")
    if ($null -eq $property) { throw "sdk_surface_detail_unknown" }
    $table = $property.GetValue($Doc, $null)
    if ($table -isnot [System.Data.DataTable]) { throw "sdk_surface_detail_unknown" }
    foreach ($column in $script:XbApCheckColumns) {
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

function Get-XbApTransferProblem {
    # The first way the transferred rows differ from the plan, or $null:
    # the field, the problem and the plan line (from 1), or the row counts.
    # Names and numbers only, never values. Each PartialTransfer adds one row,
    # so row N answers plan line N: it must come from the planned PC (doc no,
    # type PG) with the planned item, quantity and price. AutoCount 2.2 leaves
    # FromDocDtlKey empty before Save (VM proof r8), so an empty key is allowed
    # here; a key that is there must be the planned PC line. After Save the
    # poster proves each PI line's PC line by SQL (its FromDocDtlKey, and the
    # PC line's TransferedQty grown by exactly the planned quantity).
    # Lines are checked before the row count, so an extra row still shows
    # that every planned line arrived.
    param([Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Rows, [Parameter(Mandatory)]$Request)
    $lines = @($Request.lines)
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $line = $lines[$i]
        $at = [string]($i + 1)
        if ($i -ge $Rows.Count) { break }
        $row = $Rows[$i]
        foreach ($field in @("ItemCode", "Qty", "UnitPrice", "FromDocType", "FromDocNo")) {
            if (Test-XbApEmptyCell $row[$field]) { return [ordered]@{ check_field = $field; check_problem = "empty"; check_line = $at } }
        }
        if (([string]$row["FromDocType"]).Trim() -cne "PG") { return [ordered]@{ check_field = "FromDocType"; check_problem = "differs"; check_line = $at } }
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
    }
    if ($Rows.Count -ne $lines.Count) {
        return [ordered]@{ check_field = "row_count"; check_problem = "differs"; rows_found = [string]$Rows.Count; rows_expected = [string]$lines.Count }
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
    # columns (names from Get-XbApSourceColumns) are filled. At most 100 rows.
    param([Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Rows, [Parameter(Mandatory)]$Request, [AllowEmptyCollection()][string[]]$SourceColumns = @())
    $lines = @($Request.lines)
    $out = @()
    $index = 0
    foreach ($row in $Rows) {
        $index++
        if ($index -gt 100) { break }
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

function Assert-XbApPostRequest {
    param([Parameter(Mandatory)]$Request)
    Assert-XbApBook -Book ([string]$Request.book)
    if ($null -eq $SessionFactory -and -not (Test-XbApOrdinal ([string]$Request.book) $TargetBook)) { throw "payload_book_mismatch" }
    if ([string]$Request.from_doc_type -cne "PG") { throw "post_request_invalid" }
    if ([string]$Request.ref_no2 -cnotmatch '^AUTO-[0-9A-F]{12}$') { throw "post_request_invalid" }
    if ([string]$Request.doc_date -cnotmatch '^[0-9]{4}-[0-9]{2}-[0-9]{2}$') { throw "post_request_invalid" }
    $lines = @($Request.lines)
    if ($lines.Count -lt 1 -or $lines.Count -gt 100) { throw "post_request_invalid" }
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
    # PartialTransfer per plan line. Nothing is saved here.
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request)
    $command = $Session.Command
    $doc = Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoiceCommand.AddNew" -VendorBlock { $command.AddNew() }
    Set-XbApHeader -Doc $doc -Request $Request
    $docType = $doc.GetType()
    foreach ($line in @($Request.lines)) {
        Write-XbApStep -Name "Bridge.TransferShape"
        $call = Resolve-XbApCall -Type $docType -Name "PartialTransfer" -Values (Get-XbApTransferValues -Line $line)
        if ($null -eq $call) { throw "sdk_surface_transfer_unknown" }
        [void](Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoice.PartialTransfer" -VendorBlock { $call.Method.Invoke($doc, [object[]]$call.Arguments) })
    }
    return , $doc  # never unrolled, whatever the document type implements
}

function Invoke-XbApTransferPreview {
    # Test book only (gated by the caller): a post's own steps and check with
    # no claim and no Save. The unsaved document is dropped with the process.
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request)
    $doc = Invoke-XbApTransferLines -Session $Session -Request $Request
    Write-XbApStep -Name "Bridge.CheckTransfer"
    $headerOk = $true
    try { Assert-XbApHeader -Doc $doc -Request $Request } catch { $headerOk = $false }
    $table = Get-XbApDetailTable -Doc $doc
    $rows = Get-XbApDetailRows -Table $table
    $problem = Get-XbApTransferProblem -Rows $rows -Request $Request
    $sourceColumns = Get-XbApSourceColumns -Table $table
    Write-XbApStep -Name "Bridge.PreviewDone"
    return [ordered]@{ ok = ($headerOk -and $null -eq $problem); header_ok = $headerOk; problem = $problem; rows_expected = @($Request.lines).Count
        rows_found = $rows.Count; source_columns = $sourceColumns; rows = (Get-XbApRowSummary -Rows $rows -Request $Request -SourceColumns $sourceColumns) }
}

function Invoke-XbApPost {
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request, [Parameter(Mandatory)][string]$ClaimPath)
    $doc = Invoke-XbApTransferLines -Session $Session -Request $Request
    $docType = $doc.GetType()
    # Nothing is saved unless the transferred lines are exactly the plan.
    Write-XbApStep -Name "Bridge.CheckTransfer"
    Assert-XbApHeader -Doc $doc -Request $Request
    $problem = Get-XbApTransferProblem -Rows (Get-XbApDetailRows -Table (Get-XbApDetailTable -Doc $doc)) -Request $Request
    if ($null -ne $problem) { throw (New-XbApMismatchError -Problem $problem) }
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

function New-XbApClaim {
    param([Parameter(Mandatory)][string]$ClaimPath)
    try { $stream = [System.IO.File]::Open($ClaimPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write) }
    catch { throw "fence_already_claimed" }
    $stream.Dispose()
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
    if (-not (Test-XbApOrdinal ([Environment]::GetEnvironmentVariable("XB_AC2_DATABASE_NAME", "Process")) $TargetBook)) { throw "book_environment_mismatch" }
    $user = [Environment]::GetEnvironmentVariable("XB_AC2_USER_ID", "Process")
    if ([string]::IsNullOrWhiteSpace($user) -or $user.Trim().ToLowerInvariant() -eq "sa") { throw "ac2_user_refused" }
    Write-XbApStep -Name "Bridge.Pins"
    Assert-XbApAssemblyPins -Root $AcRoot -Pins $Pins
    # Registered first, so it answers before the member adapter's handler.
    Write-XbApStep -Name "Bridge.Resolver"
    Register-XbApAssemblyResolver -Root $AcRoot
    Write-XbApStep -Name "Bridge.Login"
    $real = Initialize-XbAutoCountReviewedSession -AssemblyRoot $AcRoot
    Write-XbApStep -Name "Bridge.BookCheck"
    # The adapter's handler reads a variable of the function that has just
    # returned and calls cmdlets: once outside it, a load that reaches that
    # handler recurses until the process dies. The bridge's resolver stays.
    $adapterHandler = $real.PSObject.Properties["AssemblyResolveHandler"]
    if ($null -ne $adapterHandler -and $adapterHandler.Value -is [System.ResolveEventHandler]) {
        [System.AppDomain]::CurrentDomain.remove_AssemblyResolve($adapterHandler.Value)
    }
    [void][System.Reflection.Assembly]::LoadFrom((Join-Path $AcRoot "AutoCount.Purchase.dll"))
    $dbName = [string]$real.DBSetting.ExecuteScalar("SELECT DB_NAME()", [object[]]@())
    if (-not (Test-XbApOrdinal $dbName $TargetBook)) { throw "book_identity_mismatch" }
    Write-XbApStep -Name "Bridge.CommandType"
    $commandType = $null
    foreach ($assembly in [System.AppDomain]::CurrentDomain.GetAssemblies()) {
        $t = $assembly.GetType($script:XbApPiCommandType, $false, $false)
        if ($null -ne $t) { $commandType = $t; break }
    }
    if ($null -eq $commandType) { throw "sdk_surface_command_unknown" }
    $create = Find-XbAutoCountPublicStaticMethodByTypes -Type $commandType -Name "Create" -ParameterTypeNames @("AutoCount.Authentication.UserSession", "AutoCount.Data.DBSetting")
    if ($null -eq $create) { throw "sdk_surface_command_unknown" }
    $command = Invoke-XbApVendor -Stage "before_save" -CallName "PurchaseInvoiceCommand.Create" -VendorBlock { $create.Invoke($null, @($real.UserSession, $real.DBSetting)) }
    return [pscustomobject]@{ Command = $command; UserId = $user }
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
    $piType = $null
    foreach ($assembly in [System.AppDomain]::CurrentDomain.GetAssemblies()) {
        $t = $assembly.GetType($script:XbApPiType, $false, $false)
        if ($null -ne $t) { $piType = $t; break }
    }
    $transfer = $(if ($null -eq $piType) { $null } else { Resolve-XbApCall -Type $piType -Name "PartialTransfer" -Values (Get-XbApTransferValues -Line (New-XbApSampleLine)) })
    $save = $(if ($null -eq $piType) { $null } else { $piType.GetMethod("Save", [Type[]]@()) })
    $hasCommand = ($null -ne $session.Command)
    return [ordered]@{ ok = [bool]($hasCommand -and $null -ne $transfer -and $null -ne $save); command = $hasCommand; transfer = ($null -ne $transfer); save = ($null -ne $save) }
}

function Get-XbApMethodText {
    param([Parameter(Mandatory)][System.Reflection.MethodInfo]$Method)
    $params = @($Method.GetParameters() | ForEach-Object { $_.ParameterType.FullName + " " + $_.Name }) -join ", "
    return ("{0}{1}.{2}({3})" -f $(if ($Method.IsStatic) { "static " } else { "" }), $Method.DeclaringType.Name, $Method.Name, $params)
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
        $type = $null
        foreach ($assembly in [System.AppDomain]::CurrentDomain.GetAssemblies()) {
            $t = $assembly.GetType($typeName, $false, $false)
            if ($null -ne $t) { $type = $t; break }
        }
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
            $transfer = Resolve-XbApCall -Type $type -Name "PartialTransfer" -Values (Get-XbApTransferValues -Line $sampleLine)
            & $note "transfer" $transfer
            # The enum value the transfer passes as its first argument.
            $resolved["transfer_from"] = $(if ($null -eq $transfer) { $null } else { [string]$transfer.Arguments[0] })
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
        $payload = ConvertTo-XbApRecord -Raw $request.payload -Names $script:XbApPostKeys -Code "post_request_invalid"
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
    if ($FenceId -cnotmatch '^fence-[0-9a-f]{32}$') { throw "fence_id_invalid" }
    if ([string]::IsNullOrWhiteSpace($ClaimDirectory) -or -not (Test-Path -LiteralPath $ClaimDirectory -PathType Container)) { throw "claim_directory_invalid" }
    [DateTimeOffset]$deadline = [DateTimeOffset]::MinValue
    if (-not [DateTimeOffset]::TryParseExact([string]$WriteDeadlineUtc, "yyyy-MM-ddTHH:mm:ssZ", [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal, [ref]$deadline)) {
        throw "writer_deadline_invalid"
    }
    $remaining = ($deadline - [DateTimeOffset]::UtcNow).TotalMilliseconds
    if ($remaining -le 0) { throw "writer_deadline_expired" }
    if ($remaining -gt 3600000) { throw "writer_deadline_invalid" }
    $watchdogCallback = [System.Threading.TimerCallback]{
        param($State)
        try { [System.Diagnostics.Process]::GetCurrentProcess().Kill() } catch { }
    }
    $watchdog = [System.Threading.Timer]::new($watchdogCallback, $null, [int][Math]::Ceiling($remaining), -1)

    $line = [Console]::In.ReadLine()
    if ([string]::IsNullOrWhiteSpace($line)) { throw "bridge_input_missing" }
    try { $raw = $line | ConvertFrom-Json } catch { throw "bridge_request_invalid" }
    $request = ConvertTo-XbApRecord -Raw $raw -Names $script:XbApRequestKeys -Code "bridge_request_invalid"
    if ($request.fence_id -isnot [string] -or $request.fence_id -cne $FenceId) { throw "fence_binding_mismatch" }
    if ($request.payload_canonical -isnot [string] -or $request.digest_salt -isnot [string] -or
        (Get-XbApPayloadDigest -Salt $request.digest_salt -PayloadCanonical $request.payload_canonical) -cne [string]$request.payload_digest) {
        throw "payload_digest_mismatch"
    }
    try { $payloadRaw = $request.payload_canonical | ConvertFrom-Json } catch { throw "bridge_request_invalid" }
    $claimPath = Join-Path $ClaimDirectory ($FenceId + ".claim")
    if ($Operation -ceq "post") {
        $payload = ConvertTo-XbApRecord -Raw $payloadRaw -Names $script:XbApPostKeys -Code "post_request_invalid"
        Assert-XbApPostRequest -Request $payload
        $session = New-XbApSession -Pins $request.assembly_pins
        $result = Invoke-XbApPost -Session $session -Request $payload -ClaimPath $claimPath
    }
    else {
        $payload = ConvertTo-XbApRecord -Raw $payloadRaw -Names $script:XbApCancelKeys -Code "cancel_request_invalid"
        Assert-XbApBook -Book ([string]$payload.book)
        if ($null -eq $SessionFactory -and -not (Test-XbApOrdinal ([string]$payload.book) $TargetBook)) { throw "payload_book_mismatch" }
        if ([string]$payload.ref_no2 -cnotmatch '^AUTO-[0-9A-F]{12}$') { throw "cancel_request_invalid" }
        $session = New-XbApSession -Pins $request.assembly_pins
        $result = Invoke-XbApCancel -Session $session -Request $payload -ClaimPath $claimPath
    }
    Write-XbApResult -Value $result
    $exitCode = 0
}
catch {
    $record = $_
    $exception = $record.Exception
    $out = [ordered]@{ error = (ConvertTo-XbApCode -Message $exception.Message); stage = "before_save" }
    if ($null -ne $script:XbApLastStep) { $out["step"] = $script:XbApLastStep }
    $load = $null
    if ($exception.Data.Contains("xb_stage")) {
        $out.stage = [string]$exception.Data["xb_stage"]
        $out["exception_type"] = [string]$exception.Data["xb_exception_type"]
        $out["call"] = [string]$exception.Data["xb_call"]
        if ($exception.Data.Contains("xb_refusal_hints")) { $out["refusal_hints"] = [string]$exception.Data["xb_refusal_hints"] }
        if ($exception.Data.Contains("xb_load")) { $load = $exception.Data["xb_load"] }
    }
    else {
        # An assembly that would not load outside a wrapped call (for example
        # while reading the SDK's method signatures) is still named.
        $load = Get-XbApLoadDetail -Exception $exception
        if ($null -ne $load) { $out.error = "assembly_load_failed" }
        # Not one of the bridge's own codes (VM proof r6 held only
        # {"stage": "before_save"}): the type name and the line that threw.
        if ($out.error -ceq "bridge_failed" -or $out.error -ceq "assembly_load_failed") {
            $out["exception_type"] = (Get-XbApInnerException -Exception $exception).GetType().FullName
            $place = Get-XbApErrorPlace -Record $record
            if ($null -ne $place) { $out["at"] = $place }
        }
    }
    if ($null -ne $load) { foreach ($key in $load.Keys) { $out[$key] = $load[$key] } }
    # transfer_result_mismatch: which field and plan line, or the row counts (VM proof r7 could not tell).
    if ($exception.Data.Contains("xb_check")) {
        $check = $exception.Data["xb_check"]
        foreach ($key in $check.Keys) { $out[$key] = [string]$check[$key] }
    }
    if ($out.error -eq "fence_already_claimed") { $exitCode = 3 }
    Write-XbApResult -Value $out
}
finally {
    if ($null -ne $watchdog) { $watchdog.Dispose() }
}
exit $exitCode
