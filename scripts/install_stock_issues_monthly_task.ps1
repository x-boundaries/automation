<#
Registers the monthly stock issue email (#197, #292) as the Windows Task Scheduler task
\XB\XB-StockIssuesMonthly on the server PC, DISABLED. A copy of the sales report installer pattern
(scripts/install_sales_weekly_task.ps1) for scripts/stock_issues_monthly.py.

NOT RUN BY THE BUILD. Registering this task needs a separate owner OK.
Run the dry run first; see docs/stock_issues_monthly.md, section "Live steps".

Behaviour:
- Every day at 09:00 local time (the server PC runs on Singapore time), repeated every hour for
  3 hours 5 minutes, so it runs at 09:00, 10:00, 11:00 and 12:00. The script reports the month just
  closed once and then does nothing until the next month, so the email goes on the 1st, or on the
  first later run that finds good files. On the 1st it posts a "held" alert only from 12:00 on (its
  final_attempt_hour), so the early runs just wait for late data.
  Windows PowerShell's ScheduledTasks module has no monthly trigger, so the month logic lives in the
  script, where the tests cover it.
- StartWhenAvailable: a missed run starts as soon as the user is next logged on.
- The task is registered DISABLED. Nothing runs until the owner's first run by hand has passed
  and the task is enabled (docs/stock_issues_monthly.md).
- MultipleInstances IgnoreNew and a 10-minute ExecutionTimeLimit.
- Runs as the named user, only when that user is logged on (Interactive logon), least privilege
  (RunLevel Limited). Use the user signed in to Google Drive for desktop: the Drive folders and
  the Credential Manager entry exist only for that signed-in user.
- Action: <PythonExe> "<RepoRoot>\scripts\stock_issues_monthly.py" run --config "<ConfigPath>"
- PythonExe is the full path to python.exe, never a name resolved from PATH.
- Before anything else it runs `stock_issues_monthly.py check-settings` with the same Python and settings
  file and stops if the settings are not valid (reads the settings file only).
- Task Scheduler folder: -TaskPath, default \XB\. It must start and end with a backslash and name
  at least one folder; letters, digits, spaces, _ and - only.
- Refuses if a task with the same name already exists in that folder or in the Task Scheduler root
  (\). It never replaces or moves an existing task.
- RepoRoot defaults to the clone this script is in, and must be a pinned clone,
  C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD with no changed tracked files
  (scripts\xb_pinned_clone.ps1). Registering from any other folder is refused; the dry run says so.
  RepoRoot is worked out in the script body: Windows PowerShell 5.1 leaves $PSScriptRoot empty in
  param() defaults (the #273 lesson).
- -DryRun runs every check, prints what it would register and stops before Register-ScheduledTask.
  Nothing is registered. The tests use it, and only it.

Windows PowerShell 5.1 compatible. Example (fake user name):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_stock_issues_monthly_task.ps1 `
      -PythonExe "C:\path\to\python.exe" -UserId "EXAMPLE-PC\example-user" `
      -ConfigPath "C:\path\outside\the\clone\stock_issues_monthly.local.json" -DryRun
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [string]$TaskName = "XB-StockIssuesMonthly",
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
$scriptPath = Join-Path $RepoRoot "scripts\stock_issues_monthly.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "Stock issue script not found under the repository root."
}
if (-not [System.IO.Path]::IsPathRooted($ConfigPath) -or -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "ConfigPath must be the full path to the local settings file (copy config\stock_issues_monthly.example.json outside the clone first)."
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path

# Read-only: the script checks the settings file and prints {"ok":true} or a reason code.
$check = & $PythonExe $scriptPath check-settings --config $ConfigPath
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

$startAt = (Get-Date).Date.AddHours(9)
$trigger = New-ScheduledTaskTrigger -Daily -At $startAt
$repeat = New-ScheduledTaskTrigger -Once -At $startAt -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 3 -Minutes 5)
$trigger.Repetition = $repeat.Repetition
$actionArgs = "`"$scriptPath`" run --config `"$ConfigPath`""
$action = New-ScheduledTaskAction -Execute $PythonExe -Argument $actionArgs -WorkingDirectory $RepoRoot
# -Disable: the task is created switched off. The owner enables it after the first run by hand.
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -Disable
$principal = New-ScheduledTaskPrincipal `
    -UserId $UserId `
    -LogonType Interactive `
    -RunLevel Limited
$description = "Monthly stock issue email (#197, #292): reads the closed month's AC2 stock issue file on Drive, checks it and posts one report in units (or a held alert) to n8n on this PC. Runs daily; does nothing once the month's email has gone. Created disabled; see docs/stock_issues_monthly.md."

if ($DryRun) {
    Write-Host "Dry run: would register $TaskPath$TaskName (disabled)"
    Write-Host "Repo root: $RepoRoot"
    Write-Host "Runs daily at 09:00, again every hour until 12:00; StartWhenAvailable, IgnoreNew, 10 minute limit, Interactive logon, RunLevel Limited."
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
Write-Host "Runs daily at 09:00, again every hour until 12:00, once enabled. Runs only when the named user is logged on."
Write-Host "Next (docs/stock_issues_monthly.md): run 'check' by hand, then the owner-approved first run, then enable the task."
