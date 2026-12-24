# #546 slice A1: AutoCount child bridge of the item probe, one operation per
# process, on the test book AED_TESTINGAPI only. Started only by
# xb_item_probe.py. Protected values arrive only on stdin or in this process's
# own environment; stdout carries one JSON line of codes, field names and
# member names; vendor messages never leave the process.
#
# Operations:
#   probe       read only, no login: sha256 of the pinned DLLs, the public
#               members of the item types, and the member each field would use.
#   create      NewItem, every field, a claim file, SaveData.
#   duplicate   the same with an item code that already exists.
#   required    NewItem with a few fields only, saved; on a refusal the next,
#               longer list, until one is saved.
#   delete      ItemDataAccess.Delete of the fake item.
#   inactivate  LoadItem, IsActive off, SaveData.
# A refusal by AutoCount is an answer here, not an error: {"saved": false,
# "refusal": {code, exception_type, call, hints}}. AutoCount does not document
# which members take the user fields and the barcode, so each field names the
# members to try and the answer says which one took the value.
# The login, pins, fence, digest, deadline, claim and error codes are the AP
# poster's (../autocount-ap-poster/ac2_bridge_common.ps1).
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet("probe", "create", "duplicate", "required", "delete", "inactivate")][string]$Operation,
    [switch]$EnableProductionAdapter,
    [string]$FenceId,
    [string]$ClaimDirectory,
    [string]$WriteDeadlineUtc,
    [string]$TargetBook,
    [string]$AcRoot = "C:\Program Files\AutoCount\Accounting 2.2"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "..\autocount-ap-poster\ac2_bridge_common.ps1")

$script:XbItemBook = "AED_TESTINGAPI"
# Must equal ITEM_CODE_RE in xb_item_probe.py: no real item code looks like this.
$script:XbItemCodePattern = '^XBPROBE-[0-9]{14}\z'
# The one list of AutoCount files this bridge checks and loads; must equal
# ASSEMBLIES in xb_item_probe.py. ItemDataAccess is in AutoCount.Accounting.dll
# in the installed build (2.2.0.0).
$script:XbApAssemblies = @("AutoCount.dll", "AutoCount.Stock.dll", "AutoCount.StockMaint.dll", "AutoCount.Accounting.dll")
$script:XbItemAccessType = "AutoCount.Stock.Item.ItemDataAccess"
# Must equal FIELDS in xb_item_probe.py, in the same order. Members: the
# properties to try, first match wins. Udf: the user field's name.
$script:XbItemFields = [ordered]@{
    ItemCode         = @{ Level = "item"; Members = @("ItemCode") }
    Description      = @{ Level = "item"; Members = @("Description") }
    Desc2            = @{ Level = "item"; Members = @("Desc2") }
    ItemGroup        = @{ Level = "item"; Members = @("ItemGroup") }
    ItemType         = @{ Level = "item"; Members = @("ItemType") }
    ItemBrand        = @{ Level = "item"; Members = @("ItemBrand") }
    ItemCategory     = @{ Level = "item"; Members = @("ItemCategory") }
    ItemClass        = @{ Level = "item"; Members = @("ItemClass") }
    LeadTime         = @{ Level = "item"; Members = @("LeadTime") }
    StockControl     = @{ Level = "item"; Members = @("StockControl") }
    UOM              = @{ Level = "unit"; Members = @("Uom", "UOM") }
    Rate             = @{ Level = "unit"; Members = @("Rate", "UomRate") }
    Price            = @{ Level = "unit"; Members = @("StandardSellingPrice", "Price") }
    Cost             = @{ Level = "unit"; Members = @("StandardCost", "Cost") }
    UDF_StockColour  = @{ Level = "item"; Udf = "StockColour" }
    UDF_StockSize    = @{ Level = "item"; Udf = "StockSize" }
    UDF_StockGender  = @{ Level = "item"; Udf = "StockGender" }
    UDF_UOM_AutoSync = @{ Level = "unit"; Udf = "AutoSync" }
    BarCode          = @{ Level = "unit"; Members = @("BarCode", "Barcode") }
}
# Must equal HINTS in xb_item_probe.py. Only these names leave the bridge.
$script:XbApRefusalHints = [ordered]@{
    duplicate    = 'duplicat|already\s+(exist|used|been\s+used|in\s+use)|\bexists\b|unique|primary\s+key'
    required     = 'required|mandatory|must\s+(be|have|not)|cannot\s+be\s+(empty|blank|null)|(is|are)\s+(empty|blank)|not\s+allow(ed)?\s+null'
    too_long     = 'max\s*length|too\s+long|exceed|truncat'
    item_code    = 'item\s*code'
    item_group   = 'item\s*group'
    description  = 'description'
    uom          = '\buom\b|unit\s+of\s+measure'
    barcode      = 'bar\s*code'
    costing      = 'costing'
    tax          = '\btax\b'
    access_right = 'access\s*right|permission|not\s+authori|unauthori'
    in_use       = 'transaction|used\s+(in|by)|been\s+used|reference'
}

