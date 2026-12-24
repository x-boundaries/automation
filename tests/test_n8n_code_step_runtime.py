"""Every n8n export's steps, tested the way n8n 3.6.4 really runs them (#244). Offline: files only.

The SIMBA and Town Council trials of 24 Dec 2026 failed on two things the offline tests could not see, because
plain Node is more generous than n8n:

- a Code step used URL, which n8n's Code steps do not have (CodeStepHelperTests);
- the Crypto step hands on a file's hash and leaves the file behind, so the next step had no PDF
  (FileAfterHashTests).

The proof run in a separate n8n 3.6.4 then found a third: $('Step').first() reads the output of that step wired
nearest to the asking step, so a step also wired to its error output reads that empty output on a good run
(EarlierStepOutputTests).

tests/n8n_code_runtime.py holds the model of all three and says where in n8n it was read.
"""

import base64
import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import n8n_code_runtime as runtime  # noqa: E402

EXPORTS = ROOT / "n8n-workflows"
CODE = "n8n-nodes-base.code"

# `require` works only for a module the instance allows (NODE_FUNCTION_ALLOW_BUILTIN). Exact steps, exact module.
REQUIRE_ALLOWED = {
    ("member_forms_gateway_ingest.workflow.json", "Canonicalize source page"): "crypto",
    ("member_welcome_email_outbox.workflow.json", "Validate claimed welcome message"): "crypto",
}

# Hash steps whose next step still expects the file. Exact steps, each with its reason.
FILE_LOST_KNOWN = {
    ("energygrid_drive_upload.workflow.json", "Hash PDF SHA256"):
        "EnergyGrid files ship in their own pull request; keep the PDF for Hash PDF MD5 there, then remove this line",
}

# Steps that take a file from their own input, by type: the parameter that must hold the value to make it so.
FILE_READERS = {
    "n8n-nodes-base.extractFromFile": lambda p: True,
    "n8n-nodes-base.crypto": lambda p: p.get("binaryData") is True,
    "n8n-nodes-base.httpRequest": lambda p: p.get("contentType") == "binaryData",
}

# Steps that hand on their input item and never make a file, so a file lost before them is still lost after them.
PASS_ON = {"n8n-nodes-base." + kind for kind in ("if", "switch", "filter", "noOp", "limit", "set")}

PDF = {"data": base64.b64encode(b"%PDF-1.7\n% made-up file\n" + b"0" * 2048 + b"\n%%EOF\n").decode("ascii"),
       "mimeType": "application/pdf", "fileName": "made-up.pdf", "fileExtension": "pdf"}


def load(name):
    return json.loads((EXPORTS / name).read_text(encoding="utf-8"))


def exports():
    found = []
    for path in sorted(EXPORTS.rglob("*.json")):
        name = path.relative_to(EXPORTS).as_posix()
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("nodes"), list):
            found.append((name, data))
    return found


def by_name(workflow):
    return {node["name"]: node for node in workflow["nodes"]}


def missing_names_in(source):
    """Names n8n's Code steps do not have, used as code (not in a comment, a text or a pattern)."""
    code = runtime.code_only(source)
    found = []
    for name in runtime.MISSING_NAMES + ("require",):
        used = re.search(r"(?:(?<![\w$.])|(?<=\.\.\.))" + name + r"(?![\w$])(?!\s*:[^:])", code)
        declared = re.search(r"\b(?:const|let|var|function|class)\s+" + name + r"(?![\w$])", code)
        if used and not declared:
            found.append(name)
    return found


def code_findings(name, workflow):
    findings = []
    for node in workflow["nodes"]:
        if node["type"] == CODE:
            for missing in missing_names_in(node["parameters"]["jsCode"]):
                if missing == "require" and (name, node["name"]) in REQUIRE_ALLOWED:
                    continue
                findings.append("%s: %s uses %s" % (name, node["name"], missing))
    return findings


def rough_run_findings(steps):
    """Runs each step once on a nearly empty item. Its own complaint about that item is fine; a missing name is not."""
    item = {"json": {"id": "18f0a1b2c3d4e5f6", "url": "https://example.com/a.pdf"}, "binary": {"data": PDF}}
    results = runtime.run_code_steps([{"code": node["parameters"]["jsCode"], "input": [item], "watch": True}
                                      for _name, node in steps])
    findings = []
    for (name, node), result in zip(steps, results):
        label = "%s: %s" % (name, node["name"])
        findings += ["%s reached %s" % (label, missing) for missing in result["reached"]]
        if result["ok"]:
            continue
        refused = re.search(r"Module '(\w+)' is disallowed", result["error"])
        if refused and REQUIRE_ALLOWED.get((name, node["name"])) == refused.group(1):
            continue
        if refused or result["kind"] in ("ReferenceError", "SyntaxError"):
            findings.append("%s: %s" % (label, result["error"]))
    return findings


