<#
Registers the #268 slice E member removals tool as the Windows Task Scheduler task
\XB\XB-MemberRemovals. The task runs the status wrapper directlocal\xb_member_removals_status.py,
which runs directlocal\xb_member_removals.py scheduled (observe or --apply, unchanged) and then
writes a codes-only last_run_status.json into -StatusDir for the daily health check. Same pattern
as the member benefits installer (scripts\install_member_benefits_task.ps1); see
docs\autocount2-automation\member_removals_runbook.md.

NOT RUN BY THE BUILD. Without -Register this script only validates and prints the task XML it
would register (a dry run; the default). Registering needs -Register and the owner's OK for that
runbook step.

Behaviour:
- -Mode observe (the default) runs "scheduled": revoke then expire, AutoCount and member core
  ledger reads only, the tool's own ledger, would_revoke / would_expire counts; no AutoCount save
  is reachable. -Mode apply runs "scheduled --apply" and is refused unless the config's
  expire_write_enabled or revoke_write_enabled is true (check-config); each kind still writes only
  when its own switch is on.
- ONE trigger: a one-time start today at 00:40 that repeats every hour with no end, away from the
  BF2 :57-:03 window and the tags tool's :11 runs. -OffsetMinutes changes the 40 (20-50).
- MultipleInstancesPolicy IgnoreNew (the ledger lock refuses a second runner as well).
  ExecutionTimeLimit PT10M. RunLevel LeastPrivilege.
- LogonType Password only: the tool reads its AutoCount password from Windows Credential Manager
  of the task account; an S4U task cannot read it. The tool has no Shopify access at all.
- -Disabled registers the task disabled (Enabled false).
- Task Scheduler folder pinned to \XB\ (ordinal). The task name defaults to XB-MemberRemovals;
  the #155 sync's, the type move's, the benefits tool's and the tags tool's task names are refused. Refuses if a task with that name
  already exists (never replaced).
- PythonExe is the full path to python.exe. The config is validated first with that interpreter
  (check-config: no login, no network, no ledger).
- RepoRoot must be a pinned clone, C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD
  with no changed tracked files (scripts\xb_pinned_clone.ps1). Registering from any other folder
  is refused; the dry run says so. See docs/autocount2-automation/vm_pinned_clones_runbook.md.
- StatusDir is the Drive-synced folder that gets last_run_status.json after every run (the
  daily health check reads it). It must be an existing full path, not a drive root, and not the
  removals state root or a folder inside it (the private ledger folder). The wrapper checks the
  same again on every run; a refused folder never stops or changes the removals run.
- The printed XML is exactly the XML that -Register registers. No password or secret is in it.