function Get-XbItemProperty {
    # The public property of that exact name without index parameters, the
    # most derived one first, or $null.
    param([Parameter(Mandatory)][Type]$Type, [Parameter(Mandatory)][string]$Name)
    for ($t = $Type; $null -ne $t; $t = $t.BaseType) {
        foreach ($property in $t.GetProperties([System.Reflection.BindingFlags]"Public, Instance, DeclaredOnly")) {
            if ($property.Name -ceq $Name -and $property.GetIndexParameters().Count -eq 0) { return $property }
        }
    }
    return $null
}

function Get-XbItemUdfIndexer {
    # The settable ["name"] indexer of a user-field holder type, or $null.
    param([Parameter(Mandatory)][Type]$Type)
    for ($t = $Type; $null -ne $t; $t = $t.BaseType) {
        foreach ($property in $t.GetProperties([System.Reflection.BindingFlags]"Public, Instance, DeclaredOnly")) {
            $index = $property.GetIndexParameters()
            if ($index.Count -eq 1 -and $index[0].ParameterType -eq [string] -and $null -ne $property.GetSetMethod()) { return $property }
        }
    }
    return $null
}

function Get-XbItemRoute {
    # Which member of $Type takes a field, from the types alone: used by the
    # probe and by the real calls, so the probe shows what a run would do.
    param([AllowNull()][Type]$Type, [Parameter(Mandatory)][hashtable]$Field)
    $status = "no_member"
    if ($null -eq $Type) { return @{ Status = $status } }
    if ($Field.ContainsKey("Udf")) {
        $holder = Get-XbItemProperty -Type $Type -Name "UDF"
        if ($null -eq $holder) { return @{ Status = $status } }
        $indexer = Get-XbItemUdfIndexer -Type $holder.PropertyType
        if ($null -eq $indexer) { return @{ Status = "read_only" } }
        return @{ Status = "udf:" + $Field.Udf; Holder = $holder; Property = $indexer }
    }
    foreach ($name in $Field.Members) {
        $property = Get-XbItemProperty -Type $Type -Name $name
        if ($null -eq $property) { continue }
        if ($null -eq $property.GetSetMethod()) { $status = "read_only"; continue }
        return @{ Status = "property:" + $name; Property = $property }
    }
    return @{ Status = $status }
}

function ConvertTo-XbItemValue {
    # A text value as the member's type. T and F are AutoCount's flags: a
    # plain cast would turn "F" into $true.
    param([Parameter(Mandatory)][Type]$Type, [Parameter(Mandatory)][string]$Value)
    $target = [Nullable]::GetUnderlyingType($Type)
    if ($null -eq $target) { $target = $Type }
    if ($target.Name -cmatch 'Bool(ean)?$') {
        if ($Value -cnotin @("T", "F")) { throw "item_flag_invalid" }
        return [System.Management.Automation.LanguagePrimitives]::ConvertTo(($Value -ceq "T"), $target)
    }
    return [System.Management.Automation.LanguagePrimitives]::ConvertTo($Value, $target, [System.Globalization.CultureInfo]::InvariantCulture)
}

function Get-XbItemRefusal {
    # A vendor exception as codes and names (New-XbApVendorError), with the
    # hint names for any exception type.
    param([Parameter(Mandatory)][System.Exception]$Exception, [Parameter(Mandatory)][string]$CallName)
    $err = New-XbApVendorError -Exception $Exception -Stage "save" -CallName $CallName
    $refusal = [ordered]@{ code = $err.Message; exception_type = [string]$err.Data["xb_exception_type"]; call = $CallName }
    $hints = Get-XbApRefusalHints -Message (Get-XbApInnerException -Exception $Exception).Message
    if ($null -ne $hints) { $refusal["hints"] = $hints }
    if ($err.Data.Contains("xb_load")) { foreach ($key in $err.Data["xb_load"].Keys) { $refusal[$key] = $err.Data["xb_load"][$key] } }
    return $refusal
}

