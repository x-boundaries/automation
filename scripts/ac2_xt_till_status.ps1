# #355 slice S2: the XT till status tool's AutoCount child, profile
# xt_status_p1.
#
# Dot-sourced by ac2_xt_till_status_bridge.ps1 after the gateway adapter
# (unchanged), the book guard, the #268 type move library (unchanged; its
# record, digest, request and type helpers are reused as they are) and the
# #155 sync's member create (unchanged; a create uses its field rules).
#
# Three writes only (G0 #355 addendum r2 section 2). The traveller type
# (xt_member_type) is a setting carried in the payload and never MEMBER,
# GUEST or Default in any case:
#   on      GUEST or Default -> the traveller type, only if the type and
#           LastModified are still what the parent read (staff win).
#   off     the traveller type -> GUEST or Default, bound to one period of the
#           parent's ledger, only if the type is still exactly the traveller
#           type.
#   create  a new member with the traveller type by the #155 sync's create
#           rules (New-XbSyncAutoCountMember), only if neither MemberNo form
#           exists.
# MEMBER is refused as a source or a target before any session or claim, and
# a record that reads MEMBER just before the save is skipped. on and off
# assign only MemberType; every other column must read back unchanged (the
# type move's digest excludes only MemberType, LastModified and
# LastModifiedUserID). Every skip happens before the claim file.
# The server time comes from the book guard's own Get-XbDlPosSyncState read.

Set-StrictMode -Version Latest

$script:XbXtProfile = "xt_status_p1"
$script:XbXtMember = "MEMBER"
$script:XbXtNonMemberTypes = @("GUEST", "Default")
$script:XbXtReservedTypes = @("member", "guest", "default")
$script:XbXtKinds = @("on", "off", "create")
$script:XbXtTypePattern = '\A[A-Za-z0-9][A-Za-z0-9_-]{0,19}\z'
$script:XbXtStoredPattern = '\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}\z'
$script:XbXtDayPattern = '\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z'
$script:XbXtSaltPattern = '\A[0-9a-f]{32}\z'
$script:XbXtPeriodPattern = '\Axp-[0-9a-f]{32}\z'
$script:XbXtTextMax = 200

function Get-XbXtServerNow {
    # The AutoCount server's local time (yyyy-MM-ddTHH:mm:ss); the parent
    # checks it against the VM clock.
    param([Parameter(Mandatory)]$DBSetting)
    try { return [string](Get-XbDlPosSyncState -DBSetting $DBSetting).server_now_local }
    catch { throw "pos_sync_state_unreadable" }
}

function Test-XbXtIsMember {
    param([AllowNull()][object]$Value)
    return ($Value -is [string] -and [string]::Equals($Value.Trim(), $script:XbXtMember, [StringComparison]::OrdinalIgnoreCase))
}

function Assert-XbXtType {
    # The traveller type's own rule: a short AutoCount code, never MEMBER,
    # GUEST or Default in any case or with spaces around.
    param([AllowNull()][object]$Value)
    if ($Value -isnot [string] -or $Value -cnotmatch $script:XbXtTypePattern) { throw "xt_type_not_allowed" }
    foreach ($reserved in $script:XbXtReservedTypes) {
        if ([string]::Equals($Value.Trim(), $reserved, [StringComparison]::OrdinalIgnoreCase)) { throw "xt_type_not_allowed" }
    }
}

function Test-XbXtText {
    param([AllowNull()][object]$Value, [switch]$Required)
    if ($null -eq $Value) { return (-not $Required) }
    return ($Value -is [string] -and -not [string]::IsNullOrWhiteSpace($Value) -and $Value.Length -le $script:XbXtTextMax -and $Value -cnotmatch '[\x00-\x1F\x7F]')
}

