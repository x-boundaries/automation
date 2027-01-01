# AutoCount item poster bridge (#546 slice N1). Started by xb_item_poster.py,
# one process per item, never by hand.
#
# create  makes ONE new stock item: NewItem, every value the request holds,
#         SaveData. It never loads, changes or deletes an item. If AutoCount
#         does not take one of the values, nothing is saved. When the request
#         names the item's style number as new, that is saved first, with
#         AutoCount's own ItemClassCommand and the code only. AutoCount refuses
#         an item whose style number is not in its list.
#
# Refused unless: -EnableProductionAdapter, a fence never used before, a
# deadline in the future, a payload that matches its digest, the test book (or
# the live book with -LiveOk), pinned AutoCount files, and a user that is
# neither sa nor ADMIN. Answers one JSON line with codes, field names and
# member names only: no value and no AutoCount message.
#
# The login, pins, fence, digest, deadline, claim and error codes are the
# invoice poster's (../autocount-ap-poster/ac2_bridge_common.ps1); the item
# calls and the field list are the item probe's
# (../autocount-item-probe/ac2_item_common.ps1).
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet("create")][string]$Operation,
    [switch]$EnableProductionAdapter,
    [switch]$LiveOk,
    [string]$FenceId,
    [string]$ClaimDirectory,
    [string]$WriteDeadlineUtc,
    [string]$TargetBook,
    [string]$AcRoot = "C:\Program Files\AutoCount\Accounting 2.2"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "..\autocount-ap-poster\ac2_bridge_common.ps1")
. (Join-Path $PSScriptRoot "..\autocount-item-probe\ac2_item_common.ps1")

# Must equal TEST_BOOK and LIVE_BOOK in xb_ap_poster.py.
$script:XbItemTestBook = "AED_TESTINGAPI"
$script:XbItemLiveBook = "AED_XBOUNDARIES"
# Must equal HEADINGS in xb_item_rows.py: every field but the barcode, which the sheet does not carry.
$script:XbItemHeadings = @($script:XbItemFields.Keys | Where-Object { $_ -cne "BarCode" })
# Must equal ITEM_SETTINGS in xb_item_poster.py: what the sheet does not carry and a new item gets all the same.
$script:XbItemSettings = @("IsCalcBonusPoint", "AutoUOMConversion")
$script:XbItemClassType = "AutoCount.Stock.ItemClass.ItemClassCommand"

function Assert-XbItemBook {
    param([AllowNull()][AllowEmptyString()][string]$Book)
    if (Test-XbApOrdinal $Book $script:XbItemTestBook) { return }
    if ((Test-XbApOrdinal $Book $script:XbItemLiveBook) -and $LiveOk) { return }
    throw "target_book_not_allowed"
}

function Assert-XbItemRequest {
    param([Parameter(Mandatory)]$Request)
    if (-not (Test-XbApOrdinal ([string]$Request.book) $TargetBook)) { throw "target_book_not_allowed" }
    $fields = ConvertTo-XbApRecord -Raw $Request.fields -Names $script:XbItemHeadings -Code "item_request_invalid"
    foreach ($name in $script:XbItemHeadings) {
        if ($fields.$name -isnot [string] -or $fields.$name.Length -gt 1000) { throw "item_request_invalid" }
    }
    # Printable ASCII without a blank at either end, 30 characters at most.
    if ($fields.ItemCode -cnotmatch '^[\x21-\x7e]([\x20-\x7e]{0,28}[\x21-\x7e])?\z') { throw "item_request_invalid" }
    $settings = ConvertTo-XbApRecord -Raw $Request.settings -Names $script:XbItemSettings -Code "item_request_invalid"
    foreach ($name in $script:XbItemSettings) { if ($settings.$name -cnotin @("", "T", "F")) { throw "item_request_invalid" } }
    # Empty, or the item's own style number.
    if ($Request.new_class -isnot [string] -or ($Request.new_class -cne "" -and $Request.new_class -cne $fields.ItemClass)) { throw "item_request_invalid" }
}

function Set-XbItemSetting {
    # One of XbItemSettings: T, F or empty. A member that is a plain yes or no
    # cannot be empty; then the empty value goes into the item's own table,
    # which the entity shows as ItemTable. $true when AutoCount took it.
    param([Parameter(Mandatory)]$Entity, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][AllowEmptyString()][string]$Value)
    Write-XbApStep -Name ("Item." + $Name)
    try {
        $property = Get-XbItemProperty -Type $Entity.GetType() -Name $Name
        $settable = ($null -ne $property -and $null -ne $property.GetSetMethod())
        if ($Value -cne "") {
            if (-not $settable) { return $false }
            $property.SetValue($Entity, (ConvertTo-XbItemValue -Type $property.PropertyType -Value $Value), $null)
            return $true
        }
        if ($settable -and (-not $property.PropertyType.IsValueType -or $null -ne [Nullable]::GetUnderlyingType($property.PropertyType))) {
            $property.SetValue($Entity, $null, $null)
            return $true
        }
        $holder = Get-XbItemProperty -Type $Entity.GetType() -Name "ItemTable"
        if ($null -eq $holder -or $holder.PropertyType -ne [System.Data.DataTable]) { return $false }
        $table = $holder.GetValue($Entity, $null)
        if ($null -eq $table -or $table.Rows.Count -ne 1 -or -not $table.Columns.Contains($Name)) { return $false }
        $table.Rows[0][$Name] = [System.DBNull]::Value
        return $true
    }
    catch { return $false }
}

