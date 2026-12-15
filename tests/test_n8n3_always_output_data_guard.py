"""Repo-wide n8n 3.0 export guards (#332). Offline: files only.

AlwaysOutputDataGuardTests (#332 T4): no "Always Output Data" on a node with more than one main output.
N8n3ReadinessGuardTests (#332 slice C): no export uses a node, node version, expression helper or
sub-workflow source that n8n 3.0 removes or runs differently; see that class.

The file keeps its first name because the n8n-export-guards CI job and tests/test_n8n_export_guards_ci.py
name it; rename it the next time that CI file changes anyway.

n8n 3.0 changes Always Output Data on a multi-output node: it adds the empty item only when every
output is empty. On 2.x the empty item lands on output 0 even when the error output has items, so a
failed lookup can run both branches (#332 G0, section 1). A node that is single-output behaves the
same on both versions, which is the repo pattern: `onError: continueRegularOutput` with
`alwaysOutputData: true`, then a Code or If node that classifies the result.

A node counts as multi-output when it has `onError: continueErrorOutput`, is a type with more than one
main output (If, Switch, Filter, Loop Over Items, Remove Duplicates, Compare Datasets), or has more
than one main output wired. Offline: files only.
"""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPORTS = ROOT / "n8n-workflows"
MULTI_OUTPUT_TYPES = {
    "n8n-nodes-base.if", "n8n-nodes-base.switch", "n8n-nodes-base.filter", "n8n-nodes-base.splitInBatches",
    "n8n-nodes-base.removeDuplicates", "n8n-nodes-base.compareDatasets",
}

# Exact file names only, each with its reason (owner, #332 Q1b, 20 Nov 2026).
EXEMPT = {
    "energygrid_invoice_delivery.workflow.json":
        "archived live (Q1b); remove the exemption if restored",
}

# n8n 3.0 removals (#332 slice C). Source: https://docs.n8n.io/changelog/v30-breaking-changes.md, read
# 15 Dec 2026. That page names nodes only; each type ID below is the node's `name` in n8n's source at tag
# n8n@2.48.5 (the version this instance runs), so a 2.x export carries exactly these IDs.
REMOVED_NODE_TYPES = frozenset(
    ["n8n-nodes-base." + name for name in (
        "function", "functionItem", "itemLists", "cron", "interval", "htmlExtract", "iCal", "moveBinaryData",
        "readBinaryFile", "readBinaryFiles", "writeBinaryFile", "readPDF", "workflowTrigger", "orbit",
        "openAi", "aiTransform",
    )]
    + ["@n8n/n8n-nodes-langchain." + name for name in (
        "code", "openAiAssistant", "lmOpenAi", "toolHttpRequest", "toolSerpApi", "manualChatTrigger",
        "memoryChatRetriever", "memoryMotorhead", "memoryZep", "documentBinaryInputLoader",
        "documentJsonInputLoader", "documentGithubLoader", "vectorStoreInMemoryInsert", "vectorStoreInMemoryLoad",
        "vectorStorePineconeInsert", "vectorStorePineconeLoad", "vectorStoreSupabaseInsert",
        "vectorStoreSupabaseLoad", "vectorStoreZep", "vectorStoreZepInsert", "vectorStoreZepLoad",
    )]
)
# Lowest typeVersion that 3.0 still runs as written. Gmail Trigger below 1.4 runs as 1.4 (a per-poll cap,
# sent-only, scheduled and draft mail skipped); Edit Image 1 and 1.1 and AI Agent 1 are removed.
MIN_TYPE_VERSIONS = {
    "n8n-nodes-base.gmailTrigger": 1.4,
    "n8n-nodes-base.editImage": 2,
    "@n8n/n8n-nodes-langchain.agent": 1.1,
}
# The 1.4 trigger reads at most maxResults emails per poll (1 to 50, default 10); the export states it so the
# per-workflow tests pin it.
GMAIL_MAX_RESULTS = range(1, 51)
# Removed expression helpers. $evaluateExpression still works inside {{ }} fields on 3.0, but no export uses
# it, so the guard keeps it out altogether.
REMOVED_HELPERS = ("$getPairedItem", "$evaluateExpression")
# 3.0 removes the Local File and URL sources; every repo export calls its sub-workflows from the database.
SUB_WORKFLOW_SOURCE = "database"


def workflow_exports():
    found = []
    for path in sorted(EXPORTS.rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("nodes"), list):
            found.append((path.relative_to(EXPORTS).as_posix(), data))
    return found


