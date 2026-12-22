<#
Registers the #268 write-proof file writer as the Windows Task Scheduler task \XB\XB-WriteProof.
The task runs directlocal\xb_write_proof_status.py run: it opens each write tool's own ledger read
only (mode=ro, query_only) and writes one codes-only write_proof_status.json into the Drive-synced
status folder named in its settings, for the daily health check's "Not yet proven" list. See
docs\autocount2-automation\write_proof_status_runbook.md.

NOT RUN BY THE BUILD. Without -Register this script only validates and prints the task XML it
would register (a dry run; the default). Registering needs -Register and the owner's OK for that
runbook step.

Behaviour:
- ONE trigger: a one-time start today at 00:25 that repeats every hour with no end, away from the
  benefits tool's :07, the tags tool's :11 and the removals tool's :40 runs, and from the BF2
  :57-:03 window. -OffsetMinutes changes the 25 (20-35).
- MultipleInstancesPolicy IgnoreNew. ExecutionTimeLimit PT5M. RunLevel LeastPrivilege.
- LogonType Password only: the task must reach the account's Drive-synced folder and the tools'
  private configs and ledgers with the account's own rights when nobody is signed in. The writer
  needs no AutoCount, Shopify or Credential Manager access and has none.
- -Disabled registers the task disabled (Enabled false).
- Task Scheduler folder pinned to \XB\ (ordinal). The task name defaults to XB-WriteProof; the
  write tools' own task names are refused. Refuses if a task with that name already exists (never
  replaced).
- PythonExe is the full path to python.exe. The settings are checked first with that interpreter
  (check-config: reads each tool config and checks the status folder; it opens no ledger and
  writes nothing). The status folder must exist and sit outside every tool's state root.
- RepoRoot must be a pinned clone, C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD
  with no changed tracked files (scripts\xb_pinned_clone.ps1). Registering from any other folder
  is refused; the dry run says so. See docs/autocount2-automation/vm_pinned_clones_runbook.md.
- The printed XML is exactly the XML that -Register registers. No password or secret is in it.

Windows PowerShell 5.1 compatible. Dry run (the default):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_write_proof_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -SettingsPath "C:\path\to\write_proof_status.json" `
      -PythonExe "C:\path\to\python.exe"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$SettingsPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [int]$OffsetMinutes = 25,
    [string]$LogonType = "Password",
    [string]$TaskName = "XB-WriteProof",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$Disabled,
    [switch]$Register
)

$ErrorActionPreference = "Stop"

if (-not [string]::Equals($LogonType, "Password", [StringComparison]::Ordinal)) {
    throw "LogonType must be Password: the task reads the account's Drive-synced folder and the tools' private folders when nobody is signed in."
}
if ($OffsetMinutes -lt 20 -or $OffsetMinutes -gt 35) {
    throw "OffsetMinutes must be from 20 to 35 (away from the write tools' :07, :11 and :40 runs and the BF2 :57-:03 window)."
}
$PinnedTaskPath = "\XB\"
if (-not [string]::Equals($TaskPath, $PinnedTaskPath, [StringComparison]::Ordinal)) {
    throw "TaskPath is pinned to \XB\ (the runbook off switch is \XB\XB-WriteProof)."
}
if ($TaskName -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9 _-]{0,63}\z') {
    throw "TaskName may use letters, digits, spaces, _ and - only."
}
$trimmed = $TaskName.Trim()
foreach ($taken in @("XB-MemberSync", "XB-TypeMove", "XB-MemberBenefits", "XB-MemberTags", "XB-MemberRemovals", "XB-XtTillStatus")) {
    if ($trimmed -like ($taken + "*")) {
        throw "TaskName may not be a write tool's own task name."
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
$scriptPath = Join-Path $RepoRoot "directlocal\xb_write_proof_status.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "Write-proof script not found under the repository root."
}
if ($SettingsPath.Contains('"') -or -not (Test-Path -LiteralPath $SettingsPath -PathType Leaf)) {
    throw "Settings file not found."
}
$SettingsPath = (Resolve-Path -LiteralPath $SettingsPath).Path
if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
}

$checked = & $PythonExe $scriptPath check-config --config $SettingsPath
if ($LASTEXITCODE -ne 0) {
    throw "The settings are refused by check-config for this python.exe (a missing status folder, or one inside a tool's state root, is refused too). Run check-config and fix it first."
}
$summary = ($checked | Out-String) | ConvertFrom-Json
if (-not [string]::Equals([string]$summary.status, "ok", [StringComparison]::Ordinal)) {
    throw "check-config did not return status ok."
}
$configReads = @()
foreach ($tool in @("member_core", "member_tags", "member_removals", "xt_till")) {
    $configReads += ($tool + " " + [string]$summary.tool_configs.$tool)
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
$arguments = "`"$scriptPath`" run --config `"$SettingsPath`""
$description = "#268 write proof, hourly at :$($OffsetMinutes.ToString('00')): reads the write tools' own ledgers read only and writes write_proof_status.json (codes, counts and times only) for the daily health check's Not yet proven list. See write_proof_status_runbook.md."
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
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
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
    Write-Host "Hourly from 00:$($OffsetMinutes.ToString('00')), no end; IgnoreNew; PT5M limit; LeastPrivilege; LogonType Password; enabled $enabled."
    Write-Host ("Tool configs: " + ($configReads -join ", ") + ". Status folder ok.")
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Task XML:"
    Write-Host $taskXml
    Write-Host "Nothing was registered. Registering needs -Register and the owner's OK (runbook step P5)."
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
Write-Host "Off switch: Disable-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName. Check write_proof_status.json in the status folder after the first run."