function Save-XbItemClass {
    # Adds one style number to AutoCount's list, with its code only. $null when
    # it is saved, else the refusal. It never loads, changes or deletes one.
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Entity, [Parameter(Mandatory)][string]$Code, [Parameter(Mandatory)][string]$ItemCode, [Parameter(Mandatory)][string]$ClaimPath)
    $type = Get-XbItemAccessType -Name $script:XbItemClassType
    if ($null -eq $type) { throw "sdk_surface_class_unknown" }
    $create = Find-XbAutoCountPublicStaticMethodByTypes -Type $type -Name "Create" -ParameterTypeNames @("AutoCount.Authentication.UserSession", "AutoCount.Data.DBSetting")
    $new = Find-XbItemCall -Type $type -Name "NewItemClass" -Fits { param($p) @($p).Count -eq 0 }
    if ($null -eq $create -or $null -eq $new) { throw "sdk_surface_class_unknown" }
    $entityType = $new.ReturnType
    $save = Find-XbItemCall -Type $type -Name "SaveItemClass" -Fits { param($p) @($p).Count -eq 1 -and $p[0].ParameterType.IsAssignableFrom($entityType) }
    $property = Get-XbItemProperty -Type $entityType -Name "ItemClass"
    if ($null -eq $save -or $null -eq $property -or $null -eq $property.GetSetMethod()) { throw "sdk_surface_class_unknown" }
    $call = "ItemClassCommand.Create"
    try {
        Write-XbApStep -Name $call
        $command = $create.Invoke($null, [object[]]@($Item.Session.UserSession, $Item.Session.DBSetting))
        $call = "ItemClassCommand.NewItemClass"
        Write-XbApStep -Name $call
        $class = $new.Invoke($command, [object[]]@())
        if ($null -eq $class) { return [ordered]@{ code = "ac2_no_new_class"; call = $call } }
        $call = "ItemClassEntity.ItemClass"
        $property.SetValue($class, (ConvertTo-XbItemValue -Type $property.PropertyType -Value $Code), $null)
    }
    catch { return (Get-XbItemRefusal -Exception $_.Exception -CallName $call) }
    if (-not (Test-XbApOrdinal ([string]$property.GetValue($class, $null)).Trim() $Code)) { throw "item_class_not_ours" }
    Open-XbItemClaim -Entity $Entity -Code $ItemCode -ClaimPath $ClaimPath
    $call = "ItemClassCommand.SaveItemClass"
    Write-XbApStep -Name $call
    try { [void]$save.Invoke($command, [object[]]@($class)) }
    catch { return (Get-XbItemRefusal -Exception $_.Exception -CallName $call) }
    return $null
}

function New-XbItem {
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Request, [Parameter(Mandatory)][string]$ClaimPath)
    $fields = $Request.fields
    $names = @($script:XbItemHeadings | Where-Object { $fields.$_ -cne "" })
    $draft = New-XbItemDraft -Item $Item -Fields $fields -Names $names
    $notTaken = @($names | Where-Object { $draft.Set[$_].set -cnotmatch '^(property|udf):' })
    if ($notTaken.Count -gt 0) {
        $first = $draft.Set[$notTaken[0]]
        return [ordered]@{ saved = $false; new_class = ""; not_taken = $notTaken; refusal = $(if ($first.Contains("refusal")) { $first.refusal } else { $null }) }
    }
    $notTaken = @($script:XbItemSettings | Where-Object { -not (Set-XbItemSetting -Entity $draft.Entity -Name $_ -Value $Request.settings.$_) })
    if ($notTaken.Count -gt 0) { return [ordered]@{ saved = $false; new_class = ""; not_taken = $notTaken; refusal = $null } }
    # Last of all, so that no style number is added for an item with another fault.
    $newClass = ""
    if ($Request.new_class -cne "") {
        $refusal = Save-XbItemClass -Item $Item -Entity $draft.Entity -Code $Request.new_class -ItemCode $fields.ItemCode -ClaimPath $ClaimPath
        if ($null -ne $refusal) { return [ordered]@{ saved = $false; new_class = "refused"; not_taken = @(); refusal = $refusal } }
        $newClass = "saved"
    }
    $refusal = Save-XbItemEntity -Item $Item -Entity $draft.Entity -Code $fields.ItemCode -ClaimPath $ClaimPath
    return [ordered]@{ saved = ($null -eq $refusal); new_class = $newClass; not_taken = @(); refusal = $refusal }
}

$exitCode = 1
$watchdog = $null
$script:XbItemClaimed = $false
try {
    if (-not $EnableProductionAdapter) { throw "autocount_adapter_disabled" }
    Assert-XbItemBook -Book $TargetBook
    Assert-XbApClaimGate -Fence $FenceId -Directory $ClaimDirectory
    $watchdog = Start-XbApWatchdog -DeadlineUtc $WriteDeadlineUtc

    $request = Read-XbApFencedRequest -Fence $FenceId
    $payload = ConvertTo-XbApRecord -Raw $request.Payload -Names @("book", "fields", "settings", "new_class") -Code "item_request_invalid"
    Assert-XbItemRequest -Request $payload
    $item = New-XbItemAccess -Pins $request.Pins
    Write-XbApResult -Value (New-XbItem -Item $item -Request $payload -ClaimPath (Join-Path $ClaimDirectory ($FenceId + ".claim")))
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
