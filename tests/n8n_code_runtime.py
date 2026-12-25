"""How n8n 3.6.4 really runs a Code step and a Crypto step, for the offline workflow tests (#244).

Read from n8n's own files in the 3.6.4 image, 24 Dec 2026:

- Code step (task runner, js-task-runner.js: getNativeVariables, buildContext, createVmExecutableCode): the code
  runs in its own JavaScript context. Beyond the language itself it gets only RUNNER_HELPERS, n8n's own names
  ($input, $, $json, helpers ...) and a `require` that refuses every module the instance does not allow. There is
  no URL, no fetch and no process, although plain Node has them.
- Crypto step (CryptoV1.node.js and CryptoV2.node.js, execute): when it hashes a file it hands on the item's JSON
  plus the hash, and leaves the file behind.

Test support only: nothing here imports, activates or runs an n8n workflow. When n8n is updated, check both again.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

# getNativeVariables() in n8n 3.6.4: everything a Code step has beyond the language itself.
RUNNER_HELPERS = (
    "Buffer", "setTimeout", "setInterval", "setImmediate", "clearTimeout", "clearInterval", "clearImmediate",
    "btoa", "atob", "TextDecoder", "TextDecoderStream", "TextEncoder", "TextEncoderStream", "FormData",
)

# Names plain Node or a browser has and an n8n Code step does not.
MISSING_NAMES = (
    "URL", "URLSearchParams", "URLPattern", "fetch", "Headers", "Request", "Response", "process", "crypto",
    "Crypto", "CryptoKey", "SubtleCrypto", "structuredClone", "queueMicrotask", "performance", "Blob", "File",
    "FileReader", "AbortController", "AbortSignal", "Event", "EventTarget", "CustomEvent", "MessageChannel",
    "MessagePort", "BroadcastChannel", "WebSocket", "XMLHttpRequest", "DOMParser", "DOMException",
    "ReadableStream", "WritableStream", "TransformStream", "CompressionStream", "DecompressionStream",
    "navigator", "localStorage", "sessionStorage", "window", "document", "self", "__dirname", "__filename",
)

# runCodeStep(code, scope, options): runs one Code step as n8n's task runner does.
#   scope    n8n's own names for this run ($input, $, $json, helpers)
#   options  now: a fixed Date.now(); reached: a Set that collects each MISSING_NAMES entry the code touches
#            (it then reads undefined, so a try/catch around it cannot hide the use)
RUNNER_JS = r"""
const RUNNER_HELPERS = """ + json.dumps(RUNNER_HELPERS) + r""";
const MISSING_NAMES = """ + json.dumps(MISSING_NAMES) + r""";
function runCodeStep(code, scope, options = {}) {
  const quiet = Object.fromEntries(['log', 'warn', 'error', 'info', 'debug'].map((name) => [name, () => {}]));
  const context = { __isExecutionContext: true, console: quiet,
    require: (name) => { throw new Error("Module '" + name + "' is disallowed"); } };
  for (const name of RUNNER_HELPERS) context[name] = globalThis[name];
  Object.assign(context, scope);
  if (options.reached) {
    for (const name of MISSING_NAMES) {
      Object.defineProperty(context, name, { configurable: true, get() { options.reached.add(name); return undefined; } });
    }
  }
  const setup = [
    'globalThis.global = globalThis', 'var module = { exports: {} }',
    ...(options.now ? ['Date.now = () => ' + Number(options.now)] : []),
    'Object.getPrototypeOf = () => ({})', 'Reflect.getPrototypeOf = () => ({})',
    'Object.defineProperty = () => ({})', 'Object.defineProperties = () => ({})',
    '[Object, Function, Array, String, Number, Boolean, RegExp, Error, TypeError, RangeError, SyntaxError, ReferenceError, '
      + 'Promise, Symbol, Map, Set, WeakMap, WeakSet, Date, JSON, Math, Reflect].forEach((c) => { try { Object.freeze(c); } catch {} })',
    'module.exports = async function VmCodeWrapper() {' + code + '\n}()',
  ].join('; ');
  const vm = require('vm');
  return vm.runInContext(setup, vm.createContext(context), { timeout: options.timeout || 30000 });
}
"""

_RUN_ONE_JS = RUNNER_JS + r"""
const fs = require('fs');
const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
(async () => {
  const results = [];
  for (const c of cases) {
    const input = c.input || [];
    const pick = (name) => {
      if (c.refs) {
        if (!(name in c.refs)) throw new Error('node not executed: ' + name);
        return c.refs[name];
      }
      return input;  // a rough run: every earlier step answers like the input
    };
    // As in n8n: asking whether a step ran is always fine, reading one that did not run is an error.
    const $ = (name) => ({ first: () => pick(name)[0], last: () => pick(name).at(-1), all: () => pick(name),
      get item() { return pick(name)[0]; }, isExecuted: !c.refs || name in c.refs });
    const reads = [];
    // The step's own file, watched: a step that reads it needs it on its own input.
    const own = input.map((item) => { const copy = { json: item.json };
      Object.defineProperty(copy, 'binary', { enumerable: true, get() { reads.push('binary'); return item.binary; } });
      return copy; });
    const reached = new Set();
    const helpers = { getBinaryDataBuffer: async (index, key) => {
      reads.push('binary');
      const file = input[index] && input[index].binary && input[index].binary[key];
      if (!file) throw new Error("This operation expects the node's input data to contain a binary file '" + key + "', but none was found");
      return Buffer.from(file.data, 'base64');
    } };
    const store = {};
    const scope = { $input: { all: () => own, first: () => own[0], last: () => own.at(-1), item: own[0] }, $, items: own,
      item: own[0], $json: own[0] ? own[0].json : {}, $itemIndex: 0, $runIndex: 0, helpers, $getWorkflowStaticData: () => store,
      $execution: { id: '1', mode: 'trigger' }, $workflow: { id: 'w', name: 'w' },
      $prevNode: { name: c.previous || 'Previous Step', outputIndex: 0, runIndex: 0 } };
    let result;
    try {
      const output = await runCodeStep(c.code, scope, c.watch ? { reached, timeout: 5000 } : {});
      result = { ok: true, output };
    } catch (error) {
      result = { ok: false, error: String(error && error.message || error), kind: error && error.name };
    }
    results.push({ ...result, reached: [...reached], reads_own_file: reads.length > 0 });
  }
  process.stdout.write(JSON.stringify(results));
})();
"""


def run_code_steps(cases: list[dict]) -> list[dict]:
    """Runs Code steps as n8n does. Each case: code, input (items), refs (step name -> items), previous (step name), watch.

    A result holds ok, output or error, reached (missing names touched, with watch) and reads_own_file.
    """
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required: these tests run the committed Code steps and may not be skipped")
    with tempfile.TemporaryDirectory() as temp:
        script = Path(temp) / "run.js"
        script.write_text(_RUN_ONE_JS, encoding="utf-8")
        cases_path = Path(temp) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        done = subprocess.run([node, str(script), str(cases_path)], capture_output=True, encoding="utf-8",
                              timeout=120, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-2000:])
    return json.loads(done.stdout)


def hashes_a_file(node: dict) -> bool:
    params = node.get("parameters") or {}
    return (node.get("type") == "n8n-nodes-base.crypto" and params.get("action", "hash") in ("hash", "hmac")
            and params.get("binaryData") is True)


def crypto_step_output(node: dict, item: dict) -> dict:
    """What n8n's Crypto step hands on after hashing a file: the JSON plus the hash, and no file."""
    params = node["parameters"]
    assert hashes_a_file(node) and params.get("action", "hash") == "hash", node.get("name")
    data = base64.b64decode(item["binary"][params["binaryPropertyName"]]["data"])
    digest = hashlib.new(params["type"].lower(), data)
    value = digest.hexdigest() if params["encoding"] == "hex" else base64.b64encode(digest.digest()).decode("ascii")
    return {"json": {**item["json"], params["dataPropertyName"]: value}}


