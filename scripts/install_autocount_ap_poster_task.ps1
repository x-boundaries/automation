<#
Registers the #117 AutoCount AP poster (autocount-ap-poster\xb_ap_poster.py run) as the Windows Task
Scheduler task \XB\XB-APPoster on the AutoCount server. After every run the poster writes a codes-only
last_run_status.json into -StatusDir for the daily health check. Switch-on hold 6; the ordered switch-on is
in autocount-ap-poster\README.md ("Switch-on, in order").

NOT RUN BY THE BUILD. Without -Register this script only validates and prints the task XML it would
register (a dry run; the default). It reads nothing from Task Scheduler in a dry run. Registering needs
-Register and the owner's OK for that switch-on step.

Behaviour:
- ONE trigger: a one-time start today at 00:05 that repeats every 15 minutes with no end (no daily
  trigger, so no double start), so runs start at :05, :20, :35 and :50. The 00:05 run is the poster's
  night login retry. -OffsetMinutes changes the 5: from 1 to 14, never 11 (member tags runs at :11; member
  sync at :00, :15, :30 and :45 is never hit).
- MultipleInstancesPolicy IgnoreNew (the poster's lock refuses a second run as well). ExecutionTimeLimit
  PT10M. RunLevel LeastPrivilege.
- LogonType Password only: the poster reads the AUTOPOST password (and the SQL reader's, with
  sql.identity sql_login) from Windows Credential Manager of the task account; an S4U task cannot read it.
  Those entries are stored for the Windows account XB on the server, so -UserId is that account.
- Task Scheduler folder pinned to \XB\ (ordinal). The task name is XB-APPoster, or XB-APPoster-<word>
  (for example XB-APPoster-Test for the test book); no other name is accepted. Refuses if a task with that
  name already exists (never replaced; upgrades use scripts\xb_repoint_task_clone.ps1).
- PythonExe is the full path to python.exe. The settings are checked first with that interpreter
  (check-config: no login, no SQL, no network; it also proves the server sees the queue folders).
- The live book with dry_run false is refused: the task is installed in dry run, and posting is switched
  on later in the settings (switch-on step 6, the owner's "OK AP posting on Brimag").
- RepoRoot must be a pinned clone, C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD with no
  changed tracked files (scripts\xb_pinned_clone.ps1). Registering from any other folder is refused; the
  dry run says so. See docs/autocount2-automation/vm_pinned_clones_runbook.md.
- StatusDir is the Drive-synced folder that gets last_run_status.json. It must be an existing full path,
  not a drive root, and not the poster's state_root or queue_root or a folder inside either (both hold
  private data). The poster checks the same again on every run; a refused folder never stops or changes
  the run.
- The printed XML is exactly the XML that -Register registers. No password or secret is in it.

Windows PowerShell 5.1 compatible. Dry run (the default):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autocount_ap_poster_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -SettingsPath "C:\path\to\ap_poster.live.json" `
      -PythonExe "C:\path\to\python.exe" -StatusDir "C:\path\to\drive\ap_poster_status"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$SettingsPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [Parameter(Mandatory = $true)]
    [string]$StatusDir,
    [int]$OffsetMinutes = 5,
    [string]$LogonType = "Password",
    [string]$TaskName = "XB-APPoster",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$Register
)

$ErrorActionPreference = "Stop"

if (-not [string]::Equals($LogonType, "Password", [StringComparison]::Ordinal)) {
    throw "LogonType must be Password: an S4U (or any other) logon cannot read the Credential Manager entries the poster needs."
}
if ($OffsetMinutes -lt 1 -or $OffsetMinutes -gt 14 -or $OffsetMinutes -eq 11) {
    throw "OffsetMinutes must be from 1 to 14 and not 11 (member sync runs at :00, :15, :30 and :45; member tags at :11)."
}
$PinnedTaskPath = "\XB\"
if (-not [string]::Equals($TaskPath, $PinnedTaskPath, [StringComparison]::Ordinal)) {
    throw "TaskPath is pinned to \XB\ (the runbook off switch is \XB\XB-APPoster)."
}
if ($TaskName -cnotmatch '\AXB-APPoster(-[A-Za-z0-9]{1,20})?\z') {
    throw "TaskName must be XB-APPoster or XB-APPoster-<letters and digits> (for example XB-APPoster-Test)."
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
$scriptPath = Join-Path $RepoRoot "autocount-ap-poster\xb_ap_poster.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "Poster script not found under the repository root."
}
if (-not (Test-Path -LiteralPath $SettingsPath -PathType Leaf)) {
    throw "Settings file not found."
}
$SettingsPath = (Resolve-Path -LiteralPath $SettingsPath).Path
if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
}

# The status folder: an existing full path, never a drive root (a trailing \ would also escape the closing
# quote of the task argument), never inside the state or queue folder. Through powershell -File,
# "C:\folder\" passes a literal quote: refuse it in plain words.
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

$checked = & $PythonExe $scriptPath check-config --settings $SettingsPath
if ($LASTEXITCODE -ne 0) {
    throw "The settings are refused by check-config for this python.exe. Run check-config and fix them first."
}
$summary = ($checked | Out-String) | ConvertFrom-Json
if ($summary.ok -ne $true) {
    throw "check-config did not answer ok."
}
$book = [string]$summary.settings.book
$dryRun = $summary.settings.dry_run -eq $true
if ($book -ceq "AED_XBOUNDARIES" -and -not $dryRun) {
    throw "The live book with dry_run false is refused: install the task in dry run, then switch posting on in the settings (switch-on step 6)."
}

$settingsValue = [System.IO.File]::ReadAllText($SettingsPath) | ConvertFrom-Json
foreach ($key in @("state_root", "queue_root")) {
    $private = [System.IO.Path]::GetFullPath([string]$settingsValue.$key).TrimEnd([char[]]@('\', '/'))
    if ([string]::Equals($StatusDir, $private, [StringComparison]::OrdinalIgnoreCase) -or
        $StatusDir.StartsWith($private + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "StatusDir may not be the poster's $key or a folder inside it (it holds private data)."
    }
}

function ConvertTo-XbXmlText {
    param([AllowEmptyString()][string]$Value)
    return [System.Security.SecurityElement]::Escape($Value)
}

$startAt = (Get-Date).Date.AddMinutes($OffsetMinutes).ToString("yyyy-MM-ddTHH:mm:ss", [System.Globalization.CultureInfo]::InvariantCulture)
$minute = $OffsetMinutes.ToString('00')
$arguments = "`"$scriptPath`" run --settings `"$SettingsPath`" --status-dir `"$StatusDir`""
$description = "#117 AutoCount AP poster (book $book), every 15 minutes from 00:$minute; the 00:$minute run is the night login retry. Posting switches (dry_run, suppliers) live in the settings; last_run_status.json goes to the status folder. See autocount-ap-poster/README.md."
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
    Write-Host "Status file: last_run_status.json in the status folder after every run (codes and counts only)."
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Task XML:"
    Write-Host $taskXml
    Write-Host "Nothing was registered. Registering needs -Register and the owner's OK (switch-on step 4)."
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
Write-Host "Next: Start-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName, wait for it to finish, then check last_run_status.json (result ok, or attention with a known reason). Off switch: Disable-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName."
