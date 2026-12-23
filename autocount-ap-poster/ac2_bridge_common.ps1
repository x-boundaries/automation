# Shared parts of the AutoCount child bridges: the AP poster's
# (ac2_ap_poster_bridge.ps1) and the item probe's
# (../autocount-item-probe/ac2_item_probe_bridge.ps1). Dot-sourced by them,
# never run on its own: it defines functions and does nothing else.
#
# Login through the reviewed member-gateway adapter, the DLL pins, the book
# identity check, the fence, digest and deadline gate, the claim file, and
# errors as fixed codes (vendor messages never leave the process).
#
# The bridge that loads this file sets two script variables first or right after:
#   XbApAssemblies    the DLL file names whose sha256 is pinned
#   XbApRefusalHints  fixed hint name -> pattern for an AutoCount refusal
. (Join-Path $PSScriptRoot "..\scripts\ac2_member_gateway_autocount_adapter.ps1")

# The last step named on stderr; every error answer repeats it.
$script:XbApLastStep = $null

function Write-XbApResult {
    param([Parameter(Mandatory)]$Value)
    [Console]::Out.WriteLine(($Value | ConvertTo-Json -Compress -Depth 6))
}

function ConvertTo-XbApCode {
    # Only bounded codes leave the process; vendor messages never do.
    param([AllowNull()][string]$Message)
    if ($Message -cmatch '^[a-z0-9_]{1,64}$') { return $Message }
    return "bridge_failed"
}

function Test-XbApOrdinal {
    param([AllowNull()][AllowEmptyString()][string]$A, [AllowNull()][AllowEmptyString()][string]$B)
    return [string]::Equals($A, $B, [StringComparison]::Ordinal)
}

function Get-XbApSha256Hex {
    param([Parameter(Mandatory)][string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return (($sha.ComputeHash([System.IO.File]::ReadAllBytes($Path)) | ForEach-Object { $_.ToString("x2") }) -join "") }
    finally { $sha.Dispose() }
}

function Assert-XbApAssemblyPins {
    # Writes run only on the AutoCount build the test-book proof qualified.
    param([Parameter(Mandatory)][string]$Root, $Pins)
    if ($null -eq $Pins) { throw "autocount_build_not_qualified" }
    foreach ($name in $script:XbApAssemblies) {
        $property = $Pins.PSObject.Properties[$name]
        if ($null -eq $property -or $property.Value -isnot [string]) { throw "autocount_build_not_qualified" }
        $path = Join-Path $Root $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "autocount_build_not_qualified" }
        if ((Get-XbApSha256Hex -Path $path) -cne [string]$property.Value) { throw "autocount_build_not_qualified" }
    }
}

function ConvertTo-XbApRecord {
    # Exactly the named keys, nothing more or less.
    param($Raw, [Parameter(Mandatory)][string[]]$Names, [Parameter(Mandatory)][string]$Code)
    if ($null -eq $Raw -or $Raw -isnot [System.Management.Automation.PSCustomObject]) { throw $Code }
    $have = @($Raw.PSObject.Properties | ForEach-Object { $_.Name })
    if ($have.Count -ne $Names.Count) { throw $Code }
    foreach ($name in $Names) { if ($have -cnotcontains $name) { throw $Code } }
    return $Raw
}

function Get-XbApPayloadDigest {
    param([Parameter(Mandatory)][string]$Salt, [Parameter(Mandatory)][string]$PayloadCanonical)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Salt + ":" + $PayloadCanonical)
        return "sha256:" + (-join ($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString("x2") }))
    }
    finally { $sha.Dispose() }
}

