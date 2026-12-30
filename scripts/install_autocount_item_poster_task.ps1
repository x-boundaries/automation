<#
Registers the #546 AutoCount item poster (autocount-item-poster\xb_item_poster.py run) as the Windows Task
Scheduler task \XB\XB-ItemPoster on the AutoCount server. The ordered switch-on is in
docs\autocount2-automation\item_poster_runbook.md.

NOT RUN BY THE BUILD. Without -Register this script only validates and prints the task XML it would
register (a dry run; the default). It reads nothing from Task Scheduler in a dry run. Registering needs
-Register and the owner's OK for that switch-on step.

Behaviour:
- ONE trigger: a one-time start today at 00:12 that repeats every 15 minutes with no end (no daily
  trigger, so no double start), so runs start at :12, :27, :42 and :57. The 00:12 run is the night login
  retry. -OffsetMinutes changes the 12: from 1 to 14, never 5, 7 or 11 (other AutoCount tasks start then).
- MultipleInstancesPolicy IgnoreNew (the tool's lock refuses a second run as well). ExecutionTimeLimit
  PT10M. RunLevel LeastPrivilege.
- LogonType Password only: the tool reads its AutoCount password (and the SQL reader's, with
  sql.identity sql_login) from Windows Credential Manager of the task account; an S4U task cannot read it.
- Task Scheduler folder pinned to \XB\ (ordinal). The task name is XB-ItemPoster, or XB-ItemPoster-<word>
  (for example XB-ItemPoster-Test for the test book); no other name is accepted. Refuses if a task with
  that name already exists (never replaced; upgrades use scripts\xb_repoint_task_clone.ps1).
- PythonExe is the full path to python.exe. The settings are checked first with that interpreter
  (check-config: no login, no SQL, no network; it also proves the server sees the queue folders).
- The live book with dry_run false is refused: the task is installed in dry run, and creating is switched
  on later in the settings, with the owner's OK.
- RepoRoot must be a pinned clone, C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD with no
  changed tracked files (scripts\xb_pinned_clone.ps1). Registering from any other folder is refused; the
  dry run says so. See docs/autocount2-automation/vm_pinned_clones_runbook.md.
- The printed XML is exactly the XML that -Register registers. No password or secret is in it.

Windows PowerShell 5.1 compatible. Dry run (the default):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autocount_item_poster_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -SettingsPath "C:\path\to\item_poster.live.json" `
      -PythonExe "C:\path\to\python.exe"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$SettingsPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [int]$OffsetMinutes = 12,
    [string]$LogonType = "Password",
    [string]$TaskName = "XB-ItemPoster",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$Register
)

$ErrorActionPreference = "Stop"

if (-not [string]::Equals($LogonType, "Password", [StringComparison]::Ordinal)) {
    throw "LogonType must be Password: an S4U (or any other) logon cannot read the Credential Manager entries the tool needs."
}
if ($OffsetMinutes -lt 1 -or $OffsetMinutes -gt 14 -or $OffsetMinutes -in @(5, 7, 11)) {
    throw "OffsetMinutes must be from 1 to 14 and not 5, 7 or 11 (other AutoCount tasks start then; member sync runs at :00, :15, :30 and :45)."
}
$PinnedTaskPath = "\XB\"
if (-not [string]::Equals($TaskPath, $PinnedTaskPath, [StringComparison]::Ordinal)) {
    throw "TaskPath is pinned to \XB\ (the runbook off switch is \XB\XB-ItemPoster)."
}
if ($TaskName -cnotmatch '\AXB-ItemPoster(-[A-Za-z0-9]{1,20})?\z') {
    throw "TaskName must be XB-ItemPoster or XB-ItemPoster-<letters and digits> (for example XB-ItemPoster-Test)."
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
$scriptPath = Join-Path $RepoRoot "autocount-item-poster\xb_item_poster.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "The tools script was not found under the repository root."
}
if (-not (Test-Path -LiteralPath $SettingsPath -PathType Leaf)) {
    throw "Settings file not found."
}
$SettingsPath = (Resolve-Path -LiteralPath $SettingsPath).Path
if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
}

$checked = & $PythonExe $scriptPath check-config --settings $SettingsPath
if ($LASTEXITCODE -ne 0) {
    throw "The settings are refused by check-config for this python.exe. Run check-config and fix them first."
}
$summary = ($checked | Out-String) | ConvertFrom-Json
if ($summary.ok -ne $true) {
    throw "check-config did not answer ok."
}
$book = [string]$summary.book
$dryRun = $summary.dry_run -eq $true
if ($book -ceq "AED_XBOUNDARIES" -and -not $dryRun) {
    throw "The live book with dry_run false is refused: install the task in dry run, then switch creating on in the settings with the owner's OK."
}

function ConvertTo-XbXmlText {
    param([AllowEmptyString()][string]$Value)
    return [System.Security.SecurityElement]::Escape($Value)
}

$startAt = (Get-Date).Date.AddMinutes($OffsetMinutes).ToString("yyyy-MM-ddTHH:mm:ss", [System.Globalization.CultureInfo]::InvariantCulture)
$minute = $OffsetMinutes.ToString('00')
$arguments = "`"$scriptPath`" run --settings `"$SettingsPath`""
$description = "#546 AutoCount item poster (book $book), every 15 minutes from 00:$minute. New stock items from checked rows of the product sheet. The switch (dry_run) is in the settings. See docs/autocount2-automation/item_poster_runbook.md."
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
        <Interval>PT15M</Interval>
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
    <Enabled>true</Enabled>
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
# The XML must parse before anything is shown or registered.
[void]([xml]$taskXml)

if (-not $Register) {
    Write-Host "Dry run (the default): would register $TaskPath$TaskName"
    Write-Host "Book $book; dry_run $($dryRun.ToString().ToLowerInvariant()); every 15 minutes from 00:$minute, no end; IgnoreNew; PT10M limit; LeastPrivilege; LogonType Password."
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Task XML:"
    Write-Host $taskXml
    Write-Host "Nothing was registered. Registering needs -Register and the owner's OK."
    exit 0
}
Assert-XbPinnedClone $pinProblem

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    throw "Refusing: a scheduled task with this name already exists in $TaskPath. It is never replaced by this installer (upgrades: scripts\xb_repoint_task_clone.ps1)."
}

# Password logon: the account's profile is loaded, so the run can read its Credential Manager entries. The
# Windows password typed here goes straight to Task Scheduler; it is never echoed, logged or written to a file.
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
Write-Host "Registered scheduled task: $TaskPath$TaskName (book $book, dry_run $($dryRun.ToString().ToLowerInvariant()), every 15 minutes from 00:$minute)."
Write-Host "Next: Start-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName, wait for it to finish, then read results\item_results.json in the queue folder (result ok, or attention with a known reason). Off switch: Disable-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName."
