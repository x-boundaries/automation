"""Strict config reader: refuses anything outside the documented shape."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from courier_statement_downloader.cli import main
from courier_statement_downloader.config import REPO_ROOT, load_config, parse_config
from courier_statement_downloader.errors import CourierError

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "courier.example.json"
ROOT = "C:\\fake" if Path("C:\\").exists() else "/tmp/fake"
FAKE_ACCOUNT_SHA256 = hashlib.sha256(b"example trading pte ltd").hexdigest()

FAKE_VALUES = {
    "REPLACE_WITH_PORTAL_NAME": "Courier",
    "https://REPLACE_WITH_PORTAL_HOST": "https://portal.example.com",
    "/REPLACE_WITH_SIGN_IN_PATH": "/login",
    "REPLACE_WITH_REGIONAL_GATEWAY_HOST": "sg-gw.example.com",
    "/REPLACE_WITH_GATEWAY_PATH": "/index.php/",
    "/REPLACE_WITH_DOWNLOAD_PATH/{id}": "/statements/files/{id}",
    "/v{n}/projects/REPLACE_WITH_WEB_APP_PROJECT/installations/{id}/authTokens:generate":
        "/v{n}/projects/example-app/installations/{id}/authTokens:generate",
    "C:\\REPLACE_WITH_PRIVATE_SESSION_FOLDER\\profile": ROOT + "-session",
    "REPLACE_WITH_STATEMENT_LIST_OPERATION": "_m=statement_list",
    "REPLACE_WITH_SHA256_OF_THE_ACCOUNT_NAME": FAKE_ACCOUNT_SHA256,
    "***REPLACE_WITH_LAST_3": "***ltd",
    "data.REPLACE_WITH_COMPANY_NAME_KEY": "data.corp_name",
    "http://127.0.0.1:5678/webhook/REPLACE_WITH_WEBHOOK_PATH": "http://127.0.0.1:5678/webhook/courier-sign-in",
    "REPLACE_WITH_HEADER_NAME": "X-Courier-Alert",
    "REPLACE_WITH_CREDENTIAL_MANAGER_TARGET": "xb-courier-alert-test",
    "REPLACE_WITH_FILE_LABEL": "Courier",
    "C:\\REPLACE_WITH_PRIVATE_STATE_FOLDER": ROOT + "-state",
    "C:\\REPLACE_WITH_STAGING_FOLDER": ROOT + "-staging",
}


def filled_example() -> dict:
    """The committed example with fake values, so the example stays in step with the reader."""

    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def fill(value):
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, str) and "REPLACE_WITH_" in value:
            return FAKE_VALUES.get(value, "#" + value.replace("REPLACE_WITH_", "").lower())
        return value

    return fill(data)


def with_read_operation(data: dict) -> dict:
    data["guard"]["read_operations"] = [{"host": "{region}-gw.example.com", "path": "/index.php/",
                                         "operations": ["_m=country_list"]}]
    return data


class ConfigReaderTests(unittest.TestCase):
    def assert_refused(self, data) -> None:
        with self.assertRaises(CourierError) as caught:
            parse_config(data)
        self.assertEqual(caught.exception.code, "LL_CONFIG_INVALID")

    def test_committed_example_is_refused_until_filled(self) -> None:
        with self.assertRaises(CourierError):
            load_config(EXAMPLE)
        config = parse_config(filled_example())
        self.assertEqual(config.name, "Courier")
        self.assertEqual(config.host, "portal.example.com")
        self.assertEqual(config.sign_in_url, "https://portal.example.com/login")
        self.assertEqual(config.statements_path, "/settings/statements")
        self.assertEqual(config.label, "Courier")
        self.assertTrue(config.has_refresh_write)
        self.assertEqual((config.check_days, config.keep_alive_only, config.headed), (1, False, False))
        self.assertEqual(config.needed_operations, ("_m=statement_list",))
        self.assertEqual(config.masked_account, "***ltd")
        self.assertEqual((config.account_source.operation, config.account_source.field),
                         ("_m=get_corporate", ("data", "corp_name")))
        self.assertTrue(config.alert.enabled)
        self.assertEqual(config.alert.timeout_seconds, 20)
        self.assertIsNone(config.drive_dir)  # nothing is copied until the folder is set

    def test_the_shared_drive_folder_is_optional(self) -> None:
        data = filled_example()
        data["paths"]["drive_dir"] = ROOT + "-drive\\Finance"
        self.assertEqual(parse_config(data).drive_dir, Path(ROOT + "-drive\\Finance"))
        del data["paths"]["drive_dir"]
        self.assertIsNone(parse_config(data).drive_dir)

    def test_password_login_config_is_refused(self) -> None:
        """A v1 (bot password login) config can never run in session mode."""

        old = filled_example()
        old["schema"] = "courier-statement-config/v1"
        self.assert_refused(old)
        for name, mutate in {
            "login write purpose": lambda d: d["guard"]["writes"].append(
                {"purpose": "login", "method": "POST", "host": "sg-gw.example.com", "path": "/index.php/",
                 "operations": ["_m=login"]}),
            "login_path key": lambda d: d["portal"].update(login_path="/login"),
            "login_result key": lambda d: d["portal"].update(login_result={"field": "ret", "success": [0]}),
            "username selector": lambda d: d["selectors"].update(username="#user"),
            "password selector": lambda d: d["selectors"].update(password="#pass"),
            "password_mode selector": lambda d: d["selectors"].update(password_mode="#pw"),
            "submit selector": lambda d: d["selectors"].update(submit="#go"),
            "otp selector": lambda d: d["selectors"].update(otp_marker="#otp"),
        }.items():
            with self.subTest(name=name):
                data = filled_example()
                mutate(data)
                self.assert_refused(data)

    def test_refusals(self) -> None:
        base = with_read_operation(filled_example())

        def variant(mutate):
            data = copy.deepcopy(base)
            mutate(data)
            return data

        refresh = lambda d: d["guard"]["writes"][0]  # noqa: E731 - the renewal entry
        cases = {
            "unknown top key": lambda d: d.update(extra=1),
            "unknown portal key": lambda d: d["portal"].update(cookie="x"),
            "wrong schema": lambda d: d.update(schema="v0"),
            "http portal": lambda d: d["portal"].update(base_url="http://portal.example.com"),
            "portal with path": lambda d: d["portal"].update(base_url="https://portal.example.com/app"),
            "portal with user": lambda d: d["portal"].update(base_url="https://u:p@portal.example.com"),
            "page template": lambda d: d["portal"].update(statements_path="/settings/{id}"),
            "regex page": lambda d: d["portal"].update(landing_paths=["/.*"]),
            "landing names orders": lambda d: d["portal"].update(landing_paths=["/orders"]),
            # portal name: shown in the email and the console
            "lower-case name": lambda d: d["portal"].update(name="courier"),
            "name with digits": lambda d: d["portal"].update(name="Courier2"),
            "name with space": lambda d: d["portal"].update(name="Big Courier"),
            "name too long": lambda d: d["portal"].update(name="C" + "o" * 20),
            "missing name": lambda d: d["portal"].pop("name"),
            # sign-in pages
            "no sign-in path": lambda d: d["portal"].update(login_paths=[]),
            "missing sign-in paths": lambda d: d["portal"].pop("login_paths"),
            "sign-in path template": lambda d: d["portal"].update(login_paths=["/login/{id}"]),
            "sign-in path is the statements page": lambda d: d["portal"].update(login_paths=["/settings/statements"]),
            "sign-in path is a landing page": lambda d: d["portal"].update(landing_paths=["/home"],
                                                                           login_paths=["/home"]),
            # the renewal entry
            "no renewal entry": lambda d: d["guard"].update(writes=[]),
            "renewal without operations": lambda d: refresh(d).pop("operations"),
            "renewal other operation": lambda d: refresh(d).update(operations=["_m=login"]),
            "renewal two operations": lambda d: refresh(d).update(operations=["_m=refresh_token", "_m=banner"]),
            "two renewal entries": lambda d: d["guard"]["writes"].append(dict(refresh(d))),
            "renewal host not read for answers": lambda d: d["guard"].update(answer_hosts=["portal.example.com"]),
            "answer host outside the portal": lambda d: d["guard"].update(answer_hosts=["other.example.com"]),
            "no answer hosts": lambda d: d["guard"].update(answer_hosts=[]),
            "write purpose": lambda d: d["guard"]["writes"].append(
                {"purpose": "order", "method": "POST", "host": "api.example.com", "path": "/api/x"}),
            "write method GET": lambda d: refresh(d).update(method="GET"),
            "write method PUT": lambda d: refresh(d).update(method="PUT"),
            "write method DELETE": lambda d: refresh(d).update(method="DELETE"),
            "write method PATCH": lambda d: refresh(d).update(method="PATCH"),
            "write names order": lambda d: refresh(d).update(path="/api/orders"),
            "operations not a list": lambda d: refresh(d).update(operations="_m=refresh_token"),
            "host pattern on an allowed write": lambda d: refresh(d).update(host="api{n}.example.com"),
            "host pattern on a read host": lambda d: d["guard"].update(read_hosts=["cdn{n}.example.com"]),
            "quiet host pattern not in first label": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "ignored", "method": "POST", "host": "ingest.o{n}.example.net", "path": "/t"}]),
            "quiet host star": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "ignored", "method": "POST", "host": "*.example.net", "path": "/t"}]),
            "quiet purpose": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "refresh", "method": "POST", "host": "api.example.com", "path": "/t"}]),
            "host with path": lambda d: d["guard"].update(read_hosts=["cdn.example.com/x"]),
            "host wildcard": lambda d: d["guard"].update(read_hosts=["*.example.com"]),
            "captcha host": lambda d: d["guard"].update(read_hosts=["www.google.com"]),
            "download template regex": lambda d: d["guard"].update(download_paths=["/files/.*"]),
            # session
            "missing session": lambda d: d.pop("session"),
            "unknown session key": lambda d: d["session"].update(cookies="x"),
            "relative profile": lambda d: d["session"].update(profile_dir="profile"),
            "profile is the state folder": lambda d: d["session"].update(profile_dir=d["paths"]["state_dir"]),
            "profile inside the staging folder": lambda d: d["session"].update(
                profile_dir=d["paths"]["staging_dir"] + "\\profile"),
            "staging inside the profile": lambda d: d["paths"].update(
                staging_dir=d["session"]["profile_dir"] + "\\staging"),
            "state inside the profile, other case": lambda d: d["paths"].update(
                state_dir=d["session"]["profile_dir"].upper() + "\\state"),
            "profile inside the repository clone": lambda d: d["session"].update(
                profile_dir=str(REPO_ROOT / ".tmp" / "profile")),
            "profile holding the repository clone": lambda d: d["session"].update(profile_dir=str(REPO_ROOT.parent)),
            "check days zero": lambda d: d["session"].update(check_days=0),
            "check days eight": lambda d: d["session"].update(check_days=8),
            "check days bool": lambda d: d["session"].update(check_days=True),
            "keep-alive-only text": lambda d: d["session"].update(keep_alive_only="yes"),
            "headed number": lambda d: d["session"].update(headed=1),
            "needed operation bare name": lambda d: d["session"].update(needed_operations=["_m"]),
            "needed operation names wallet": lambda d: d["session"].update(needed_operations=["_m=wallet_list"]),
            # account check
            "missing account": lambda d: d.pop("account"),
            "account hash upper case": lambda d: d["account"].update(expected_sha256=FAKE_ACCOUNT_SHA256.upper()),
            "account hash short": lambda d: d["account"].update(expected_sha256="ab" * 10),
            "account name in clear": lambda d: d["account"].update(name="Example Trading Pte Ltd"),
            "masked without stars": lambda d: d["account"].update(masked="ltd"),
            "masked too long": lambda d: d["account"].update(masked="***tdltd"),
            "masked upper case": lambda d: d["account"].update(masked="***LTD"),
            "missing account source": lambda d: d["account"].pop("source"),
            # alert
            "missing alert": lambda d: d.pop("alert"),
            "alert https": lambda d: d["alert"].update(webhook_url="https://127.0.0.1:5678/webhook/x"),
            "alert public host": lambda d: d["alert"].update(webhook_url="http://n8n.example.com:5678/webhook/x"),
            "alert localhost name": lambda d: d["alert"].update(webhook_url="http://localhost:5678/webhook/x"),
            "alert no port": lambda d: d["alert"].update(webhook_url="http://127.0.0.1/webhook/x"),
            "alert not a webhook path": lambda d: d["alert"].update(webhook_url="http://127.0.0.1:5678/api/v1/x"),
            "alert with query": lambda d: d["alert"].update(webhook_url="http://127.0.0.1:5678/webhook/x?k=1"),
            "alert secret in config": lambda d: d["alert"].update(secret="fake-secret"),
            "alert header name with space": lambda d: d["alert"].update(auth_header_name="X Key"),
            "alert target with space": lambda d: d["alert"].update(credential_target="xb courier"),
            "alert missing target": lambda d: d["alert"].pop("credential_target"),
            "switched-off alert with a url": lambda d: d["alert"].update(enabled=False),
            "alert timeout too long": lambda d: d["alert"].update(timeout_seconds=600),
            # selectors and the rest
            "year option without picker": lambda d: d["selectors"].update(year_option="text={year}"),
            "year option without year": lambda d: d["selectors"].update(year_picker="#year", year_option="#y"),
            "missing selector": lambda d: d["selectors"].pop("summary_download"),
            "old page account marker": lambda d: d["selectors"].update(account_marker="#account-name"),
            "missing signed-in marker": lambda d: d["selectors"].pop("logged_in"),
            "unknown selector": lambda d: d["selectors"].update(order_button="#x"),
            "placeholder selector": lambda d: d["selectors"].update(logged_in="REPLACE_WITH_SIGNED_IN"),
            "empty selector": lambda d: d["selectors"].update(logged_in=" "),
            "label with slash": lambda d: d["files"].update(label="a/b"),
            "relative folder": lambda d: d["paths"].update(state_dir="state"),
            "relative shared drive folder": lambda d: d["paths"].update(drive_dir="Finance"),
            "blank shared drive folder": lambda d: d["paths"].update(drive_dir=""),
            "shared drive placeholder": lambda d: d["paths"].update(drive_dir=ROOT + "\\REPLACE_WITH_FOLDER"),
            "shared drive folder is the staging folder": lambda d: d["paths"].update(
                drive_dir=d["paths"]["staging_dir"]),
            "shared drive folder around the state folder": lambda d: d["paths"].update(
                drive_dir=str(Path(d["paths"]["state_dir"]).parent)),
            "shared drive folder inside the profile": lambda d: d["paths"].update(
                drive_dir=d["session"]["profile_dir"] + "\\x"),
            "shared drive folder in the repository": lambda d: d["paths"].update(drive_dir=str(REPO_ROOT / "out")),
            "timeout too long": lambda d: d["timeouts"].update(step_ms=999999),
            "timeout bool": lambda d: d["timeouts"].update(step_ms=True),
            "not an object": lambda d: d.update(portal=[]),
            "read operation with no pin": lambda d: d["guard"]["read_operations"][0].update(operations=[]),
            "read operation bare name": lambda d: d["guard"]["read_operations"][0].update(operations=["_m"]),
            "read operation names wallet": lambda d: d["guard"]["read_operations"][0].update(
                operations=["_m=wallet_list"]),
            "read operation path names order": lambda d: d["guard"]["read_operations"][0].update(path="/orders"),
            "read operation unknown key": lambda d: d["guard"]["read_operations"][0].update(method="POST"),
            "region not at the start": lambda d: d["guard"]["read_operations"][0].update(host="gw-{region}.example.com"),
            "region twice": lambda d: d["guard"]["read_operations"][0].update(host="{region}{region}.example.com"),
            "region over a whole top domain": lambda d: d["guard"]["read_operations"][0].update(host="{region}-gw.org"),
            "bare region label": lambda d: d["guard"]["read_operations"][0].update(host="{region}.example.com"),
            "region star": lambda d: d["guard"]["read_operations"][0].update(host="*-gw.example.com"),
            "region on a read host": lambda d: d["guard"].update(read_hosts=["{region}-gw.example.com"]),
            "region over a bot-check host": lambda d: d["guard"]["read_operations"][0].update(
                host="{region}-api.arkoselabs.com"),
        }
        self.assertEqual(parse_config(copy.deepcopy(base)).name, "Courier")
        for name, mutate in cases.items():
            with self.subTest(name=name):
                self.assert_refused(variant(mutate))
        self.assert_refused([])
        self.assert_refused(None)

    def test_switched_off_alert_holds_nothing_else(self) -> None:
        data = filled_example()
        data["alert"] = {"enabled": False}
        self.assertFalse(parse_config(data).alert.enabled)

    def test_l1c_shapes_are_accepted(self) -> None:
        data = filled_example()
        data["guard"]["quiet_writes"] = [
            {"purpose": "ignored", "method": "POST", "host": "watch.example.net", "path": "/api/v{n}/collect"},
            {"purpose": "ignored", "method": "POST", "host": "portal.example.com", "path": "/cdn-cgi/rum"},
            {"purpose": "ignored", "method": "POST", "host": "o{n}.ingest.example.net",
             "path": "/api/{n}/envelope/"},
        ]
        data["selectors"].update(year_picker="#year", year_option="role=option[name=\"{year}\"]")
        config = parse_config(data)
        self.assertEqual(config.writes[0].operations, ("_m=refresh_token",))
        self.assertEqual(config.quiet_writes[2].host, "o{n}.ingest.example.net")

    def test_export_entry_needs_no_pin(self) -> None:
        data = filled_example()
        data["guard"]["writes"].append({"purpose": "statement_export", "method": "POST",
                                        "host": "api.example.com", "path": "/api/statements/export"})
        self.assertEqual(parse_config(data).writes[1].operations, ())

    def test_loopback_http_allowed_for_tests(self) -> None:
        data = filled_example()
        data["portal"]["base_url"] = "http://127.0.0.1:8123"
        self.assertEqual(parse_config(data).scheme, "http")

    def test_load_refuses_non_json_and_large_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(CourierError):
                load_config(path)
            path.write_text(" " * 70000, encoding="utf-8")
            with self.assertRaises(CourierError):
                load_config(path)
            with self.assertRaises(CourierError):
                load_config(Path(tmp) / "missing.json")

    def run_cli(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = main(list(argv))
        return status, json.loads(out.getvalue())

    def test_check_config_command_is_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text(json.dumps(filled_example()), encoding="utf-8")
            status, result = self.run_cli("--config", str(path), "check-config")
            self.assertEqual(status, 0)
            self.assertEqual(result["code"], "LL_OK")
            self.assertEqual(result["portal"], "Courier")
            self.assertEqual(result["sign_in_pages"], ["/login"])
            self.assertEqual(result["writes"], [{"purpose": "refresh", "method": "POST", "host": "sg-gw.example.com",
                                                 "path": "/index.php/", "operations": ["_m=refresh_token"]}])
            self.assertEqual(result["answer_hosts"], ["sg-gw.example.com"])
            self.assertEqual(result["needed_operations"], ["_m=statement_list"])
            self.assertEqual(result["session"], {"check_days": 1, "keep_alive_only": False, "headed": False})
            self.assertEqual(result["account"], "***ltd")
            # The answer field's key name is shown so an operator can check it; never a value.
            self.assertEqual(result["account_source"], {"operation": "_m=get_corporate", "field": "data.corp_name"})
            self.assertIs(result["alert"], True)
            # Nothing of the account hash or the alert's secret entry is printed.
            text = json.dumps(result)
            for secret_ish in (FAKE_ACCOUNT_SHA256, "xb-courier-alert-test", "X-Courier-Alert"):
                self.assertNotIn(secret_ish, text)

            status, result = self.run_cli("--config", str(EXAMPLE), "check-config")
            self.assertEqual((status, result["code"]), (2, "LL_CONFIG_INVALID"))
            status, result = self.run_cli("--config", str(path), "download", "--month", "2026-13")
            self.assertEqual(status, 2)

    def test_account_source_takes_one_plain_pin_and_one_plain_field_path(self) -> None:
        """account.source is read default-deny: anything outside the plain shape is refused."""

        def with_source(**source) -> dict:
            data = filled_example()
            data["account"]["source"] = source
            return data

        for name, field in {
            "one key": "name",
            "two levels": "data.corp_name",
            "four levels": "data.corporate.profile_v2.Name",
            "camel case": "data.corporateName",
            "41-character key": "data." + "a" * 41,
        }.items():
            with self.subTest(valid=name):
                config = parse_config(with_source(operation="_m=get_corporate", field=field))
                self.assertEqual(config.account_source.field, tuple(field.split(".")))

        hostile = {
            # the field path
            "empty field": {"field": ""},
            "blank field": {"field": "   "},
            "field with a space": {"field": "data.corp name"},
            "trailing space": {"field": "data.corp_name "},
            "double dot": {"field": "data..corp_name"},
            "leading dot": {"field": ".data.corp_name"},
            "trailing dot": {"field": "data.corp_name."},
            "parent segment": {"field": "data.."},
            "list index": {"field": "data.list[0]"},
            "bracket key": {"field": "data['corp_name']"},
            "segment starting with a digit": {"field": "data.0name"},
            "cyrillic lookalike": {"field": "d\u0430ta.corp_name"},
            "full-width letters": {"field": "\uff44\uff41\uff54\uff41"},
            "five levels": {"field": "a.b.c.d.e"},
            "42-character key": {"field": "data." + "a" * 42},
            "very long": {"field": "a" * 5000},
            "dash in a key": {"field": "data.corp-name"},
            "token key": {"field": "data.access_token"},
            "camel token key": {"field": "data.accessToken"},
            "password key": {"field": "data.Password"},
            "secret key": {"field": "data.client_secret"},
            "api key": {"field": "data.api_key"},
            "cookie key": {"field": "data.cookie"},
            "session key": {"field": "data.session_id"},
            "auth key": {"field": "data.authorization"},
            "token as a parent": {"field": "token.corp_name"},
            "field not a string": {"field": ["data", "corp_name"]},
            "field a number": {"field": 7},
            "field placeholder": {"field": "data.REPLACE_WITH_COMPANY_NAME_KEY"},
            # the operation pin
            "bare operation name": {"operation": "_m"},
            "empty operation": {"operation": ""},
            "operation without a name": {"operation": "=get_corporate"},
            "operation with two pins": {"operation": "_m=get_corporate&lang=en"},
            "operation with two equals": {"operation": "_m=get_corporate=1"},
            "operation with a space": {"operation": "_m=get corporate"},
            "operation with a dot": {"operation": "_m=get.corporate"},
            "operation cyrillic lookalike": {"operation": "_m=g\u0435t_corporate"},
            "operation names a user": {"operation": "_m=get_user_info"},
            "operation names a wallet": {"operation": "_m=wallet_list"},
            "operation names a token": {"operation": "_m=get_token"},
            "operation names a session": {"operation": "_m=session_check"},
            "operation names auth": {"operation": "_m=auth_info"},
            "operation very long": {"operation": "_m=" + "a" * 70},
            "operation not a string": {"operation": ["_m=get_corporate"]},
            # the object itself
            "extra key": {"host": "sg-gw.example.com"},
            "missing field": {"field": None},
            "missing operation": {"operation": None},
        }
        for name, change in hostile.items():
            with self.subTest(hostile=name):
                source = {"operation": "_m=get_corporate", "field": "data.corp_name", **change}
                source = {k: v for k, v in source.items() if v is not None}
                self.assert_refused(with_source(**source))
        for name, value in {"a list": [], "a string": "_m=get_corporate", "null": None}.items():
            with self.subTest(source=name):
                data = filled_example()
                data["account"]["source"] = value
                self.assert_refused(data)

    def test_password_login_commands_are_gone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text(json.dumps(filled_example()), encoding="utf-8")
            for argv in (["capture-shapes"], ["list", "--headed"], ["download", "--headed"], ["run", "--month", "x"],
                         ["keep-alive", "--shapes"]):
                with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), \
                        self.assertRaises(SystemExit):
                    main(["--config", str(path), *argv])


class DigitPatternsOnlyWhereRuled(unittest.TestCase):
    """Ruling 2: {n} only in quiet_writes, once, in one path segment or the first host label."""

    def refused(self, mutate) -> None:
        data = copy.deepcopy(filled_example())
        mutate(data)
        with self.assertRaises(CourierError):
            parse_config(data)

    def test_allowed_write_path_takes_no_digit_pattern(self) -> None:
        self.refused(lambda c: c["guard"]["writes"][0].update(path="/api/v{n}/index.php"))

    def test_download_path_takes_no_digit_pattern(self) -> None:
        self.refused(lambda c: c["guard"].update(download_paths=["/files/{n}"]))

    def test_quiet_path_takes_digit_pattern_in_one_segment_only(self) -> None:
        self.refused(lambda c: c["guard"].update(quiet_writes=[
            {"purpose": "ignored", "method": "POST", "host": "t.example.net", "path": "/a{n}/b{n}"}]))

    def test_page_paths_take_no_digit_pattern(self) -> None:
        self.refused(lambda c: c["portal"].update(landing_paths=["/home{n}"]))


class ColonOnlyInQuietPaths(unittest.TestCase):
    """The page's token request ends in "authTokens:generate": only guard.quiet_writes may say so."""

    TOKEN_URL = ("https://firebaseinstallations.googleapis.com/v1/projects/example-app/installations/"
                 "cFakeInstall-Id_abcde/authTokens:generate")

    def test_the_example_entry_makes_the_token_request_quiet(self) -> None:
        guard = parse_config(filled_example()).build_guard()
        for url, reason in ((self.TOKEN_URL, "quiet_refused"),
                            (self.TOKEN_URL.replace(":generate", ":revoke"), "write_not_allowed"),
                            (self.TOKEN_URL.replace("example-app", "other-app"), "write_not_allowed")):
            with self.subTest(url=url):
                decision = guard.decide("POST", url, navigation=False)
                self.assertEqual((decision.allowed, decision.reason), (False, reason))

    def test_every_other_path_still_refuses_a_colon(self) -> None:
        for name, mutate in {
            "statements path": lambda d: d["portal"].update(statements_path="/settings/statements:list"),
            "landing path": lambda d: d["portal"].update(landing_paths=["/home:start"]),
            "sign-in path": lambda d: d["portal"].update(login_paths=["/login:start"]),
            "renewal path": lambda d: d["guard"]["writes"][0].update(path="/index.php:renew"),
            "export path": lambda d: d["guard"]["writes"].append(
                {"purpose": "statement_export", "method": "POST", "host": "api.example.com",
                 "path": "/api/statements:export"}),
            "download path": lambda d: d["guard"].update(download_paths=["/files:get/{id}"]),
            "file store download path": lambda d: d["guard"].update(download_paths=["//files:get/{id}"]),
            "read operation path": lambda d: d["guard"]["read_operations"][0].update(path="/index:php"),
        }.items():
            data = with_read_operation(filled_example())
            parse_config(copy.deepcopy(data))   # accepted before the change below
            mutate(data)
            with self.subTest(name=name), self.assertRaises(CourierError) as caught:
                parse_config(data)
            self.assertEqual(caught.exception.code, "LL_CONFIG_INVALID")


