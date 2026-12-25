<#
Registers the marketplace job that runs by itself (#520 row 90) as the Windows Task Scheduler task
\XB\Marketplace Net Sales on the server PC, DISABLED.

NOT RUN BY THE BUILD. Registering this task needs a separate owner OK. Run the dry run first; see
docs/marketplace_returns.md, section "The job by itself".

Behaviour:
- Every day at 06:15 local time (the server PC runs on Singapore time): after AutoCount's nightly files of
  02:40, and before the daily health check of 07:30. The script itself knows on which days a visit is due.
- StartWhenAvailable: a missed morning starts as soon as the user is next logged on.
- The task is registered DISABLED. Nothing runs until the first run by hand has passed and the owner has
  said OK to switching it on.
- MultipleInstances IgnoreNew and a 30-minute ExecutionTimeLimit.
- Runs as the named user, only when that user is logged on (Interactive logon), least privilege
  (RunLevel Limited). Use the user signed in to Google Drive for desktop: the Drive folders and
  the Credential Manager entry exist only for that signed-in user.
- Action: <PythonExe> "<RepoRoot>\scripts\marketplace_daily.py" run --config "<ConfigPath>"
- PythonExe is the full path to python.exe, never a name resolved from PATH.
- Before anything else it runs `marketplace_daily.py check-settings` with the same Python and settings
  file and stops if the settings are not valid (reads the settings files only).
- Task Scheduler folder: -TaskPath, default \XB\. It must start and end with a backslash and name
  at least one folder; letters, digits, spaces, _ and - only.
- Refuses if a task with the same name already exists in that folder or in the Task Scheduler root
  (\). It never replaces or moves an existing task.
- RepoRoot defaults to the clone this script is in, and must be a pinned clone,
  C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD with no changed tracked files
  (scripts\xb_pinned_clone.ps1). Registering from any other folder is refused; the dry run says so.
- -DryRun runs every check, prints what it would register and stops before Register-ScheduledTask.
  Nothing is registered. The tests use it, and only it.

Windows PowerShell 5.1 compatible. Example (fake user name):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_marketplace_daily_task.ps1 `
      -PythonExe "C:\path\to\python.exe" -UserId "EXAMPLE-PC\example-user" `
      -ConfigPath "C:\path\outside\the\clone\marketplace_weekly.local.json" -DryRun
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [string]$TaskName = "Marketplace Net Sales",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($TaskPath -cnotmatch '\A(\\[A-Za-z0-9_-]([A-Za-z0-9 _-]*[A-Za-z0-9_-])?)+\\\z') {
    throw "TaskPath must look like \XB\ (start and end with a backslash; letters, digits, spaces, _ and - only)."
}
if ($TaskName -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9 ()._-]{0,127}\z') {
    throw "TaskName may use letters, digits, spaces and ( ) . _ - only."
}
if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
# #117: the task must run from a pinned clone, never a shared checkout that something updates.
. (Join-Path $PSScriptRoot "xb_pinned_clone.ps1")
$pinProblem = Get-XbPinnedCloneProblem -RepoRoot $RepoRoot

if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
}
if ([string]::IsNullOrWhiteSpace($UserId)) {
    throw "UserId is required (the Windows user who is signed in to Google Drive for desktop)."
}
$scriptPath = Join-Path $RepoRoot "scripts\marketplace_daily.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "The marketplace script was not found under the repository root."
}
if (-not [System.IO.Path]::IsPathRooted($ConfigPath) -or -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "ConfigPath must be the full path to the local settings file (copy config\marketplace_weekly.example.json outside the clone first)."
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path

# Read-only: the script checks the settings files and says what is wrong with them.
$check = & $PythonExe -B $scriptPath check-settings --config $ConfigPath
if ($LASTEXITCODE -ne 0) {
    throw "Settings check failed: $check"
}

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    throw "Refusing: a scheduled task with this name already exists in $TaskPath. It is never replaced by this installer."
}
$inRoot = Get-ScheduledTask -TaskName $TaskName -TaskPath "\" -ErrorAction SilentlyContinue
if ($null -ne $inRoot) {
    throw "Refusing: a scheduled task with this name already exists in the Task Scheduler root (\). Remove or rename it first (owner OK)."
}

$startAt = (Get-Date).Date.AddHours(6).AddMinutes(15)
$trigger = New-ScheduledTaskTrigger -Daily -At $startAt
$actionArgs = "-B `"$scriptPath`" run --config `"$ConfigPath`""
$action = New-ScheduledTaskAction -Execute $PythonExe -Argument $actionArgs -WorkingDirectory $RepoRoot
# -Disable: the task is created switched off. The owner enables it after the first run by hand.
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -Disable
$principal = New-ScheduledTaskPrincipal `
    -UserId $UserId `
    -LogonType Interactive `
    -RunLevel Limited
$description = "Marketplace net sales (#520): on the days a visit is due it matches the new SiteGiant files with AutoCount and gives the Performance Hub the result. It emails only when a person must act or a Confirmed figure changed. Created disabled; see docs/marketplace_returns.md."

if ($DryRun) {
    Write-Host "Dry run: would register $TaskPath$TaskName (disabled)"
    Write-Host "Repo root: $RepoRoot"
    Write-Host "Runs every day at 06:15; StartWhenAvailable, IgnoreNew, 30 minute limit, Interactive logon, RunLevel Limited."
    Write-Host "Settings check: $check"
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Nothing was registered."
    exit 0
}
Assert-XbPinnedClone $pinProblem

Register-ScheduledTask `
    -TaskName $TaskName `
    -TaskPath $TaskPath `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description $description | Out-Null

$registered = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
if ($registered.Settings.Enabled) {
    Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath | Out-Null
}
Write-Host "Registered scheduled task: $TaskPath$TaskName (disabled)"
Write-Host "Runs every day at 06:15, once enabled. Runs only when the named user is logged on."
Write-Host "Next (docs/marketplace_returns.md): the first run by hand, then the owner's OK, then enable the task."
