"""Strict config reader: refuses anything outside the documented shape."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest

from courier_statement_downloader.cli import main
from courier_statement_downloader.config import load_config, parse_config
from courier_statement_downloader.errors import CourierError

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "courier.example.json"
ROOT = "C:\\fake" if Path("C:\\").exists() else "/tmp/fake"

FAKE_VALUES = {
    "https://REPLACE_WITH_PORTAL_HOST": "https://portal.example.com",
    "/REPLACE_WITH_LOGIN_PATH": "/login",
    "REPLACE_WITH_LOGIN_API_HOST": "api.example.com",
    "/REPLACE_WITH_LOGIN_API_PATH": "/api/login",
    "REPLACE_WITH_LOGIN_OPERATION_KEY": "_m=login",
    "/REPLACE_WITH_DOWNLOAD_PATH/{id}": "/statements/files/{id}",
    "REPLACE_WITH_FILE_LABEL": "Courier",
    "REPLACE_WITH_REGIONAL_GATEWAY_HOST": "{region}-gw.example.com",
    "/REPLACE_WITH_GATEWAY_PATH": "/index.php/",
    "REPLACE_WITH_COUNTRY_LIST_OPERATION_KEY": "_m=country_list",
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


class ConfigReaderTests(unittest.TestCase):
    def assert_refused(self, data) -> None:
        with self.assertRaises(CourierError) as caught:
            parse_config(data)
        self.assertEqual(caught.exception.code, "LL_CONFIG_INVALID")

    def test_committed_example_is_refused_until_filled(self) -> None:
        with self.assertRaises(CourierError):
            load_config(EXAMPLE)
        config = parse_config(filled_example())
        self.assertEqual(config.host, "portal.example.com")
        self.assertEqual(config.statements_path, "/settings/statements")
        self.assertEqual(config.label, "Courier")

    def test_refusals(self) -> None:
        base = filled_example()

        def variant(mutate):
            data = copy.deepcopy(base)
            mutate(data)
            return data

        cases = {
            "unknown top key": lambda d: d.update(extra=1),
            "unknown portal key": lambda d: d["portal"].update(cookie="x"),
            "wrong schema": lambda d: d.update(schema="v0"),
            "http portal": lambda d: d["portal"].update(base_url="http://portal.example.com"),
            "portal with path": lambda d: d["portal"].update(base_url="https://portal.example.com/app"),
            "portal with user": lambda d: d["portal"].update(base_url="https://u:p@portal.example.com"),
            "page template": lambda d: d["portal"].update(statements_path="/settings/{id}"),
            "regex page": lambda d: d["portal"].update(landing_paths=["/.*"]),
            "write purpose": lambda d: d["guard"]["writes"].append(
                {"purpose": "order", "method": "POST", "host": "api.example.com", "path": "/api/x"}),
            "write method GET": lambda d: d["guard"]["writes"][0].update(method="GET"),
            "write method PUT": lambda d: d["guard"]["writes"][0].update(method="PUT"),
            "write method DELETE": lambda d: d["guard"]["writes"][0].update(method="DELETE"),
            "write method PATCH": lambda d: d["guard"]["writes"][0].update(method="PATCH"),
            "landing names orders": lambda d: d["portal"].update(landing_paths=["/orders"]),
            "login path names wallet": lambda d: d["portal"].update(login_path="/wallet/login"),
            "missing code marker": lambda d: d["selectors"].pop("otp_marker"),
            "missing login error": lambda d: d["selectors"].pop("login_error"),
            "write names order": lambda d: d["guard"]["writes"][0].update(path="/api/orders"),
            "operations not a list": lambda d: d["guard"]["writes"][0].update(operations="_m=login"),
            "operation with space": lambda d: d["guard"]["writes"][0].update(operations=["_m=log in"]),
            "operation with regex": lambda d: d["guard"]["writes"][0].update(operations=["_m=.*"]),
            "operation naming wallet": lambda d: d["guard"]["writes"][0].update(operations=["_m=wallet_balance"]),
            "operation naming user": lambda d: d["guard"]["writes"][0].update(operations=["_m=user_login"]),
            "host pattern on an allowed write": lambda d: d["guard"]["writes"][0].update(host="api{n}.example.com"),
            "host pattern on a read host": lambda d: d["guard"].update(read_hosts=["cdn{n}.example.com"]),
            "quiet host pattern not in first label": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "ignored", "method": "POST", "host": "ingest.o{n}.example.net", "path": "/t"}]),
            "quiet host star": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "ignored", "method": "POST", "host": "*.example.net", "path": "/t"}]),
            "year option without picker": lambda d: d["selectors"].update(year_option="text={year}"),
            "year option without year": lambda d: d["selectors"].update(year_picker="#year", year_option="#y"),
            "quiet purpose": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "login", "method": "POST", "host": "api.example.com", "path": "/t"}]),
            "host with path": lambda d: d["guard"].update(read_hosts=["cdn.example.com/x"]),
            "host wildcard": lambda d: d["guard"].update(read_hosts=["*.example.com"]),
            "captcha host": lambda d: d["guard"].update(read_hosts=["www.google.com"]),
            "download template regex": lambda d: d["guard"].update(download_paths=["/files/.*"]),
            "missing selector": lambda d: d["selectors"].pop("summary_download"),
            "unknown selector": lambda d: d["selectors"].update(order_button="#x"),
            "placeholder selector": lambda d: d["selectors"].update(submit="REPLACE_WITH_SUBMIT"),
            "empty selector": lambda d: d["selectors"].update(submit=" "),
            "label with slash": lambda d: d["files"].update(label="a/b"),
            "relative folder": lambda d: d["paths"].update(state_dir="state"),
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
            "bare region over a public suffix": lambda d: d["guard"]["read_operations"][0].update(host="{region}.co.uk"),
            "region star": lambda d: d["guard"]["read_operations"][0].update(host="*-gw.example.com"),
            "region on a read host": lambda d: d["guard"].update(read_hosts=["{region}-gw.example.com"]),
            "region on a quiet write": lambda d: d["guard"].update(quiet_writes=[
                {"purpose": "ignored", "method": "POST", "host": "{region}.example.net", "path": "/t"}]),
            "region over a bot-check host": lambda d: d["guard"]["read_operations"][0].update(
                host="{region}-api.arkoselabs.com"),
            "read operation placeholder": lambda d: d["guard"]["read_operations"][0].update(
                operations=["REPLACE_WITH_COUNTRY_LIST_OPERATION_KEY"]),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                self.assert_refused(variant(mutate))
        self.assert_refused([])
        self.assert_refused(None)

    def test_l1c_shapes_are_accepted(self) -> None:
        data = filled_example()
        data["guard"]["writes"] = [{"purpose": "login", "method": "POST", "host": "api.example.com",
                                    "path": "/index.php/", "operations": ["_m=login", "auth.login"]}]
        data["guard"]["quiet_writes"] = [
            {"purpose": "ignored", "method": "POST", "host": "watch.example.net", "path": "/api/v{n}/collect"},
            {"purpose": "ignored", "method": "POST", "host": "portal.example.com", "path": "/cdn-cgi/rum"},
            {"purpose": "ignored", "method": "POST", "host": "o{n}.ingest.example.net",
             "path": "/api/{n}/envelope/"},
        ]
        data["selectors"].update(year_picker="#year", year_option="role=option[name=\"{year}\"]")
        config = parse_config(data)
        self.assertEqual(config.writes[0].operations, ("_m=login", "auth.login"))
        self.assertEqual(config.quiet_writes[2].host, "o{n}.ingest.example.net")
        self.assertTrue(config.has_login_write)

    def test_login_entry_may_wait_for_the_shape_capture(self) -> None:
        data = filled_example()
        data["guard"]["writes"] = []
        self.assertFalse(parse_config(data).has_login_write)

    def test_login_entry_must_pin_its_operation_key(self) -> None:
        for operations in ([], None, ["REPLACE_WITH_LOGIN_OPERATION_KEY"]):
            with self.subTest(operations=operations):
                data = filled_example()
                if operations is None:
                    data["guard"]["writes"][0].pop("operations")
                else:
                    data["guard"]["writes"][0]["operations"] = operations
                self.assert_refused(data)
        # An export entry needs no pin.
        data = filled_example()
        data["guard"]["writes"].append({"purpose": "statement_export", "method": "POST",
                                        "host": "api.example.com", "path": "/api/statements/export"})
        self.assertEqual(parse_config(data).writes[1].operations, ())

    def test_login_result_rule_is_optional_and_strict(self) -> None:
        self.assertIsNone(parse_config(filled_example()).login_result)
        data = filled_example()
        data["portal"]["login_result"] = {"field": "ret", "success": [0]}
        rule = parse_config(data).login_result
        self.assertEqual((rule.field, rule.success), ("ret", (0,)))
        self.assertTrue(rule.accepts(0))
        self.assertFalse(rule.accepts(False))  # false is not 0
        self.assertFalse(rule.accepts("0"))
        self.assertFalse(rule.accepts(10012))
        for name, value in {
            "field outside the fixed list": {"field": "msg", "success": [0]},
            "no success values": {"field": "ret", "success": []},
            "success not a list": {"field": "ret", "success": 0},
            "success object": {"field": "ret", "success": [{"a": 1}]},
            "success decimal": {"field": "ret", "success": [0.5]},
            "success too large": {"field": "ret", "success": [1234567]},
            "success text with a space": {"field": "result", "success": ["signed in"]},
            "success placeholder": {"field": "result", "success": ["REPLACE_WITH_LOGIN_SUCCESS"]},
            "unknown key": {"field": "ret", "success": [0], "message": "ok"},
            "missing field": {"success": [0]},
        }.items():
            with self.subTest(name=name):
                data = filled_example()
                data["portal"]["login_result"] = value
                self.assert_refused(data)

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

    def test_check_config_command_is_offline(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text(json.dumps(filled_example()), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main(["--config", str(path), "check-config"])
            self.assertEqual(status, 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["code"], "LL_OK")
            self.assertEqual(result["writes"][0]["purpose"], "login")
            self.assertIs(result["login_write"], True)
            self.assertEqual(result["login_operations"], ["_m=login"])
            self.assertEqual(result["writes"][0]["operations"], ["_m=login"])
            self.assertEqual(result["quiet_writes"], [])
            self.assertEqual(result["read_operations"], [{"method": "GET", "host": "{region}-gw.example.com",
                                                          "path": "/index.php/", "operations": ["_m=country_list"]}])
            self.assertIsNone(result["login_result"])

            # The captured gateway login shape (fake host), pinned with a result rule.
            data = filled_example()
            data["guard"]["writes"] = [{"purpose": "login", "method": "POST", "host": "sg-api.example.com",
                                        "path": "/index.php/", "operations": ["_m=login_by_email_pwd"]}]
            data["portal"]["login_result"] = {"field": "ret", "success": [0]}
            path.write_text(json.dumps(data), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main(["--config", str(path), "check-config"])
            self.assertEqual(status, 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["login_operations"], ["_m=login_by_email_pwd"])
            self.assertEqual(result["writes"], [{"purpose": "login", "method": "POST", "host": "sg-api.example.com",
                                                 "path": "/index.php/", "operations": ["_m=login_by_email_pwd"]}])
            self.assertEqual(result["login_result"], {"field": "ret", "success": [0]})
            path.write_text(json.dumps(filled_example()), encoding="utf-8")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main(["--config", str(EXAMPLE), "check-config"])
            self.assertEqual(status, 2)
            self.assertEqual(json.loads(out.getvalue())["code"], "LL_CONFIG_INVALID")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main(["--config", str(path), "download", "--month", "2026-13"])
            self.assertEqual(status, 2)

            # capture-shapes takes no month and no --shapes (it always prints shapes).
            for argv in (["capture-shapes", "--month", "2026-11"], ["capture-shapes", "--shapes"]):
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
        self.refused(lambda c: c["guard"]["writes"][0].update(path="/api/v{n}/login"))

    def test_download_path_takes_no_digit_pattern(self) -> None:
        self.refused(lambda c: c["guard"].update(download_paths=["/files/{n}"]))

    def test_quiet_path_takes_digit_pattern_in_one_segment_only(self) -> None:
        self.refused(lambda c: c["guard"].update(quiet_writes=[
            {"purpose": "ignored", "method": "POST", "host": "t.example.net", "path": "/a{n}/b{n}"}]))

    def test_page_paths_take_no_digit_pattern(self) -> None:
        self.refused(lambda c: c["portal"].update(landing_paths=["/home{n}"]))


if __name__ == "__main__":
    unittest.main()
