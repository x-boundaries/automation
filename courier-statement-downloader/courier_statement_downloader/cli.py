"""Command line.

check-config, session-info, run, keep-alive, list and download print one JSON
line (no portal text, no query strings, no cookies or tokens) and exit with
the status of their result code. sign-in is the person's console: it prints
plain lines only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .config import load_config
from .errors import CODES, CourierError
from .files import today_sgt, validate_month_key
from .run import run_command
from .session import CLOSE_AFTER_SECONDS, SignInConsole, session_info


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="courier_statement_downloader",
        description="Download the courier's monthly statement with a saved sign-in (read-only, behind a request guard).",
    )
    parser.add_argument("--config", required=True, type=Path, help="local config JSON file")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config", help="check the config offline; no browser")
    sign_in = sub.add_parser("sign-in", help="open the portal's sign-in page in a plain browser window for a "
                             "person to sign in, then check the sign-in once")
    sign_in.add_argument("--no-run", action="store_true", help="save the sign-in only; no check visit")
    sign_in.add_argument("--close-after", type=int, default=CLOSE_AFTER_SECONDS,
                         help="seconds the console stays open at the end (default %(default)s)")
    sub.add_parser("session-info", help="the session's state from the local records; no browser")
    sub.add_parser("run", help="the daily run: download when due, else a keep-alive visit when due, else nothing")
    sub.add_parser("keep-alive", help="visit the statement page once with the saved sign-in; no download")
    listing = sub.add_parser("list", help="list the statement months; no download")
    listing.add_argument("--shapes", action="store_true", help="also print every request as a shape")
    download = sub.add_parser("download", help="download and file one month's statement, and copy it to the shared drive folder")
    download.add_argument("--month", help="statement month as YYYY-MM (default: last month, Singapore time)")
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
        if args.command == "sign-in":
            print("The local config file is missing or invalid. Ask the builder to check the set-up.")
            return error.exit_status
        return _emit(_failure(args.command, error))

    if args.command == "check-config":
        return _emit({
            "command": "check-config", "code": "LL_OK", "message": CODES["LL_OK"][1], "exit_status": 0,
            "portal": config.name,
            "portal_host": config.host,
            "pages": [config.statements_path, *config.landing_paths],
            "sign_in_pages": list(config.login_paths),
            "writes": [{"purpose": w.purpose, "method": w.method, "host": w.host, "path": w.path.text,
                        "operations": list(w.operations)} for w in config.writes],
            "quiet_writes": [{"method": w.method, "host": w.host, "path": w.path.text}
                             for w in config.quiet_writes],
            "read_operations": [{"method": "GET", "host": r.host, "path": r.path.text,
                                 "operations": list(r.operations)} for r in config.read_operations],
            "answer_hosts": list(config.answer_hosts),
            "needed_operations": list(config.needed_operations),
            "download_paths": [t.text for t in config.download_paths],
            "session": {"check_days": config.check_days, "keep_alive_only": config.keep_alive_only,
                        "headed": config.headed},
            "account": config.masked_account,
            # The answer field's key names only; the account value is never read offline.
            "account_source": {"operation": config.account_source.operation,
                               "field": config.account_source.field_text},
            "alert": config.alert.enabled,
            "shared_drive_copy": config.drive_dir is not None,
        })
    if args.command == "sign-in":
        result = SignInConsole(config, today=today_sgt, check=not args.no_run,
                               close_after=max(0, args.close_after)).run()
        return int(result["exit_status"])
    if args.command == "session-info":
        try:
            return _emit(session_info(config, today=today_sgt()))
        except CourierError as error:
            return _emit(_failure(args.command, error))

    month = None
    if args.command == "download" and args.month:
        try:
            month = validate_month_key(args.month)
        except ValueError:
            return _emit(_failure(args.command, CourierError("LL_CONFIG_INVALID", "month")))
    result = dict(run_command(config, args.command, today=today_sgt(), month=month,
                              shapes=getattr(args, "shapes", False)))
    return _emit(result)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
