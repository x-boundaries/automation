<#
Registers the courier statement downloader's daily run as the Windows Task Scheduler task
\XB\Courier Statements, DISABLED.

NOT RUN BY THE BUILD. Registering this task needs a separate owner OK on the server PC. See
docs/courier_statement_runbook.md.

Behaviour:
- ONE daily trigger at -RunTime (default 09:30). Each run decides for itself what is due:
  the statement download from the 2nd of the month, else a keep-alive visit when one is due,
  else nothing (no browser).
- The task is registered DISABLED. Nothing runs until the owner's first supervised run by hand
  has passed and the task is enabled (runbook).
- MultipleInstances IgnoreNew: a new day never starts while a run is still going.
- ExecutionTimeLimit 30 minutes.
- RunLevel Limited (Task Scheduler's least-privilege level).
- LogonType Password, as UserId: the saved sign-in in the private profile folder is protected
  by a Windows key that only this user's password-backed logon can open (an S4U logon cannot).
  The task must run as the same Windows user that ran setup_courier_session.ps1.
- PythonExe is the full path to python.exe, never a name resolved from PATH.
- The config is checked first with that same interpreter (check-config: offline, no browser).
- UserId has no default: the owner names the Windows account explicitly.
- Task Scheduler folder: -TaskPath, default \XB\. It must start and end with a backslash.
- Refuses if a task with the same name already exists in that folder or in the root (\).
  It never replaces or moves an existing task.
- RepoRoot defaults to the clone this script is in, and must be a pinned clone,
  C:\XB\golive\automation-<purpose>-<sha7> (scripts\xb_pinned_clone.ps1).
- -DryRun runs every check, prints what it would register and stops before the password
  prompt and Register-ScheduledTask. Nothing is registered. The tests use it, and only it.

Windows PowerShell 5.1 compatible:
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_courier_statement_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -ConfigPath "C:\path\to\courier.local.json" `
      -PythonExe "C:\path\to\python.exe" -DryRun
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [string]$RunTime = "09:30",
    [string]$TaskName = "Courier Statements",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($TaskPath -cnotmatch '\A(\\[A-Za-z0-9_-]([A-Za-z0-9 _-]*[A-Za-z0-9_-])?)+\\\z') {
    throw "TaskPath must look like \XB\ (start and end with a backslash; letters, digits, spaces, _ and - only)."
}
if ($RunTime -cnotmatch '\A([01][0-9]|2[0-3]):[0-5][0-9]\z') {
    throw "RunTime must be HH:MM (24-hour)."
}
if ([string]::IsNullOrWhiteSpace($UserId)) {
    throw "UserId is required."
}
if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
. (Join-Path $PSScriptRoot "xb_pinned_clone.ps1")
$pinProblem = Get-XbPinnedCloneProblem -RepoRoot $RepoRoot

$packageDir = Join-Path $RepoRoot "courier-statement-downloader"
if (-not (Test-Path -LiteralPath (Join-Path $packageDir "courier_statement_downloader\cli.py"))) {
    throw "The courier statement downloader is not under the repository root."
}
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Local config file not found."
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
if (-not [System.IO.Path]::IsPathRooted($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "PythonExe must be the full path to an existing python.exe, not a name resolved from PATH."
}

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    throw "Refusing: a scheduled task with this name already exists in $TaskPath. It is never replaced by this installer."
}
$inRoot = Get-ScheduledTask -TaskName $TaskName -TaskPath "\" -ErrorAction SilentlyContinue
if ($null -ne $inRoot) {
    throw "Refusing: a scheduled task with this name already exists in the Task Scheduler root (\). Remove or rename it first (owner OK)."
}

Push-Location -LiteralPath $packageDir
try {
    & $PythonExe -m courier_statement_downloader --config $ConfigPath check-config | Out-Null
    $checkStatus = $LASTEXITCODE
}
finally {
    Pop-Location
}
if ($checkStatus -ne 0) {
    throw "The local config is not valid for this python.exe. Run check-config and fix it first."
}

$startAt = (Get-Date).Date.Add([TimeSpan]::Parse($RunTime))
$trigger = New-ScheduledTaskTrigger -Daily -At $startAt
$actionArgs = "-m courier_statement_downloader --config `"$ConfigPath`" run"
$action = New-ScheduledTaskAction -Execute $PythonExe -Argument $actionArgs -WorkingDirectory $packageDir
# -Disable: the task is created switched off. The owner enables it after the first run by hand.
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -Disable
$description = "Daily courier statement run. From the 2nd of the month it downloads last month's statements with the owner's saved sign-in; on other days it visits the statement page when a keep-alive is due. It never signs in, and stops with one alert email when the owner must sign in again. Created disabled; see docs/courier_statement_runbook.md."

if ($DryRun) {
    Write-Host "Dry run: would register $TaskPath$TaskName (disabled)"
    Write-Host "Repo root: $RepoRoot"
    Write-Host "Runs daily at $RunTime, IgnoreNew, 30 minute limit, RunLevel Limited, LogonType Password."
    Write-Host "Created disabled: enable it only after the first run by hand passed."
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Nothing was registered."
    exit 0
}
Assert-XbPinnedClone $pinProblem

# The Windows password typed here goes straight to Task Scheduler; it is never echoed, logged
# or written to a file. Do not run this inside a PowerShell transcript.
$credential = Get-Credential -UserName $UserId -Message "Windows password of the scheduled task account"
if ($null -eq $credential) {
    throw "No credential was entered."
}
if ($credential.UserName -ne $UserId) {
    throw "The account in the prompt must be the UserId given."
}
try {
    Register-ScheduledTask `
        -TaskName $TaskName `
        -TaskPath $TaskPath `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -User $UserId `
        -Password $credential.GetNetworkCredential().Password `
        -RunLevel Limited `
        -Description $description | Out-Null
}
finally {
    $credential = $null
}

$registered = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
if ($registered.Settings.Enabled) {
    Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath | Out-Null
}
Write-Host "Registered scheduled task: $TaskPath$TaskName (disabled)"
Write-Host "Runs daily at $RunTime once enabled, IgnoreNew, 30 minute limit, RunLevel Limited, LogonType Password."
Write-Host "Next (runbook): run the job once by hand with the same python.exe and config, then Enable-ScheduledTask -TaskPath '$TaskPath' -TaskName '$TaskName'."
