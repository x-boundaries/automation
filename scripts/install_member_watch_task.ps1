<#
Registers the #268 weekly member check as the Windows Task Scheduler task \XB\XB-MemberWatch.
The task runs directlocal\xb_member_watch_status.py run on Monday at 06:20, after the member sync's
05:00 look: it reads the sync's own ledger and counts the online members (Shopify reads only), and
writes one codes-only last_run_status.json into the Drive-synced status folder, for the Monday health
email. It changes nothing in Shopify or AutoCount. See
docs\autocount2-automation\member_sync_phase1.md, "The weekly check of the members".

NOT RUN BY THE BUILD. Without -Register this script only validates and prints the task XML it
would register (a dry run; the default). Registering needs -Register and the owner's OK for that
runbook step.

Behaviour:
- ONE trigger: every Monday at 06:20, between two runs of the member sync (every quarter of an hour),
  which uses the same Shopify app. -StartTime changes it (06:00 to 07:00: after the 05:00 look,
  before the health check at 07:30). A start that was missed runs once the server is on again.
- MultipleInstancesPolicy IgnoreNew. ExecutionTimeLimit PT30M. RunLevel LeastPrivilege.
- LogonType Password only: the task must reach the account's Drive-synced folder, the member sync's
  private folder and its Shopify secret with the account's own rights when nobody is signed in. Use
  the member sync task's own account.
- -Disabled registers the task disabled (Enabled false).
- Task Scheduler folder pinned to \XB\ (ordinal). The member tools' own task names are refused.
  Refuses if a task with that name already exists (never replaced).
- PythonExe is the full path to python.exe. The config and the folder are checked first with that
  interpreter (check-config: no login, no ledger, nothing written). The status folder must exist and
  sit outside every state root of the config.
- RepoRoot must be a pinned clone, C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD
  with no changed tracked files (scripts\xb_pinned_clone.ps1). Registering from any other folder
  is refused; the dry run says so. See docs/autocount2-automation/vm_pinned_clones_runbook.md.
- The printed XML is exactly the XML that -Register registers. No password or secret is in it.

Windows PowerShell 5.1 compatible. Dry run (the default):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_member_watch_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -ConfigPath "C:\path\to\member_sync.live.json" `
      -StatusDir "C:\path\to\drive\member_watch_status" -PythonExe "C:\path\to\python.exe"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [Parameter(Mandatory = $true)]
    [string]$StatusDir,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [string]$StartTime = "06:20",
    [string]$LogonType = "Password",
    [string]$TaskName = "XB-MemberWatch",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$Disabled,
    [switch]$Register
)

$ErrorActionPreference = "Stop"

if (-not [string]::Equals($LogonType, "Password", [StringComparison]::Ordinal)) {
    throw "LogonType must be Password: the task reads the account's Drive-synced folder and the member sync's private folder when nobody is signed in."
}
if ($StartTime -cnotmatch '\A(06:[0-5][0-9]|07:00)\z') {
    throw "StartTime must be from 06:00 to 07:00 (after the 05:00 look, before the health check at 07:30)."
}
$PinnedTaskPath = "\XB\"
if (-not [string]::Equals($TaskPath, $PinnedTaskPath, [StringComparison]::Ordinal)) {
    throw "TaskPath is pinned to \XB\ (the runbook off switch is \XB\XB-MemberWatch)."
}
if ($TaskName -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9 _-]{0,63}\z') {
    throw "TaskName may use letters, digits, spaces, _ and - only."
}
$trimmed = $TaskName.Trim()
foreach ($taken in @("XB-MemberSync", "XB-TypeMove", "XB-WriteProof", "XB-MemberBenefits", "XB-MemberTags", "XB-MemberRemovals", "XB-XtTillStatus")) {
    if ($trimmed -like ($taken + "*")) {
        throw "TaskName may not be another member tool's own task name."
    }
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
$scriptPath = Join-Path $RepoRoot "directlocal\xb_member_watch_status.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "Member watch script not found under the repository root."
}
if ($ConfigPath.Contains('"') -or -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Config file not found."
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
if ($StatusDir.Contains('"') -or $StatusDir.EndsWith("\") -or -not (Test-Path -LiteralPath $StatusDir -PathType Container)) {
    throw "The status folder was not found (give it without a closing backslash)."
}
if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
}

$checked = & $PythonExe $scriptPath check-config --config $ConfigPath --status-dir $StatusDir
if ($LASTEXITCODE -ne 0) {
    throw "The config or the status folder is refused by check-config for this python.exe (a status folder inside a state root is refused too). Run check-config and fix it first."
}
if (-not [string]::Equals([string](($checked | Out-String) | ConvertFrom-Json).status, "ok", [StringComparison]::Ordinal)) {
    throw "check-config did not return status ok."
}

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    throw "Refusing: a scheduled task with this name already exists in $TaskPath. It is never replaced by this installer."
}

function ConvertTo-XbXmlText {
    param([AllowEmptyString()][string]$Value)
    return [System.Security.SecurityElement]::Escape($Value)
}

$startAt = (Get-Date).ToString("yyyy-MM-dd", [System.Globalization.CultureInfo]::InvariantCulture) + "T" + $StartTime + ":00"
$enabled = $(if ($Disabled) { "false" } else { "true" })
$arguments = "`"$scriptPath`" run --config `"$ConfigPath`" --status-dir `"$StatusDir`""
$description = "#268 weekly member check, Monday at ${StartTime}: counts the online members and reads the linked pairs that no longer match (reads only), and writes last_run_status.json (codes, counts and last 3 digits only) for the Monday health email. See member_sync_phase1.md, The weekly check of the members."
$taskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>$(ConvertTo-XbXmlText $description)</Description>
    <URI>$(ConvertTo-XbXmlText ($TaskPath + $TaskName))</URI>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>$startAt</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek>
          <Monday />
        </DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
    </CalendarTrigger>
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
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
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
    Write-Host "Every Monday at $StartTime; IgnoreNew; PT30M limit; LeastPrivilege; LogonType Password; enabled $enabled."
    Write-Host "Config and status folder ok."
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Task XML:"
    Write-Host $taskXml
    Write-Host "Nothing was registered. Registering needs -Register and the owner's OK (runbook step W5)."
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
Write-Host "Registered scheduled task: $TaskPath$TaskName (enabled $enabled)."
Write-Host "Off switch: Disable-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName. Check last_run_status.json in the status folder after the first run."
