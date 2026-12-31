"""Copy the shared email renderer into the n8n Code nodes and the script that use it.

Source of truth: n8n-workflows/shared/xb_email_render.js. It holds named blocks between
`// ==== BEGIN xb_email_render.js block "<name>" ...` and `// ==== END xb_email_render.js block "<name>" ====`
lines. Each target Code node below carries the same marker lines; this script replaces what sits between
them with the source block, so every sender runs exactly the reviewed code. The "brief" block (xbBrief, the
caller helper for a table-first alert) goes into each caller Code node that builds its report with it: add
the caller's node here when it adopts it. SCRIPT_TARGETS lists the files outside n8n that hold a block the same way.

Usage (from the repository root):
    python n8n-workflows/scripts/generate_email_render.py           rewrite the copies
    python n8n-workflows/scripts/generate_email_render.py --check   exit 1 if any copy differs (CI drift check)

Offline only: it reads and writes files in this repository and nothing else.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "n8n-workflows" / "shared" / "xb_email_render.js"
# workflow file -> {Code node name: [block names, in the order they appear in the node]}
TARGETS = {
    "accounts_notice_email.workflow.json": {
        "Validate Notice Request": ["report-check", "board-check", "subject"],
        "Render Email": ["design", "render", "board"],
    },
    "ops_alert_email.workflow.json": {
        "Validate Alert Request": ["report-check"],
        "Decide Fold Or Send": ["subject"],
        "Render Email": ["design", "render"],
    },
    "ac2_arap_weekly_summary.workflow.json": {
        "Validate Summary Event": ["report-check"],
    },
    "accounts_reminder.workflow.json": {
        "Validate Reminder Event": ["report-check"],
    },
    "sales_weekly_send.workflow.json": {
        "Validate Sales Event": ["report-check", "board-check"],
    },
    "stock_issues_monthly_send.workflow.json": {
        "Validate Stock Issue Event": ["report-check"],
    },
    # Callers that build a table-first alert with xbBrief (#117 email tables E2, E3a and E3b), in file-name order.
    "ac2_arap_alert.workflow.json": {
        "Validate Alert Event": ["brief"],
    },
    "ac2_sales_alert.workflow.json": {
        "Validate Alert Event": ["brief"],
    },
    "ac2_stock_alert.workflow.json": {
        "Validate Alert Event": ["brief"],
    },
    "member_pos_exceptions_alert.workflow.json": {
        "Validate Alert Event": ["brief"],
    },
    "member_sync_error_alert.workflow.json": {
        "Validate Alert Event": ["brief"],
    },
    "xb_daily_health.workflow.json": {
        "Judge And Build Email": ["brief"],
    },
    "xb_kit_retagger.workflow.json": {
        "Work Out Kit Tag Changes": ["brief"],
        "Check Write Results": ["brief"],
    },
    "xb_website_checks_orders_checkouts.workflow.json": {
        "Decide What To Tell": ["brief"],
    },
    "xb_website_checks_product_prices.workflow.json": {
        "Find Small Markdowns": ["brief"],
    },
    "xb_website_checks_same_day.workflow.json": {
        "Decide What To Do": ["brief"],
    },
    "xb_website_checks_site_up.workflow.json": {
        "Decide What To Tell": ["brief"],
    },
    "xt_trip_discount_codes.workflow.json": {
        "Build Error Alert": ["brief"],
    },
}
# script outside n8n -> [block names]: the off-PC heartbeat check sends its own two emails in the same design.
SCRIPT_TARGETS = {
    "apps-script/xb_heartbeat_watch/Code.js": ["design"],
}
# EnergyGrid's own copy: its files ship in a pull request of their own, so this script only says when it is behind.
ENERGYGRID = ("energygrid_owner_email.workflow.json", {"Draw Email": ["design", "render"]})
BLOCK_RE = re.compile(
    r'^// ==== BEGIN xb_email_render\.js block "(?P<name>[a-z-]+)".*?^// ==== END xb_email_render\.js block "(?P=name)" ====$',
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
        print("usage: generate_email_render.py [--check]")
        return 2
    blocks = source_blocks()
    drifted = []
    copies = [(name, ROOT / "n8n-workflows" / name, nodes) for name, nodes in TARGETS.items()]
    copies += [(name, ROOT / name, names) for name, names in SCRIPT_TARGETS.items()]
    for file_name, path, blocks_of in copies:
        if file_name in TARGETS:
            current, generated = render_workflow(path, blocks_of, blocks)
        else:
            current = path.read_text(encoding="utf-8")
            generated = apply_blocks(current, blocks_of, blocks)
        if current != generated:
            drifted.append(file_name)
            if not check:
                path.write_text(generated, encoding="utf-8")
    current, generated = render_workflow(ROOT / "n8n-workflows" / ENERGYGRID[0], ENERGYGRID[1], blocks)
    if current != generated:
        print("EnergyGrid's copy is behind now. Right after this change is merged, open a pull request of its own:")
        print("  python tests/test_energygrid_owner_email_workflow.py --write-design")
    if check and drifted:
        print("Out of date (run python n8n-workflows/scripts/generate_email_render.py): " + ", ".join(drifted))
        return 1
    print(("Up to date: " if check else "Written: ") + ", ".join(drifted or [name for name, _, _ in copies]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
