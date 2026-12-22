<#
Registers the #355 XT till status tool (directlocal\xb_xt_till_status.py observe, or apply) as the
Windows Task Scheduler task \XB\XB-XtTillStatus. Same pattern as the member tags installer
(scripts\install_member_tags_task.ps1); see docs\xt_till_status.md.

NOT RUN BY THE BUILD. A dry run is the default (and what -DryRun asks for): the script only
validates and prints the task XML it would register. Registering needs -Register and the owner's
OK for that runbook step; -DryRun and -Register together are refused.

Behaviour:
- -Mode observe (the default) runs "observe": Shopify and AutoCount reads only, the tool's own
  ledger, would_lower / would_raise / would_close counts; no Shopify mutation is reachable.
  -Mode apply runs "apply" and is refused unless the config turns on at least one write switch
  (check-config): shopify_write_enabled (code limits), or slice S2's ac2_write_enabled (the
  AutoCount traveller type; creates also need create_enabled) or tag_write_enabled (the Shopify
  customer tag).
- ONE trigger: daily at 10:20, repeating every 60 minutes for 12 hours 5 minutes, so it runs at
  10:20, 11:20 ... 22:20 (Singapore shop hours; the VM's clock is Singapore time).
- MultipleInstancesPolicy IgnoreNew (the ledger lock refuses a second runner as well).
  ExecutionTimeLimit PT15M. RunLevel LeastPrivilege.
- LogonType Password only: the tool reads its SQL password and alert secret from Windows
  Credential Manager and its Shopify app values from user-scope environment variables of the
  task account; an S4U task can read neither.
- -Disabled registers the task disabled (Enabled false).
- Task Scheduler folder pinned to \XB\ (ordinal). The task name defaults to XB-XtTillStatus; the
  member tools' task names are refused. Refuses if a task with that name already exists (never
  replaced).
- PythonExe is the full path to python.exe. The config is validated first with that interpreter
  (check-config: no sign-in, no network, no ledger).
- RepoRoot must be a pinned clone, C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD
  with no changed tracked files (scripts\xb_pinned_clone.ps1). Registering from any other folder
  is refused; the dry run says so. See docs/autocount2-automation/vm_pinned_clones_runbook.md.
