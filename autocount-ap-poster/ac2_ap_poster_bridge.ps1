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
    [Parameter(Mandatory)][ValidateSet("probe", "post", "cancel")][string]$Operation,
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
$script:XbApLineKeys = @("pc_doc_key", "pc_doc_no", "pc_dtl_key", "item_code", "qty", "unit_price")
$script:XbApCancelKeys = @("book", "doc_key", "doc_no", "ref_no2")
$script:XbApFromDocTypeNames = @("PG", "PurchaseConsignment")
$script:XbApProbeMethods = @("Create", "AddNew", "Edit", "View", "CancelDocument", "Save", "PartialTransfer", "FullTransfer", "AddPartialTransferRow", "SetPartialTransfer")
$script:XbApProbeProperties = @("DataTableDetail", "DocNo", "DocKey", "DocDate", "CreditorCode", "SupplierInvoiceNo", "RefNo2", "Description")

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
    if ($n -match 'foc') { return "foc_qty" }
    if ($n -match '^(from|source)?doc(ument)?type$') { return "from_doc_type" }
    if ($n -match '^(from|source)?(doc)?(dtl|detail)key$') { return "dtl_key" }
    if ($n -match '^(from|source)?dockey$') { return "doc_key" }
    if ($n -match '^(from|source)?docno$') { return "doc_no" }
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
    # The single public overload named $Name whose every parameter maps to a
    # supplied role and converts; none or several -> $null.
    param([Parameter(Mandatory)][Type]$Type, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][hashtable]$Values, [switch]$Static)
    $flags = [System.Reflection.BindingFlags]::Public -bor ($(if ($Static) { [System.Reflection.BindingFlags]::Static } else { [System.Reflection.BindingFlags]::Instance }))
    $found = @()
    foreach ($method in $Type.GetMethods($flags)) {
        if ($method.Name -cne $Name) { continue }
        $callArgs = @()
        $ok = $true
        foreach ($parameter in $method.GetParameters()) {
            $role = Get-XbApParamRole -Name $parameter.Name
            if ($null -eq $role -or -not $Values.ContainsKey($role)) { $ok = $false; break }
            $converted = ConvertTo-XbApArgument -Type $parameter.ParameterType -Value $Values[$role]
            if (-not $converted[0]) { $ok = $false; break }
            $callArgs += , $converted[1]
        }
        if ($ok) { $found += , @{ Method = $method; Arguments = $callArgs } }
    }
    if ($found.Count -ne 1) { return $null }
    return $found[0]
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

function New-XbApVendorError {
    # A vendor exception becomes a fixed code plus its type name only.
    param([Parameter(Mandatory)][System.Exception]$Exception, [Parameter(Mandatory)][string]$Stage)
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
    return $err
}

function Invoke-XbApVendor {
    param([Parameter(Mandatory)][scriptblock]$VendorBlock, [Parameter(Mandatory)][string]$Stage)
    try { return (& $VendorBlock) }
    catch {
        $exception = $_.Exception
        if ($exception.Data.Contains("xb_stage")) { throw }
        throw (New-XbApVendorError -Exception $exception -Stage $Stage)
    }
}

function Get-XbApDetailRows {
    param([Parameter(Mandatory)]$Doc)
    $property = $Doc.GetType().GetProperty("DataTableDetail")
    if ($null -eq $property) { throw "sdk_surface_detail_unknown" }
    $table = $property.GetValue($Doc, $null)
    if ($table -isnot [System.Data.DataTable]) { throw "sdk_surface_detail_unknown" }
    foreach ($column in @("ItemCode", "Qty", "UnitPrice", "FromDocType", "FromDocDtlKey")) {
        if (-not $table.Columns.Contains($column)) { throw "sdk_surface_detail_unknown" }
    }
    $rows = @()
    foreach ($row in $table.Rows) {
        if ($row.RowState -eq [System.Data.DataRowState]::Deleted) { continue }
        $rows += , $row
    }
    return , $rows
}

