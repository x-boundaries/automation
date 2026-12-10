"""Offline contract of the inactive "XT Till Status - Error Email" n8n export (#355).

No n8n instance, Gmail account, Shopify shop or AutoCount server is contacted. The committed Code node
is run with the local Node runtime against literal events written here from the contract (the VM tool
module is not imported; a round-trip test against the real tool is a separate test). A valid result is
handed to the committed Code node of the shared XB Ops Alert Email sub-workflow. The workflow is a copy
of the reviewed member POS alert's shape (itself a copy of the AR/AP alert); the tests pin that the
graph, settings and responses stay the same. Every value here is synthetic.
"""

import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "n8n-workflows" / "xt_till_status_alert.workflow.json"
TEMPLATE = ROOT / "n8n-workflows" / "member_pos_exceptions_alert.workflow.json"
SUB_WORKFLOW = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
WEBHOOK_NODE = "XT Till Status Webhook"
TEMPLATE_WEBHOOK_NODE = "Member Discount Check Webhook"
CODE_NODE = "Validate Alert Event"
CALL_NODE = "Send Alert Email"
SYSTEM = "XT-TILL"
RUN_ID = "0123456789abcdef0123456789abcdef"
LINE_RE = re.compile(r"^[ -~]{0,300}$")
OTHER_SYSTEMS = ("AC2-STOCK", "AC2-ARAP", "ENERGYGRID", "MEMBER-SYNC", "HEALTH", "KIT-RETAG", "MEMBER-POS", "XT-CODES", "AC2-SALES")

# The event contract, written out literally (the order of the keys is part of it).
SCHEMA = "xb.xt.till_status_alert.v1"
EVENT = "xt_till_status"
KEYS = ["schema", "event", "run_id", "status", "failure_code", "alerts", "counts"]
COUNT_KEYS = ["codes_read", "codes_open", "in_store_uses", "would_lower", "would_raise", "would_close",
              "lowered", "raised", "closed"]
FAILURE_CODES = ["shopify_read_failed", "sql_read_failed", "identity_refused", "credential_unavailable",
                 "sql_lock_timeout", "links_unreadable", "ledger_refused", "internal_error"]
ALERT_CODES = ["pos_sync_stale", "clock_mismatch", "xt_code_unexpected", "limit_changed_outside", "closed_then_voided",
               "memberno_conflict", "link_conflict", "write_rejected", "write_uncertain", "write_unresolved",
               "writes_capped", "stop_file_present", "over_three_uses",
               # #355 slice S2: the traveller type and the customer tag
               "move_held", "move_uncertain", "move_unresolved", "move_refused", "xt_type_missing", "xt_type_changed_open_records",
               "xt_type_not_ours", "xt_type_without_code", "xt_changed_at_till", "xt_move_surge", "moves_capped", "writer_busy",
               "tag_not_ours", "tag_write_failed", "tag_scope_missing", "create_unstorable",
               # member tools slice S3
               "member_core_not_ready"]
ERROR_ALERTS = {"write_uncertain", "write_rejected", "write_unresolved", "closed_then_voided", "limit_changed_outside",
                "move_held", "move_uncertain", "move_unresolved", "move_refused", "xt_type_missing", "xt_type_changed_open_records",
                "xt_move_surge", "tag_write_failed", "tag_scope_missing", "member_core_not_ready"}

def xt_module():
    sys.path.insert(0, str(ROOT / "directlocal"))
    import xb_xt_till_status as xt

    return xt


HARNESS = r"""
const fs = require('fs');
const [workflowPath, subPath, casesPath, system] = process.argv.slice(2);
const codeOf = (path, name) => JSON.parse(fs.readFileSync(path, 'utf8')).nodes.find((n) => n.name === name).parameters.jsCode;
const code = codeOf(workflowPath, 'Validate Alert Event');
const subCode = codeOf(subPath, 'Validate Alert Request');
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const results = cases.map((body) => {
  const $input = { all: () => [{ json: { body, headers: { 'x-xb-alert-token': 'FAKE-SECRET-NOT-READ' } } }] };
  try {
    const out = new Function('$input', code)($input);
    let sub = null;
    if (out.length === 1 && out[0].json.valid === true) {
      const j = out[0].json;
      const call = { system, severity: j.severity, key: j.key, short: j.short, lines: j.lines };
      sub = new Function('$input', subCode)({ all: () => [{ json: call }] });
    }
    return { ok: true, out, sub };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  }
});
process.stdout.write(JSON.stringify(results));
"""