def lost_file_findings(name, workflow):
    """Each step after a file hash, directly or behind steps that only pass the item on, that still takes the file
    from its own input."""
    nodes = by_name(workflow)
    findings = []
    for node in workflow["nodes"]:
        if not runtime.hashes_a_file(node):
            continue
        hashed = runtime.crypto_step_output(node, {"json": {}, "binary": {node["parameters"]["binaryPropertyName"]: PDF}})
        seen, queue = set(), runtime.next_steps(workflow, node["name"])
        while queue:
            follower = queue.pop(0)
            if follower in seen:
                continue
            seen.add(follower)
            step = nodes[follower]
            if step["type"] in PASS_ON:
                for output in range(len(workflow["connections"].get(follower, {}).get("main") or [])):
                    queue += runtime.next_steps(workflow, follower, output)
                continue
            if step["type"] == CODE:
                (result,) = runtime.run_code_steps([{"code": step["parameters"]["jsCode"], "input": [hashed]}])
                reads = result["reads_own_file"]
            else:
                reads = step["type"] in FILE_READERS and FILE_READERS[step["type"]](step["parameters"])
            if reads:
                findings.append((name, node["name"], follower))
    return findings


class CodeStepHelperTests(unittest.TestCase):
    def test_no_export_uses_a_name_n8n_does_not_have(self):
        findings = []
        for name, workflow in exports():
            findings += code_findings(name, workflow)
        self.assertEqual(findings, [], "n8n's Code steps have only " + ", ".join(runtime.RUNNER_HELPERS))

    def test_every_code_step_runs_with_only_what_n8n_gives(self):
        steps = [(name, node) for name, workflow in exports() for node in workflow["nodes"] if node["type"] == CODE]
        self.assertGreater(len(steps), 150)
        self.assertEqual(rough_run_findings(steps), [])

    def test_the_guard_sees_a_missing_name_and_only_that(self):
        for source, expected in (
            ("try { return new URL($json.url); } catch (error) { return []; }", ["URL"]),
            ("const x = `${new URL(a)}`; return x;", ["URL"]),
            ("return [...fetch(a)];", ["fetch"]),
            ("const crypto = require('crypto'); return crypto.createHash('md5');", ["require"]),
            ("return a / 2 / process.uptime();", ["process"]),
            ("// new URL(a)\n/* fetch */ return 'URL' + \"fetch\" + `process` + /URL/.test(a);", []),
            ("return { URL: 1, x: item.URL, y: $('Fetch URL').first() };", []),
            ("function fetch() { return 1; } return fetch();", []),
        ):
            with self.subTest(source=source):
                self.assertEqual(missing_names_in(source), expected)

        def step(source):
            return ("x", {"name": "S", "type": CODE, "parameters": {"jsCode": source}})
        self.assertEqual(rough_run_findings([step("try { return new URL($json.url); } catch (error) { return []; }")]),
                         ["x: S reached URL"])
        self.assertEqual(rough_run_findings([step("return somethingNobodyDefined;")]),
                         ["x: S: somethingNobodyDefined is not defined"])
        self.assertEqual(rough_run_findings([step("return [{ json: { a: Buffer.from('a').length } }];")]), [])

    def test_the_model_has_exactly_n8ns_helpers(self):
        names = runtime.RUNNER_HELPERS + runtime.MISSING_NAMES
        code = "return [%s];" % ", ".join("typeof %s !== 'undefined'" % name for name in names)
        (result,) = runtime.run_code_steps([{"code": code, "input": [{"json": {}}]}])
        self.assertEqual(result["output"], [True] * len(runtime.RUNNER_HELPERS) + [False] * len(runtime.MISSING_NAMES))

    def test_the_require_exceptions_are_still_needed(self):
        for (name, step), module in REQUIRE_ALLOWED.items():
            self.assertIn("require('%s')" % module, by_name(load(name))[step]["parameters"]["jsCode"], (name, step))


