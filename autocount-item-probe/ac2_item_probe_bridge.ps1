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
# poster's (../autocount-ap-poster/ac2_bridge_common.ps1); the item calls and the
# field list are shared with the item poster (ac2_item_common.ps1).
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
. (Join-Path $PSScriptRoot "ac2_item_common.ps1")

$script:XbItemBook = "AED_TESTINGAPI"
# Must equal ITEM_CODE_RE in xb_item_probe.py: no real item code looks like this.
$script:XbItemCodePattern = '^XBPROBE-[0-9]{14}\z'
function Save-XbItem {
    # NewItem, the named fields, SaveData.
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Fields, [Parameter(Mandatory)][string[]]$Names, [Parameter(Mandatory)][string]$ClaimPath)
    $draft = New-XbItemDraft -Item $Item -Fields $Fields -Names $Names
    $set = $draft.Set
    # A refused code setter is AutoCount's answer; the item is not saved without its code.
    $refusal = $(if ($set["ItemCode"].set -ceq "refused") { $set["ItemCode"].refusal } else { Save-XbItemEntity -Item $Item -Entity $draft.Entity -Code ([string]$Fields.ItemCode) -ClaimPath $ClaimPath })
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
