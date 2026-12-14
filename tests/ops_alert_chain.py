"""Offline send chain for the callers of XB Ops Alert Email (#117 email tables E3a). Not a test module.

Runs the committed Code nodes in order, the way n8n hands data between them on the real path:
caller `Validate Alert Event` -> the call node's mapping (system pinned) -> sender `Validate Alert Request` ->
`Decide Fold Or Send` (an empty alert log, so the email is sent) -> `Render Email`. The MIME message Render Email
builds for the Gmail API is decoded, so a test sees the exact subject, text part and HTML part. Nothing is sent and
no n8n instance is contacted. It also evaluates a caller's committed "Email Was Handled" / "Email Send Failed"
conditions for a sender answer, so a test can follow which Respond node answers the VM.
"""

import base64
import email
import email.policy
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
# 14 Dec 2026 10:05:00 SGT: a fixed clock for Decide Fold Or Send and the mail Date header.
NOW_MS = 1797213900000

HARNESS = r"""
const fs = require('fs');
const [callerPath, senderPath, casesPath, system, nowMs] = process.argv.slice(2);
const nodeOf = (path, name) => JSON.parse(fs.readFileSync(path, 'utf8')).nodes.find((n) => n.name === name);
const run = (code, $input, $) => new Function('$input', '$', code)($input, $);
const callerCode = nodeOf(callerPath, 'Validate Alert Event').parameters.jsCode;
const senderCode = (name) => nodeOf(senderPath, name).parameters.jsCode;
const condition = (name) => {
  const expr = nodeOf(callerPath, name).parameters.conditions.conditions[0].leftValue;
  return new Function('$json', 'return (' + expr.replace(/^=\{\{/, '').replace(/\}\}$/, '') + ');');
};
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
Date.now = () => Number(nowMs);
const results = cases.map((c) => {
  try {
    if (c.route !== undefined) {
      const answer = { ok: c.route !== 'send_failed', outcome: c.route, code: '' };
      return { ok: true, handled: condition('Email Was Handled')(answer), failed: condition('Email Send Failed')(answer) };
    }
    const out = run(callerCode, { all: () => [{ json: { body: c.body, headers: { 'x-xb-alert-token': 'FAKE-SECRET' } } }] });
    if (out.length !== 1 || out[0].json.valid !== true) return { ok: true, out, sub: null, mail: null };
    const j = out[0].json;
    // `report_patch` changes report fields on the way to the sender (a refusal test); otherwise it is passed as mapped.
    const report = c.report_patch ? { ...j.report, ...c.report_patch } : j.report;
    const call = { system, severity: j.severity, key: j.key, short: j.short, lines: j.lines, report };
    const sub = run(senderCode('Validate Alert Request'), { all: () => [{ json: call }] });
    if (sub[0].json.valid !== true) return { ok: true, out, sub, mail: null };
    const ref = (nodes) => (name) => {
      if (!(name in nodes)) throw new Error('unexpected node reference: ' + name);
      return { first: () => ({ json: nodes[name] }) };
    };
    const decide = run(senderCode('Decide Fold Or Send'), { all: () => [{ json: {} }] },
      ref({ 'Validate Alert Request': sub[0].json }));
    const render = run(senderCode('Render Email'), { all: () => [{ json: {} }] },
      ref({ 'Decide Fold Or Send': decide[0].json }));
    return { ok: true, out, sub, decide: decide[0].json, render_code: render[0].json.render_code, raw: render[0].json.raw };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  }
});
process.stdout.write(JSON.stringify(results));
"""


def _decode(raw):
    """The subject, text part and HTML part of the base64url MIME message Render Email built."""
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)
    # MIME lines end in CRLF; the tests compare the text with "\n" line ends.
    parts = {part.get_content_type(): part.get_content().replace("\r\n", "\n")
             for part in message.walk() if not part.is_multipart()}
    return {"subject": str(message["Subject"]), "text": parts.get("text/plain", ""), "html": parts.get("text/html", "")}


def run_chain(caller, system, cases):
    """Run each case through the chain. A case is {"body": ...} (optionally "report_patch": {...}) or {"route": outcome}."""
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("a Node runtime is required")
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "chain.js"
        harness.write_text(HARNESS, encoding="utf-8")
        cases_path = Path(tmp) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        done = subprocess.run([node, str(harness), str(caller), str(SENDER), str(cases_path), system, str(NOW_MS)],
                              capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise RuntimeError(done.stderr)
    results = json.loads(done.stdout)
    for result in results:
        if result.get("raw"):
            result["mail"] = _decode(result["raw"])
    return results


def send(caller, system, bodies):
    """Shorthand: run event bodies through the chain."""
    return run_chain(caller, system, [{"body": body} for body in bodies])


def routes(caller, system, outcomes):
    """{outcome: (handled, send_failed)} from the caller's committed conditions."""
    results = run_chain(caller, system, [{"route": outcome} for outcome in outcomes])
    return {outcome: (r["handled"], r["failed"]) for outcome, r in zip(outcomes, results)}