def multi_output_always_output_nodes(name, workflow):
    """Every node of one export with alwaysOutputData and more than one main output."""

    findings = []
    connections = workflow.get("connections") or {}
    for node in workflow["nodes"]:
        if node.get("alwaysOutputData") is not True:
            continue
        wired = len((connections.get(node.get("name")) or {}).get("main") or [])
        if node.get("onError") == "continueErrorOutput" or node.get("type") in MULTI_OUTPUT_TYPES or wired > 1:
            findings.append("%s: %s" % (name, node.get("name")))
    return findings


def n8n3_readiness_findings(name, workflow):
    """Every node of one export that n8n 3.0 removes, or runs differently from what the export says."""

    findings = []
    for node in workflow["nodes"]:
        label = "%s: %s" % (name, node.get("name"))
        node_type = node.get("type")
        version = node.get("typeVersion")
        params = node.get("parameters") or {}
        if node_type in REMOVED_NODE_TYPES:
            findings.append("%s: removed node type %s" % (label, node_type))
        if node_type in MIN_TYPE_VERSIONS:
            minimum = MIN_TYPE_VERSIONS[node_type]
            if isinstance(version, bool) or not isinstance(version, (int, float)) or version < minimum:
                findings.append("%s: typeVersion %r is below %s" % (label, version, minimum))
        if node_type == "n8n-nodes-base.gmailTrigger":
            limit = params.get("maxResults")
            if isinstance(limit, bool) or limit not in GMAIL_MAX_RESULTS:
                findings.append("%s: maxResults %r is not 1 to 50" % (label, limit))
        if node_type == "n8n-nodes-base.executeWorkflow" and params.get("source") != SUB_WORKFLOW_SOURCE:
            findings.append("%s: sub-workflow source %r is not database" % (label, params.get("source")))
        text = json.dumps(node)
        for helper in REMOVED_HELPERS:
            if helper in text:
                findings.append("%s: uses %s" % (label, helper))
    return findings


class N8n3ReadinessGuardTests(unittest.TestCase):
    """#332 slice C. Every export, archived ones included: none has an exemption."""

    def test_every_export_is_ready_for_n8n3(self):
        findings = []
        for name, workflow in workflow_exports():
            findings += n8n3_readiness_findings(name, workflow)
        self.assertEqual(findings, [], "see the n8n 3.0 breaking changes (#332)")

    def test_the_guard_catches_each_n8n3_break(self):
        # Mutation proof on the clean SIMBA intake export: its Gmail Trigger is 1.4 with maxResults 10, it calls
        # two sub-workflows from the database and has Code nodes. Each 3.0 break must be reported.
        workflow = json.loads((EXPORTS / "simba_invoice_intake.workflow.json").read_text(encoding="utf-8"))
        self.assertEqual(n8n3_readiness_findings("x", workflow), [])

        def changed(node_name, **fields):
            copy = json.loads(json.dumps(workflow))
            node = next(n for n in copy["nodes"] if n["name"] == node_name)
            for key, value in fields.items():
                target = node["parameters"] if key in ("maxResults", "source", "jsCode") else node
                if value is None:
                    target.pop(key)
                else:
                    target[key] = value
            return n8n3_readiness_findings("x", copy)

        trigger = "Watch Mailbox For SIMBA Emails"
        self.assertEqual(changed(trigger, typeVersion=1.2), ["x: %s: typeVersion 1.2 is below 1.4" % trigger])
        self.assertEqual(changed(trigger, typeVersion=1), ["x: %s: typeVersion 1 is below 1.4" % trigger])
        self.assertEqual(changed(trigger, typeVersion=None), ["x: %s: typeVersion None is below 1.4" % trigger])
        self.assertEqual(changed(trigger, maxResults=None), ["x: %s: maxResults None is not 1 to 50" % trigger])
        self.assertEqual(changed(trigger, maxResults=51), ["x: %s: maxResults 51 is not 1 to 50" % trigger])
        self.assertEqual(changed(trigger, maxResults=0), ["x: %s: maxResults 0 is not 1 to 50" % trigger])
        self.assertEqual(changed(trigger, maxResults="10"), ["x: %s: maxResults '10' is not 1 to 50" % trigger])
        self.assertEqual(changed(trigger, maxResults=True), ["x: %s: maxResults True is not 1 to 50" % trigger])
        self.assertEqual(changed(trigger, maxResults=50), [])

        code = "Choose Label"
        for removed in ("n8n-nodes-base.function", "n8n-nodes-base.cron", "@n8n/n8n-nodes-langchain.code"):
            self.assertEqual(changed(code, type=removed), ["x: %s: removed node type %s" % (code, removed)])
        self.assertEqual(changed(code, type="n8n-nodes-base.editImage", typeVersion=1.1),
                         ["x: %s: typeVersion 1.1 is below 2" % code])
        self.assertEqual(changed(code, type="n8n-nodes-base.editImage", typeVersion=2), [])
        self.assertEqual(changed(code, type="@n8n/n8n-nodes-langchain.agent", typeVersion=1),
                         ["x: %s: typeVersion 1 is below 1.1" % code])
        for helper in REMOVED_HELPERS:
            self.assertEqual(changed(code, jsCode="return [{ json: %s(0) }];" % helper),
                             ["x: %s: uses %s" % (code, helper)])

        call = "Send Review Alert"
        for source in ("localFile", "url", "parameter"):
            self.assertEqual(changed(call, source=source),
                             ["x: %s: sub-workflow source %r is not database" % (call, source)])
        self.assertEqual(changed(call, source=None), ["x: %s: sub-workflow source None is not database" % call])

    def test_the_removed_lists_are_well_formed(self):
        # A typo in a prefix would silently drop a whole family from the guard.
        self.assertEqual(len(REMOVED_NODE_TYPES), 37)
        for node_type in REMOVED_NODE_TYPES | set(MIN_TYPE_VERSIONS):
            self.assertRegex(node_type, r"^(n8n-nodes-base|@n8n/n8n-nodes-langchain)\.[a-zA-Z]+$")
        self.assertTrue(REMOVED_NODE_TYPES.isdisjoint(MIN_TYPE_VERSIONS))


