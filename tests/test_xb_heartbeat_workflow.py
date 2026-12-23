"""#325 row 5: the off-PC heartbeat. The n8n export n8n-workflows/xb_heartbeat.workflow.json (inactive, one
daily call to XB Ops Alert Email, system HEALTH, key heartbeat) and the owner's Apps Script
apps-script/xb_heartbeat_watch/ that checks each morning the heartbeat arrived.

Offline only: the committed Code nodes of the sender run under Node with a fixed clock; the two expressions
of the call run with a fake `$now`. No n8n instance, Gmail or Google account is used.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "n8n-workflows" / "xb_heartbeat.workflow.json"
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
HEALTH = ROOT / "n8n-workflows" / "xb_daily_health.workflow.json"
SCRIPT_DIR = ROOT / "apps-script" / "xb_heartbeat_watch"
WATCHED_SUBJECT = "[ XB Heartbeat ] Server PC Is Running, 21 Dec 2026"
README = ROOT / "n8n-workflows" / "README.md"
RUNBOOK = ROOT / "docs" / "daily_health_check.md"

# Evaluates the call's `short` and `lines` expressions with a fake Luxon `$now` (only setZone().toFormat() is
# used), then runs the sender's Validate Alert Request and Decide Fold Or Send nodes on the request.
HARNESS = r"""
const fs = require('fs');
const [workflowPath, senderPath] = process.argv.slice(2);
const workflow = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const sender = JSON.parse(fs.readFileSync(senderPath, 'utf8'));
const FORMATS = { 'yyyy-MM-dd': '2026-12-21', 'ccc d LLL yyyy, HH:mm': 'Mon 21 Dec 2026, 07:00' };
const zones = [];
const $now = { setZone: (zone) => { zones.push(zone); return { toFormat: (f) => {
  if (!(f in FORMATS)) throw new Error('unexpected format ' + f);
  return FORMATS[f];
} }; } };
const expr = (value) => {
  if (typeof value !== 'string' || !value.startsWith('={{') || !value.endsWith('}}')) return value;
  return new Function('$now', 'return (' + value.slice(3, -2) + ');')($now);
};
const call = workflow.nodes.find((n) => n.name === 'Send Heartbeat').parameters.workflowInputs.value;
const request = Object.fromEntries(Object.entries(call).map(([k, v]) => [k, expr(v)]));
const code = (name) => sender.nodes.find((n) => n.name === name).parameters.jsCode;
const validated = new Function('$input', '$', code('Validate Alert Request'))({ all: () => [{ json: request }] }, null)[0].json;
const realNow = Date.now;
Date.now = () => Date.UTC(2026, 11, 20, 23, 0);
let decided = null;
try {
  if (validated.valid) {
    const $ = (name) => ({ first: () => ({ json: validated }), all: () => [{ json: validated }] });
    decided = new Function('$input', '$', code('Decide Fold Or Send'))({ all: () => [{ json: {} }] }, $)[0].json;
  }
} finally {
  Date.now = realNow;
}
process.stdout.write(JSON.stringify({ request, validated, decided, zones }));
"""


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class HeartbeatShapeTests(unittest.TestCase):
    def setUp(self):
        self.workflow = load(WORKFLOW)
        self.nodes = {n["name"]: n for n in self.workflow["nodes"]}

    def test_inactive_mcp_hidden_no_saved_data_and_no_live_identity(self):
        w = self.workflow
        self.assertEqual(w["name"], "XB Heartbeat")
        self.assertIs(w["active"], False)
        self.assertIsNone(w["staticData"])
        self.assertNotIn("pinData", w)
        self.assertEqual(w["settings"], {"executionOrder": "v1", "availableInMCP": False, "timezone": "Asia/Singapore",
                                         "saveDataErrorExecution": "none", "saveDataSuccessExecution": "none",
                                         "saveManualExecutions": False, "saveExecutionProgress": False})
        for node in w["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
        self.assertEqual({n["type"] for n in w["nodes"]}, {"n8n-nodes-base.scheduleTrigger", "n8n-nodes-base.executeWorkflow",
                                                           "n8n-nodes-base.stickyNote"})
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

    def test_one_daily_trigger_at_0700_calls_the_sender_once(self):
        trigger = self.nodes["Every Day 07:00"]
        self.assertEqual(trigger["parameters"]["rule"]["interval"],
                         [{"field": "days", "daysInterval": 1, "triggerAtHour": 7, "triggerAtMinute": 0}])
        self.assertEqual(self.workflow["connections"],
                         {"Every Day 07:00": {"main": [[{"node": "Send Heartbeat", "type": "main", "index": 0}]]}})
        call = self.nodes["Send Heartbeat"]["parameters"]
        self.assertEqual(call["workflowId"], {"__rl": True, "value": "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "mode": "id"})
        self.assertEqual(call["mode"], "once")
        self.assertEqual(call["options"], {"waitForSubWorkflow": True})
        inputs = call["workflowInputs"]
        self.assertEqual(inputs["mappingMode"], "defineBelow")
        self.assertEqual({k: v for k, v in inputs["value"].items() if k in ("system", "severity", "key")},
                         {"system": "HEALTH", "severity": "INFO", "key": "heartbeat"})
        # The sender's closed lines-only input, nothing else.
        self.assertEqual(sorted(inputs["value"]), ["key", "lines", "severity", "short", "system"])
        self.assertEqual([f["id"] for f in inputs["schema"]], ["system", "severity", "key", "short", "lines"])
        # No error branch on purpose: a failed call means no heartbeat, which the Apps Script reports.
        self.assertNotIn("onError", self.nodes["Send Heartbeat"])

    def test_daily_health_watches_it_and_the_docs_name_it(self):
        judge = next(n for n in load(HEALTH)["nodes"] if n["name"] == "Judge And Build Email")["parameters"]["jsCode"]
        self.assertIn("{ id: 'REPLACE_WITH_HEARTBEAT_WORKFLOW_ID', label: 'off-PC heartbeat', errors: false, bind_later: true },",
                      judge)
        self.assertEqual(self.workflow["id"], "xbHeartbeat00001")
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### xb_heartbeat.workflow.json", readme)
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for text in ("xb_heartbeat.workflow.json", "apps-script/xb_heartbeat_watch/", "HB1", "HB2", "HB3"):
            self.assertIn(text, runbook)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class HeartbeatThroughSenderTests(unittest.TestCase):
    def test_the_call_is_accepted_by_the_sender_and_gets_the_watched_subject(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SENDER)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(out["request"], {
            "system": "HEALTH", "severity": "INFO", "key": "heartbeat", "short": "OK 2026-12-21",
            "lines": ["n8n is running on the server PC (Mon 21 Dec 2026, 07:00 SGT).",
                      "This email is for the off-PC check only: the Apps Script in this mailbox files it away each morning."]})
        self.assertEqual(out["zones"], ["Asia/Singapore", "Asia/Singapore"])
        self.assertEqual(out["validated"], {"valid": True, **out["request"]})
        self.assertEqual(out["decided"]["mail"]["subject"], WATCHED_SUBJECT)
        self.assertIsNone(out["decided"]["held_outcome"])
        self.assertEqual(out["decided"]["mail_row"]["key"], "heartbeat")


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to run the Apps Script tests")
class HeartbeatWatchScriptTests(unittest.TestCase):
    def test_apps_script_tests_pass(self):
        done = subprocess.run([shutil.which("node"), "--test", str(SCRIPT_DIR / "tests" / "heartbeat_watch.test.cjs")], capture_output=True, text=True,
                              encoding="utf-8", timeout=120, cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"pass [1-9]")
        self.assertRegex(done.stdout, r"fail 0")

    def test_script_watches_the_subject_the_sender_writes(self):
        code = (SCRIPT_DIR / "Code.js").read_text(encoding="utf-8")
        # The sender's real subject (the test above) and the older one both pass the script's own check.
        probe = ("const vm = require('node:vm'); const box = {}; vm.createContext(box);"
                 "vm.runInContext(require('node:fs').readFileSync(process.argv[1], 'utf8') + ';this.re = HEARTBEAT_RE;', box);"
                 "process.stdout.write(JSON.stringify(process.argv.slice(2).map((s) => box.re.test(s))));")
        done = subprocess.run([shutil.which("node"), "-e", probe, str(SCRIPT_DIR / "Code.js"), WATCHED_SUBJECT,
                               "[XB heartbeat] OK 2026-12-21", "[ Daily Health ] All 12 Jobs OK, Mon 21 Dec"],
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, "[true,true,false]"), done.stderr)
        self.assertIn("const RUN_HOUR = 9;", code)
        readme = (SCRIPT_DIR / "README.md").read_text(encoding="utf-8")
        for text in ("installDailyTrigger", "checkHeartbeat", "[ XB Heartbeat Watch ] No Heartbeat from the Server PC",
                     "// COPY ONLY. This project does not run.", "never run installDailyTrigger here"):
            self.assertIn(text, readme)


if __name__ == "__main__":
    unittest.main()