function Assert-XbXtSaveRequest {
    # Every value the save uses, checked before any session or claim: the
    # child's copy of check_move_payload (directlocal/xb_xt_till_moves.py).
    param([Parameter(Mandatory)]$Request)
    if ($Request.kind -isnot [string] -or -not (Test-XbDlOrdinalIn -Value $Request.kind -Set $script:XbXtKinds)) { throw "xt_request_invalid" }
    Assert-XbXtType -Value $Request.xt_member_type
    if ((Test-XbXtIsMember -Value $Request.from_type) -or (Test-XbXtIsMember -Value $Request.to_type)) { throw "xt_type_not_allowed" }
    Assert-XbTmMemberNo -MemberNo $Request.member_no
    if ($Request.salt -isnot [string] -or $Request.salt -cnotmatch $script:XbXtSaltPattern) { throw "xt_request_invalid" }
    $xt = [string]$Request.xt_member_type
    $createFields = @($Request.name, $Request.mobile_phone, $Request.email_address, $Request.register_date)
    $noCreate = (@($createFields | Where-Object { $null -ne $_ }).Count -eq 0)
    switch ([string]$Request.kind) {
        "on" {
            if ($Request.from_type -isnot [string] -or -not (Test-XbDlOrdinalIn -Value $Request.from_type -Set $script:XbXtNonMemberTypes) -or
                $Request.to_type -isnot [string] -or -not [string]::Equals($Request.to_type, $xt, [StringComparison]::Ordinal)) { throw "xt_type_not_allowed" }
            if ($Request.expected_last_modified_local -isnot [string] -or $Request.expected_last_modified_local -cnotmatch $script:XbXtStoredPattern -or
                $null -ne $Request.period_id -or $null -ne $Request.alt_member_no -or -not $noCreate) { throw "xt_request_invalid" }
        }
        "off" {
            if ($Request.from_type -isnot [string] -or -not [string]::Equals($Request.from_type, $xt, [StringComparison]::Ordinal) -or
                $Request.to_type -isnot [string] -or -not (Test-XbDlOrdinalIn -Value $Request.to_type -Set $script:XbXtNonMemberTypes)) { throw "xt_type_not_allowed" }
            if ($Request.period_id -isnot [string] -or $Request.period_id -cnotmatch $script:XbXtPeriodPattern -or
                $null -ne $Request.expected_last_modified_local -or $null -ne $Request.alt_member_no -or -not $noCreate) { throw "xt_request_invalid" }
        }
        "create" {
            if ($null -ne $Request.from_type -or $Request.to_type -isnot [string] -or -not [string]::Equals($Request.to_type, $xt, [StringComparison]::Ordinal)) { throw "xt_type_not_allowed" }
            if ($null -ne $Request.alt_member_no) {
                Assert-XbTmMemberNo -MemberNo $Request.alt_member_no
                if ([string]::Equals([string]$Request.alt_member_no, [string]$Request.member_no, [StringComparison]::Ordinal)) { throw "xt_request_invalid" }
            }
            if ($null -ne $Request.expected_last_modified_local -or $null -ne $Request.period_id) { throw "xt_request_invalid" }
            if (-not (Test-XbXtText -Value $Request.name -Required) -or -not (Test-XbXtText -Value $Request.mobile_phone) -or -not (Test-XbXtText -Value $Request.email_address)) {
                throw "xt_request_invalid"
            }
            [datetime]$parsed = [datetime]::MinValue
            if ($Request.register_date -isnot [string] -or $Request.register_date -cnotmatch $script:XbXtDayPattern -or
                -not [datetime]::TryParseExact($Request.register_date, "yyyy-MM-dd", [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::None, [ref]$parsed)) {
                throw "xt_request_invalid"
            }
        }
    }
}

function Invoke-XbXtMemberRead {
    # Read-only: one member's type, LastModified, the salted digest of its
    # other columns, and the server's local time.
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request)
    Assert-XbTmMemberNo -MemberNo $Request.member_no
    if ($Request.salt -isnot [string] -or $Request.salt -cnotmatch $script:XbXtSaltPattern) { throw "xt_request_invalid" }
    try { $entity = Get-XbAutoCountMember -Session $Session -MemberNo ([string]$Request.member_no) }
    catch { throw "xt_member_read_failed" }
    $now = Get-XbXtServerNow -DBSetting $Session.DBSetting
    if ($null -eq $entity) { return [ordered]@{ found = $false; server_now_local = $now } }
    $record = Get-XbTmRecord -Entity $entity
    return [ordered]@{
        found = $true
        member_type = Get-XbTmFieldValue -Record $record -Field "MemberType"
        last_modified_local = Get-XbTmFieldValue -Record $record -Field "LastModified"
        fields_digest = Get-XbTmFieldsDigest -Record $record -Salt ([string]$Request.salt)
        server_now_local = $now
    }
}

