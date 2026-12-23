# #268 row 57: the member core's email step, AutoCount child, profile
# benefit_e1.
#
# Dot-sourced by ac2_member_benefits_bridge.ps1 after the member core's own
# library (its digest helpers are reused as they are).
#
# EmailAddress only (owner decision INT-AUT268-028, 23 Dec 2026):
#   - kind "fill" writes the sign-up's email over a blank (nothing, or only
#     spaces). An email already there is never written over: the blank is
#     checked again here, just before SaveMember.
#   - kind "take_back" clears the email this tool wrote, and only while it is
#     exactly that one (salted fingerprint). The request carries no email.
#   - Staff win: LastModified must still be what the parent read. Otherwise
#     the member is skipped with a code, before the claim file.
#   - Only EmailAddress is assigned. The read-back compares every other
#     column by salted digest (LastModified and LastModifiedUserID excepted).
# The email is never in a result, a claim or an outcome file.

Set-StrictMode -Version Latest

$script:XbMeProfile = "benefit_e1"
$script:XbMeSaveKeys = @("kind", "member_no", "email", "email_digest", "expected_last_modified_local", "salt")
$script:XbMeKinds = @("fill", "take_back")
# Columns the save itself may change; every other column must read back equal.
$script:XbMeUnchangedExclusions = @("EmailAddress", "LastModified", "LastModifiedUserID")
$script:XbMeEmailPattern = '\A[^@\s]+@[^@\s]+\.[^@\s]+\z'
$script:XbMeEmailWidth = 200
$script:XbMeDigestPattern = '\Asha256:[0-9a-f]{64}\z'

function Test-XbMeBlank {
    param([AllowNull()][object]$Email)
    return ($null -eq $Email -or ([string]$Email).Trim([char]' ').Length -eq 0)
}

function Get-XbMeEmailDigest {
    # As email_fingerprint in xb_member_email_fill.py (a test pins both).
    param([Parameter(Mandatory)][string]$Salt, [Parameter(Mandatory)][string]$Email)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Salt + ":email:" + $Email)
        return "sha256:" + (-join ($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString("x2") }))
    }
    finally { $sha.Dispose() }
}

function Assert-XbMeSaveRequest {
    # Every value the save uses, checked before any session or claim.
    param([Parameter(Mandatory)]$Request)
    Assert-XbTmMemberNo -MemberNo $Request.member_no
    foreach ($name in @("kind", "email_digest", "expected_last_modified_local", "salt")) {
        if ($Request.$name -isnot [string]) { throw "benefit_request_invalid" }
    }
    if ($Request.salt -cnotmatch $script:XbMbSaltPattern -or $Request.email_digest -cnotmatch $script:XbMeDigestPattern -or
        $Request.expected_last_modified_local -cnotmatch $script:XbMbLastModifiedPattern) { throw "benefit_request_invalid" }
    if (-not (Test-XbDlOrdinalIn -Value $Request.kind -Set $script:XbMeKinds)) { throw "benefit_email_not_allowed" }
    if ([string]$Request.kind -ceq "take_back") {
        if ($null -ne $Request.email) { throw "benefit_email_not_allowed" }
        return
    }
    if ($Request.email -isnot [string] -or $Request.email.Length -gt $script:XbMeEmailWidth -or $Request.email -cmatch '[^\x21-\x7E]' -or
        $Request.email -cnotmatch $script:XbMeEmailPattern) { throw "benefit_email_not_allowed" }
    if (-not [string]::Equals((Get-XbMeEmailDigest -Salt $Request.salt -Email $Request.email), $Request.email_digest, [StringComparison]::Ordinal)) {
        throw "benefit_email_not_allowed"
    }
}

function Invoke-XbMeMemberRead {
    # Read-only: whether one member's email is blank and its salted
    # fingerprint, never the email itself.
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)]$Request)
    Assert-XbTmMemberNo -MemberNo $Request.member_no
    if ($Request.salt -isnot [string] -or $Request.salt -cnotmatch $script:XbMbSaltPattern) { throw "benefit_request_invalid" }
    try { $entity = Get-XbAutoCountMember -Session $Session -MemberNo ([string]$Request.member_no) }
    catch { throw "benefit_member_read_failed" }
    if ($null -eq $entity) { return [ordered]@{ found = $false } }
    $record = Get-XbTmRecord -Entity $entity
    $email = Get-XbTmFieldValue -Record $record -Field "EmailAddress"
    $blank = Test-XbMeBlank -Email $email
    return [ordered]@{
        found = $true
        member_type = Get-XbTmFieldValue -Record $record -Field "MemberType"
        is_active = Get-XbTmFieldValue -Record $record -Field "IsActive"
        email_blank = $blank
        email_digest = $(if ($blank) { $null } else { Get-XbMeEmailDigest -Salt ([string]$Request.salt) -Email ([string]$email) })
        last_modified_local = Get-XbTmFieldValue -Record $record -Field "LastModified"
        fields_digest = Get-XbMbFieldsDigest -Record $record -Salt ([string]$Request.salt) -Exclude $script:XbMeUnchangedExclusions
    }
}

