"""The outside world of the daily run, in memory: the two loopback n8n workflows and Google.

`FakeN8n` answers Drive Verify and Owner Email. Behind it are a cloud folder that Drive for desktop fills
from the synced folder when the run waits, Google's own sha256Checksum (available or not yet), and a
mailer with the workflow's Data Table claim. It renders messages from its own copy of the templates, so a
drift from native_notify.message_for is caught by the render digest. `FakeClock` makes every wait instant.
Synthetic data only; no network, n8n or Google.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from energygrid_bill_downloader import n8n_loopback as loopback
from energygrid_bill_downloader import native_bridge as bridge
from energygrid_bill_downloader import native_notify as notify

EB, TN = "EB_BILL", "TENANT_BILL"
LABELS = {EB: "EB Bill", TN: "Tenant Bill"}
FLAT = "FOLDER_FLAT_SYNTHETIC_0003"
SENDER = "sender@example.com"
RECIPIENT = "recipient@example.com"
READER = "reader@example.com"
PREFIX = "EnergyGrid UAT"


def render(prefix: str, request: dict) -> tuple[str, str]:
    """The Owner Email workflow's own templates (independent of native_notify.message_for)."""
    label = LABELS[request["stream"]]
    if request["kind"] == "SUCCESS":
        return (f"{prefix}: {label} processed - {request['display_filename']}",
                f"EnergyGrid processed a new {label}.\nFile: {request['display_filename']}\n"
                f"Google Drive: https://drive.google.com/file/d/{request['drive_file_id']}/view\n")
    if request["status_text"] == "HOLD_RELEASED_NO_DISPATCH":
        return (f"{prefix}: {label} hold released - {request['support_ref']}",
                f"An operator released a held {label} upload that was never sent to Google Drive.\n"
                f"File: {request['display_filename']}\nStatus: {request['status_text']}\n"
                f"Reference: {request['support_ref']}\nThe next scheduled run tries it again; it is never uploaded "
                "twice. Check the EnergyGrid status report.\n")
    return (f"{prefix}: {label} needs attention - {request['support_ref']}",
            f"EnergyGrid could not complete the {label} stream.\nStatus: {request['status_text']}\n"
            f"Reference: {request['support_ref']}\nUncertain uploads are never retried automatically. "
            "Check the EnergyGrid status report.\n")


