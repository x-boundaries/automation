"""Copy the shared website check code into the n8n Code steps that use it (docs/website_checks.md).

Source of truth: n8n-workflows/shared/xb_website_checks.js, in named blocks between marker lines, as in the other
shared files; the block handling itself is generate_stock_bills_code.py's.

Usage (from the repository root):
    python n8n-workflows/scripts/generate_website_checks_code.py           rewrite the workflow files
    python n8n-workflows/scripts/generate_website_checks_code.py --check   exit 1 if any copy differs (CI drift check)

Offline only: it reads and writes files in this repository and nothing else.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_stock_bills_code import ROOT, SHARED, block_re, render_workflow  # noqa: E402

FILE = "xb_website_checks.js"
ANSWER, TEXT = (FILE, "answer"), (FILE, "text")
# workflow file -> {Code step name: [(shared file, block name), in the order they appear in the step]}
TARGETS = {
    "xb_website_checks_same_day.workflow.json": {
        "Choose Orders To Read": [ANSWER],
        "Decide What To Do": [ANSWER, TEXT],
    },
}


def source_blocks():
    """{(shared file, block name): block text including its two marker lines}."""
    return {(FILE, m.group("name")): m.group(0) for m in block_re(FILE).finditer((SHARED / FILE).read_text(encoding="utf-8"))}


def main(argv):
    if argv[1:] not in ([], ["--check"]):
        print("usage: generate_website_checks_code.py [--check]")
        return 2
    check, blocks, drifted = bool(argv[1:]), source_blocks(), []
    for file_name, steps in TARGETS.items():
        path = ROOT / "n8n-workflows" / file_name
        current, generated = render_workflow(path, steps, blocks)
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