- -StatusDir (#325): the Drive-synced folder that gets a codes-only last_run_status.json after every run,
  so the daily health check on the server PC can see whether this task still runs. With it the task runs
  directlocal\xb_task_run_status.py xt_till_status (the same tool, config, mode and exit code, through the wrapper).
  The folder must exist and may not be a drive root or inside a state root of the config
  (scripts\xb_task_run_status_dir.ps1). Without it the task runs the tool directly, as before, and the
  dry run says the health check cannot see it.
- The printed XML is exactly the XML that -Register registers. No password or secret is in it.

Windows PowerShell 5.1 compatible. Dry run:
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_xt_till_status_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -ConfigPath "C:\path\to\xt_till_status.live.json" `
      -PythonExe "C:\path\to\python.exe" -DryRun
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [string]$Mode = "observe",
    [string]$LogonType = "Password",
    [string]$TaskName = "XB-XtTillStatus",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [string]$StatusDir = "",
    [switch]$Disabled,
    [switch]$DryRun,
    [switch]$Register
)

$ErrorActionPreference = "Stop"

if ($DryRun -and $Register) {
    throw "Use -DryRun or -Register, not both."
}
if (-not [string]::Equals($LogonType, "Password", [StringComparison]::Ordinal)) {
    throw "LogonType must be Password: an S4U (or any other) logon cannot read the Credential Manager entries or the environment variables the tool needs."
}
if (-not ([string]::Equals($Mode, "observe", [StringComparison]::Ordinal) -or [string]::Equals($Mode, "apply", [StringComparison]::Ordinal))) {
    throw "Mode must be observe or apply."
}
$PinnedTaskPath = "\XB\"
if (-not [string]::Equals($TaskPath, $PinnedTaskPath, [StringComparison]::Ordinal)) {
    throw "TaskPath is pinned to \XB\ (the runbook off switch is \XB\XB-XtTillStatus)."
}
if ($TaskName -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9 _-]{0,63}\z') {
    throw "TaskName may use letters, digits, spaces, _ and - only."
}
$trimmed = $TaskName.Trim()
if ($trimmed -like "XB-Member*" -or $trimmed -like "XB-TypeMove*") {
    throw "TaskName may not be a member tool's task name."
}
if ([string]::IsNullOrWhiteSpace($UserId)) {
    throw "UserId is required."
}
if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
# #117: the task must run from a pinned clone, never a shared checkout that something updates.
. (Join-Path $PSScriptRoot "xb_pinned_clone.ps1")
. (Join-Path $PSScriptRoot "xb_task_run_status_dir.ps1")
$pinProblem = Get-XbPinnedCloneProblem -RepoRoot $RepoRoot
$scriptPath = Join-Path $RepoRoot "directlocal\xb_xt_till_status.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "XT till status script not found under the repository root."
}
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Config file not found."
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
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
$switches = @($summary.shopify_write_enabled, $summary.s2_switches.ac2_write_enabled, $summary.s2_switches.tag_write_enabled)
if ($Mode -ceq "apply" -and @($switches | Where-Object { $_ -eq $true }).Count -eq 0) {
    throw "Mode apply needs a write switch true in the config: shopify_write_enabled, ac2_write_enabled or tag_write_enabled (and the owner's OK for the apply step)."
}

# #325 row 3: with -StatusDir the task runs through the did-it-run wrapper (a codes-only status file for the
# daily health check). The folder is checked against every state root of the config.
$statusFolder = ""
if (-not [string]::IsNullOrEmpty($StatusDir)) {
    $statusFolder = Resolve-XbTaskRunStatusDir -StatusDir $StatusDir -ConfigPath $ConfigPath
    $statusWrapperPath = Join-Path $RepoRoot "directlocal\xb_task_run_status.py"
    if (-not (Test-Path -LiteralPath $statusWrapperPath -PathType Leaf)) {
        throw "Task-run status wrapper not found under the repository root."
    }
}

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    throw "Refusing: a scheduled task with this name already exists in $TaskPath. It is never replaced by this installer."
}

function ConvertTo-XbXmlText {
    param([AllowEmptyString()][string]$Value)
    return [System.Security.SecurityElement]::Escape($Value)
}

$startAt = (Get-Date).Date.AddHours(10).AddMinutes(20).ToString("yyyy-MM-ddTHH:mm:ss", [System.Globalization.CultureInfo]::InvariantCulture)
$enabled = $(if ($Disabled) { "false" } else { "true" })
$arguments = "`"$scriptPath`" $Mode --config `"$ConfigPath`""
$description = "#355 XT till status ($Mode, book $book), hourly 10:20 to 22:20. Write switches live in the config; see docs\xt_till_status.md."
if ($statusFolder) {
    $arguments = "`"$statusWrapperPath`" xt_till_status --config `"$ConfigPath`" --status-dir `"$statusFolder`" --mode $Mode"
    $description += " Through the did-it-run status wrapper (last_run_status.json for the daily health check)."
}
$taskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>$(ConvertTo-XbXmlText $description)</Description>
    <URI>$(ConvertTo-XbXmlText ($TaskPath + $TaskName))</URI>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <Repetition>
        <Interval>PT1H</Interval>
        <Duration>PT12H5M</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>$startAt</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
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
    <StartWhenAvailable>false</StartWhenAvailable>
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
    <ExecutionTimeLimit>PT15M</ExecutionTimeLimit>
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
    Write-Host "Mode $Mode. Book $book; daily 10:20, every 60 minutes to 22:20; IgnoreNew; PT15M limit; LeastPrivilege; LogonType Password; enabled $enabled."
    Write-Host $(if ($statusFolder) { "Status file: last_run_status.json in the status folder (did-it-run check for the daily health)." } else { "No -StatusDir: no status file, so the daily health check cannot see whether this task runs." })
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Task XML:"
    Write-Host $taskXml
    Write-Host "Nothing was registered. Registering needs -Register and the owner's OK (runbook step L2, or L4 for -Mode apply)."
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
Write-Host "Off switch: Disable-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName. Check the run output and digest after the first run."