class FileAfterHashTests(unittest.TestCase):
    def test_no_step_expects_the_file_from_a_hash_step(self):
        findings = []
        for name, workflow in exports():
            findings += [f for f in lost_file_findings(name, workflow) if f[:2] not in FILE_LOST_KNOWN]
        self.assertEqual(findings, [], "the Crypto step leaves the file behind: take it from the step before the hash")

    def test_the_known_exception_is_still_needed(self):
        for (name, step), reason in FILE_LOST_KNOWN.items():
            self.assertIn("own pull request", reason)
            self.assertIn((name, step), [f[:2] for f in lost_file_findings(name, load(name))],
                          "%s: %s no longer loses its file: remove the exception" % (name, step))

    # The step that gets the file, the first step that needs it with its hash, and the JSON of earlier steps.
    CHAINS = {
        "simba_invoice_intake.workflow.json": ("Download Invoice PDF", "data", "Check Downloaded PDF", {}),
        "town_council_notice_intake.workflow.json": (
            "Turn Attachment Into File", "data", "Check Notice PDF",
            {"Read And Classify Notice Email": {"month": "2026-10", "review_reasons": [], "gmail_message_id": "18f0a1b2c3d4e5f6"}}),
        "consignment_invoice_check.workflow.json": ("Invoice To File", "invoice", "Read Invoice Text", {}),
    }

    def through_the_hash(self, name, workflow, files):
        """One loop run per file, up to the step that needs it: returns that step's input item for the last one."""
        source, key, target, earlier = self.CHAINS[name]
        nodes = by_name(workflow)
        refs = {step: [{"json": data}] for step, data in earlier.items()}
        for index, file in enumerate(files):
            item = {"json": {"run": index}, "binary": {key: file}}
            refs[source] = [item]
            (step,) = runtime.next_steps(workflow, source)
            while step != target:
                if nodes[step]["type"] == CODE:
                    (result,) = runtime.run_code_steps([{"code": nodes[step]["parameters"]["jsCode"], "input": [item],
                                                         "refs": refs}])
                    self.assertTrue(result["ok"], result)
                    (item,) = result["output"]
                else:
                    item = runtime.crypto_step_output(nodes[step], item)
                refs[step] = [item]
                (step,) = runtime.next_steps(workflow, step)
        return item, refs

    def test_the_pdf_arrives_together_with_its_fingerprint(self):
        other = dict(PDF, data=base64.b64encode(b"%PDF-1.7\nanother made-up file\n").decode("ascii"))
        for name, (_source, key, target, _earlier) in self.CHAINS.items():
            with self.subTest(name):
                workflow = load(name)
                item, refs = self.through_the_hash(name, workflow, [other, PDF])
                self.assertEqual((item.get("binary") or {}).get(key), PDF, "the PDF of this email, not of the one before")
                self.assertEqual(item["json"]["run"], 1)
                (hash_step,) = [node for node in workflow["nodes"] if runtime.hashes_a_file(node)]
                field = hash_step["parameters"]["dataPropertyName"]
                self.assertEqual(item["json"][field], runtime.crypto_step_output(
                    hash_step, {"json": {}, "binary": {key: PDF}})["json"][field])
                step = by_name(workflow)[target]
                if step["type"] == CODE:
                    (result,) = runtime.run_code_steps([{"code": step["parameters"]["jsCode"], "input": [item], "refs": refs}])
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result["output"][0]["binary"][key], PDF)

    def test_a_missing_file_or_fingerprint_is_an_error_not_a_pass(self):
        for name, (source, key, _target, _earlier) in self.CHAINS.items():
            workflow = load(name)
            hash_step = next(node["name"] for node in workflow["nodes"] if runtime.hashes_a_file(node))
            (keep,) = runtime.next_steps(workflow, hash_step)
            code = by_name(workflow)[keep]["parameters"]["jsCode"]
            good = {"json": {by_name(workflow)[hash_step]["parameters"]["dataPropertyName"]: "a" * 64}}
            for label, hashed, before in (("no file", good, {"json": {}}),
                                          ("no fingerprint", {"json": {}}, {"json": {}, "binary": {key: PDF}})):
                with self.subTest(name=name, case=label):
                    (result,) = runtime.run_code_steps([{"code": code, "input": [hashed], "refs": {source: [before]}}])
                    self.assertFalse(result["ok"], result)

    def test_the_guard_sees_a_lost_file(self):
        # Mutation proof: the hash step wired straight to the step that needs the file, as it was on 24 Dec 2026.
        for name, (_source, _key, target, _earlier) in self.CHAINS.items():
            workflow = copy.deepcopy(load(name))
            hash_step = next(node["name"] for node in workflow["nodes"] if runtime.hashes_a_file(node))
            self.assertEqual(lost_file_findings(name, workflow), [])
            workflow["connections"][hash_step]["main"][0][0]["node"] = target
            self.assertEqual(lost_file_findings(name, workflow), [(name, hash_step, target)])

    def test_the_guard_sees_a_file_lost_behind_an_if_step(self):
        # The hash step, then If steps that only pass the item on, then the step that needs the file.
        for name, (_source, _key, target, _earlier) in self.CHAINS.items():
            for output in (0, 1):
                with self.subTest(name=name, if_output=output):
                    workflow = copy.deepcopy(load(name))
                    hash_step = next(node["name"] for node in workflow["nodes"] if runtime.hashes_a_file(node))
                    for step in ("First If", "Second If"):
                        workflow["nodes"].append({"name": step, "type": "n8n-nodes-base.if", "parameters": {}})
                    links = workflow["connections"]
                    links[hash_step]["main"][0][0]["node"] = "First If"
                    # The second If can also lead back to the first: the walk must end.
                    links["First If"] = {"main": [[{"node": "Second If", "type": "main", "index": 0}], []]}
                    to_target = [{"node": target, "type": "main", "index": 0}]
                    back = [{"node": "First If", "type": "main", "index": 0}]
                    links["Second If"] = {"main": [to_target, back] if output == 0 else [back, to_target]}
                    self.assertEqual(lost_file_findings(name, workflow), [(name, hash_step, target)])

    def test_the_guard_stops_where_the_file_is_put_back(self):
        # An If step in front of the step that puts the file back loses nothing.
        for name in self.CHAINS:
            with self.subTest(name):
                workflow = copy.deepcopy(load(name))
                hash_step = next(node["name"] for node in workflow["nodes"] if runtime.hashes_a_file(node))
                (keep,) = runtime.next_steps(workflow, hash_step)
                workflow["nodes"].append({"name": "An If", "type": "n8n-nodes-base.if", "parameters": {}})
                workflow["connections"][hash_step]["main"][0][0]["node"] = "An If"
                workflow["connections"]["An If"] = {"main": [[{"node": keep, "type": "main", "index": 0}], []]}
                self.assertEqual(lost_file_findings(name, workflow), [])


