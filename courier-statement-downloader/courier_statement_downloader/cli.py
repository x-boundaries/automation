"""Command line: check-config, list, download.

Prints one JSON line (no portal text, no query strings, no credentials) and
exits with the status of its result code.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .config import load_config
from .errors import CODES, CourierError
from .files import today_sgt, validate_month_key
from .run import CAPTURE_COMMAND, run_command


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="courier_statement_downloader",
        description="Download the courier's monthly statement (read-only, behind a request guard).",
    )
    parser.add_argument("--config", required=True, type=Path, help="local config JSON file")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config", help="check the config offline; no browser, no login")
    capture = sub.add_parser(CAPTURE_COMMAND, help="log in once, stop on the page after the login and "
                             "print every request as a shape (no bodies, no values)")
    capture.add_argument("--headed", action="store_true", help="show the browser window")
    listing = sub.add_parser("list", help="log in once and list the statement months; no download")
    listing.add_argument("--headed", action="store_true", help="show the browser window")
    listing.add_argument("--shapes", action="store_true", help="also print every request as a shape")
    download = sub.add_parser("download", help="download and file one month's statement")
    download.add_argument("--month", help="statement month as YYYY-MM (default: last month, Singapore time)")
    download.add_argument("--headed", action="store_true", help="show the browser window")
    download.add_argument("--shapes", action="store_true", help="also print every request as a shape")
    return parser


def _emit(result: dict) -> int:
    print(json.dumps(result, sort_keys=True))
    return int(result["exit_status"])


def _failure(command: str, error: CourierError) -> dict:
    return {"command": command, "code": error.code, "message": error.message, "exit_status": error.exit_status}


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except CourierError as error:
        return _emit(_failure(args.command, error))

    if args.command == "check-config":
        return _emit({
            "command": "check-config", "code": "LL_OK", "message": CODES["LL_OK"][1], "exit_status": 0,
            "portal_host": config.host,
            "pages": [config.login_path, config.statements_path, *config.landing_paths],
            "writes": [{"purpose": w.purpose, "method": w.method, "host": w.host, "path": w.path.text,
                        "operations": list(w.operations)} for w in config.writes],
            "quiet_writes": [{"method": w.method, "host": w.host, "path": w.path.text}
                             for w in config.quiet_writes],
            "read_operations": [{"method": "GET", "host": r.host, "path": r.path.text,
                                 "operations": list(r.operations)} for r in config.read_operations],
            "login_write": config.has_login_write,
            "login_operations": [o for w in config.writes if w.purpose == "login" for o in w.operations],
            "login_result": ({"field": config.login_result.field, "success": list(config.login_result.success)}
                             if config.login_result else None),
            "download_paths": [t.text for t in config.download_paths],
        })

    month = None
    if args.command == "download" and args.month:
        try:
            month = validate_month_key(args.month)
        except ValueError:
            return _emit(_failure(args.command, CourierError("LL_CONFIG_INVALID", "month")))
    result = dict(run_command(config, args.command, today=today_sgt(), month=month, headed=args.headed,
                              shapes=getattr(args, "shapes", False)))
    return _emit(result)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
