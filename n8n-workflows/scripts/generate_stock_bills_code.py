"""Copy the shared stock bill code into the n8n Code nodes that use it (#197 row 24).

Source of truth: n8n-workflows/shared/xb_stock_bills.js, plus two blocks that belong to others and are only copied:
"decimal" of xb_bill_reader.js (exact amounts) and "hash" of xb_ap_approvals.js. Each source holds named blocks between
`// ==== BEGIN <file> block "<name>" ...` and `// ==== END <file> block "<name>" ====` lines. Each target Code node
below carries the same marker lines; this script replaces what sits between them with the source block, so the
workflows run exactly the reviewed code.

Usage (from the repository root):
    python n8n-workflows/scripts/generate_stock_bills_code.py           rewrite the workflow files
    python n8n-workflows/scripts/generate_stock_bills_code.py --check   exit 1 if any copy differs (CI drift check)

Offline only: it reads and writes files in this repository and nothing else.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "n8n-workflows" / "shared"
DECIMAL = ("xb_bill_reader.js", "decimal")
HASH = ("xb_ap_approvals.js", "hash")
BILLS, FIND, COMPARE, PLAN, QUEUE = (("xb_stock_bills.js", name) for name in ("bills", "find", "compare", "plan", "queue"))
# workflow file -> {Code node name: [(shared file, block name), in the order they appear in the node]}
TARGETS = {
    "stock_bill_drafts.workflow.json": {
        "Plan Reading": [DECIMAL, HASH, BILLS, FIND],
        "Keep What Was Read": [DECIMAL, HASH, BILLS, FIND],
        "Plan Rows": [DECIMAL, HASH, BILLS, FIND],
        "Place Bills In Rows": [DECIMAL, HASH, BILLS, FIND],
        "Check Rows Written": [DECIMAL, BILLS],
    },
    "stock_bill_check.workflow.json": {
        "Plan Check": [DECIMAL, HASH, BILLS, COMPARE],
        "Compare Bills": [DECIMAL, HASH, BILLS, COMPARE, PLAN],
        "Pick Queue Files": [DECIMAL, HASH, BILLS, QUEUE],
        "Plan Hand-Over": [DECIMAL, HASH, BILLS, QUEUE],
        "Build Sheet Update": [DECIMAL, BILLS],
        "Check Rows Written": [DECIMAL, BILLS],
    },
}


def block_re(file_name):
    name = re.escape(file_name)
    return re.compile(r'^// ==== BEGIN ' + name + r' block "(?P<name>[a-z-]+)".*?^// ==== END ' + name + r' block "(?P=name)" ====$',
                      re.MULTILINE | re.DOTALL)


def source_blocks():
    """{(shared file, block name): block text including its two marker lines}."""
    wanted = {block for nodes in TARGETS.values() for blocks in nodes.values() for block in blocks}
    found = {}
    for file_name in {name for name, _ in wanted}:
        for m in block_re(file_name).finditer((SHARED / file_name).read_text(encoding="utf-8")):
            found[(file_name, m.group("name"))] = m.group(0)
    missing = sorted(wanted - set(found))
    if missing:
        raise ValueError("no such shared block: %s" % missing)
    return found


def apply_blocks(code, names, blocks):
    """Return `code` with each named block replaced by its source. Raises if a marker is missing, extra or doubled."""
    for file_name in {name for name, _ in names} | {name for name, _ in blocks}:
        there = [m.group("name") for m in block_re(file_name).finditer(code)]
        if there != [name for source, name in names if source == file_name]:
            raise ValueError("blocks of %s in the node are %s" % (file_name, there))
    for file_name, block in names:
        m = next(m for m in block_re(file_name).finditer(code) if m.group("name") == block)
        code = code[: m.start()] + blocks[(file_name, block)] + code[m.end():]
    return code


def render_workflow(path, nodes, blocks):
    """(current text, generated text) of one workflow file."""
    current = path.read_text(encoding="utf-8")
    workflow = json.loads(current)
    by_name = {node["name"]: node for node in workflow["nodes"]}
    for node_name, names in nodes.items():
        node = by_name.get(node_name)
        if node is None or node["type"] != "n8n-nodes-base.code":
            raise ValueError("%s: no Code node named %s" % (path.name, node_name))
        node["parameters"]["jsCode"] = apply_blocks(node["parameters"]["jsCode"], names, blocks)
    return current, json.dumps(workflow, indent=2, ensure_ascii=False) + "\n"


def main(argv):
    check = argv[1:] == ["--check"]
    if argv[1:] not in ([], ["--check"]):
        print("usage: generate_stock_bills_code.py [--check]")
        return 2
    blocks = source_blocks()
    drifted = []
    for file_name, nodes in TARGETS.items():
        path = ROOT / "n8n-workflows" / file_name
        current, generated = render_workflow(path, nodes, blocks)
        if current != generated:
            drifted.append(file_name)
            if not check:
                path.write_text(generated, encoding="utf-8")
    if check and drifted:
        print("Out of date (run python n8n-workflows/scripts/generate_stock_bills_code.py): " + ", ".join(drifted))
        return 1
    print(("Up to date: " if check else "Written: ") + ", ".join(drifted or list(TARGETS)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
