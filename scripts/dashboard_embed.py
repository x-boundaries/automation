#!/usr/bin/env python3
"""Inline shared dashboard parts from this repository into a dashboard page source.

The XB dashboards are private claude.ai artifact pages whose source lives in the private mailbox.
Their shared parts (for example dashboards/shared/xb_dash_top.js and .css, or
dashboards/sales_margin_desk/top_sellers.js) live here, are tested in CI, and are copied into each
page between BEGIN/END markers that record the file's sha256 (taken over the file with LF line
endings, as git stores it, so a CRLF checkout on Windows records the same value):

    // BEGIN dashboards/shared/xb_dash_top.js sha256 <64 hex>        (JavaScript)
    ...the file, unchanged...
    // END dashboards/shared/xb_dash_top.js

    /* BEGIN dashboards/shared/xb_dash_top.css sha256 <64 hex> */    (CSS)
    ...
    /* END dashboards/shared/xb_dash_top.css */

To add a part to a page for the first time, put one placeholder line where it belongs:

    <!-- EMBED dashboards/shared/xb_dash_top.css -->

It becomes a <style> block (for .css) or a <script> block (for .js) holding the marked copy.

Usage:
    python scripts/dashboard_embed.py PAGE [--out OUT]   refresh every block and fill every placeholder
    python scripts/dashboard_embed.py --check PAGE       exit 1 if any block is not the current file

Without --out the page is written over in place. Page sources kept as add-only records (for example
in the private mailbox) must always be built with --out to a new file.

The page is never printed: the output names only the repository paths, their sha256 and what
happened. Exit codes: 0 done (or up to date), 1 --check found a stale block, 2 a page or path problem
(nothing is written).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ALLOWED_SUFFIXES = (".js", ".css")
PATH_RE = r"[A-Za-z0-9_][A-Za-z0-9_./-]*"

# One pattern per comment style. The END marker must name the same path as its BEGIN marker.
BLOCK_RES = (
    re.compile(r"// BEGIN (?P<path>\S+) sha256 (?P<sha>[0-9a-f]{64}|[A-Za-z0-9_-]*)(?P<nl>\r?\n)"),
    re.compile(r"/\* BEGIN (?P<path>\S+) sha256 (?P<sha>[0-9a-f]{64}|[A-Za-z0-9_-]*) \*/(?P<nl>\r?\n)"),
)
# Any path word is captured, so a bad path is refused by name instead of being skipped.
PLACEHOLDER_RE = re.compile(r"^(?P<indent>[ \t]*)<!-- EMBED (?P<path>\S+) -->[ \t]*(?P<nl>\r?\n|$)", re.M)
CLOSERS = {".js": re.compile(r"</script", re.I), ".css": re.compile(r"</style", re.I)}


class EmbedError(Exception):
    """A page or path problem; nothing is written."""


@dataclass
class Part:
    path: str
    text: str  # LF line endings, ends with a newline
    sha: str

    @property
    def suffix(self) -> str:
        return Path(self.path).suffix


def begin_marker(part: Part, nl: str) -> str:
    if part.suffix == ".css":
        return f"/* BEGIN {part.path} sha256 {part.sha} */{nl}"
    return f"// BEGIN {part.path} sha256 {part.sha}{nl}"


def end_marker(path: str) -> str:
    if path.endswith(".css"):
        return f"/* END {path} */"
    return f"// END {path}"


def load_part(rel: str, root: Path, cache: dict[str, Part]) -> Part:
    if rel in cache:
        return cache[rel]
    parts = rel.split("/")
    if rel.startswith("/") or ".." in parts or "" in parts or "." in parts:
        raise EmbedError(f"{rel}: not a plain repository path")
    if not rel.endswith(ALLOWED_SUFFIXES):
        raise EmbedError(f"{rel}: only {', '.join(ALLOWED_SUFFIXES)} files can be embedded")
    file = (root / rel).resolve()
    try:
        file.relative_to(root.resolve())
    except ValueError:
        raise EmbedError(f"{rel}: outside the repository") from None
    if not file.is_file():
        raise EmbedError(f"{rel}: no such file in the repository")
    raw = file.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise EmbedError(f"{rel}: not UTF-8") from None
    # A Windows checkout may hold CRLF copies. The file in git is LF, so read it as LF and hash that,
    # and every computer records the same sha256 for the same commit.
    text = text.replace("\r\n", "\n")
    if "\r" in text:
        raise EmbedError(f"{rel}: has a stray CR character")
    if not text.endswith("\n"):
        raise EmbedError(f"{rel}: must end with a newline")
    suffix = Path(rel).suffix
    if CLOSERS[suffix].search(text):
        raise EmbedError(f"{rel}: contains a closing {'</script>' if suffix == '.js' else '</style>'} tag and cannot be inlined")
    for style in BLOCK_RES:
        if style.search(text):
            raise EmbedError(f"{rel}: contains an embed marker line")
    part = Part(rel, text, hashlib.sha256(text.encode("utf-8")).hexdigest())
    cache[rel] = part
    return part


def find_blocks(page: str) -> list[tuple[int, int, int, str, str, str]]:
    """Return (start, content_start, end_after_marker, path, sha, newline) for each block, in order."""
    found = []
    for style in BLOCK_RES:
        for m in style.finditer(page):
            path = m.group("path")
            end = end_marker(path)
            e = page.find(end, m.end())
            nxt = min([x.start() for s in BLOCK_RES for x in s.finditer(page, m.end())] or [len(page)])
            if e < 0 or e > nxt:
                raise EmbedError(f"{path}: BEGIN marker without a matching END marker")
            found.append((m.start(), m.end(), e + len(end), path, m.group("sha"), m.group("nl")))
    found.sort()
    seen = set()
    for _, _, _, path, _, _ in found:
        if path in seen:
            raise EmbedError(f"{path}: embedded more than once")
        seen.add(path)
    # An END marker with no BEGIN is also a broken page.
    for m in re.finditer(r"(?://|/\*) END (" + PATH_RE + r"\.(?:js|css))(?![A-Za-z0-9_./-])", page):
        if m.group(1) not in seen:
            raise EmbedError(f"{m.group(1)}: END marker without a BEGIN marker")
    return found


def block_text(part: Part, nl: str) -> str:
    body = part.text if nl == "\n" else part.text.replace("\n", nl)
    return begin_marker(part, nl) + body + end_marker(part.path)


def normalise(s: str) -> str:
    return s.replace("\r\n", "\n")


def embed(page: str, root: Path = REPO_ROOT) -> tuple[str, list[tuple[str, str, str]]]:
    """Return the new page and a report [(path, sha, action)]; action is updated, unchanged or inserted."""
    cache: dict[str, Part] = {}
    report = []
    out = []
    pos = 0
    for start, content_start, end, path, sha, nl in find_blocks(page):
        part = load_part(path, root, cache)
        new = block_text(part, nl)
        old = page[start:end]
        report.append((path, part.sha, "unchanged" if old == new else "updated"))
        out.append(page[pos:start])
        out.append(new)
        pos = end
    out.append(page[pos:])
    page = "".join(out)

    def fill(m: re.Match) -> str:
        path, indent, nl = m.group("path"), m.group("indent"), m.group("nl")
        if any(r[0] == path for r in report):
            raise EmbedError(f"{path}: already embedded; remove the placeholder")
        part = load_part(path, root, cache)
        line_end = nl or "\n"
        tag = "style" if part.suffix == ".css" else "script"
        report.append((path, part.sha, "inserted"))
        return f"{indent}<{tag}>{line_end}{block_text(part, line_end)}{line_end}{indent}</{tag}>{nl}"

    page = PLACEHOLDER_RE.sub(fill, page)
    return page, report


def check(page: str, root: Path = REPO_ROOT) -> list[tuple[str, str, str]]:
    """Return [(path, sha, state)] where state is current or stale; placeholders count as stale."""
    cache: dict[str, Part] = {}
    report = []
    for start, content_start, end, path, sha, nl in find_blocks(page):
        part = load_part(path, root, cache)
        current = normalise(page[start:end]) == block_text(part, "\n")
        report.append((path, part.sha, "current" if current else "stale"))
    for m in PLACEHOLDER_RE.finditer(page):
        part = load_part(m.group("path"), root, cache)
        report.append((part.path, part.sha, "stale (placeholder not filled)"))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Inline shared dashboard parts into a dashboard page source.")
    ap.add_argument("page", type=Path, help="the page source (.html)")
    ap.add_argument("--out", type=Path, help="write here instead of over the page")
    ap.add_argument("--check", action="store_true", help="only check; exit 1 if any block is stale")
    ap.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        raw = args.page.read_bytes()
    except OSError as exc:
        print(f"dashboard_embed: cannot read the page ({exc.strerror})", file=sys.stderr)
        return 2
    try:
        page = raw.decode("utf-8")
    except UnicodeDecodeError:
        print("dashboard_embed: the page is not UTF-8", file=sys.stderr)
        return 2
    try:
        if args.check:
            report = check(page, args.root)
            if not report:
                print("dashboard_embed: the page embeds no shared parts", file=sys.stderr)
                return 2
            for path, sha, state in report:
                print(f"{state}: {path} sha256 {sha}")
            return 1 if any(state != "current" for _, _, state in report) else 0
        new, report = embed(page, args.root)
    except EmbedError as exc:
        print(f"dashboard_embed: {exc}; nothing written", file=sys.stderr)
        return 2
    if not report:
        print("dashboard_embed: the page has no BEGIN/END blocks and no EMBED placeholders; nothing written", file=sys.stderr)
        return 2
    target = args.out or args.page
    if args.out or new != page:
        target.write_bytes(new.encode("utf-8"))
    for path, sha, action in report:
        print(f"{action}: {path} sha256 {sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