function Set-XbItemField {
    # Sets one field and says which member took it, or why none did.
    param([AllowNull()]$Target, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Value)
    $route = Get-XbItemRoute -Type $(if ($null -eq $Target) { $null } else { $Target.GetType() }) -Field $script:XbItemFields[$Name]
    $out = [ordered]@{ set = $route.Status }
    if (-not $route.ContainsKey("Property")) { return $out }
    $call = "Item." + $Name
    Write-XbApStep -Name $call
    try {
        $converted = ConvertTo-XbItemValue -Type $route.Property.PropertyType -Value $Value
        if ($route.ContainsKey("Holder")) {
            $holder = $route.Holder.GetValue($Target, $null)
            if ($null -eq $holder) { return [ordered]@{ set = "no_member" } }
            $route.Property.SetValue($holder, $converted, [object[]]@($script:XbItemFields[$Name].Udf))
        }
        else { $route.Property.SetValue($Target, $converted, $null) }
    }
    catch { return [ordered]@{ set = "refused"; refusal = (Get-XbItemRefusal -Exception $_.Exception -CallName $call) } }
    return $out
}

function Find-XbItemCall {
    # The single public method of that name whose parameters pass $Fits, or $null.
    param([Parameter(Mandatory)][Type]$Type, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][scriptblock]$Fits)
    $found = @($Type.GetMethods([System.Reflection.BindingFlags]"Public, Instance") | Where-Object { $_.Name -ceq $Name -and (& $Fits $_.GetParameters()) })
    if ($found.Count -ne 1) { return $null }
    return $found[0]
}

function Get-XbItemCalls {
    # The ItemDataAccess calls the probe uses, found by parameter types.
    param([Parameter(Mandatory)][Type]$Type)
    $new = Find-XbItemCall -Type $Type -Name "NewItem" -Fits { param($p) @($p).Count -eq 0 }
    $entity = $(if ($null -eq $new) { $null } else { $new.ReturnType })
    return @{
        Create = (Find-XbAutoCountPublicStaticMethodByTypes -Type $Type -Name "Create" -ParameterTypeNames @("AutoCount.Authentication.UserSession", "AutoCount.Data.DBSetting"))
        NewItem = $new
        SaveData = (Find-XbItemCall -Type $Type -Name "SaveData" -Fits { param($p) @($p).Count -eq 1 -and $null -ne $entity -and $p[0].ParameterType.IsAssignableFrom($entity) })
        LoadItem = (Find-XbItemCall -Type $Type -Name "LoadItem" -Fits { param($p) @($p).Count -eq 2 -and $p[0].ParameterType -eq [string] -and $p[1].ParameterType.IsEnum -and [Enum]::GetNames($p[1].ParameterType) -ccontains "Edit" })
        Delete = (Find-XbItemCall -Type $Type -Name "Delete" -Fits { param($p) @($p).Count -eq 1 -and $p[0].ParameterType -eq [string] })
        Entity = $entity
    }
}

function Get-XbItemAccessType {
    # ItemDataAccess from the loaded files, or $null. The login loads files
    # whose hash nobody checked, so the class counts only from a pinned one.
    $type = Find-XbApType -Name $script:XbItemAccessType
    if ($null -eq $type) { return $null }
    $pinned = @($script:XbApAssemblies | ForEach-Object { [System.IO.Path]::GetFullPath((Join-Path $AcRoot $_)) })
    if ($pinned -notcontains $type.Assembly.Location) { throw "sdk_surface_item_unpinned" }
    return $type
}

