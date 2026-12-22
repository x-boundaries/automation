<#
#325 row 3: the status folder check shared by the member sync, member core, member tags and XT till status
installers. Dot-source it, then call Resolve-XbTaskRunStatusDir. With -StatusDir an installer registers its task
through directlocal\xb_task_run_status.py, which writes a codes-only last_run_status.json into that folder after
every run for the daily health check (docs\daily_health_check.md, "VM jobs: did they run?").

The folder must be an existing full path, never a drive root (a trailing \ would also escape the closing quote of
the task argument), and never a state root named in the config (any key ending in state_root: the private ledger
folders) or a folder inside one. Through powershell -File, "C:\folder\" passes a literal quote: refused in plain
words. The same rule as the member removals installer; the wrapper checks it again before every write.

Windows PowerShell 5.1 compatible.
#>

function Resolve-XbTaskRunStatusDir {
    param(
        [Parameter(Mandatory = $true)][string]$StatusDir,
        [Parameter(Mandatory = $true)][string]$ConfigPath
    )
    if ($StatusDir.IndexOfAny([System.IO.Path]::GetInvalidPathChars()) -ge 0 -or $StatusDir.Contains('"')) {
        throw "StatusDir has a character a folder path cannot have (often a quote: do not end the folder with \ before the closing quote)."
    }
    if (-not [System.IO.Path]::IsPathRooted($StatusDir) -or -not (Test-Path -LiteralPath $StatusDir -PathType Container)) {
        throw "StatusDir must be the full path to an existing folder (the Drive-synced status folder)."
    }
    $resolved = [System.IO.Path]::GetFullPath((Resolve-Path -LiteralPath $StatusDir).ProviderPath)
    if ($null -eq [System.IO.Path]::GetDirectoryName($resolved)) {
        throw "StatusDir may not be a drive root."
    }
    $resolved = $resolved.TrimEnd([char[]]@('\', '/'))
    $config = $null
    try {
        $config = [System.IO.File]::ReadAllText($ConfigPath) | ConvertFrom-Json
    }
    catch {
        $config = $null
    }
    if ($null -eq $config) {
        throw "The config cannot be read; the status folder cannot be checked against its state roots."
    }
    $roots = @($config.PSObject.Properties | Where-Object { $_.Name.EndsWith("state_root", [StringComparison]::Ordinal) -and -not [string]::IsNullOrWhiteSpace([string]$_.Value) })
    if ($roots.Count -eq 0) {
        throw "The config has no readable state_root; the status folder cannot be checked against it."
    }
    foreach ($root in $roots) {
        $rootPath = [System.IO.Path]::GetFullPath([string]$root.Value).TrimEnd([char[]]@('\', '/'))
        if ([string]::Equals($resolved, $rootPath, [StringComparison]::OrdinalIgnoreCase) -or
            $resolved.StartsWith($rootPath + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw "StatusDir may not be a state root of the config or a folder inside it (the private ledger folders)."
        }
    }
    return $resolved
}