class AlwaysOutputDataGuardTests(unittest.TestCase):
    def test_no_multi_output_node_has_always_output_data(self):
        findings = []
        for name, workflow in workflow_exports():
            if name not in EXEMPT:
                findings += multi_output_always_output_nodes(name, workflow)
        self.assertEqual(findings, [], "use onError: continueRegularOutput with alwaysOutputData (single output)")

    def test_exemptions_are_exact_files_with_a_reason(self):
        self.assertEqual(set(EXEMPT), {"energygrid_invoice_delivery.workflow.json"})
        for name, reason in EXEMPT.items():
            self.assertNotIn("*", name)
            self.assertNotIn("/", name)
            self.assertIn("remove the exemption if restored", reason)

    def test_the_guard_catches_each_multi_output_shape(self):
        # Mutation proof: a clean single-output read of the daily health export, turned multi-output in
        # each of the three ways, must be reported; the repo pattern itself must pass.
        workflow = json.loads((EXPORTS / "xb_daily_health.workflow.json").read_text(encoding="utf-8"))
        self.assertEqual(multi_output_always_output_nodes("x", workflow), [])

        def changed(mutate):
            copy = json.loads(json.dumps(workflow))
            node = next(n for n in copy["nodes"] if n["name"] == "Read Health Runs")
            self.assertEqual((node["onError"], node["alwaysOutputData"]), ("continueRegularOutput", True))
            mutate(copy, node)
            return multi_output_always_output_nodes("x", copy)

        self.assertEqual(changed(lambda w, n: n.update(onError="continueErrorOutput")), ["x: Read Health Runs"])
        self.assertEqual(changed(lambda w, n: n.update(type="n8n-nodes-base.if")), ["x: Read Health Runs"])
        self.assertEqual(changed(lambda w, n: w["connections"]["Read Health Runs"]["main"].append(
            [{"node": "Email Plan", "type": "main", "index": 0}])), ["x: Read Health Runs"])
        self.assertEqual(changed(lambda w, n: n.update(onError="continueErrorOutput", alwaysOutputData=False)), [])

    def test_the_exempt_export_is_the_known_case(self):
        # The archived invoice delivery export still holds the pattern; the guard sees it, the exemption hides it.
        # A stale exemption fails instead of skipping (#334 G2 L3): when the export is removed or no longer
        # holds the pattern, remove its EXEMPT entry in the same change.
        for name in EXEMPT:
            path = EXPORTS / name
            with self.subTest(name=name):
                self.assertTrue(path.is_file(), "%s is gone: remove its EXEMPT entry" % name)
                found = multi_output_always_output_nodes(name, json.loads(path.read_text(encoding="utf-8")))
                self.assertGreaterEqual(len(found), 1, "%s no longer needs the exemption: remove it" % name)


if __name__ == "__main__":
    unittest.main()