class FakeN8n:
    """Drive Verify + Owner Email + Google, in memory."""

    def __init__(self, test) -> None:
        self.test = test
        self.cloud: dict[str, dict] = {}
        self.counter = 0
        self.healthy = True
        self.verify_up = True
        self.email_up = True
        self.sha_ready = True
        self.sync_enabled = True
        self.sync_after_waits = 1
        self.never_synced: set[str] = set()
        self.waits = 0
        self.reader = READER
        self.sender = SENDER
        self.recipient = RECIPIENT
        self.prefix = PREFIX
        self.email_mode = "OK"
        self.claims: dict[str, str] = {}
        self.sent: list[dict] = []
        self.verify_calls = 0
        self.tamper = None

    def _id(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}{self.counter:012d}"

    # -- Google Drive --------------------------------------------------------
    def put(self, name: str, data: bytes | None, **extra) -> str:
        file_id = self._id("CLOUDFILE")
        self.cloud[file_id] = {"name": name, "parents": [FLAT], "mimeType": "application/pdf", "bytes": data, **extra}
        return file_id

    def file_by_hand(self, name: str, data: bytes) -> str:
        """Someone puts a file into the Drive folder; Drive for desktop shows it in the synced folder too."""
        (self.test.root / "sync" / name).write_bytes(data)
        return self.put(name, data)

    def names(self) -> list[str]:
        return [row["name"] for row in self.cloud.values()]

    def named(self, name: str) -> dict:
        """The one cloud file with that name."""
        (row,) = [row for row in self.cloud.values() if row["name"] == name]
        return row

    def sync(self) -> None:
        """Drive for desktop: upload every final-named local file the cloud folder does not have yet."""
        names = {row["name"] for row in self.cloud.values()}
        for path in sorted((self.test.root / "sync").iterdir()):
            if path.name.startswith(".eg-stage-") or path.name in names or path.name in self.never_synced:
                continue
            self.put(path.name, path.read_bytes())

    def on_wait(self) -> None:
        self.waits += 1
        if self.sync_enabled and self.waits >= self.sync_after_waits:
            self.sync()

    def _file(self, file_id: str, row: dict) -> dict:
        item = {"id": file_id, "name": row["name"], "mimeType": row["mimeType"], "parents": list(row["parents"]),
                "trashed": row.get("trashed", False)}
        if row.get("shortcut"):
            item["shortcutDetails"] = {"targetId": "TARGETFILE000001"}
        if row["bytes"] is not None:
            item["size"] = str(len(row["bytes"]))
            item["md5Checksum"] = hashlib.md5(row["bytes"]).hexdigest()
            if self.sha_ready and not row.get("no_sha"):
                item["sha256Checksum"] = hashlib.sha256(row["bytes"]).hexdigest()
        return item

    def verify(self, doc: dict) -> loopback.Answer:
        self.verify_calls += 1
        if not self.verify_up:
            return loopback.Answer(loopback.NOT_SENT, support_ref="EG_N8N_UNREACHABLE")
        if set(doc) != {"schema", "nonce"} or doc["schema"] != bridge.LISTING_REQUEST_SCHEMA:
            return loopback.Answer(loopback.HTTP_STATUS, status=422, body={"outcome": "REFUSED"})
        files = [self._file(key, row) for key, row in self.cloud.items()
                 if FLAT in row["parents"] and not row.get("trashed")]
        body = {"schema": bridge.LISTING_RESPONSE_SCHEMA, "nonce": doc["nonce"], "folder_id": FLAT,
                "reader_account": self.reader, "complete": True, "pages": 1, "incomplete_search": False,
                "next_page_token_present": False, "files": files}
        if self.tamper is not None:
            self.tamper(body)
        return loopback.Answer(loopback.OK, status=200, body=body)

    # -- Owner Email -----------------------------------------------------------
    def email(self, doc: dict) -> loopback.Answer:
        if not self.email_up:
            return loopback.Answer(loopback.NOT_SENT, support_ref="EG_N8N_UNREACHABLE")
        schema = notify.EMAIL_RESPONSE_SCHEMA
        if doc.get("mode") == "PROBE":
            return loopback.Answer(loopback.OK, status=200, body={
                "schema": schema, "mode": "PROBE", "nonce": doc["nonce"], "ready": True, "sender_account": self.sender,
                "recipient_sha256": hashlib.sha256(self.recipient.lower().encode()).hexdigest()})
        ids = {"notification_id": doc["notification_id"], "dispatch_id": doc["dispatch_id"]}
        subject, body = render(self.prefix, doc)
        if hashlib.sha256(f"{subject}\n{body}".encode()).hexdigest() != doc["render_sha256"]:
            return loopback.Answer(loopback.HTTP_STATUS, status=422, body={
                "schema": schema, "mode": "SEND", **ids, "outcome": "REFUSED", "reason": "EG_EMAIL_RENDER_MISMATCH"})
        if doc["notification_id"] in self.claims:
            return loopback.Answer(loopback.HTTP_STATUS, status=409, body={
                "schema": schema, "mode": "SEND", **ids, "outcome": "DUPLICATE"})
        self.claims[doc["notification_id"]] = "CLAIMED"
        if self.email_mode == "GMAIL_ERROR":
            return loopback.Answer(loopback.HTTP_STATUS, status=502, body={
                "schema": schema, "mode": "SEND", **ids, "outcome": "SEND_UNCERTAIN"})
        message_id = self._id("MSG")
        self.sent.append({"to": self.recipient, "subject": subject, "body": body, "message_id": message_id})
        if self.email_mode == "TIMEOUT":
            return loopback.Answer(loopback.SENT_UNCERTAIN, support_ref="EG_N8N_TRANSPORT_UNCERTAIN")
        if self.email_mode == "CRASH":
            raise KeyboardInterrupt("simulated crash after the send")
        return loopback.Answer(loopback.OK, status=200, body={
            "schema": schema, "mode": "SEND", **ids, "outcome": "SENT", "message_id": message_id})

    # -- client interface --------------------------------------------------------
    def health(self) -> bool:
        return self.healthy

    def post(self, path: str, document: dict, timeout: int) -> loopback.Answer:
        document = json.loads(json.dumps(document))
        if path == loopback.VERIFY_PATH:
            return self.verify(document)
        if path == loopback.EMAIL_PATH:
            return self.email(document)
        raise AssertionError(path)

    def successes(self) -> list[dict]:
        return [m for m in self.sent if " processed - " in m["subject"]]

    def failures(self) -> list[dict]:
        return [m for m in self.sent if " needs attention - " in m["subject"]]


class FakeClock:
    def __init__(self, test) -> None:
        self.test = test
        self.slept = 0.0

    def now_ms(self) -> int:
        return self.test.tick()

    def local_now(self) -> datetime:
        return datetime.fromtimestamp(self.test.clock / 1000)

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        self.test.clock += int(seconds * 1000)
        self.test.n8n.on_wait()