# $('Step').first(), .last() or .all() with no output number, in a Code step or an expression.
EARLIER_STEP = re.compile(r"""\$\(\s*(['"])((?:(?!\1).)+)\1\s*\)\s*\.\s*(?:first|last|all)\(\s*\)""")


def texts_in(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for inner in value.values() if isinstance(value, dict) else value:
            yield from texts_in(inner)


def unclear_output_findings(name, workflow):
    """Reads of an earlier step that reach the asking step from several of its outputs, with no output named."""
    found = set()
    for node in workflow["nodes"]:
        if node["type"] == "n8n-nodes-base.stickyNote":
            continue
        for text in texts_in(node.get("parameters", {})):
            for match in EARLIER_STEP.finditer(text):
                if len(runtime.outputs_leading_to(workflow, match[2], node["name"])) > 1:
                    output = runtime.nearest_output(workflow, node["name"], match[2])
                    found.add((name, node["name"], match[2], f"n8n reads output {output}"))
    return sorted(found)


class EarlierStepOutputTests(unittest.TestCase):
    CASE = ("town_council_notice_intake.workflow.json", "Verify Stored File", "Upload File Bytes")

    def test_no_step_leaves_the_output_to_n8n_when_several_lead_to_it(self):
        found = []
        for name, workflow in exports():
            found += unclear_output_findings(name, workflow)
        self.assertEqual(found, [], "name the output: $('Step').first(0) is the normal one")

    def test_the_guard_sees_the_error_output_being_read(self):
        # Mutation proof: the Town Council read-back check as it was; n8n read the upload step's error output (1).
        name, step, earlier = self.CASE
        workflow = load(name)
        code = by_name(workflow)[step]["parameters"]
        self.assertIn(f"$('{earlier}').first(0)", code["jsCode"])
        code["jsCode"] = code["jsCode"].replace(f"$('{earlier}').first(0)", f"$('{earlier}').first()")
        self.assertEqual(unclear_output_findings(name, workflow), [(name, step, earlier, "n8n reads output 1")])


if __name__ == "__main__":
    unittest.main()