function Set-XbApHeader {
    param([Parameter(Mandatory)]$Doc, [Parameter(Mandatory)]$Request)
    try {
        $Doc.CreditorCode = [string]$Request.creditor_code
        $Doc.DocDate = [datetime]::ParseExact([string]$Request.doc_date, "yyyy-MM-dd", [System.Globalization.CultureInfo]::InvariantCulture)
        $Doc.SupplierInvoiceNo = [string]$Request.supplier_invoice_no
        $Doc.RefNo2 = [string]$Request.ref_no2
        $Doc.Description = [string]$Request.description
    }
    catch { throw (New-XbApVendorError -Exception $_.Exception -Stage "before_save") }
}

function Assert-XbApHeader {
    param([Parameter(Mandatory)]$Doc, [Parameter(Mandatory)]$Request)
    if (-not (Test-XbApOrdinal ([string]$Doc.CreditorCode) ([string]$Request.creditor_code)) -or
        -not (Test-XbApOrdinal ([string]$Doc.SupplierInvoiceNo) ([string]$Request.supplier_invoice_no)) -or
        -not (Test-XbApOrdinal ([string]$Doc.RefNo2) ([string]$Request.ref_no2))) {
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
    }
}

function Invoke-XbApPost {
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request, [Parameter(Mandatory)][string]$ClaimPath)
    $command = $Session.Command
    $doc = Invoke-XbApVendor -Stage "before_save" -VendorBlock { $command.AddNew() }
    Set-XbApHeader -Doc $doc -Request $Request
    $docType = $doc.GetType()
    foreach ($line in @($Request.lines)) {
        $values = @{ from_doc_type = $script:XbApFromDocTypeNames; doc_key = [long]$line.pc_doc_key; dtl_key = [long]$line.pc_dtl_key; qty = [decimal]$line.qty; foc_qty = [decimal]0 }
        $call = Resolve-XbApCall -Type $docType -Name "PartialTransfer" -Values $values
        if ($null -eq $call) { throw "sdk_surface_transfer_unknown" }
        [void](Invoke-XbApVendor -Stage "before_save" -VendorBlock { $call.Method.Invoke($doc, [object[]]$call.Arguments) })
    }
    # Nothing is saved unless the transferred lines are exactly the plan.
    Assert-XbApHeader -Doc $doc -Request $Request
    $rows = Get-XbApDetailRows -Doc $doc
    if ($rows.Count -ne @($Request.lines).Count) { throw "transfer_result_mismatch" }
    foreach ($line in @($Request.lines)) {
        $match = @($rows | Where-Object { [long]$_["FromDocDtlKey"] -eq [long]$line.pc_dtl_key })
        if ($match.Count -ne 1) { throw "transfer_result_mismatch" }
        $row = $match[0]
        if (-not [string]::Equals(([string]$row["ItemCode"]).Trim(), ([string]$line.item_code).Trim(), [StringComparison]::OrdinalIgnoreCase)) { throw "transfer_result_mismatch" }
        if ([decimal]$row["Qty"] -ne [decimal]$line.qty) { throw "transfer_result_mismatch" }
        if ([Math]::Abs([decimal]$row["UnitPrice"] - [decimal]$line.unit_price) -gt [decimal]"0.01") { throw "transfer_result_mismatch" }
        if (([string]$row["FromDocType"]).Trim() -cne "PG") { throw "transfer_result_mismatch" }
    }
    $save = $docType.GetMethod("Save", [Type[]]@())
    if ($null -eq $save) { throw "sdk_surface_save_unknown" }
    New-XbApClaim -ClaimPath $ClaimPath
    [void](Invoke-XbApVendor -Stage "save" -VendorBlock { $save.Invoke($doc, [object[]]@()) })
    return [ordered]@{ ok = $true; doc_no = [string]$doc.DocNo; doc_key = [long]$doc.DocKey }
}

