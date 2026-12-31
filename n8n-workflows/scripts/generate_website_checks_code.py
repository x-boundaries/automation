"""Copy the shared website check code into the n8n steps that use it (docs/website_checks.md).

Source of truth: n8n-workflows/shared/xb_website_checks.js, in named blocks between marker lines, as in the other
shared files; the block handling itself is generate_stock_bills_code.py's. A Set step can hold a block too, inside the
expression of its only value: that is how the "did not run" email is built without a Code step.

Usage (from the repository root):
    python n8n-workflows/scripts/generate_website_checks_code.py           rewrite the workflow files
    python n8n-workflows/scripts/generate_website_checks_code.py --check   exit 1 if any copy differs (CI drift check)

Offline only: it reads and writes files in this repository and nothing else.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_stock_bills_code import ROOT, SHARED, apply_blocks, block_re, render_workflow  # noqa: E402

FILE = "xb_website_checks.js"
ANSWER, TEXT, ORDERS, EMAIL, NOT_RUN = ((FILE, name) for name in ("answer", "text", "orders", "email", "not-run"))
# workflow file -> {Code step name: [(shared file, block name), in the order they appear in the step]}
TARGETS = {
    "xb_website_checks_same_day.workflow.json": {
        "Choose Orders To Read": [ANSWER, ORDERS],
        "Decide What To Do": [ANSWER, TEXT, EMAIL],
    },
    "xb_website_checks_orders_checkouts.workflow.json": {
        "Decide What To Tell": [ANSWER, TEXT, ORDERS, EMAIL],
    },
    "xb_website_checks_product_prices.workflow.json": {
        "Find Small Markdowns": [ANSWER, TEXT, EMAIL],
    },
    "xb_website_checks_site_up.workflow.json": {
        "Decide What To Tell": [EMAIL],
    },
    # Not a website check: the daily auto-sync list emails item names, which need the same clean-up.
    "auto_sync_list_email.workflow.json": {
        "Check List And Build Email": [TEXT],
    },
}
# workflow file -> {Set step name: [(shared file, block name)]}
SET_TARGETS = {
    "xb_website_checks_same_day.workflow.json": {"Build Did-Not-Run Email": [NOT_RUN]},
    "xb_website_checks_orders_checkouts.workflow.json": {"Build Did-Not-Run Email": [NOT_RUN]},
    "xb_website_checks_product_prices.workflow.json": {"Build Did-Not-Run Email": [NOT_RUN]},
    "xb_website_checks_site_up.workflow.json": {"Build Did-Not-Run Email": [NOT_RUN], "Build Not-Written Email": [NOT_RUN]},
}


def source_blocks():
    """{(shared file, block name): block text including its two marker lines}."""
    return {(FILE, m.group("name")): m.group(0) for m in block_re(FILE).finditer((SHARED / FILE).read_text(encoding="utf-8"))}


def render(file_name, blocks):
    """(current text, generated text) of one workflow file, its Code steps and its Set steps."""
    current, generated = render_workflow(ROOT / "n8n-workflows" / file_name, TARGETS[file_name], blocks)
    workflow = json.loads(generated)
    for step_name, names in SET_TARGETS.get(file_name, {}).items():
        step = next(node for node in workflow["nodes"] if node["name"] == step_name)
        (value,) = step["parameters"]["assignments"]["assignments"]
        value["value"] = apply_blocks(value["value"], names, blocks)
    return current, json.dumps(workflow, indent=2, ensure_ascii=False) + "\n"


def main(argv):
    if argv[1:] not in ([], ["--check"]):
        print("usage: generate_website_checks_code.py [--check]")
        return 2
    check, blocks, drifted = bool(argv[1:]), source_blocks(), []
    for file_name in TARGETS:
        path = ROOT / "n8n-workflows" / file_name
        current, generated = render(file_name, blocks)
        if current != generated:
            drifted.append(file_name)
            if not check:
                path.write_text(generated, encoding="utf-8")
    if check and drifted:
        print("Out of date (run python n8n-workflows/scripts/generate_website_checks_code.py): " + ", ".join(drifted))
        return 1
    print(("Up to date: " if check else "Written: ") + ", ".join(drifted or list(TARGETS)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