function New-XbXtClaim {
    # Exclusive claim immediately before the sole write of a process.
    param([Parameter(Mandatory)][string]$ClaimPath, [Parameter(Mandatory)][string]$FenceId, [Parameter(Mandatory)][string]$BeforeDigest)
    try {
        $stream = [System.IO.File]::Open($ClaimPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    }
    catch {
        if (Test-Path -LiteralPath $ClaimPath) { throw "fence_already_claimed" }
        throw "claim_create_failed"
    }
    try {
        $claim = [System.Text.Encoding]::ASCII.GetBytes((@{ fence_id = $FenceId; pid = $PID; claimed_at = [DateTimeOffset]::UtcNow.ToString("o"); before_digest = $BeforeDigest } | ConvertTo-Json -Compress))
        $stream.Write($claim, 0, $claim.Length)
        $stream.Flush($true)
    }
    finally { $stream.Dispose() }
}

function Get-XbXtPostLastModified {
    param([Parameter(Mandatory)][System.Collections.IDictionary]$Record)
    $post = Get-XbTmFieldValue -Record $Record -Field "LastModified"
    if ($null -ne $post -and [string]$post -cmatch $script:XbXtStoredPattern) { return [string]$post }
    return $null
}

function Invoke-XbXtMove {
    # on / off: one SaveMember assigning MemberType only, after the re-read
    # (staff win) and an exclusive claim file; then a read-back of every column.
    param(
        [Parameter(Mandatory)]$Session,
        [Parameter(Mandatory)]$Request,
        [Parameter(Mandatory)][string]$ClaimPath,
        [Parameter(Mandatory)][string]$FenceId,
        [switch]$RealSession
    )
    $memberNo = [string]$Request.member_no
    $fromType = [string]$Request.from_type
    $toType = [string]$Request.to_type
    $command = Get-XbAutoCountMemberCommand -Session $Session
    foreach ($type in @($fromType, $toType)) {
        if (-not (Test-XbTmMemberTypeExists -DBSetting $Session.DBSetting -MemberType $type)) { throw "member_type_unknown" }
    }
    $entity = $command.GetMember($memberNo)
    if ($null -eq $entity) { return [ordered]@{ status = "skipped"; code = "member_not_found" } }
    $row = Get-XbAutoCountMemberRow -Entity $entity
    if ($null -eq $row) { throw "autocount_member_row_unavailable" }
    $before = Get-XbTmRecord -Entity $entity
    $typeNow = Get-XbTmFieldValue -Record $before -Field "MemberType"
    if ([string]$Request.kind -ceq "on") {
        # A MEMBER (or any type but the one read) is never moved.
        if ($null -eq $typeNow -or -not [string]::Equals([string]$typeNow, $fromType, [StringComparison]::Ordinal)) { return [ordered]@{ status = "skipped"; code = "type_changed_since_read" } }
        if (-not [string]::Equals([string](Get-XbTmFieldValue -Record $before -Field "LastModified"), [string]$Request.expected_last_modified_local, [StringComparison]::Ordinal)) {
            return [ordered]@{ status = "skipped"; code = "changed_since_read" }
        }
    }
    elseif ($null -eq $typeNow -or -not [string]::Equals([string]$typeNow, $fromType, [StringComparison]::Ordinal)) {
        # off: staff changed the type (to MEMBER or anything else): leave it.
        return [ordered]@{ status = "skipped"; code = "type_not_xt_now" }
    }
    $salt = [string]$Request.salt
    $beforeDigest = Get-XbTmFieldsDigest -Record $before -Salt $salt
    New-XbXtClaim -ClaimPath $ClaimPath -FenceId $FenceId -BeforeDigest $beforeDigest
    # The only column assigned: MemberType.
    Set-XbAutoCountMemberRowValue -Row $row -Field "MemberType" -Value $toType
    $command.SaveMember($entity)
    $readback = $command.GetMember($memberNo)
    $result = [ordered]@{
        status = "saved"; save_invocation_count = 1; readback_found = ($null -ne $readback); readback_type_match = $false
        fields_unchanged = $false; changed_fields = @(); post_last_modified_local = $null; outbound_queue_changed = $false
    }
    if ($null -ne $readback) {
        $after = Get-XbTmRecord -Entity $readback
        $result.readback_type_match = [string]::Equals([string](Get-XbTmFieldValue -Record $after -Field "MemberType"), $toType, [StringComparison]::Ordinal)
        $result.fields_unchanged = [string]::Equals((Get-XbTmFieldsDigest -Record $after -Salt $salt), $beforeDigest, [StringComparison]::Ordinal)
        $result.changed_fields = Get-XbTmChangedFields -Before $before -After $after
        $result.post_last_modified_local = Get-XbXtPostLastModified -Record $after
    }
    if ($RealSession) { $result.outbound_queue_changed = [bool](Test-XbDlOutboundChanged -DBSetting $Session.DBSetting) }
    return $result
}

function Invoke-XbXtCreate {
    # create: a new member with the traveller type by the #155 sync's create
    # (one SaveMember), only if neither MemberNo form exists, after an
    # exclusive claim file; then the sync's read-back of the assigned fields.
    param(
        [Parameter(Mandatory)]$Session,
        [Parameter(Mandatory)]$Request,
        [Parameter(Mandatory)][string]$ClaimPath,
        [Parameter(Mandatory)][string]$FenceId,
        [switch]$RealSession
    )
    $memberNo = [string]$Request.member_no
    $xt = [string]$Request.xt_member_type
    $command = Get-XbAutoCountMemberCommand -Session $Session
    if (-not (Test-XbTmMemberTypeExists -DBSetting $Session.DBSetting -MemberType $xt)) { throw "member_type_unknown" }
    foreach ($candidate in @($memberNo, $Request.alt_member_no)) {
        if ($null -ne $candidate -and $null -ne $command.GetMember([string]$candidate)) { return [ordered]@{ status = "skipped"; code = "member_no_taken" } }
    }
    $member = @{ MemberNo = $memberNo; Name = [string]$Request.name; RegisterDate = [string]$Request.register_date }
    if ($null -ne $Request.mobile_phone) { $member.MobilePhone = [string]$Request.mobile_phone }
    if ($null -ne $Request.email_address) { $member.EmailAddress = [string]$Request.email_address }
    # The sync's own input rules, before the claim: a refusal is never a maybe-write.
    Assert-XbSyncMemberInput -Member $member
    Assert-XbSyncMemberType -MemberType $xt
    New-XbXtClaim -ClaimPath $ClaimPath -FenceId $FenceId -BeforeDigest "create"
    $created = New-XbSyncAutoCountMember -Session $Session -Member $member -MemberType $xt -EnableProductionAdapter
    $match = Compare-XbSyncMemberReadBack -Expected $created.Expected -Actual $created.ReadBack
    $result = [ordered]@{
        status = "saved"; save_invocation_count = [int]$created.SaveInvocationCount; readback_found = [bool]$match.Found; readback_type_match = $false
        fields_unchanged = [bool]$match.Match; changed_fields = @(); post_last_modified_local = $null; outbound_queue_changed = $false
    }
    # The exact type and LastModified, from every column of a second read.
    $readback = $(if ($match.Found) { $command.GetMember($memberNo) } else { $null })
    if ($null -ne $readback) {
        $after = Get-XbTmRecord -Entity $readback
        $result.readback_type_match = [string]::Equals([string](Get-XbTmFieldValue -Record $after -Field "MemberType"), $xt, [StringComparison]::Ordinal)
        $result.post_last_modified_local = Get-XbXtPostLastModified -Record $after
    }
    if ($RealSession) { $result.outbound_queue_changed = [bool](Test-XbDlOutboundChanged -DBSetting $Session.DBSetting) }
    return $result
}