Windows PowerShell 5.1 compatible. Dry run (the default):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_member_removals_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -ConfigPath "C:\path\to\member_removals.live.json" `
      -PythonExe "C:\path\to\python.exe" -StatusDir "C:\path\to\drive\member_removals_status"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [Parameter(Mandatory = $true)]
    [string]$StatusDir,
    [string]$Mode = "observe",
    [int]$OffsetMinutes = 40,
    [string]$LogonType = "Password",
    [string]$TaskName = "XB-MemberRemovals",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$Disabled,
    [switch]$Register
)

$ErrorActionPreference = "Stop"

if (-not [string]::Equals($LogonType, "Password", [StringComparison]::Ordinal)) {
    throw "LogonType must be Password: an S4U (or any other) logon cannot read the Credential Manager entry the tool needs."
}
if (-not ([string]::Equals($Mode, "observe", [StringComparison]::Ordinal) -or [string]::Equals($Mode, "apply", [StringComparison]::Ordinal))) {
    throw "Mode must be observe or apply."
}
if ($OffsetMinutes -lt 20 -or $OffsetMinutes -gt 50) {
    throw "OffsetMinutes must be from 20 to 50 (away from the BF2 :57-:03 window and the tags :11 runs)."
}
$PinnedTaskPath = "\XB\"
if (-not [string]::Equals($TaskPath, $PinnedTaskPath, [StringComparison]::Ordinal)) {
    throw "TaskPath is pinned to \XB\ (the runbook off switch is \XB\XB-MemberRemovals)."
}
if ($TaskName -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9 _-]{0,63}\z') {
    throw "TaskName may use letters, digits, spaces, _ and - only."
}
$trimmed = $TaskName.Trim()
if ($trimmed -like "XB-MemberSync*" -or $trimmed -like "XB-TypeMove*" -or $trimmed -like "XB-MemberBenefits*" -or $trimmed -like "XB-MemberTags*") {
    throw "TaskName may not be the #155 sync's, the type move's, the benefits tool's or the tags tool's task name."
}
if ([string]::IsNullOrWhiteSpace($UserId)) {
    throw "UserId is required."
}
if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
# #117: the task must run from a pinned clone, never a shared checkout that something updates.
. (Join-Path $PSScriptRoot "xb_pinned_clone.ps1")
$pinProblem = Get-XbPinnedCloneProblem -RepoRoot $RepoRoot
$scriptPath = Join-Path $RepoRoot "directlocal\xb_member_removals.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "Removals script not found under the repository root."
}
$wrapperPath = Join-Path $RepoRoot "directlocal\xb_member_removals_status.py"
if (-not (Test-Path -LiteralPath $wrapperPath -PathType Leaf)) {
    throw "Removals status wrapper not found under the repository root."
}
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Config file not found."
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
}

# The status folder: an existing full path, never a drive root (a trailing \ would also escape the
# closing quote of the task argument), never the removals state root or a folder inside it.
# Through powershell -File, "C:\folder\" passes a literal quote: refuse it in plain words.
if ($StatusDir.IndexOfAny([System.IO.Path]::GetInvalidPathChars()) -ge 0 -or $StatusDir.Contains('"')) {
    throw "StatusDir has a character a folder path cannot have (often a quote: do not end the folder with \ before the closing quote)."
}
if (-not [System.IO.Path]::IsPathRooted($StatusDir) -or -not (Test-Path -LiteralPath $StatusDir -PathType Container)) {
    throw "StatusDir must be the full path to an existing folder (the Drive-synced status folder)."
}
$StatusDir = [System.IO.Path]::GetFullPath((Resolve-Path -LiteralPath $StatusDir).ProviderPath)
if ($null -eq [System.IO.Path]::GetDirectoryName($StatusDir)) {
    throw "StatusDir may not be a drive root."
}
$StatusDir = $StatusDir.TrimEnd([char[]]@('\', '/'))
$stateRootText = $null
try {
    $stateRootText = [string](([System.IO.File]::ReadAllText($ConfigPath) | ConvertFrom-Json).state_root)
}
catch {
    $stateRootText = $null
}
if ([string]::IsNullOrWhiteSpace($stateRootText)) {
    throw "The config has no readable state_root; the status folder cannot be checked against it."
}
$stateRoot = [System.IO.Path]::GetFullPath($stateRootText).TrimEnd([char[]]@('\', '/'))
if ([string]::Equals($StatusDir, $stateRoot, [StringComparison]::OrdinalIgnoreCase) -or
    $StatusDir.StartsWith($stateRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw "StatusDir may not be the removals state root or a folder inside it (the private ledger folder)."
}

$checked = & $PythonExe $scriptPath check-config --config $ConfigPath
if ($LASTEXITCODE -ne 0) {
    throw "The config is refused by check-config for this python.exe. Run check-config and fix it first."
}
$summary = ($checked | Out-String) | ConvertFrom-Json
if (-not [string]::Equals([string]$summary.status, "ok", [StringComparison]::Ordinal)) {
    throw "check-config did not return status ok."
}
$book = [string]$summary.autocount_book
if ($Mode -ceq "apply" -and $summary.expire_write_enabled -ne $true -and $summary.revoke_write_enabled -ne $true) {
    throw "Mode apply needs expire_write_enabled or revoke_write_enabled true in the config (and the owner's OK for that pilot step)."
}

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    throw "Refusing: a scheduled task with this name already exists in $TaskPath. It is never replaced by this installer."
}

function ConvertTo-XbXmlText {
    param([AllowEmptyString()][string]$Value)
    return [System.Security.SecurityElement]::Escape($Value)
}

$startAt = (Get-Date).Date.AddMinutes($OffsetMinutes).ToString("yyyy-MM-ddTHH:mm:ss", [System.Globalization.CultureInfo]::InvariantCulture)
$enabled = $(if ($Disabled) { "false" } else { "true" })
$applyFlag = $(if ($Mode -ceq "apply") { " --apply" } else { "" })
$arguments = "`"$wrapperPath`" scheduled --config `"$ConfigPath`" --status-dir `"$StatusDir`"$applyFlag"
$description = "#268 member removals ($Mode, book $book), hourly at :$($OffsetMinutes.ToString('00')), through the status wrapper (last_run_status.json for the daily health check). Write switches expire_write_enabled and revoke_write_enabled live in the config; see member_removals_runbook.md."
$taskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>$(ConvertTo-XbXmlText $description)</Description>
    <URI>$(ConvertTo-XbXmlText ($TaskPath + $TaskName))</URI>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1H</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>$startAt</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$(ConvertTo-XbXmlText $UserId)</UserId>
      <LogonType>Password</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>$enabled</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$(ConvertTo-XbXmlText $PythonExe)</Command>
      <Arguments>$(ConvertTo-XbXmlText $arguments)</Arguments>
      <WorkingDirectory>$(ConvertTo-XbXmlText $RepoRoot)</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@
[void]([xml]$taskXml)

if (-not $Register) {
    Write-Host "Dry run (the default): would register $TaskPath$TaskName"
    Write-Host "Mode $Mode. Book $book; hourly from 00:$($OffsetMinutes.ToString('00')), no end; IgnoreNew; PT10M limit; LeastPrivilege; LogonType Password; enabled $enabled."
    Write-Host "Status file: last_run_status.json in the status folder after every run (codes and counts only)."
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Task XML:"
    Write-Host $taskXml
    Write-Host "Nothing was registered. Registering needs -Register and the owner's OK (runbook step X2, or X4/X5 for -Mode apply)."
    exit 0
}
Assert-XbPinnedClone $pinProblem

$credential = Get-Credential -UserName $UserId -Message "Windows password of the scheduled task account"
if ($null -eq $credential) {
    throw "No credential was entered."
}
if ($credential.UserName -ne $UserId) {
    throw "The account in the prompt must be the UserId given."
}
try {
    Register-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Xml $taskXml -User $UserId -Password $credential.GetNetworkCredential().Password | Out-Null
}
finally {
    $credential = $null
}
Write-Host "Registered scheduled task: $TaskPath$TaskName (book $book, mode $Mode, enabled $enabled)."
Write-Host "Off switch: Disable-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName. Check the run summary, the digest and last_run_status.json in the status folder after the first run."