class DoubleSlashOnlyInDownloadPaths(unittest.TestCase):
    """A file store's key may start with "/" (path "//..."): only guard.download_paths
    may say so, with exactly one leading "//"."""

    STORE = "//statement/{id}/{id}/{id}/{id}"

    def data(self, mutate=None) -> dict:
        data = with_read_operation(copy.deepcopy(filled_example()))
        data["guard"].update(download_hosts=["files.example.com"], download_paths=[self.STORE])
        if mutate:
            mutate(data)
        return data

    def assert_refused(self, mutate) -> None:
        with self.assertRaises(CourierError) as caught:
            parse_config(self.data(mutate))
        self.assertEqual(caught.exception.code, "LL_CONFIG_INVALID")

    def test_download_paths_take_one_leading_double_slash(self) -> None:
        config = parse_config(self.data())
        self.assertEqual([t.text for t in config.download_paths], [self.STORE])
        decision = config.build_guard().decide(
            "GET", "https://files.example.com//statement/101/202/303/a1b2c3.pdf?X-Amz-Signature=ab12", navigation=True)
        self.assertEqual((decision.allowed, decision.reason), (True, "statement_download"))

    def test_download_paths_refuse_other_double_slashes(self) -> None:
        for text in ("//", "///statement/{id}", "//statement//{id}", "/statement//{id}", "//statement/../{id}",
                     "//statement/{n}"):
            with self.subTest(text=text):
                self.assert_refused(lambda d: d["guard"].update(download_paths=[text]))

    def test_every_other_path_still_refuses_a_double_slash(self) -> None:
        refresh = lambda d: d["guard"]["writes"][0]  # noqa: E731
        for name, mutate in {
            "statements path": lambda d: d["portal"].update(statements_path="//settings/statements"),
            "landing path": lambda d: d["portal"].update(landing_paths=["//home"]),
            "sign-in path": lambda d: d["portal"].update(login_paths=["//login"]),
            "write path": lambda d: refresh(d).update(path="//index.php/"),
            "quiet write path": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "ignored", "method": "POST", "host": "t.example.net", "path": "//t"}]),
            "read operation path": lambda d: d["guard"]["read_operations"][0].update(path="//index.php/"),
        }.items():
            with self.subTest(name=name):
                self.assert_refused(mutate)


if __name__ == "__main__":
    unittest.main()
