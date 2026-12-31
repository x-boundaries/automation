<#
Registers the month job (#520 row 224) as the Windows Task Scheduler task \XB\XB-MonthlyFiles on the server PC,
DISABLED. The same pattern as scripts/install_order_paste_list_task.ps1, for scripts/marketplace_month_job.py: the
file desk for the monthly files of Shopee and Lazada, and the reminder email while one of them is missing.

NOT RUN BY THE BUILD. Registering this task needs a separate owner OK.
Run the dry run first; see docs/marketplace_month_files.md, section "Live steps".

Behaviour:
- Every 5 minutes from 07:00 to 22:55, and every 15 minutes from 23:00 to 06:45. By day a person waits on the Hub's
  page for the answer about a file that they just sent, and a look takes well under a minute. The page promises an
  answer "within about 15 minutes" at any time, and calls the list old after 2 hours, so the night keeps both true.
- StartWhenAvailable: a missed run starts as soon as the user is next logged on.
- The task is registered DISABLED. Nothing runs until the first run by hand has passed and the task is enabled.
- MultipleInstances IgnoreNew and a 15-minute ExecutionTimeLimit. The script has a lock too, which a run by hand
  also takes, so two runs never go at once.
- Runs as the named user, only when that user is logged on (Interactive logon), least privilege
  (RunLevel Limited). Use the user signed in to Google Drive for desktop: the Drive folders and the Credential
  Manager entry exist only for that signed-in user.
- Action: <folder of PythonExe>\pythonw.exe "<RepoRoot>\scripts\marketplace_month_job.py" run --settings "<ConfigPath>"
  pythonw.exe opens no window. What a run says is in last_run.txt in the work folder.
- PythonExe is the full path to python.exe, never a name resolved from PATH. pythonw.exe must be beside it.
- Before anything else it runs `marketplace_month_job.py check-settings` with the same Python and settings
  file and stops if the settings are not valid (reads the settings file only).
- Refuses if a task with the same name already exists in the task folder (-TaskPath, default \XB\) or in
  the Task Scheduler root (\). It never replaces or moves an existing task.
- RepoRoot defaults to the clone this script is in, and must be a pinned clone,
  C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD with no changed tracked files
  (scripts\xb_pinned_clone.ps1). Registering from any other folder is refused; the dry run says so.
- -DryRun runs every check, prints what it would register and stops before Register-ScheduledTask.
  Nothing is registered. The tests use it, and only it.

Windows PowerShell 5.1 compatible. Example (fake user name):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_marketplace_month_task.ps1 `
      -PythonExe "C:\path\to\python.exe" -UserId "EXAMPLE-PC\example-user" `
      -ConfigPath "C:\path\outside\the\clone\marketplace_file_desk.json" -DryRun
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [string]$TaskName = "XB-MonthlyFiles",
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
$windowless = Join-Path (Split-Path -Parent $PythonExe) "pythonw.exe"
if (-not (Test-Path -LiteralPath $windowless -PathType Leaf)) {
    throw "There is no pythonw.exe beside PythonExe, so the task would open a window at every run."
}
if ([string]::IsNullOrWhiteSpace($UserId)) {
    throw "UserId is required (the Windows user who is signed in to Google Drive for desktop)."
}
$scriptPath = Join-Path $RepoRoot "scripts\marketplace_month_job.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "The month job was not found under the repository root."
}
if (-not [System.IO.Path]::IsPathRooted($ConfigPath) -or -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "ConfigPath must be the full path to the local settings file (copy config\marketplace_file_desk.example.json outside the clone first)."
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path

# Read-only: the script checks the settings file and says what is wrong with it.
$check = & $PythonExe $scriptPath check-settings --settings $ConfigPath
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

# A daily trigger that repeats: the repetition can only be made on a -Once trigger, so it is copied from one.
function New-RepeatingTrigger {
    param([int]$FromHour, [int]$EveryMinutes, [timespan]$For)
    $startAt = (Get-Date).Date.AddHours($FromHour)
    $trigger = New-ScheduledTaskTrigger -Daily -At $startAt
    $repeat = New-ScheduledTaskTrigger -Once -At $startAt -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes) -RepetitionDuration $For
    $trigger.Repetition = $repeat.Repetition
    return $trigger
}
$triggers = @(
    (New-RepeatingTrigger -FromHour 7 -EveryMinutes 5 -For (New-TimeSpan -Hours 15 -Minutes 55)),
    (New-RepeatingTrigger -FromHour 23 -EveryMinutes 15 -For (New-TimeSpan -Hours 7 -Minutes 50))
)
$actionArgs = "`"$scriptPath`" run --settings `"$ConfigPath`""
$action = New-ScheduledTaskAction -Execute $windowless -Argument $actionArgs -WorkingDirectory $RepoRoot
# -Disable: the task is created switched off. The owner enables it after the first run by hand.
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15) `
    -Disable
$principal = New-ScheduledTaskPrincipal `
    -UserId $UserId `
    -LogonType Interactive `
    -RunLevel Limited
$description = "Monthly files (#520): tells the files of Shopee and Lazada that people send with the Hub's Import button, files them, and writes the list that the Hub shows. One email a day while a file of a finished month is missing. It signs in nowhere and deletes nothing. Created disabled; see docs/marketplace_month_files.md."

if ($DryRun) {
    Write-Host "Dry run: would register $TaskPath$TaskName (disabled)"
    Write-Host "Repo root: $RepoRoot"
    foreach ($trigger in $triggers) {
        Write-Host "Runs daily from $(([datetime]$trigger.StartBoundary).ToString('HH:mm')), every $($trigger.Repetition.Interval) for $($trigger.Repetition.Duration)"
    }
    Write-Host "Program: $($action.Execute)"
    Write-Host "Arguments: $($action.Arguments)"
    Write-Host "StartWhenAvailable, IgnoreNew, 15 minute limit, Interactive logon, RunLevel Limited."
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
    -Trigger $triggers `
    -Settings $settings `
    -Principal $principal `
    -Description $description | Out-Null

$registered = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
if ($registered.Settings.Enabled) {
    Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath | Out-Null
}
Write-Host "Registered scheduled task: $TaskPath$TaskName (disabled)"
Write-Host "Runs every 5 minutes by day and every 15 minutes at night, once enabled. Runs only when the named user is logged on."
Write-Host "Next (docs/marketplace_month_files.md): the first run by hand, then enable the task."