def next_steps(workflow: dict, name: str, output: int = 0) -> list[str]:
    outputs = ((workflow.get("connections") or {}).get(name) or {}).get("main") or []
    return [link["node"] for link in (outputs[output] or [])] if output < len(outputs) else []


def code_only(source: str) -> str:
    """The JavaScript without its comments, quoted text and regular expressions (code inside ${ } stays)."""
    out: list[str] = []
    stack: list[int] = []  # open ${ } of template strings, each with its own brace count
    i, size, last = 0, len(source), ""

    def template(pos: int) -> int:
        while pos < size:
            if source[pos] == "\\":
                pos += 2
            elif source[pos] == "`":
                return pos + 1
            elif source.startswith("${", pos):
                stack.append(0)
                out.append(" (")
                return pos + 2
            else:
                pos += 1
        return pos

    while i < size:
        char = source[i]
        if source.startswith("//", i):
            end = source.find("\n", i)
            i = size if end < 0 else end
            continue
        if source.startswith("/*", i):
            i = source.index("*/", i) + 2
            out.append(" ")
            continue
        if char in "'\"":
            i += 1
            while source[i] != char:
                i += 2 if source[i] == "\\" else 1
            i, last = i + 1, "'"
            out.append("''")
            continue
        if char == "`":
            i, last = template(i + 1), "'"
            out.append("''")
            continue
        if char == "/":
            word = "".join(out[-12:]).rstrip().split(" ")[-1].split("\n")[-1]
            if last == "" or last in "(,=:[!&|?{};+-*%<>~^" or word.endswith(("return", "typeof", "case", "=>")):
                i += 1
                in_class = False
                while source[i] != "/" or in_class:
                    in_class = {"[": True, "]": False}.get(source[i], in_class)
                    i += 2 if source[i] == "\\" else 1
                i, last = i + 1, "'"
                out.append("''")
                continue
        if stack and char == "{":
            stack[-1] += 1
        elif stack and char == "}":
            if stack[-1] == 0:
                stack.pop()
                out.append(") ")
                i, last = template(i + 1), "'"
                continue
            stack[-1] -= 1
        out.append(char)
        if not char.isspace():
            last = char
        i += 1
    return "".join(out)


