<#
Registers the order paste list (#546 row 11) as the Windows Task Scheduler task \XB\XB-OrderPasteList on the
server PC, DISABLED. A copy of the restock list installer pattern (scripts/install_restock_list_task.ps1) for
scripts/order_paste_list.py.

NOT RUN BY THE BUILD. Registering this task needs a separate owner OK.
Run the dry run first; see docs/order_paste_list.md, section "Live steps".

Behaviour:
- Every 10 minutes, all day. A run without a new file only looks at the folder.
- StartWhenAvailable: a missed run starts as soon as the user is next logged on.
- The task is registered DISABLED. Nothing runs until the first run by hand has passed and the task is enabled.
- MultipleInstances IgnoreNew and a 9-minute ExecutionTimeLimit.
- Runs as the named user, only when that user is logged on (Interactive logon), least privilege
  (RunLevel Limited). Use the user signed in to Google Drive for desktop: the Drive folders exist only
  for that signed-in user.
- Action: <PythonExe> "<RepoRoot>\scripts\order_paste_list.py" run --config "<ConfigPath>"
- PythonExe is the full path to python.exe, never a name resolved from PATH.
- Before anything else it runs `order_paste_list.py check-settings` with the same Python and settings
  file and stops if the settings are not valid (reads the settings file only).
- Refuses if a task with the same name already exists in the task folder (-TaskPath, default \XB\) or in
  the Task Scheduler root (\). It never replaces or moves an existing task.
- RepoRoot defaults to the clone this script is in, and must be a pinned clone,
  C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD with no changed tracked files
  (scripts\xb_pinned_clone.ps1). Registering from any other folder is refused; the dry run says so.
- -DryRun runs every check, prints what it would register and stops before Register-ScheduledTask.
  Nothing is registered. The tests use it, and only it.

Windows PowerShell 5.1 compatible. Example (fake user name):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_order_paste_list_task.ps1 `
      -PythonExe "C:\path\to\python.exe" -UserId "EXAMPLE-PC\example-user" `
      -ConfigPath "C:\path\outside\the\clone\order_paste_list.local.json" -DryRun
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [string]$TaskName = "XB-OrderPasteList",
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
$scriptPath = Join-Path $RepoRoot "scripts\order_paste_list.py"
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "Order paste list script not found under the repository root."
}
if (-not [System.IO.Path]::IsPathRooted($ConfigPath) -or -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "ConfigPath must be the full path to the local settings file (copy config\order_paste_list.example.json outside the clone first)."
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

$startAt = (Get-Date).Date
$trigger = New-ScheduledTaskTrigger -Daily -At $startAt
$repeat = New-ScheduledTaskTrigger -Once -At $startAt -RepetitionInterval (New-TimeSpan -Minutes 10) -RepetitionDuration (New-TimeSpan -Hours 23 -Minutes 55)
$trigger.Repetition = $repeat.Repetition
$actionArgs = "`"$scriptPath`" run --config `"$ConfigPath`""
$action = New-ScheduledTaskAction -Execute $PythonExe -Argument $actionArgs -WorkingDirectory $RepoRoot
# -Disable: the task is created switched off. The owner enables it after the first run by hand.
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 9) `
    -Disable
$principal = New-ScheduledTaskPrincipal `
    -UserId $UserId `
    -LogonType Interactive `
    -RunLevel Limited
$description = "Order paste list (#546): checks each supplier order file dropped in the order folder against the hourly AutoCount item list and last prices, and writes a result file with the lines ready to paste into AutoCount's purchase order screen. Reads and writes files only; never opens AutoCount. Created disabled; see docs/order_paste_list.md."

if ($DryRun) {
    Write-Host "Dry run: would register $TaskPath$TaskName (disabled)"
    Write-Host "Repo root: $RepoRoot"
    Write-Host "Runs every 10 minutes; StartWhenAvailable, IgnoreNew, 9 minute limit, Interactive logon, RunLevel Limited."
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
Write-Host "Runs every 10 minutes, once enabled. Runs only when the named user is logged on."
Write-Host "Next (docs/order_paste_list.md): the first run by hand, then enable the task."
