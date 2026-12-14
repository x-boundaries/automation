<#
Sets up the courier statement downloader's private sign-in folder and the owner's sign-in
shortcut on the server PC.

NOT RUN BY THE BUILD. Running it with -Apply needs a separate owner OK. See
docs/courier_statement_runbook.md.

What it does (dry run unless -Apply):
1. Checks the local config with the given python.exe (check-config: offline, no browser) and
   reads session.profile_dir from it.
2. Creates that folder if it is missing and sets its access list: inheritance off, and only
   the Windows user running this script and SYSTEM have entries (full control, for the folder
   and everything in it). The downloader refuses to start when the folder has any other entry.
   The folder's contents are never read or printed.
3. Unless -ProfileOnly: puts a shortcut on the desktop (or -ShortcutFolder) that opens the
   sign-in console: python -m courier_statement_downloader --config <config> sign-in. The
   console opens the portal's sign-in page in a plain browser window for the owner to sign in.
   The shortcut runs code from RepoRoot, so RepoRoot must be a pinned clone
   (scripts\xb_pinned_clone.ps1); -ProfileOnly makes no shortcut and needs no pinned clone.
   An existing shortcut with the same name is kept unless -ReplaceShortcut is given.
   -NoCheckRun makes the shortcut save the sign-in only (sign-in --no-run: no check visit), for
   the first sign-in (runbook step L1); run the script again with -ReplaceShortcut afterwards.

Run it as the Windows user the daily task runs as: Chromium protects the saved sign-in with a
key that only that Windows user can read.

Windows PowerShell 5.1 compatible:
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup_courier_session.ps1 `
      -ConfigPath "C:\path\to\courier.local.json" -PythonExe "C:\path\to\python.exe" `
      -ShortcutName "Sign in to the courier"            (dry run: prints what it would do)
  ... -Apply                                             (does it)
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [string]$ShortcutName = "Sign in to the courier",
    [string]$ShortcutFolder = "",
    [string]$RepoRoot = "",
    [switch]$ProfileOnly,
    [switch]$ReplaceShortcut,
    [switch]$NoCheckRun,
    [switch]$Apply
)

$ErrorActionPreference = "Stop"
$SystemSid = "S-1-5-18"

function Get-CourierProfileAclProblem {
    # "" when the folder's access list is private (inheritance off, only the user and SYSTEM),
    # else one word. Reads security IDs, never localised names. Mirrors profile.py acl_problem.
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$UserSid)
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return "missing" }
    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) { return "inherited" }
    $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]))
    foreach ($rule in $rules) {
        if ($rule.IsInherited) { return "inherited" }
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { return "deny_entry" }
        $sid = $rule.IdentityReference.Value
        if ($sid -ne $UserSid -and $sid -ne $SystemSid) { return "extra_entry" }
    }
    if (-not ($rules | Where-Object { $_.IdentityReference.Value -eq $UserSid })) { return "user_missing" }
    return ""
}

function Set-CourierProfileAcl {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$UserSid)
    $inherit = [System.Security.AccessControl.InheritanceFlags]"ContainerInherit, ObjectInherit"
    $propagate = [System.Security.AccessControl.PropagationFlags]::None
    $full = [System.Security.AccessControl.FileSystemRights]::FullControl
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)   # inheritance off; nothing copied from the parent
    foreach ($sid in @($UserSid, $SystemSid)) {
        $identity = New-Object System.Security.Principal.SecurityIdentifier($sid)
        $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($identity, $full, $inherit, $propagate, $allow)))
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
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
if ($ShortcutName -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}\z') {
    throw "ShortcutName must be 1-60 letters, digits, spaces, dots, _ or -."
}

Push-Location -LiteralPath $packageDir
try {
    $checked = & $PythonExe -m courier_statement_downloader --config $ConfigPath check-config
    $checkStatus = $LASTEXITCODE
}
finally {
    Pop-Location
}
if ($checkStatus -ne 0) {
    throw "The local config is not valid for this python.exe. Run check-config and fix it first."
}
$profileDir = [string]((Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json).session.profile_dir)
if (-not [System.IO.Path]::IsPathRooted($profileDir)) {
    throw "session.profile_dir must be a full path."
}
$userSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$problem = Get-CourierProfileAclProblem -Path $profileDir -UserSid $userSid

$shortcutPath = ""
if (-not $ProfileOnly) {
    if ([string]::IsNullOrWhiteSpace($ShortcutFolder)) {
        $ShortcutFolder = [Environment]::GetFolderPath("Desktop")
    }
    if (-not (Test-Path -LiteralPath $ShortcutFolder -PathType Container)) {
        throw "The shortcut folder does not exist."
    }
    $shortcutPath = Join-Path $ShortcutFolder ($ShortcutName + ".lnk")
    if ((Test-Path -LiteralPath $shortcutPath) -and -not $ReplaceShortcut) {
        throw "A shortcut with this name already exists. Add -ReplaceShortcut to replace it."
    }
    . (Join-Path $PSScriptRoot "xb_pinned_clone.ps1")
    $pinProblem = Get-XbPinnedCloneProblem -RepoRoot $RepoRoot
}

$signInArgs = if ($NoCheckRun) { "sign-in --no-run" } else { "sign-in" }
$folderLine = if ($problem -eq "") { "already private" } elseif ($problem -eq "missing") { "create it, then make it private" } else { "make it private (now: $problem)" }
if (-not $Apply) {
    Write-Host "Dry run. Config checked."
    Write-Host "Sign-in folder: $folderLine (only this Windows user and SYSTEM)."
    if ($ProfileOnly) {
        Write-Host "Shortcut: none (-ProfileOnly)."
    }
    else {
        Write-Host "Shortcut: $shortcutPath (opens the sign-in console: $signInArgs)."
        Write-Host (Format-XbPinnedCloneLine $pinProblem)
    }
    Write-Host "Nothing was changed."
    exit 0
}

if (-not $ProfileOnly) {
    Assert-XbPinnedClone $pinProblem
}
if ($problem -ne "") {
    if ($problem -eq "missing") {
        New-Item -ItemType Directory -Path $profileDir | Out-Null
    }
    Set-CourierProfileAcl -Path $profileDir -UserSid $userSid
}
$after = Get-CourierProfileAclProblem -Path $profileDir -UserSid $userSid
if ($after -ne "") {
    throw "The sign-in folder is still not private ($after)."
}
Write-Host "Sign-in folder is private (only this Windows user and SYSTEM)."

if (-not $ProfileOnly) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($shortcutPath)
    $link.TargetPath = $PythonExe
    $link.Arguments = "-m courier_statement_downloader --config `"$ConfigPath`" $signInArgs"
    $link.WorkingDirectory = $packageDir
    $link.Description = "Sign in to the courier portal for the statement downloader"
    $link.Save()
    Write-Host "Shortcut created: $shortcutPath"
}
Write-Host "Next: the owner double-clicks the shortcut and signs in (runbook, live step L1)."