def nearest_output(workflow: dict, step: str, earlier: str) -> int | None:
    """Which output of `earlier` n8n reads for `$('earlier').first()` (or .last(), .all()) written in `step`.

    n8n 3.6.4, Workflow.getNodeConnectionIndexes: with no output number given, it walks back from the step, nearest
    connection first, and takes the output it meets. That can be the error output, which is empty on a good run.
    """
    sources: dict[str, dict[int, list[tuple[str, int]]]] = {}
    for source, kinds in workflow["connections"].items():
        for output, targets in enumerate(kinds.get("main") or []):
            for target in targets or []:
                sources.setdefault(target["node"], {}).setdefault(target["index"], []).append((source, output))
    seen: set[str] = set()
    queue = [step]
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        for index in sorted(sources.get(current, {})):
            for source, output in sources[current][index]:
                if source == earlier:
                    return output
                if source not in seen:
                    queue.append(source)
    return None


def outputs_leading_to(workflow: dict, earlier: str, step: str) -> list[int]:
    """The outputs of `earlier` from which `step` is reached for the same email (a loop step ends the walk)."""
    kinds = {node["name"]: node["type"] for node in workflow["nodes"]}
    connections = workflow["connections"]
    found = []
    for output, targets in enumerate(connections.get(earlier, {}).get("main") or []):
        seen: set[str] = set()
        queue = [target["node"] for target in targets or []]
        while queue:
            current = queue.pop()
            if current == step:
                found.append(output)
                break
            if current in seen or current == earlier or kinds[current] == "n8n-nodes-base.splitInBatches":
                continue
            seen.add(current)
            queue += [target["node"] for row in connections.get(current, {}).get("main") or [] for target in row or []]
    return found
