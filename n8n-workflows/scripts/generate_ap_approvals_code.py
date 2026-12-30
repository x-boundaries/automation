"""Copy the shared AP approval helpers into the n8n Code nodes that use them (#117 G1-AP1).

Source of truth: n8n-workflows/shared/xb_ap_approvals.js. It holds named blocks between
`// ==== BEGIN xb_ap_approvals.js block "<name>" ...` and `// ==== END xb_ap_approvals.js block "<name>" ====`
lines. Each target Code node below carries the same marker lines; this script replaces what sits between
them with the source block, so every AP approval workflow runs exactly the reviewed code.

Usage (from the repository root):
    python n8n-workflows/scripts/generate_ap_approvals_code.py           rewrite the workflow files
    python n8n-workflows/scripts/generate_ap_approvals_code.py --check   exit 1 if any copy differs (CI drift check)

Offline only: it reads and writes files in this repository and nothing else.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "n8n-workflows" / "shared" / "xb_ap_approvals.js"
# workflow file -> {Code node name: [block names, in the order they appear in the node]}
TARGETS = {
    "ap_approvals_add_row.workflow.json": {
        "Validate Row Request": ["sheet", "long-number", "hash", "supplier"],
        "Find Existing Row": ["sheet", "supplier"],
        "Compare Pending File": ["hash"],
    },
    "ap_approvals_save_queue_file.workflow.json": {
        "Validate Save Request": ["hash"],
    },
    "ap_approvals_sync.workflow.json": {
        "Plan Sync": ["sheet", "supplier"],
        "Decide Changes": ["sheet", "long-number", "hash", "supplier"],
        "Check Sheet Updated": ["sheet"],
    },
    "ap_approvals_daily_notices.workflow.json": {
        "Build Daily Notices": ["sheet", "long-number", "supplier", "notice"],
    },
    # The supplier table's Lists tab (#197 v2).
    "ap_approvals_refresh_lists.workflow.json": {
        "Build Lists Update": ["sheet", "hash", "supplier"],
    },
    # The item sheet reader (docs/item_sheet_reader.md) signs its rows file with the same SHA-256.
    "item_sheet_reader.workflow.json": {
        "Build Rows File": ["hash"],
    },
    # The sender checks each daily notice by rebuilding it with the same "notice" block (email tables E4).
    "accounts_notice_email.workflow.json": {
        "Validate Notice Request": ["notice"],
    },
}
BLOCK_RE = re.compile(
    r'^// ==== BEGIN xb_ap_approvals\.js block "(?P<name>[a-z-]+)".*?^// ==== END xb_ap_approvals\.js block "(?P=name)" ====$',
    re.MULTILINE | re.DOTALL,
)


def source_blocks(text=None):
    """{block name: block text including its two marker lines}."""
    text = SOURCE.read_text(encoding="utf-8") if text is None else text
    blocks = {m.group("name"): m.group(0) for m in BLOCK_RE.finditer(text)}
    if not blocks:
        raise ValueError("no blocks found in " + SOURCE.name)
    return blocks


def apply_blocks(code, names, blocks):
    """Return `code` with each named block replaced by the source block. Raises if a marker is missing."""
    for name in names:
        found = [m for m in BLOCK_RE.finditer(code) if m.group("name") == name]
        if len(found) != 1:
            raise ValueError('expected exactly one block "%s", found %d' % (name, len(found)))
        m = found[0]
        code = code[: m.start()] + blocks[name] + code[m.end():]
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
        print("usage: generate_ap_approvals_code.py [--check]")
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
        print("Out of date (run python n8n-workflows/scripts/generate_ap_approvals_code.py): " + ", ".join(drifted))
        return 1
    print(("Up to date: " if check else "Written: ") + ", ".join(drifted or list(TARGETS)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