function Invoke-XbApCancel {
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request, [Parameter(Mandatory)][string]$ClaimPath)
    $command = $Session.Command
    $values = @{ doc_key = [long]$Request.doc_key; doc_no = [string]$Request.doc_no; user_id = [string]$Session.UserId }
    $call = Resolve-XbApCall -Type $command.GetType() -Name "CancelDocument" -Values $values
    if ($null -ne $call) {
        New-XbApClaim -ClaimPath $ClaimPath
        [void](Invoke-XbApVendor -Stage "save" -VendorBlock { $call.Method.Invoke($command, [object[]]$call.Arguments) })
        return [ordered]@{ ok = $true; route = "command" }
    }
    $edit = Resolve-XbApCall -Type $command.GetType() -Name "Edit" -Values @{ doc_key = [long]$Request.doc_key; doc_no = [string]$Request.doc_no }
    if ($null -eq $edit) { throw "sdk_surface_cancel_unknown" }
    $doc = Invoke-XbApVendor -Stage "before_save" -VendorBlock { $edit.Method.Invoke($command, [object[]]$edit.Arguments) }
    if ($null -eq $doc) { throw "cancel_pi_not_found" }
    if (-not (Test-XbApOrdinal ([string]$doc.RefNo2) ([string]$Request.ref_no2)) -or -not (Test-XbApOrdinal ([string]$doc.DocNo) ([string]$Request.doc_no))) { throw "cancel_not_our_pi" }
    $docCancel = Resolve-XbApCall -Type $doc.GetType() -Name "CancelDocument" -Values @{ user_id = [string]$Session.UserId }
    $save = $doc.GetType().GetMethod("Save", [Type[]]@())
    if ($null -eq $docCancel -or $null -eq $save) { throw "sdk_surface_cancel_unknown" }
    New-XbApClaim -ClaimPath $ClaimPath
    [void](Invoke-XbApVendor -Stage "save" -VendorBlock { $docCancel.Method.Invoke($doc, [object[]]$docCancel.Arguments) })
    [void](Invoke-XbApVendor -Stage "save" -VendorBlock { $save.Invoke($doc, [object[]]@()) })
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
    Assert-XbApAssemblyPins -Root $AcRoot -Pins $Pins
    $real = Initialize-XbAutoCountReviewedSession -AssemblyRoot $AcRoot
    [void][System.Reflection.Assembly]::LoadFrom((Join-Path $AcRoot "AutoCount.Purchase.dll"))
    $dbName = [string]$real.DBSetting.ExecuteScalar("SELECT DB_NAME()", [object[]]@())
    if (-not (Test-XbApOrdinal $dbName $TargetBook)) { throw "book_identity_mismatch" }
    $commandType = $null
    foreach ($assembly in [System.AppDomain]::CurrentDomain.GetAssemblies()) {
        $t = $assembly.GetType($script:XbApPiCommandType, $false, $false)
        if ($null -ne $t) { $commandType = $t; break }
    }
    if ($null -eq $commandType) { throw "sdk_surface_command_unknown" }
    $create = Find-XbAutoCountPublicStaticMethodByTypes -Type $commandType -Name "Create" -ParameterTypeNames @("AutoCount.Authentication.UserSession", "AutoCount.Data.DBSetting")
    if ($null -eq $create) { throw "sdk_surface_command_unknown" }
    $command = Invoke-XbApVendor -Stage "before_save" -VendorBlock { $create.Invoke($null, @($real.UserSession, $real.DBSetting)) }
    return [pscustomobject]@{ Command = $command; UserId = $user }
}

function Get-XbApMethodText {
    param([Parameter(Mandatory)][System.Reflection.MethodInfo]$Method)
    $params = @($Method.GetParameters() | ForEach-Object { $_.ParameterType.FullName + " " + $_.Name }) -join ", "
    return ("{0}{1}.{2}({3})" -f $(if ($Method.IsStatic) { "static " } else { "" }), $Method.DeclaringType.Name, $Method.Name, $params)
}

