"""SessionProfile: the private browser profile folder that holds the saved sign-in.

The folder is a whole Chromium user-data folder. Chromium encrypts its cookies
with a key that Windows protects for the signed-in Windows user, but its local
storage is plain files, so the folder's access list is the protection: only
the Windows user that runs the bot and SYSTEM may have any entry, inheritance
is off, and nothing is inherited. Every run and the sign-in window check that
first and refuse to start otherwise (LL_STATE_ERROR, detail ``profile_acl``).

The folder's contents are never read, printed or copied by this module.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from typing import Any, Protocol

SYSTEM_SID = "S-1-5-18"
ACL_TIMEOUT_SECONDS = 60

# Reads the folder's access list by security ID (never by localised names) and
# the current Windows user's ID. The path comes in an environment variable, so
# no part of it is ever parsed as PowerShell code.
_READ_ACL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$acl = Get-Acl -LiteralPath $env:COURIER_PROFILE_ACL_PATH
$sidType = [System.Security.Principal.SecurityIdentifier]
$rules = @($acl.GetAccessRules($true, $true, $sidType) | ForEach-Object {
    @{ sid = $_.IdentityReference.Value; allow = ($_.AccessControlType -eq 'Allow');
       rights = [int]$_.FileSystemRights; inherited = [bool]$_.IsInherited }
})
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
@{ protected = [bool]$acl.AreAccessRulesProtected; user_sid = $user; rules = $rules } | ConvertTo-Json -Compress -Depth 4
"""


class AclReader(Protocol):
    def read(self, path: Path) -> dict[str, Any]:
        """{protected, user_sid, rules: [{sid, allow, rights, inherited}]}; raises OSError if unreadable."""


def windows_powershell_environment(**extra: str) -> dict[str, str]:
    """This process's environment for a Windows PowerShell 5.1 child, without PSModulePath.

    Started from PowerShell 7 (pwsh), a child powershell.exe inherits pwsh's module path, finds
    the PowerShell 7 copy of Microsoft.PowerShell.Security first and cannot load Get-Acl. Without
    the variable, Windows PowerShell builds its own default module path."""

    environ = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    environ.update(extra)
    return environ


class PowerShellAclReader:
    """Windows PowerShell's Get-Acl, by security ID."""

    def read(self, path: Path) -> dict[str, Any]:
        environ = windows_powershell_environment(COURIER_PROFILE_ACL_PATH=str(path))
        try:
            done = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                 _READ_ACL_SCRIPT],
                capture_output=True, text=True, timeout=ACL_TIMEOUT_SECONDS, env=environ,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise OSError("acl read") from exc
        if done.returncode != 0:
            raise OSError("acl read")
        try:
            data = json.loads(done.stdout)
        except ValueError as exc:
            raise OSError("acl read") from exc
        if not isinstance(data, dict):
            raise OSError("acl read")
        rules = data.get("rules")
        data["rules"] = rules if isinstance(rules, list) else ([rules] if isinstance(rules, dict) else [])
        return data


def acl_problem(acl: dict[str, Any]) -> str | None:
    """A fixed reason when the access list is wider than the user and SYSTEM, else None."""

    user = acl.get("user_sid")
    rules = acl.get("rules")
    if not isinstance(user, str) or not user.startswith("S-1-") or not isinstance(rules, list):
        return "unreadable"
    if acl.get("protected") is not True:
        return "inherited"
    allowed = {user, SYSTEM_SID}
    for rule in rules:
        if not isinstance(rule, dict) or rule.get("inherited") is not False:
            return "inherited"
        if rule.get("allow") is not True:
            return "deny_entry"
        if rule.get("sid") not in allowed:
            return "extra_entry"
    if not any(rule.get("sid") == user for rule in rules):
        return "user_missing"
    return None


class SessionProfile:
    """Owns the profile folder's presence and access-list checks."""

    def __init__(self, path: Path, acl_reader: AclReader | None = None) -> None:
        self.path = path
        self._acl_reader = acl_reader or PowerShellAclReader()

    def has_sign_in(self) -> bool:
        """True when the browser has written a profile here (a sign-in window
        was opened and closed). Whether the session is still valid is only
        known by opening the portal."""

        return (self.path / "Default").is_dir()

    def acl_problem(self) -> str | None:
        """None when the folder exists and only the user and SYSTEM have entries;
        otherwise a fixed reason word (missing, unreadable, inherited,
        deny_entry, extra_entry, user_missing)."""

        if not self.path.is_dir():
            return "missing"
        try:
            return acl_problem(self._acl_reader.read(self.path))
        except OSError:
            return "unreadable"