function Register-XbApAssemblyResolver {
    # One resolver for the probe and the real session: any version of a name
    # the AutoCount folder holds is served from that folder (as AutoCount's own
    # binding redirects would in Accounting.exe; powershell.exe has none).
    # Compiled, never a PowerShell scriptblock. A scriptblock handler (ours in
    # 912fa43, or the member adapter's) needs PowerShell's own resources; once
    # AutoCount's login has set a UI culture other than PowerShell's neutral
    # one, that lookup probes a satellite that does not exist, the failed bind
    # runs the handler again, and the process dies of a stack overflow
    # (0xC00000FD, VM proof r5; the same failure as the member sync's E5).
    # So this handler: re-pins the neutral UI culture on every resolve (the
    # adapter's handler, still registered during login, runs after it), never
    # re-enters on a thread, returns null at once for a name the folder does
    # not hold, and never throws. A CefSharp.* name missing from the folder
    # itself is looked for in its x64\ or x86\ subfolder, for this process's
    # CPU type (CefSharp.Core.Runtime on the VM); nothing outside the folder.
    param([Parameter(Mandatory)][string]$Root)
    if ($null -eq ("XbApPoster.AssemblyResolver" -as [type])) {
        try {
            Add-Type -TypeDefinition @'
using System;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Threading;
namespace XbApPoster {
    public static class AssemblyResolver {
        static string folder;
        static CultureInfo neutral;
        [ThreadStatic] static bool busy;
        public static string Folder { get { return folder; } }
        public static void Install(string root, CultureInfo culture) {
            if (folder != null) {
                if (!string.Equals(folder, root, StringComparison.OrdinalIgnoreCase)) { throw new InvalidOperationException("resolver_root_mismatch"); }
                return;
            }
            neutral = culture;
            folder = root;
            CultureInfo.DefaultThreadCurrentUICulture = culture;
            Thread.CurrentThread.CurrentUICulture = culture;
            AppDomain.CurrentDomain.AssemblyResolve += Resolve;
        }
        static Assembly Resolve(object sender, ResolveEventArgs args) {
            if (busy) { return null; }
            busy = true;
            try {
                if (!Thread.CurrentThread.CurrentUICulture.Equals(neutral)) { Thread.CurrentThread.CurrentUICulture = neutral; }
                string name = new AssemblyName(args.Name).Name;
                if (string.IsNullOrEmpty(name) || name.EndsWith(".resources", StringComparison.OrdinalIgnoreCase) || name.IndexOfAny(new char[] { '\\', '/', ':' }) >= 0) { return null; }
                string candidate = Path.Combine(folder, name + ".dll");
                if (!File.Exists(candidate) && name.StartsWith("CefSharp.", StringComparison.OrdinalIgnoreCase)) {
                    // CefSharp keeps its per-CPU assemblies (CefSharp.Core.Runtime) in x64\ or x86\;
                    // Accounting.exe picks the one for its own CPU type at start-up, as this does.
                    candidate = Path.Combine(Path.Combine(folder, Environment.Is64BitProcess ? "x64" : "x86"), name + ".dll");
                }
                if (!File.Exists(candidate)) { return null; }
                return Assembly.LoadFrom(candidate);
            }
            catch (Exception) { return null; }
            finally { busy = false; }
        }
    }
}
'@
        }
        catch { throw "assembly_resolver_unavailable" }
    }
    $neutral = [System.Management.Automation.PSObject].Assembly.GetCustomAttributes([System.Resources.NeutralResourcesLanguageAttribute], $false) | Select-Object -First 1
    if ($null -eq $neutral -or [string]::IsNullOrWhiteSpace($neutral.CultureName)) { throw "assembly_resolver_unavailable" }
    [XbApPoster.AssemblyResolver]::Install([System.IO.Path]::GetFullPath($Root), [System.Globalization.CultureInfo]::GetCultureInfo($neutral.CultureName))
}