def counts(**values):
    base = dict(zip(COUNT_KEYS, (40, 12, 9, 2, 1, 1, 0, 0, 0)))
    base.update(values)
    return base


def event(status="alerts", alerts=("pos_sync_stale",), failure_code=None, **overrides):
    """A literal event, keys in the contract order. Overrides replace a value without moving its key."""
    body = {"schema": SCHEMA, "event": EVENT, "run_id": RUN_ID, "status": status, "failure_code": failure_code,
            "alerts": sorted(alerts), "counts": counts()}
    body.update(overrides)
    return body


def failed_event(failure_code="shopify_read_failed", alerts=()):
    return event(status="failed", alerts=alerts, failure_code=failure_code)


def nodes_of(workflow):
    return {node["name"]: node for node in workflow["nodes"]}


def edges_of(workflow):
    return {
        (source, index, link["node"])
        for source, outputs in workflow["connections"].items()
        for index, branch in enumerate(outputs["main"])
        for link in branch
    }


def js_list(code, name):
    line = next(line for line in code.splitlines() if line.startswith("const %s = [" % name))
    return json.loads(line.split("=", 1)[1].strip().rstrip(";").replace("'", '"'))


class WorkflowShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        cls.nodes = nodes_of(cls.workflow)
        cls.template = json.loads(TEMPLATE.read_text(encoding="utf-8"))

    def test_inactive_mcp_hidden_unsaved_and_free_of_live_identity(self):
        self.assertIs(self.workflow["active"], False)
        self.assertEqual(self.workflow["name"], "XT Till Status - Error Email")
        settings = self.workflow["settings"]
        self.assertIs(settings["availableInMCP"], False)
        self.assertEqual((settings["saveDataSuccessExecution"], settings["saveDataErrorExecution"]), ("none", "none"))
        self.assertIs(settings["saveManualExecutions"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])

    def test_same_shape_as_the_reviewed_member_pos_alert(self):
        rename = {TEMPLATE_WEBHOOK_NODE: WEBHOOK_NODE}
        self.assertEqual(edges_of(self.workflow),
                         {(rename.get(s, s), i, rename.get(t, t)) for s, i, t in edges_of(self.template)})
        self.assertEqual(self.workflow["settings"], self.template["settings"])
        other_nodes = {rename.get(name, name): node for name, node in nodes_of(self.template).items()}
        self.assertEqual(set(self.nodes), set(other_nodes))
        for name, node in self.nodes.items():
            other = other_nodes[name]
            self.assertEqual((node["type"], node["typeVersion"], node.get("onError")),
                             (other["type"], other["typeVersion"], other.get("onError")), name)
            if node["type"] in ("n8n-nodes-base.if", "n8n-nodes-base.respondToWebhook"):
                same = json.dumps(node["parameters"]).replace("-8355-", "-8268-")
                self.assertEqual(json.loads(same), other["parameters"], name)

    def test_ids_never_collide_with_the_template(self):
        self.assertNotEqual(self.workflow["id"], self.template["id"])
        self.assertNotEqual(self.workflow["versionId"], self.template["versionId"])
        mine = {node["id"] for node in self.workflow["nodes"]}
        self.assertEqual(len(mine), len(self.workflow["nodes"]))
        self.assertFalse(mine & {node["id"] for node in self.template["nodes"]})

    def test_webhook_and_call_node(self):
        params = self.nodes[WEBHOOK_NODE]["parameters"]
        self.assertEqual((params["httpMethod"], params["authentication"], params["responseMode"]),
                         ("POST", "headerAuth", "responseNode"))
        self.assertEqual(params["path"], "REPLACE_WITH_XT_TILL_STATUS_WEBHOOK_PATH")
        call = self.nodes[CALL_NODE]["parameters"]
        self.assertEqual(call["workflowInputs"]["value"]["system"], SYSTEM)
        self.assertEqual(call["workflowId"]["value"], "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID")
        sub = nodes_of(json.loads(SUB_WORKFLOW.read_text(encoding="utf-8")))
        self.assertRegex(sub["Validate Alert Request"]["parameters"]["jsCode"],
                         r"\nconst SYSTEMS = \[[^\]\n]*'%s'[^\]\n]*\];\n" % re.escape(SYSTEM))
        self.assertIn(SYSTEM, sub["Start Here"]["parameters"]["content"])

    def test_code_allowlist_mirrors_the_contract(self):
        code = self.nodes[CODE_NODE]["parameters"]["jsCode"]
        self.assertIn("'%s'" % SCHEMA, code)
        self.assertIn("'%s'" % EVENT, code)
        self.assertEqual(js_list(code, "KEYS"), KEYS)
        self.assertEqual(js_list(code, "COUNT_KEYS"), COUNT_KEYS)
        self.assertEqual(js_list(code, "FAILURE_CODES"), FAILURE_CODES)
        # The event lists its alerts sorted ascending; the node checks that order against its own sorted list.
        self.assertEqual(js_list(code, "ALERT_CODES"), sorted(ALERT_CODES))
        self.assertEqual(set(js_list(code, "ERROR_ALERTS")), ERROR_ALERTS)
        self.assertIn("const MAX_ALERTS = 30;", code)
        self.assertEqual(tuple(ALERT_CODES), xt_module().ALERT_CODES)  # the VM side lists the same codes
        self.assertGreaterEqual(30, len(ALERT_CODES))
        for reader in (".headers", "['headers']", '["headers"]'):
            self.assertNotIn(reader, code)

    def test_notes_and_readme(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.stickyNote")
        for text in ("Required manual configuration", "REPLACE_WITH_XT_TILL_STATUS_WEBHOOK_PATH",
                     "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "XB Ops Alert Email", SYSTEM, "hourly",
                     "at most once a day", "Changes nothing", "Header Auth"):
            self.assertIn(text, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### xt_till_status_alert.workflow.json", readme)
        self.assertIn("`XT-TILL`", readme)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code node")
class WorkflowCodeExecutionTests(unittest.TestCase):
    def run_cases(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SUB_WORKFLOW), str(cases_path), SYSTEM],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_events_built_by_the_real_tool_are_accepted(self):  # noqa: D401
        """Round trip: xb_xt_till_status.build_alert_payload (the VM side of the contract) for every alert code,
        every failure code and the out-of-range and unknown values it drops or clamps."""
        sys.path.insert(0, str(ROOT / "directlocal"))
        import xb_xt_till_status as xt

        cases = [xt.build_alert_payload(RUN_ID, None, [code], {"codes_read": 3}) for code in xt.ALERT_CODES]
        cases += [xt.build_alert_payload(RUN_ID, code, ["pos_sync_stale"], {}) for code in xt.FAILURE_CODES]
        cases.append(xt.build_alert_payload("not-a-run-id", None, list(xt.ALERT_CODES) + ["made_up"], {"closed": -1, "lowered": 10 ** 9}))
        self.assertEqual(tuple(xt.ALERT_PAYLOAD_KEYS), tuple(event()))
        self.assertEqual(tuple(xt.EMAIL_COUNT_KEYS), tuple(COUNT_KEYS))
        for result in self.run_cases(cases):
            self.assertTrue(result["ok"], result)
            self.assertIs(result["out"][0]["json"]["valid"], True, result)

    def assert_email(self, result, severity, key, expected=()):
        self.assertTrue(result["ok"], result)
        (item,) = result["out"]
        self.assertIs(item["json"]["valid"], True, item)
        self.assertEqual(set(item["json"]), {"valid", "severity", "key", "short", "lines"})
        self.assertEqual((item["json"]["severity"], item["json"]["key"], item["json"]["short"]), (severity, key, key))
        self.assertRegex(key, r"^[A-Za-z0-9_:+.-]{1,120}$")
        lines = item["json"]["lines"]
        self.assertLessEqual(len(lines), 30)
        self.assertLessEqual(len("\n".join(lines)), 4000)
        for line in lines:
            self.assertRegex(line, LINE_RE)
        self.assertEqual(lines[-1], "Ask Claude to check.")
        text = "\n".join(lines)
        for needle in expected:
            self.assertIn(needle, text)
        for leak in ("FAKE-SECRET", RUN_ID):
            self.assertNotIn(leak, json.dumps(item))
        for other in OTHER_SYSTEMS:
            self.assertNotIn(other, text)
        (sub,) = result["sub"]
        self.assertIs(sub["json"]["valid"], True, sub)
        self.assertEqual(sub["json"]["system"], SYSTEM)
        return lines

    def test_one_alert_each_is_a_warning_or_an_error_with_its_own_plain_line(self):
        results = self.run_cases([event(alerts=[code]) for code in ALERT_CODES])
        for code, res in zip(ALERT_CODES, results):
            with self.subTest(alert=code):
                lines = self.assert_email(res, "ERROR" if code in ERROR_ALERTS else "WARN", "alerts:" + code)
                matching = [line for line in lines if line.startswith(code + ": ")]
                self.assertEqual(len(matching), 1, lines)
                self.assertGreater(len(matching[0]), len(code) + 40)
                self.assertEqual(lines[0], "XT till status: the hourly run found 1 problem(s).")

    def test_stale_till_line_says_what_happened_and_what_the_tool_did(self):
        (res,) = self.run_cases([event(alerts=["pos_sync_stale"])])
        self.assert_email(res, "WARN", "alerts:pos_sync_stale", [
            "pos_sync_stale: a shop till has not synced to AutoCount within the set time; in-store uses may be low, "
        "so no Shopify use limit was changed and no code was closed this run.",
            "Counts for this run:", "codes_read: 40", "codes_open: 12", "in_store_uses: 9", "would_lower: 2",
            "would_raise: 1", "would_close: 1", "lowered: 0", "raised: 0", "closed: 0"])

    def test_mixed_alerts_take_the_highest_severity_and_join_in_order(self):
        (res,) = self.run_cases([event(alerts=["over_three_uses", "write_rejected", "pos_sync_stale"])])
        lines = self.assert_email(res, "ERROR", "alerts:over_three_uses+pos_sync_stale+write_rejected")
        listed = [line.split(":")[0] for line in lines if line.split(":")[0] in ALERT_CODES]
        self.assertEqual(listed, ["over_three_uses", "pos_sync_stale", "write_rejected"])
        (res,) = self.run_cases([event(alerts=["over_three_uses", "pos_sync_stale", "stop_file_present", "writes_capped"])])
        self.assert_email(res, "WARN", "alerts:over_three_uses+pos_sync_stale+stop_file_present+writes_capped")

    def test_every_alert_at_once_fits_the_sender_with_an_exact_short_key(self):
        """30 codes do not fit the sender's 30 lines and 4000 characters as plain lines: as many as fit are
        described in order and the rest are still named, by code, in packed lines of at most 300 characters."""
        everything = sorted(ALERT_CODES)
        almost = everything[:-1]
        first, second, failed = self.run_cases([event(alerts=everything), event(alerts=almost),
                                                failed_event("sql_read_failed", alerts=everything)])
        for res, key in ((first, "alerts:many-3fffffff"), (second, "alerts:many-1fffffff"), (failed, "failed:sql_read_failed")):
            lines = self.assert_email(res, "ERROR", key)
            described = [line.split(":")[0] for line in lines if line.split(":")[0] in ALERT_CODES]
            packed = [code for line in lines if line.startswith("More problems (codes only): ")
                      for code in line.removeprefix("More problems (codes only): ").split(" ")]
            listed = everything if res is not second else almost
            self.assertEqual(described + packed, listed)
            self.assertGreater(len(described), 3)
            self.assertTrue(packed)
            self.assertEqual(lines[-11], "Counts for this run:")
        # A set whose plain lines fit keeps them all.
        (few,) = self.run_cases([event(alerts=everything[:5])])
        self.assertNotIn("More problems", "\n".join(self.assert_email(few, "ERROR", few["out"][0]["json"]["key"])))
        # A different set never shares a key with this one, and a set that fits keeps its own readable key.
        self.assertNotEqual(first["out"][0]["json"]["key"], second["out"][0]["json"]["key"])

    def test_failed_emails_for_every_failure_code(self):
        cases = [failed_event(code) for code in FAILURE_CODES]
        for body, res in zip(cases, self.run_cases(cases)):
            with self.subTest(failure_code=body["failure_code"]):
                lines = self.assert_email(res, "ERROR", "failed:" + body["failure_code"], [
                    "XT till status: the hourly run FAILED (" + body["failure_code"] + ").",
                    "The run stopped before finishing."])
                self.assertNotIn("Also flagged", "\n".join(lines))
                self.assertGreater(len(lines[1]), 20)

    def test_failed_run_may_still_list_alerts(self):
        (res,) = self.run_cases([failed_event("sql_read_failed", alerts=["pos_sync_stale", "writes_capped"])])
        self.assert_email(res, "ERROR", "failed:sql_read_failed", ["Also flagged before it stopped:", "pos_sync_stale: ", "writes_capped: "])

    def test_counts_are_whole_numbers_up_to_the_limit(self):
        (res,) = self.run_cases([event(counts=counts(codes_read=1000000, closed=0))])
        self.assert_email(res, "WARN", "alerts:pos_sync_stale", ["codes_read: 1000000"])

    def test_every_departure_from_the_contract_is_rejected(self):
        base = event()
        failed = failed_event()

        def reordered(body, first, second):
            keys = list(body)
            i, j = keys.index(first), keys.index(second)
            keys[i], keys[j] = keys[j], keys[i]
            return {key: body[key] for key in keys}

        def with_counts(**change):
            body = copy.deepcopy(base)
            body["counts"].update(change)
            return body

        def without_count(name):
            body = copy.deepcopy(base)
            del body["counts"][name]
            return body

        swapped_counts = copy.deepcopy(base)
        swapped_counts["counts"] = reordered(swapped_counts["counts"], "codes_read", "codes_open")
        cases = [
            {**base, "member_no": "TEST000987"},
            {**base, "message": "free text"},
            {k: v for k, v in base.items() if k != "alerts"},
            reordered(base, "schema", "event"),
            reordered(base, "alerts", "counts"),
            swapped_counts,
            {**base, "schema": "xb.xt.till_status_alert.v2"},
            {**base, "event": "member_pos_exceptions"},
            {**base, "run_id": "x"},
            {**base, "run_id": RUN_ID.upper()},
            {**base, "run_id": RUN_ID[:-1]},
            {**base, "run_id": None},
            {**base, "status": "ok"},
            {**base, "status": "failed"},  # failed needs a failure code
            {**base, "failure_code": "internal_error"},  # alerts must carry none
            {**failed, "failure_code": None},
            {**failed, "failure_code": "ledger_mismatch"},
            {**base, "alerts": []},  # status alerts needs at least one
            {**base, "alerts": "pos_sync_stale"},
            {**base, "alerts": None},
            {**base, "alerts": ["not_an_alert"]},
            {**base, "alerts": ["write_rejected", "pos_sync_stale"]},  # not sorted ascending
            {**base, "alerts": ["pos_sync_stale", "pos_sync_stale"]},  # not unique
            {**base, "alerts": [["pos_sync_stale"]]},
            {**base, "alerts": sorted(ALERT_CODES) + ["zzz"]},
            {**base, "alerts": ["pos_sync_stale"] * 21},
            {**base, "counts": None},
            {**base, "counts": []},
            {**base, "counts": {**base["counts"], "extra": 1}},
            without_count("closed"),
            with_counts(codes_read=-1),
            with_counts(codes_read=1.5),
            with_counts(codes_read=1000001),
            with_counts(codes_read="5"),
            with_counts(codes_read=True),
            with_counts(codes_read=None),
            [],
            None,
            "text",
        ]
        for case, res in zip(cases, self.run_cases(cases)):
            with self.subTest(case=json.dumps(case)[:120]):
                self.assertTrue(res["ok"], res)
                (item,) = res["out"]
                self.assertEqual(set(item["json"]), {"valid", "reason"})
                self.assertIs(item["json"]["valid"], False)
                self.assertRegex(item["json"]["reason"], r"^TILL_XS_[A-Z_]+$")
                self.assertIsNone(res["sub"])


if __name__ == "__main__":
    unittest.main()
