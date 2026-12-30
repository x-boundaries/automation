# AutoCount item poster bridge (#546 slice N1). Started by xb_item_poster.py,
# one process per item, never by hand.
#
# create  makes ONE new stock item: NewItem, every value the request holds,
#         SaveData. It never loads, changes or deletes an item. If AutoCount
#         does not take one of the values, nothing is saved.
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
}

function New-XbItem {
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Fields, [Parameter(Mandatory)][string]$ClaimPath)
    $names = @($script:XbItemHeadings | Where-Object { $Fields.$_ -cne "" })
    $draft = New-XbItemDraft -Item $Item -Fields $Fields -Names $names
    $notTaken = @($names | Where-Object { $draft.Set[$_].set -cnotmatch '^(property|udf):' })
    if ($notTaken.Count -gt 0) {
        $first = $draft.Set[$notTaken[0]]
        return [ordered]@{ saved = $false; not_taken = $notTaken; refusal = $(if ($first.Contains("refusal")) { $first.refusal } else { $null }) }
    }
    $refusal = Save-XbItemEntity -Item $Item -Entity $draft.Entity -Code $Fields.ItemCode -ClaimPath $ClaimPath
    return [ordered]@{ saved = ($null -eq $refusal); not_taken = @(); refusal = $refusal }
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
    $payload = ConvertTo-XbApRecord -Raw $request.Payload -Names @("book", "fields") -Code "item_request_invalid"
    Assert-XbItemRequest -Request $payload
    $item = New-XbItemAccess -Pins $request.Pins
    Write-XbApResult -Value (New-XbItem -Item $item -Fields $payload.fields -ClaimPath (Join-Path $ClaimDirectory ($FenceId + ".claim")))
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