function Invoke-XbApProbe {
    # Read only: loads the assemblies (no login, no database) and reports.
    $root = [System.IO.Path]::GetFullPath($AcRoot)
    $hashes = [ordered]@{}
    foreach ($name in $script:XbApAssemblies) {
        if (-not [System.IO.File]::Exists([System.IO.Path]::Combine($root, $name))) { throw "autocount_assembly_missing" }
    }
    # .NET calls only inside the handler: a cmdlet there can itself need an
    # assembly load and recurse until the process dies.
    $handler = [System.ResolveEventHandler] {
        param($sender, $eventArgs)
        $candidate = [System.IO.Path]::Combine($root, ([System.Reflection.AssemblyName]::new($eventArgs.Name)).Name + ".dll")
        if ([System.IO.File]::Exists($candidate)) { return [System.Reflection.Assembly]::LoadFrom($candidate) }
        return $null
    }
    [System.AppDomain]::CurrentDomain.add_AssemblyResolve($handler)
    foreach ($name in $script:XbApAssemblies) {
        $path = [System.IO.Path]::Combine($root, $name)
        $hashes[$name] = Get-XbApSha256Hex -Path $path
        [void][System.Reflection.Assembly]::LoadFrom($path)
    }
    $report = [ordered]@{ ok = $true; assembly_sha256 = $hashes; types = [ordered]@{} }
    $shapes = [ordered]@{}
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
            $shapes["transfer"] = ($null -ne (Resolve-XbApCall -Type $type -Name "PartialTransfer" -Values @{ from_doc_type = $script:XbApFromDocTypeNames; doc_key = [long]1; dtl_key = [long]1; qty = [decimal]1; foc_qty = [decimal]0 }))
            $shapes["save"] = ($null -ne $type.GetMethod("Save", [Type[]]@()))
            $shapes["details"] = ($props -ccontains "DataTableDetail")
            $shapes["document_cancel"] = ($null -ne (Resolve-XbApCall -Type $type -Name "CancelDocument" -Values @{ user_id = "x" }))
        }
        else {
            $shapes["create"] = ($null -ne (Find-XbAutoCountPublicStaticMethodByTypes -Type $type -Name "Create" -ParameterTypeNames @("AutoCount.Authentication.UserSession", "AutoCount.Data.DBSetting")))
            $shapes["command_cancel"] = ($null -ne (Resolve-XbApCall -Type $type -Name "CancelDocument" -Values @{ doc_key = [long]1; doc_no = "x"; user_id = "x" }))
            $shapes["edit"] = ($null -ne (Resolve-XbApCall -Type $type -Name "Edit" -Values @{ doc_key = [long]1; doc_no = "x" }))
        }
    }
    $report["shapes"] = $shapes
    $report["supported"] = [bool]($shapes.Contains("transfer") -and $shapes["transfer"] -and $shapes["save"] -and $shapes["details"] -and $shapes["create"] -and
        ($shapes["command_cancel"] -or ($shapes["edit"] -and $shapes["document_cancel"])))
    return $report
}

$exitCode = 1
$watchdog = $null
try {
    if ($Operation -ceq "probe") {
        Write-XbApResult -Value (Invoke-XbApProbe)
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
    $exception = $_.Exception
    $out = [ordered]@{ error = (ConvertTo-XbApCode -Message $exception.Message); stage = "before_save" }
    if ($exception.Data.Contains("xb_stage")) { $out.stage = [string]$exception.Data["xb_stage"] }
    if ($exception.Data.Contains("xb_exception_type")) { $out["exception_type"] = [string]$exception.Data["xb_exception_type"] }
    if ($out.error -eq "fence_already_claimed") { $exitCode = 3 }
    Write-XbApResult -Value $out
}
finally {
    if ($null -ne $watchdog) { $watchdog.Dispose() }
}
exit $exitCode