function New-XbItemAccess {
    # The real session and ItemDataAccess on the test book.
    param($Pins)
    $user = [Environment]::GetEnvironmentVariable("XB_AC2_USER_ID", "Process")
    if ($null -ne $user -and $user.Trim().ToLowerInvariant() -eq "admin") { throw "ac2_user_refused" }
    $real = Connect-XbApReviewedSession -Root $AcRoot -Book $TargetBook -Pins $Pins
    foreach ($name in $script:XbApAssemblies) { [void][System.Reflection.Assembly]::LoadFrom((Join-Path $AcRoot $name)) }
    Write-XbApStep -Name "Bridge.ItemType"
    $type = Get-XbItemAccessType
    if ($null -eq $type) { throw "sdk_surface_item_unknown" }
    $calls = Get-XbItemCalls -Type $type
    foreach ($name in @("Create", "NewItem", "SaveData")) { if ($null -eq $calls[$name]) { throw "sdk_surface_item_unknown" } }
    $access = Invoke-XbApVendor -Stage "before_save" -CallName "ItemDataAccess.Create" -VendorBlock { $calls.Create.Invoke($null, [object[]]@($real.UserSession, $real.DBSetting)) }
    return @{ Access = $access; Calls = $calls }
}

function Save-XbItemEntity {
    # The only call to SaveData: the item must hold the fake code at that
    # moment, whatever its setters did. Then the claim (once per process).
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Entity, [Parameter(Mandatory)][string]$Code, [Parameter(Mandatory)][string]$ClaimPath)
    $access = $Item.Access
    $save = $Item.Calls.SaveData
    $property = Get-XbItemProperty -Type $Entity.GetType() -Name "ItemCode"
    if ($null -eq $property -or -not (Test-XbApOrdinal ([string]$property.GetValue($Entity, $null)).Trim() $Code)) { throw "item_not_ours" }
    if (-not $script:XbItemClaimed) { New-XbApClaim -ClaimPath $ClaimPath; $script:XbItemClaimed = $true }
    Write-XbApStep -Name "ItemDataAccess.SaveData"
    try { [void]$save.Invoke($access, [object[]]@($Entity)) }
    catch { return (Get-XbItemRefusal -Exception $_.Exception -CallName "ItemDataAccess.SaveData") }
    return $null
}

function Save-XbItem {
    # NewItem, the named fields, SaveData.
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Fields, [Parameter(Mandatory)][string[]]$Names, [Parameter(Mandatory)][string]$ClaimPath)
    $access = $Item.Access
    $calls = $Item.Calls
    $entity = Invoke-XbApVendor -Stage "before_save" -CallName "ItemDataAccess.NewItem" -VendorBlock { $calls.NewItem.Invoke($access, [object[]]@()) }
    if ($null -eq $entity) { throw "sdk_surface_item_unknown" }
    $unitProperty = Get-XbItemProperty -Type $entity.GetType() -Name "BaseUomRecord"
    $unit = $(if ($null -eq $unitProperty) { $null } else { $unitProperty.GetValue($entity, $null) })
    $set = [ordered]@{}
    foreach ($name in $script:XbItemFields.Keys) {
        if ($Names -cnotcontains $name) { continue }
        $target = $(if ($script:XbItemFields[$name].Level -ceq "unit") { $unit } else { $entity })
        $set[$name] = Set-XbItemField -Target $target -Name $name -Value ([string]$Fields.$name)
    }
    # A refused code setter is AutoCount's answer; the item is not saved without its code.
    $refusal = $(if ($set["ItemCode"].set -ceq "refused") { $set["ItemCode"].refusal } else { Save-XbItemEntity -Item $Item -Entity $entity -Code ([string]$Fields.ItemCode) -ClaimPath $ClaimPath })
    return [ordered]@{ saved = ($null -eq $refusal); fields = $set; refusal = $refusal }
}

function Invoke-XbItemRequired {
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Request, [Parameter(Mandatory)][string]$ClaimPath)
    $tries = @()
    foreach ($names in $Request.tries) {
        $answer = Save-XbItem -Item $Item -Fields $Request.fields -Names @($names) -ClaimPath $ClaimPath
        $tries += , [ordered]@{ fields = @($names); saved = $answer.saved; refusal = $answer.refusal }
        if ($answer.saved) { break }
    }
    return [ordered]@{ tries = $tries }
}

function Invoke-XbItemDelete {
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)][string]$Code, [Parameter(Mandatory)][string]$ClaimPath)
    $access = $Item.Access
    $delete = $Item.Calls.Delete
    if ($null -eq $delete) { return [ordered]@{ done = $false; refusal = [ordered]@{ code = "sdk_no_delete_call" } } }
    New-XbApClaim -ClaimPath $ClaimPath
    Write-XbApStep -Name "ItemDataAccess.Delete"
    try { [void]$delete.Invoke($access, [object[]]@($Code)) }
    catch { return [ordered]@{ done = $false; refusal = (Get-XbItemRefusal -Exception $_.Exception -CallName "ItemDataAccess.Delete") } }
    return [ordered]@{ done = $true; refusal = $null }
}

