"""Test stand-ins for the profile's access list and the alert path (fake data only)."""

from __future__ import annotations

from pathlib import Path

from courier_statement_downloader.profile import SYSTEM_SID, SessionProfile

FAKE_USER_SID = "S-1-5-21-1000000000-2000000000-3000000000-1001"


def private_acl(extra: list[dict] | None = None, protected: bool = True) -> dict:
    rules = [{"sid": FAKE_USER_SID, "allow": True, "rights": 2032127, "inherited": False},
             {"sid": SYSTEM_SID, "allow": True, "rights": 2032127, "inherited": False}]
    return {"protected": protected, "user_sid": FAKE_USER_SID, "rules": rules + (extra or [])}


class FakeAclReader:
    def __init__(self, acl: dict | None = None) -> None:
        self.acl = acl or private_acl()
        self.reads = 0

    def read(self, path: Path) -> dict:
        self.reads += 1
        return self.acl


def private_profile(path: Path, acl: dict | None = None) -> SessionProfile:
    """A profile whose access list reads as private (the real check runs on Windows only)."""

    return SessionProfile(path, FakeAclReader(acl))


class RecordingSender:
    """Records each event and answers with the next outcome (the last one repeats)."""

    def __init__(self, *outcomes: str) -> None:
        self.outcomes = list(outcomes or ("sent",))
        self.payloads: list[dict[str, str]] = []

    def send(self, payload: dict[str, str]) -> str:
        self.payloads.append(dict(payload))
        return self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