function Get-XbApAssemblyLabel {
    # An assembly name and version, or a bare file name: never a folder path
    # (it could hold a Windows user name).
    param([AllowNull()][string]$FileName)
    if ([string]::IsNullOrWhiteSpace($FileName)) { return $null }
    $label = $null
    if ($FileName.IndexOfAny([char[]]@('\', '/', ':')) -lt 0) {
        try {
            $parsed = [System.Reflection.AssemblyName]::new($FileName)
            $label = $parsed.Name + $(if ($null -ne $parsed.Version) { ", Version=" + $parsed.Version } else { "" })
        }
        catch { $label = $null }
    }
    if ($null -eq $label) {
        $label = [System.IO.Path]::GetFileName(($FileName -replace '^file:/+', '').Replace('/', '\'))
    }
    if ($label -cmatch '^[A-Za-z0-9_][A-Za-z0-9_.,= -]{0,159}$') { return $label }
    return "unreadable"
}

function Get-XbApLoadDetail {
    # For an assembly that would not load: which one, its HRESULT and the type
    # of what stopped it. Names and numbers only, never the message text.
    param([Parameter(Mandatory)][System.Exception]$Exception)
    for ($e = $Exception; $null -ne $e; $e = $e.InnerException) {
        if ($e -is [System.IO.FileLoadException] -or $e -is [System.IO.FileNotFoundException] -or $e -is [System.BadImageFormatException]) {
            $detail = [ordered]@{ load_exception_type = $e.GetType().FullName; assembly = (Get-XbApAssemblyLabel -FileName $e.FileName); hresult = ("0x{0:X8}" -f $e.HResult) }
            if ($null -ne $e.InnerException) { $detail["inner_exception_type"] = $e.InnerException.GetType().FullName }
            return $detail
        }
    }
    return $null
}

function Get-XbApInnerException {
    param([Parameter(Mandatory)][System.Exception]$Exception)
    $current = $Exception
    while ($null -ne $current.InnerException -and ($current -is [System.Reflection.TargetInvocationException] -or
            $current -is [System.Management.Automation.MethodInvocationException] -or $current -is [System.Management.Automation.RuntimeException])) {
        $current = $current.InnerException
    }
    return $current
}

function Get-XbApRefusalHints {
    # The hint names whose pattern matches, comma-separated in a fixed order, or $null.
    param([AllowNull()][AllowEmptyString()][string]$Message)
    if ([string]::IsNullOrWhiteSpace($Message)) { return $null }
    $found = @($script:XbApRefusalHints.Keys | Where-Object { $Message -match $script:XbApRefusalHints[$_] })
    if ($found.Count -eq 0) { return "none" }
    return ($found -join ",")
}

function New-XbApVendorError {
    # A vendor exception becomes a fixed code, the call that threw and the
    # type name only (plus the assembly detail when a load failed, and for an
    # AutoCount refusal the fixed hint names its message matched).
    param([Parameter(Mandatory)][System.Exception]$Exception, [Parameter(Mandatory)][string]$Stage, [Parameter(Mandatory)][string]$CallName)
    $inner = Get-XbApInnerException -Exception $Exception
    $typeName = $inner.GetType().FullName
    $code = "ac2_call_failed"
    if ($typeName -like "AutoCount*") {
        $code = "ac2_refused_other"
        if ($typeName -match 'Duplicate') { $code = "ac2_refused_duplicate" }
        elseif ($typeName -match 'OverTransfer|QtyLessThanTransfered') { $code = "ac2_refused_over_transfer" }
        elseif ($typeName -match 'NotAllowToCancel|NotAllowCancel|CannotCancel') { $code = "ac2_refused_cancel" }
        elseif ($typeName -match 'AccessRight|Permission|NoRight|Unauthori') { $code = "ac2_refused_no_access_right" }
        elseif ($typeName -match 'IsCancelled') { $code = "ac2_refused_source_cancelled" }
    }
    $err = [System.Exception]::new($code)
    $err.Data["xb_stage"] = $Stage
    $err.Data["xb_exception_type"] = $typeName
    $err.Data["xb_call"] = $CallName
    if ($code -like "ac2_refused_*") {
        $hints = Get-XbApRefusalHints -Message $inner.Message
        if ($null -ne $hints) { $err.Data["xb_refusal_hints"] = $hints }
    }
    $load = Get-XbApLoadDetail -Exception $Exception
    if ($null -ne $load) { $err.Data["xb_load"] = $load }
    return $err
}

function Write-XbApStep {
    # One fixed name per line on stderr, written before each step, so a crash
    # that leaves no answer (a stack overflow kills the process) still shows
    # how far the bridge got. Names only, never values.
    param([Parameter(Mandatory)][string]$Name)
    $script:XbApLastStep = $Name
    [Console]::Error.WriteLine("XBSTEP " + $Name)
    [Console]::Error.Flush()
}

function Get-XbApErrorPlace {
    # Where an unexpected error was thrown: the script's file name and line
    # number, never its folder (it could hold a Windows user name).
    # The first frame of the script stack trace ("at <function>, <file>: line
    # <n>"), not InvocationInfo: that names the outermost call in this file.
    param([Parameter(Mandatory)]$Record)
    $top = ([string]$Record.ScriptStackTrace -split "`r?`n")[0]
    if ($top -notmatch ', (.+): line ([0-9]{1,6})$') { return $null }
    try { $place = [System.IO.Path]::GetFileName($Matches[1]) + ":" + $Matches[2] } catch { return $null }
    if ($place -cmatch '^[A-Za-z0-9_.-]{1,64}:[0-9]{1,6}$') { return $place }
    return $null
}

function Invoke-XbApVendor {
    param([Parameter(Mandatory)][scriptblock]$VendorBlock, [Parameter(Mandatory)][string]$Stage, [Parameter(Mandatory)][string]$CallName)
    Write-XbApStep -Name $CallName
    try { return (& $VendorBlock) }
    catch {
        $exception = $_.Exception
        if ($exception.Data.Contains("xb_stage")) { throw }
        throw (New-XbApVendorError -Exception $exception -Stage $Stage -CallName $CallName)
    }
}

function New-XbApClaim {
    param([Parameter(Mandatory)][string]$ClaimPath)
    try { $stream = [System.IO.File]::Open($ClaimPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write) }
    catch { throw "fence_already_claimed" }
    $stream.Dispose()
}

function Get-XbApMethodText {
    param([Parameter(Mandatory)][System.Reflection.MethodInfo]$Method)
    $params = @($Method.GetParameters() | ForEach-Object { $_.ParameterType.FullName + " " + $_.Name }) -join ", "
    return ("{0}{1}.{2}({3})" -f $(if ($Method.IsStatic) { "static " } else { "" }), $Method.DeclaringType.Name, $Method.Name, $params)
}

function Connect-XbApReviewedSession {
    # The real login: environment, pins, resolver, login as the bridge's own
    # AutoCount user (never sa), then DB_NAME() must equal the book.
    param([Parameter(Mandatory)][string]$Root, [AllowNull()][AllowEmptyString()][string]$Book, $Pins)
    if (-not (Test-XbApOrdinal ([Environment]::GetEnvironmentVariable("XB_AC2_DATABASE_NAME", "Process")) $Book)) { throw "book_environment_mismatch" }
    $user = [Environment]::GetEnvironmentVariable("XB_AC2_USER_ID", "Process")
    if ([string]::IsNullOrWhiteSpace($user) -or $user.Trim().ToLowerInvariant() -eq "sa") { throw "ac2_user_refused" }
    Write-XbApStep -Name "Bridge.Pins"
    Assert-XbApAssemblyPins -Root $Root -Pins $Pins
    # Registered first, so it answers before the member adapter's handler.
    Write-XbApStep -Name "Bridge.Resolver"
    Register-XbApAssemblyResolver -Root $Root
    Write-XbApStep -Name "Bridge.Login"
    $real = Initialize-XbAutoCountReviewedSession -AssemblyRoot $Root
    Write-XbApStep -Name "Bridge.BookCheck"
    # The adapter's handler reads a variable of the function that has just
    # returned and calls cmdlets: once outside it, a load that reaches that
    # handler recurses until the process dies. The bridge's resolver stays.
    $adapterHandler = $real.PSObject.Properties["AssemblyResolveHandler"]
    if ($null -ne $adapterHandler -and $adapterHandler.Value -is [System.ResolveEventHandler]) {
        [System.AppDomain]::CurrentDomain.remove_AssemblyResolve($adapterHandler.Value)
    }
    $dbName = [string]$real.DBSetting.ExecuteScalar("SELECT DB_NAME()", [object[]]@())
    if (-not (Test-XbApOrdinal $dbName $Book)) { throw "book_identity_mismatch" }
    return [pscustomobject]@{ UserSession = $real.UserSession; DBSetting = $real.DBSetting; UserId = $user }
}

function Find-XbApType {
    # The type of that full name in any loaded assembly, or $null.
    param([Parameter(Mandatory)][string]$Name)
    foreach ($assembly in [System.AppDomain]::CurrentDomain.GetAssemblies()) {
        $t = $assembly.GetType($Name, $false, $false)
        if ($null -ne $t) { return $t }
    }
    return $null
}

function Assert-XbApClaimGate {
    param([AllowNull()][AllowEmptyString()][string]$Fence, [AllowNull()][AllowEmptyString()][string]$Directory)
    if ($Fence -cnotmatch '^fence-[0-9a-f]{32}$') { throw "fence_id_invalid" }
    if ([string]::IsNullOrWhiteSpace($Directory) -or -not (Test-Path -LiteralPath $Directory -PathType Container)) { throw "claim_directory_invalid" }
}

function Start-XbApWatchdog {
    # Ends this process at the write deadline. The caller disposes the timer.
    param([AllowNull()][AllowEmptyString()][string]$DeadlineUtc)
    [DateTimeOffset]$deadline = [DateTimeOffset]::MinValue
    if (-not [DateTimeOffset]::TryParseExact([string]$DeadlineUtc, "yyyy-MM-ddTHH:mm:ssZ", [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal, [ref]$deadline)) {
        throw "writer_deadline_invalid"
    }
    $remaining = ($deadline - [DateTimeOffset]::UtcNow).TotalMilliseconds
    if ($remaining -le 0) { throw "writer_deadline_expired" }
    if ($remaining -gt 3600000) { throw "writer_deadline_invalid" }
    $watchdogCallback = [System.Threading.TimerCallback]{
        param($State)
        try { [System.Diagnostics.Process]::GetCurrentProcess().Kill() } catch { }
    }
    return [System.Threading.Timer]::new($watchdogCallback, $null, [int][Math]::Ceiling($remaining), -1)
}

function Read-XbApFencedRequest {
    # One JSON line on stdin, bound to the fence and to its payload's digest.
    # Must equal Bridge._call in xb_ap_poster.py.
    param([Parameter(Mandatory)][string]$Fence)
    $line = [Console]::In.ReadLine()
    if ([string]::IsNullOrWhiteSpace($line)) { throw "bridge_input_missing" }
    try { $raw = $line | ConvertFrom-Json } catch { throw "bridge_request_invalid" }
    $request = ConvertTo-XbApRecord -Raw $raw -Names @("fence_id", "payload_canonical", "payload_digest", "digest_salt", "assembly_pins") -Code "bridge_request_invalid"
    if ($request.fence_id -isnot [string] -or $request.fence_id -cne $Fence) { throw "fence_binding_mismatch" }
    if ($request.payload_canonical -isnot [string] -or $request.digest_salt -isnot [string] -or
        (Get-XbApPayloadDigest -Salt $request.digest_salt -PayloadCanonical $request.payload_canonical) -cne [string]$request.payload_digest) {
        throw "payload_digest_mismatch"
    }
    try { $payload = $request.payload_canonical | ConvertFrom-Json } catch { throw "bridge_request_invalid" }
    return [pscustomobject]@{ Pins = $request.assembly_pins; Payload = $payload }
}

function Get-XbApErrorAnswer {
    # The one JSON line an error leaves: codes, step, type names and numbers.
    param([Parameter(Mandatory)]$Record)
    $exception = $Record.Exception
    $out = [ordered]@{ error = (ConvertTo-XbApCode -Message $exception.Message); stage = "before_save" }
    if ($null -ne $script:XbApLastStep) { $out["step"] = $script:XbApLastStep }
    $load = $null
    if ($exception.Data.Contains("xb_stage")) {
        $out.stage = [string]$exception.Data["xb_stage"]
        $out["exception_type"] = [string]$exception.Data["xb_exception_type"]
        $out["call"] = [string]$exception.Data["xb_call"]
        if ($exception.Data.Contains("xb_refusal_hints")) { $out["refusal_hints"] = [string]$exception.Data["xb_refusal_hints"] }
        if ($exception.Data.Contains("xb_load")) { $load = $exception.Data["xb_load"] }
    }
    else {
        # An assembly that would not load outside a wrapped call (for example
        # while reading the SDK's method signatures) is still named.
        $load = Get-XbApLoadDetail -Exception $exception
        if ($null -ne $load) { $out.error = "assembly_load_failed" }
        # Not one of the bridge's own codes (VM proof r6 held only
        # {"stage": "before_save"}): the type name and the line that threw.
        if ($out.error -ceq "bridge_failed" -or $out.error -ceq "assembly_load_failed") {
            $out["exception_type"] = (Get-XbApInnerException -Exception $exception).GetType().FullName
            $place = Get-XbApErrorPlace -Record $Record
            if ($null -ne $place) { $out["at"] = $place }
        }
    }
    if ($null -ne $load) { foreach ($key in $load.Keys) { $out[$key] = $load[$key] } }
    # transfer_result_mismatch: which field and plan line, or the row counts (VM proof r7 could not tell).
    if ($exception.Data.Contains("xb_check")) {
        $check = $exception.Data["xb_check"]
        foreach ($key in $check.Keys) { $out[$key] = [string]$check[$key] }
    }
    return $out
}