function Invoke-XbItemInactivate {
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)][string]$Code, [Parameter(Mandatory)][string]$ClaimPath)
    $access = $Item.Access
    $calls = $Item.Calls
    if ($null -eq $calls.LoadItem) { throw "sdk_surface_load_unknown" }
    $edit = [Enum]::Parse($calls.LoadItem.GetParameters()[1].ParameterType, "Edit")
    $entity = Invoke-XbApVendor -Stage "before_save" -CallName "ItemDataAccess.LoadItem" -VendorBlock { $calls.LoadItem.Invoke($access, [object[]]@($Code, $edit)) }
    if ($null -eq $entity) { throw "item_not_found" }
    $active = Get-XbItemProperty -Type $entity.GetType() -Name "IsActive"
    if ($null -eq $active -or $null -eq $active.GetSetMethod()) { throw "sdk_surface_active_unknown" }
    try { $active.SetValue($entity, (ConvertTo-XbItemValue -Type $active.PropertyType -Value "F"), $null) }
    catch { return [ordered]@{ done = $false; refusal = (Get-XbItemRefusal -Exception $_.Exception -CallName "Item.IsActive") } }
    $refusal = Save-XbItemEntity -Item $Item -Entity $entity -Code $Code -ClaimPath $ClaimPath
    return [ordered]@{ done = ($null -eq $refusal); refusal = $refusal }
}

function Assert-XbItemRequest {
    param([Parameter(Mandatory)]$Request)
    if (-not (Test-XbApOrdinal ([string]$Request.book) $script:XbItemBook)) { throw "target_book_not_allowed" }
    if ($Request.item_code -isnot [string] -or $Request.item_code -cnotmatch $script:XbItemCodePattern) { throw "item_code_not_ours" }
    if ($Operation -cin @("delete", "inactivate")) { return }
    $fields = ConvertTo-XbApRecord -Raw $Request.fields -Names @($script:XbItemFields.Keys) -Code "item_request_invalid"
    foreach ($name in $script:XbItemFields.Keys) {
        $value = $fields.$name
        if ($value -isnot [string] -or $value.Length -lt 1 -or $value.Length -gt 100) { throw "item_request_invalid" }
    }
    if (-not (Test-XbApOrdinal $fields.ItemCode $Request.item_code) -or $fields.Description -cnotlike "XB PROBE FAKE ITEM*") { throw "item_request_invalid" }
    if ($Operation -cne "required") { return }
    $tries = @($Request.tries)
    if ($tries.Count -lt 1 -or $tries.Count -gt 10) { throw "item_request_invalid" }
    foreach ($names in $tries) {
        if (@($names) -cnotcontains "ItemCode") { throw "item_request_invalid" }
        foreach ($name in @($names)) { if (@($script:XbItemFields.Keys) -cnotcontains $name) { throw "item_request_invalid" } }
    }
}

function Get-XbItemMembers {
    # Names and types of a type's own public members, for the VM report.
    param([AllowNull()][Type]$Type)
    if ($null -eq $Type) { return $null }
    $properties = @()
    $methods = @()
    try { $all = $Type.GetProperties([System.Reflection.BindingFlags]"Public, Instance"); $calls = $Type.GetMethods([System.Reflection.BindingFlags]"Public, Instance, Static, FlattenHierarchy") }
    catch { return [ordered]@{ type = $Type.FullName; properties = @("members_unreadable"); methods = @() } }
    foreach ($property in $all) {
        $index = @($property.GetIndexParameters() | ForEach-Object { $_.ParameterType.Name }) -join ","
        $properties += "{0}{1} : {2}{3}" -f $property.Name, $(if ($index) { "[$index]" } else { "" }), $property.PropertyType.FullName, $(if ($null -eq $property.GetSetMethod()) { " (read only)" } else { "" })
    }
    foreach ($method in $calls) {
        if (-not $method.IsSpecialName -and $method.DeclaringType -ne [object]) { $methods += Get-XbApMethodText -Method $method }
    }
    return [ordered]@{ type = $Type.FullName; properties = @($properties | Sort-Object -Unique | Select-Object -First 300); methods = @($methods | Sort-Object -Unique | Select-Object -First 200) }
}

