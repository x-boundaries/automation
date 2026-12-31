# What the two item bridges share: the item probe's (ac2_item_probe_bridge.ps1)
# and the item poster's (../autocount-item-poster/ac2_item_poster_bridge.ps1).
# Dot-sourced by them after ../autocount-ap-poster/ac2_bridge_common.ps1, never
# run on its own. It sets the pinned files, the field list and the refusal hints
# and defines functions; it calls nothing. The bridge that loads it has the
# parameters AcRoot and TargetBook and sets XbItemClaimed to $false.

# The one list of AutoCount files the item bridges check and load; must equal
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
    # ItemDataAccess (or another AutoCount class the item bridges call) from the
    # loaded files, or $null. The login loads files whose hash nobody checked,
    # so the class counts only from a pinned one.
    param([string]$Name = $script:XbItemAccessType)
    $type = Find-XbApType -Name $Name
    if ($null -eq $type) { return $null }
    $pinned = @($script:XbApAssemblies | ForEach-Object { [System.IO.Path]::GetFullPath((Join-Path $AcRoot $_)) })
    if ($pinned -notcontains $type.Assembly.Location) { throw "sdk_surface_item_unpinned" }
    return $type
}

function New-XbItemAccess {
    # The real session and ItemDataAccess on the target book.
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
    return @{ Access = $access; Calls = $calls; Session = $real }
}

function Open-XbItemClaim {
    # Before the first save of this process: the item must hold the asked code
    # at that moment, whatever its setters did. Then the claim, once.
    param([Parameter(Mandatory)]$Entity, [Parameter(Mandatory)][string]$Code, [Parameter(Mandatory)][string]$ClaimPath)
    $property = Get-XbItemProperty -Type $Entity.GetType() -Name "ItemCode"
    if ($null -eq $property -or -not (Test-XbApOrdinal ([string]$property.GetValue($Entity, $null)).Trim() $Code)) { throw "item_not_ours" }
    if (-not $script:XbItemClaimed) { New-XbApClaim -ClaimPath $ClaimPath; $script:XbItemClaimed = $true }
}

function Save-XbItemEntity {
    # The only call to SaveData.
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Entity, [Parameter(Mandatory)][string]$Code, [Parameter(Mandatory)][string]$ClaimPath)
    $access = $Item.Access
    $save = $Item.Calls.SaveData
    Open-XbItemClaim -Entity $Entity -Code $Code -ClaimPath $ClaimPath
    Write-XbApStep -Name "ItemDataAccess.SaveData"
    try { [void]$save.Invoke($access, [object[]]@($Entity)) }
    catch { return (Get-XbItemRefusal -Exception $_.Exception -CallName "ItemDataAccess.SaveData") }
    return $null
}

function New-XbItemDraft {
    # NewItem and the named fields, not saved: the item and which member took each field.
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)]$Fields, [Parameter(Mandatory)][string[]]$Names)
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
    return @{ Entity = $entity; Set = $set }
}
