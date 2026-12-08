<#
Registers the nightly AC2 sales extract (#246 slice S2) as the Windows Task Scheduler task
\XB\AC2 Sales Extract, DISABLED. A copy of the AR/AP installer pattern
(scripts/install_autocount_arap_aging_task.ps1) for scripts/autocount_sales_extract.py.

NOT RUN BY THE BUILD. Registering this task needs a separate owner OK on the VM. See
docs/autocount2-automation/sales_extract_runbook.md, section "Install".

Behaviour:
- ONE daily trigger at schedule.run_time from the validated settings (default 02:40). There is
  no separate time parameter.
- The task is registered DISABLED. Nothing runs until the owner's first supervised run by hand
  has passed and the task is enabled (runbook, install steps 6 and 7).
- MultipleInstances IgnoreNew: a new night never starts while a run is still going.
- ExecutionTimeLimit 60 minutes (the job's own builder timeout is at most 60 minutes too).
- RunLevel Limited (Task Scheduler's least-privilege level; "LeastPrivilege" in task XML).
- PythonExe is the full path to python.exe, never a name resolved from PATH.
- The settings are validated first with that same interpreter (--dry-run-config, reads no
  data). The logon type comes from the validated settings, so only the two supported pairs
  can be registered:
    identity.auth_mode windows_integrated -> LogonType S4U (no stored password)
    identity.auth_mode sql_login          -> LogonType Password (Get-Credential prompt)
- UserId has no default: the owner names the Windows account explicitly.
- Task Scheduler folder: -TaskPath, default \XB\ (the company folder). It must start and end
  with a backslash and name at least one folder; letters, digits, spaces, _ and - only.
- Refuses if a task with the same name already exists in that folder or in the Task Scheduler
  root (\). It never replaces or moves an existing task.
- RepoRoot defaults to the clone this script is in, and must be a pinned clone,
  C:\XB\golive\automation-<purpose>-<sha7> at a detached HEAD with no changed tracked files
  (scripts\xb_pinned_clone.ps1). Registering from any other folder is refused; the dry run
  says so. See docs/autocount2-automation/vm_pinned_clones_runbook.md.
- -DryRun runs every check (including pyodbc and --dry-run-config), prints what it would
  register and stops before the password prompt and Register-ScheduledTask. Nothing is
  registered. The tests use it, and only it.

Windows PowerShell 5.1 compatible. Run it with -ExecutionPolicy Bypass (this one command only):
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autocount_sales_extract_task.ps1 `
      -UserId "EXAMPLE-PC\example-user" -ConfigPath "C:\path\to\settings.local.json" `
      -PythonExe "C:\path\to\python.exe" -DryRun
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [string]$TaskName = "AC2 Sales Extract",
    [string]$TaskPath = "\XB\",
    [string]$RepoRoot = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($TaskPath -cnotmatch '\A(\\[A-Za-z0-9_-]([A-Za-z0-9 _-]*[A-Za-z0-9_-])?)+\\\z') {
    throw "TaskPath must look like \XB\ (start and end with a backslash; letters, digits, spaces, _ and - only)."
}
if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
# #117: the task must run from a pinned clone, never a shared checkout that something updates.
. (Join-Path $PSScriptRoot "xb_pinned_clone.ps1")
$pinProblem = Get-XbPinnedCloneProblem -RepoRoot $RepoRoot

$scriptPath = Join-Path $RepoRoot "scripts\autocount_sales_extract.py"
if (-not (Test-Path -LiteralPath $scriptPath)) {
    throw "Extract script not found under the repository root."
}
if (-not (Test-Path -LiteralPath $ConfigPath)) {
    throw "Local settings file not found."
}
if ([string]::IsNullOrWhiteSpace($UserId)) {
    throw "UserId is required."
}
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

& $PythonExe -c "import pyodbc"
if ($LASTEXITCODE -ne 0) {
    throw "pyodbc is not installed for this python.exe."
}
$validation = & $PythonExe $scriptPath --config $ConfigPath --dry-run-config
if ($LASTEXITCODE -ne 0) {
    throw "The settings are not valid for this python.exe. Run --dry-run-config and fix them first."
}
$validated = ($validation | Out-String) | ConvertFrom-Json
$logonType = [string]$validated.scheduled_logon_type
$authMode = [string]$validated.auth_mode
$supported = (($authMode -ceq "windows_integrated") -and ($logonType -ceq "S4U")) -or
    (($authMode -ceq "sql_login") -and ($logonType -ceq "Password"))
if (-not $supported) {
    throw "Unsupported auth mode and logon type pair in the validated settings."
}
$RunTime = [string]$validated.run_time
if ($RunTime -cnotmatch '\A([01][0-9]|2[0-3]):[0-5][0-9]\z') {
    throw "The validated settings did not give a schedule.run_time as HH:MM."
}

$startAt = (Get-Date).Date.Add([TimeSpan]::Parse($RunTime))
$trigger = New-ScheduledTaskTrigger -Daily -At $startAt
$actionArgs = "`"$scriptPath`" --config `"$ConfigPath`""
$action = New-ScheduledTaskAction -Execute $PythonExe -Argument $actionArgs -WorkingDirectory $RepoRoot
# -Disable: the task is created switched off. The owner enables it after the first run by hand.
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 60) `
    -Disable
$description = "Nightly read-only AC2 sales extract (#246). Reads the open months from AutoCount, runs the sales margin builder and copies the finance files (cost and margin) and the sales files (no cost) to their Drive folders. Created disabled; see the sales extract runbook."

if ($DryRun) {
    Write-Host "Dry run: would register $TaskPath$TaskName (disabled)"
    Write-Host "Repo root: $RepoRoot"
    Write-Host "Runs daily at $RunTime, IgnoreNew, 60 minute limit, RunLevel Limited, LogonType $logonType ($authMode)."
    Write-Host "Created disabled: enable it only after the first run by hand passed."
    Write-Host (Format-XbPinnedCloneLine $pinProblem)
    Write-Host "Nothing was registered."
    exit 0
}
Assert-XbPinnedClone $pinProblem

if ($logonType -ceq "S4U") {
    $principal = New-ScheduledTaskPrincipal `
        -UserId $UserId `
        -LogonType S4U `
        -RunLevel Limited
    Register-ScheduledTask `
        -TaskName $TaskName `
        -TaskPath $TaskPath `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Principal $principal `
        -Description $description | Out-Null
}
else {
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
}

$registered = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
if ($registered.Settings.Enabled) {
    Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath | Out-Null
}
Write-Host "Registered scheduled task: $TaskPath$TaskName (disabled)"
Write-Host "Runs daily at $RunTime once enabled, IgnoreNew, 60 minute limit, RunLevel Limited, LogonType $logonType ($authMode)."
Write-Host "Next (runbook install step 6): run the job once by hand with the same python.exe and settings, check last_run_status.json, then Enable-ScheduledTask -TaskPath '$TaskPath' -TaskName '$TaskName'."
