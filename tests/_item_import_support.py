"""Runs the item import's two workflows whole for their tests, as n8n 3.6.4 does (tests/intake_whole_run.js), against a made-up
product sheet, shared folder and email log (tests/item_import_world.js), with the committed workflows they call.

Underscore-prefixed so unittest discovery never collects it. Fake data only; no n8n, Google, AutoCount or email account is touched.
"""

from __future__ import annotations

import base64
import email
import email.policy
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from tests import n8n_code_runtime as runtime

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / "n8n-workflows"
READER, MAILER, ERRORS = (WF / (name + ".workflow.json") for name in ("item_sheet_reader", "item_results_mail", "item_import_error_alert"))
SAVE, NOTICES, OPS = (WF / (name + ".workflow.json") for name in ("ap_approvals_save_queue_file", "accounts_notice_email", "ops_alert_email"))
STATE_TABLE = "REPLACE_WITH_ITEM_EMAIL_STATE_TABLE_ID"
STATE = {"name": "string", "series": "string", "emailed_no": "number", "sending_no": "number", "alerted_no": "number", "told_file": "string", "checked_at": "string"}
CALLS = {"Save Rows File": {"path": str(SAVE), "as": "file saver"}, "Send Item Email": {"path": str(NOTICES), "as": "sender"},
         "Send Ops Alert": {"path": str(OPS), "as": "sender"}, "Send Problem Alert": {"path": str(OPS), "as": "sender"}}


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def play(workflow: Path, events: list, settings: dict, start: str) -> list[dict]:
    """One story: a list of things that happen; every run of the workflow gives one snapshot."""
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required: these tests run the committed workflow and may not be skipped")
    story = {"world": str(ROOT / "tests" / "item_import_world.js"), "workflow": str(workflow), "events": events, "settings": settings, "start": start,
             "calls": CALLS, "state_table": STATE_TABLE, "columns": STATE}
    with tempfile.TemporaryDirectory() as temp:
        plan = Path(temp) / "plan.txt"
        plan.write_text(json.dumps({"runner": runtime.RUNNER_JS, "stories": [story]}), encoding="utf-8")
        done = subprocess.run([node, str(ROOT / "tests" / "intake_whole_run.js"), str(plan)], capture_output=True, encoding="utf-8", timeout=180, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-3000:])
    return json.loads(done.stdout)[0]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def mails(shot: dict, step: str | None = None) -> list:
    """The emails that really left the committed senders in this run."""
    return [email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)
            for sent in shot["sent"] if step in (None, sent["step"]) for raw in sent["emails"]]


def text_of(message) -> str:
    return message.get_body(("plain",)).get_content().replace("\r\n", "\n")


def html_of(message) -> str:
    return message.get_body(("html",)).get_content()


def subjects(shot: dict) -> list[str]:
    return [str(message["Subject"]) for message in mails(shot)]