function Invoke-XbItemProbe {
    # Read only: loads the DLLs (no login, no database) and reports.
    $root = [System.IO.Path]::GetFullPath($AcRoot)
    foreach ($name in $script:XbApAssemblies) {
        if (-not [System.IO.File]::Exists([System.IO.Path]::Combine($root, $name))) { throw "autocount_assembly_missing" }
    }
    Register-XbApAssemblyResolver -Root $root
    $hashes = [ordered]@{}
    foreach ($name in $script:XbApAssemblies) {
        $path = [System.IO.Path]::Combine($root, $name)
        $hashes[$name] = Get-XbApSha256Hex -Path $path
        [void][System.Reflection.Assembly]::LoadFrom($path)
    }
    $type = Get-XbItemAccessType
    if ($null -eq $type) { return [ordered]@{ ok = $true; supported = $false; assembly_sha256 = $hashes; calls = $null } }
    $found = Get-XbItemCalls -Type $type
    $calls = [ordered]@{}
    foreach ($name in @("Create", "NewItem", "SaveData", "LoadItem", "Delete")) { $calls[$name] = $(if ($null -eq $found[$name]) { $null } else { Get-XbApMethodText -Method $found[$name] }) }
    $unit = $(if ($null -eq $found.Entity) { $null } else { Get-XbItemProperty -Type $found.Entity -Name "BaseUomRecord" })
    $unitType = $(if ($null -eq $unit) { $null } else { $unit.PropertyType })
    $routes = [ordered]@{}
    foreach ($name in $script:XbItemFields.Keys) {
        $routes[$name] = (Get-XbItemRoute -Type $(if ($script:XbItemFields[$name].Level -ceq "unit") { $unitType } else { $found.Entity }) -Field $script:XbItemFields[$name]).Status
    }
    $udf = $(if ($null -eq $found.Entity) { $null } else { Get-XbItemProperty -Type $found.Entity -Name "UDF" })
    return [ordered]@{
        ok = $true
        supported = [bool]($null -ne $found.Create -and $null -ne $found.NewItem -and $null -ne $found.SaveData -and $null -ne $found.LoadItem)
        assembly_sha256 = $hashes; calls = $calls; fields = $routes
        members = @((Get-XbItemMembers -Type $type), (Get-XbItemMembers -Type $found.Entity), (Get-XbItemMembers -Type $unitType),
            (Get-XbItemMembers -Type $(if ($null -eq $udf) { $null } else { $udf.PropertyType })))
    }
}

$exitCode = 1
$watchdog = $null
$script:XbItemClaimed = $false
try {
    if ($Operation -ceq "probe") {
        Write-XbApResult -Value (Invoke-XbItemProbe)
        exit 0
    }
    if (-not $EnableProductionAdapter) { throw "autocount_adapter_disabled" }
    if (-not (Test-XbApOrdinal $TargetBook $script:XbItemBook)) { throw "target_book_not_allowed" }
    Assert-XbApClaimGate -Fence $FenceId -Directory $ClaimDirectory
    $watchdog = Start-XbApWatchdog -DeadlineUtc $WriteDeadlineUtc

    $request = Read-XbApFencedRequest -Fence $FenceId
    $keys = @("book", "item_code")
    if ($Operation -cnotin @("delete", "inactivate")) { $keys += "fields" }
    if ($Operation -ceq "required") { $keys += "tries" }
    $payload = ConvertTo-XbApRecord -Raw $request.Payload -Names $keys -Code "item_request_invalid"
    Assert-XbItemRequest -Request $payload
    $claimPath = Join-Path $ClaimDirectory ($FenceId + ".claim")
    $item = New-XbItemAccess -Pins $request.Pins
    switch -CaseSensitive ($Operation) {
        "required" { $result = Invoke-XbItemRequired -Item $item -Request $payload -ClaimPath $claimPath }
        "delete" { $result = Invoke-XbItemDelete -Item $item -Code $payload.item_code -ClaimPath $claimPath }
        "inactivate" { $result = Invoke-XbItemInactivate -Item $item -Code $payload.item_code -ClaimPath $claimPath }
        default { $result = Save-XbItem -Item $item -Fields $payload.fields -Names @($script:XbItemFields.Keys) -ClaimPath $claimPath }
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