function Invoke-XbMeSave {
    # The step's only member write: one SaveMember, after the pre-checks and
    # an exclusive claim file; then a read-back of every column.
    param(
        [Parameter(Mandatory)]$Session,
        [Parameter(Mandatory)]$Request,
        [Parameter(Mandatory)][string]$ClaimPath,
        [Parameter(Mandatory)][string]$FenceId,
        [switch]$RealSession
    )
    $memberNo = [string]$Request.member_no
    $salt = [string]$Request.salt
    $isFill = ([string]$Request.kind -ceq "fill")
    $command = Get-XbAutoCountMemberCommand -Session $Session
    $entity = $command.GetMember($memberNo)
    if ($null -eq $entity) { return [ordered]@{ status = "skipped"; code = "member_not_found" } }
    $row = Get-XbAutoCountMemberRow -Entity $entity
    if ($null -eq $row) { throw "autocount_member_row_unavailable" }
    $before = Get-XbTmRecord -Entity $entity
    $emailNow = Get-XbTmFieldValue -Record $before -Field "EmailAddress"
    $blankNow = Test-XbMeBlank -Email $emailNow
    if ($isFill) {
        if (-not (Test-XbDlOrdinalIn -Value ([string](Get-XbTmFieldValue -Record $before -Field "MemberType")) -Set $script:XbMbScanTypes)) {
            return [ordered]@{ status = "skipped"; code = "type_not_in_scope_now" }
        }
        # An email already there is never written over.
        if (-not $blankNow) { return [ordered]@{ status = "skipped"; code = "email_not_blank_now" } }
    }
    elseif ($blankNow -or -not [string]::Equals((Get-XbMeEmailDigest -Salt $salt -Email ([string]$emailNow)), [string]$Request.email_digest, [StringComparison]::Ordinal)) {
        return [ordered]@{ status = "skipped"; code = "email_not_ours_now" }
    }
    if (-not [string]::Equals([string](Get-XbTmFieldValue -Record $before -Field "LastModified"), [string]$Request.expected_last_modified_local, [StringComparison]::Ordinal)) {
        return [ordered]@{ status = "skipped"; code = "changed_since_read" }
    }
    $beforeDigest = Get-XbMbFieldsDigest -Record $before -Salt $salt -Exclude $script:XbMeUnchangedExclusions

    # Exclusive claim immediately before the sole SaveMember.
    try {
        $stream = [System.IO.File]::Open($ClaimPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    }
    catch {
        if (Test-Path -LiteralPath $ClaimPath) { throw "fence_already_claimed" }
        throw "claim_create_failed"
    }
    try {
        $claim = [System.Text.Encoding]::ASCII.GetBytes((@{ fence_id = $FenceId; pid = $PID; claimed_at = [DateTimeOffset]::UtcNow.ToString("o"); before_digest = $beforeDigest } | ConvertTo-Json -Compress))
        $stream.Write($claim, 0, $claim.Length)
        $stream.Flush($true)
    }
    finally { $stream.Dispose() }

    # The only column assigned. A take-back leaves nothing (NULL), never "".
    Set-XbAutoCountMemberRowValue -Row $row -Field "EmailAddress" -Value $(if ($isFill) { [string]$Request.email } else { [System.DBNull]::Value })
    $command.SaveMember($entity)

    $readback = $command.GetMember($memberNo)
    $result = [ordered]@{
        status = "saved"
        save_invocation_count = 1
        readback_found = ($null -ne $readback)
        readback_email_match = $false
        fields_unchanged = $false
        changed_fields = @()
        post_last_modified_local = $null
        outbound_queue_changed = $false
    }
    if ($null -ne $readback) {
        $after = Get-XbTmRecord -Entity $readback
        $emailAfter = Get-XbTmFieldValue -Record $after -Field "EmailAddress"
        $result.readback_email_match = $(
            if ($isFill) { [string]::Equals([string]$emailAfter, [string]$Request.email, [StringComparison]::Ordinal) } else { Test-XbMeBlank -Email $emailAfter })
        $result.fields_unchanged = [string]::Equals((Get-XbMbFieldsDigest -Record $after -Salt $salt -Exclude $script:XbMeUnchangedExclusions), $beforeDigest, [StringComparison]::Ordinal)
        $result.changed_fields = Get-XbMbChangedFields -Before $before -After $after -Exclude $script:XbMeUnchangedExclusions
        $post = Get-XbTmFieldValue -Record $after -Field "LastModified"
        $result.post_last_modified_local = $(if ($null -ne $post -and [string]$post -cmatch $script:XbMbLastModifiedPattern) { [string]$post } else { $null })
    }
    if ($RealSession) { $result.outbound_queue_changed = [bool](Test-XbDlOutboundChanged -DBSetting $Session.DBSetting) }
    try {
        $outcomeBytes = [System.Text.Encoding]::ASCII.GetBytes(($result | ConvertTo-Json -Compress -Depth 3))
        $outcomeStream = [System.IO.File]::Open(($ClaimPath -replace '\.claim$', '.outcome'), [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        try { $outcomeStream.Write($outcomeBytes, 0, $outcomeBytes.Length); $outcomeStream.Flush($true) } finally { $outcomeStream.Dispose() }
    }
    catch { $result.outcome_file = "write_failed" }
    return $result
}
