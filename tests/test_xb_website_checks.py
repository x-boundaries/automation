"""The website checks' shared code, queries, export and runbook (#325 row 49).

How the four workflows behave as a whole is in tests/test_xb_website_checks_same_day.py. Offline: no n8n, no Shopify.
"""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import n8n_code_runtime as runtime  # noqa: E402
import test_xb_website_checks_same_day as same_day  # noqa: E402

WF = ROOT / "n8n-workflows"
SHARED = WF / "shared" / "xb_website_checks.js"
RUNBOOK = same_day.RUNBOOK
CI = ROOT / ".github" / "workflows" / "xb-website-checks-tests.yml"
LOOP = "One Order At A Time"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def shared(call):
    """What the shared code answers to one expression."""
    code = SHARED.read_text(encoding="utf-8") + "\nreturn [{ json: { out: %s } }];" % call
    (result,) = runtime.run_code_steps([{"code": code, "input": [{"json": {}}]}])
    assert result["ok"], result
    return result["output"][0]["json"]["out"]


class ExportRules:
    """What holds for every export. Each class below says what is its own: PATH, QUERIES, WORDS, NAMED, WHEN, SETTINGS, KINDS, SENDERS, SAVE, CODE."""

    SAVE_FAILS = None  # the run ends there
    SAVE_AGAIN = None
    SHOP = {"API_VERSION": "2026-10", "SHOP_DOMAIN": "REPLACE_WITH_SHOPIFY_SHOP_DOMAIN"}
    URL = r"^=https://\{\{ \$\('Run Settings'\)\.first\(\)\.json\.SHOP_DOMAIN \}\}/admin/"

    @classmethod
    def setUpClass(cls):
        cls.workflow = load(cls.PATH)
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}
        cls.text = cls.PATH.read_text(encoding="utf-8")

    def of_type(self, kind):
        return [node for node in self.workflow["nodes"] if node["type"] == "n8n-nodes-base." + kind]

    def queries(self):
        return [match for node in self.of_type("httpRequest")
                for match in re.findall(r"query: '(query [^']+)'", node["parameters"].get("jsonBody", ""))]

    def test_no_query_asks_for_a_buyers_details(self):
        queries = self.queries()
        self.assertEqual(len(queries), self.QUERIES)
        words = set(re.findall(r"[A-Za-z]+", " ".join(queries)))
        # Every word of the queries, so that a new field fails here until somebody has looked at it.
        self.assertEqual(words, self.WORDS)
        # `name` is only ever the order's number, a shop, a kind of quantity or the heading of a column.
        flat = " ".join(queries)
        self.assertEqual(sorted(re.findall(r"(\w+(?:\([^)]*\))?) \{ (?:id )?name\b", flat)), self.NAMED)
        for word in ("customer", "email", "phone", "address", "note", "billing", "shipping", "displayname", "firstname", "lastname"):
            self.assertNotIn(word, flat.lower())

    def test_nothing_is_written_to_shopify(self):
        for query in self.queries():
            self.assertTrue(query.startswith("query "), query)
        self.assertNotRegex(self.text, r"(?i)\bmutation\b")
        for node in self.of_type("httpRequest"):
            self.assertRegex(node["parameters"]["url"], self.URL)
            self.assertEqual(node["parameters"]["options"]["redirect"], {"redirect": {"followRedirects": False}}, node["name"])

    def test_the_export_is_off_and_holds_no_secret(self):
        self.assertIs(self.workflow["active"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn('"credentials"', self.text)
        self.assertNotIn("pinData", self.workflow)
        settings = self.workflow["settings"]
        self.assertEqual((settings["saveDataErrorExecution"], settings["saveDataSuccessExecution"], settings["saveManualExecutions"],
                          settings["saveExecutionProgress"], settings["timezone"]), ("none", "none", False, False, "Asia/Singapore"))
        values = {a["name"]: a["value"] for a in self.nodes["Run Settings"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(values, {"DRY_RUN": True, "STARTED_AT": "={{ Date.now() }}", **self.SHOP, **self.SETTINGS})
        (trigger,) = self.of_type("scheduleTrigger")
        self.assertEqual(trigger["parameters"]["rule"]["interval"], [self.WHEN])
        setup = self.nodes["Setup"]["parameters"]["content"]
        for placeholder in set(re.findall(r"REPLACE_WITH_[A-Z_]+", self.text)):
            self.assertIn(placeholder, setup)

    def test_emails_leave_only_through_our_own_alert_sender(self):
        kinds = {node["type"].split(".")[-1] for node in self.workflow["nodes"]}
        self.assertEqual(kinds, {"scheduleTrigger", "manualTrigger", "set", "httpRequest", "dataTable", "code", "if", "executeWorkflow", "stickyNote"} | self.KINDS)
        senders = self.of_type("executeWorkflow")
        self.assertEqual([n["name"] for n in senders], self.SENDERS)
        for node in senders:
            self.assertEqual(node["parameters"]["workflowId"]["value"], "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID")
            self.assertEqual(node["parameters"]["workflowInputs"]["value"]["system"], "WEBSITE")
            self.assertNotIn("retryOnFail", node, "a second try could send a second email")

    def test_a_failed_step_goes_on_except_the_one_that_writes_the_run(self):
        for node in self.of_type("httpRequest") + self.of_type("dataTable") + self.of_type("code") + self.of_type("executeWorkflow"):
            expected = self.SAVE_FAILS if node["name"] in (self.SAVE, self.SAVE_AGAIN) else "continueRegularOutput"
            self.assertEqual(node.get("onError"), expected, node["name"])
            outputs = 2 if expected == "continueErrorOutput" else 1
            self.assertEqual(len(self.workflow["connections"].get(node["name"], {"main": [[]]})["main"]), outputs, node["name"])

    def test_the_code_steps_fit_n8ns_limits(self):
        steps = self.of_type("code")
        self.assertEqual([node["name"] for node in steps], self.CODE)
        marks = []
        for node in steps:
            code = runtime.code_only(node["parameters"]["jsCode"])
            for name in runtime.MISSING_NAMES + ("require",):
                self.assertNotRegex(code, r"(?<![.\w$])%s\b" % re.escape(name), node["name"])
            marks.append(re.search(r"const MARK = '([^']+)'", node["parameters"]["jsCode"]).group(1))
        self.assertEqual(len(set(marks)), len(steps), "a step that hands on the other step's result must not look like its own")
        for mark in marks:
            self.assertIn("$json.mark === '%s'" % mark, self.text)

    def test_every_step_reads_an_earlier_step_by_its_good_output(self):
        for node in self.workflow["nodes"]:
            if node["type"].endswith("stickyNote"):
                continue
            for earlier, call in re.findall(r"\$\('([^']+)'\)\.(\w+(?:\(\d*\))?)", json.dumps(node["parameters"])):
                self.assertIn(earlier, self.nodes)
                if call in ("first()", "all()"):
                    self.assertEqual(runtime.nearest_output(self.workflow, node["name"], earlier), 0, (node["name"], earlier))
                    self.assertNotEqual(earlier, LOOP, "name the loop's output: 0 is done, 1 is the order in hand")

    def test_no_expression_ends_too_early(self):
        # n8n ends an expression at the first pair of closing braces.
        def values(thing):
            if isinstance(thing, dict):
                for key, value in thing.items():
                    if key not in ("jsCode", "content"):
                        yield from values(value)
            elif isinstance(thing, list):
                for value in thing:
                    yield from values(value)
            elif isinstance(thing, str) and thing.startswith("="):
                yield thing
        for node in self.workflow["nodes"]:
            for value in values(node["parameters"]):
                self.assertEqual(value.count("{{"), value.count("}}"), (node["name"], value[:80]))


def hourly(minute):
    return {"field": "hours", "hoursInterval": 1, "triggerAtMinute": minute}


class ExportTests(ExportRules, unittest.TestCase):
    PATH = same_day.WORKFLOW
    WORDS = {
        "query", "CancelledOrders", "NoStockItems", "String", "ID", "search", "recent", "after", "first", "sortKey", "id",
        "orders", "order", "pageInfo", "hasNextPage", "endCursor", "nodes", "name", "cancelledAt", "cancelReason", "updatedAt",
        "createdAt", "lineItems", "title", "variantTitle", "sku", "quantity", "variant", "sellableOnlineQuantity",
        "inventoryPolicy", "product", "status", "onlineStoreUrl", "inventoryItem", "tracked", "inventoryLevels", "location", "fulfillsOnlineOrders",
        "quantities", "names", "available"}
    NAMED = ["location", "nodes", 'quantities(names: ["available"])']
    QUERIES, WHEN, SETTINGS, KINDS = 2, hourly(20), {"LOOK_BACK_DAYS": 3}, {"splitInBatches"}
    SENDERS, SAVE, CODE = ["Send No-Stock Email", "Send Did-Not-Run Email"], "Save This Run", [same_day.CHOOSE, same_day.DECIDE]


class SecondExportTests(ExportRules, unittest.TestCase):
    PATH = same_day.SECOND
    WORDS = {
        "query", "NewOrders", "VisitorCounts", "String", "search", "recent", "after", "first", "sortKey", "ID", "id", "orders", "pageInfo",
        "hasNextPage", "endCursor", "nodes", "name", "createdAt", "cancelledAt", "displayFulfillmentStatus", "risk", "recommendation",
        "assessments", "riskLevel", "by", "day", "country", "days", "countries", "shopifyqlQuery", "parseErrors", "parseWarnings",
        "tableData", "columns", "rows"}
    NAMED = ["columns", "columns", "nodes"]
    QUERIES, WHEN, KINDS = 2, hourly(40), {"splitOut"}
    SETTINGS = {"LOOK_BACK_DAYS": 3, "HIGH_RISK_ON": True, "CHECKOUTS_ON": False, "COUNTRY_LIMIT": 20, "DAY_LIMIT": 50, "LATE_RISK_DAYS": 14}
    SENDERS, SAVE, CODE = ["Send Website Email", "Send Did-Not-Run Email"], "Save The Runs", [same_day.TELL]

    def test_the_question_about_visitors_leaves_nobody_out(self):
        """Card testing is done by bots, so a filter for human visitors would hide it."""
        dates = self.nodes["Work Out Dates"]["parameters"]["assignments"]["assignments"][0]["value"]
        self.assertEqual(len(re.findall(r"FROM sessions SHOW", dates)), 2)
        self.assertNotRegex(self.text, r"(?i)\bWHERE\s+\w+\s*(?:=|IN\b|IS\b|!=)|human_or_bot|session_is_human")

    def test_the_log_of_sent_emails_is_read_whole_and_nothing_cleans_it(self):
        """What was told is only written there, so its rows must outlive the days that a check looks back."""
        read = self.nodes["Read Told Emails"]["parameters"]
        self.assertEqual((read["operation"], read["returnAll"], "limit" in read), ("get", True, False))
        self.assertEqual({one["keyName"]: one["keyValue"] for one in read["filters"]["conditions"]}, {"system": "WEBSITE", "outcome": "sent"})
        uses = {(node["parameters"].get("operation"), path.name) for path in (ROOT / "n8n-workflows").glob("*.workflow.json") for node in load(path)["nodes"]
                if node["type"] == "n8n-nodes-base.dataTable" and node["parameters"]["dataTableId"]["value"] == same_day.LOG_TABLE}
        self.assertEqual({operation for operation, _ in uses}, {"get", "insert"})
        self.assertIn(("insert", "ops_alert_email.workflow.json"), uses)
        rule = (ROOT / "docs" / "ops_alert_email_log.md").read_text(encoding="utf-8")
        days = re.search(r"must keep at least the last \*\*(\d+) days\*\*", rule)
        self.assertGreater(int(days.group(1)), max(self.run_settings()[name] for name in ("LOOK_BACK_DAYS", "LATE_RISK_DAYS")) + 1)

    def run_settings(self):
        return {one["name"]: one["value"] for one in self.nodes["Run Settings"]["parameters"]["assignments"]["assignments"]}

    def test_the_two_apps_never_mix(self):
        for step, token in ((same_day.NEW_ORDERS, same_day.ORDERS_TOKEN), (same_day.COUNTS, same_day.COUNTS_TOKEN)):
            headers = json.dumps(self.nodes[step]["parameters"]["headerParameters"])
            self.assertEqual(re.findall(r"\$\('([^']+)'\)", headers), [token])


class ThirdExportTests(ExportRules, unittest.TestCase):
    PATH = same_day.THIRD
    WORDS = {
        "query", "ActivePrices", "String", "after", "first", "sortKey", "ID", "id", "limit", "null", "status", "active", "product", "title",
        "productsCount", "productVariants", "variantsCount", "count", "precision", "price", "compareAtPrice", "pageInfo", "hasNextPage", "endCursor", "nodes"}
    NAMED = []
    QUERIES, WHEN, SETTINGS, KINDS = 1, {"field": "days", "daysInterval": 1, "triggerAtHour": 7, "triggerAtMinute": 10}, {}, set()
    SENDERS, SAVE, CODE = ["Send Price Email", "Send Did-Not-Run Email"], "Save This Run", [same_day.FIND]

    def test_it_signs_in_as_the_other_checks_do(self):
        """The same app, so the same step: only its place on the canvas and its id differ."""
        other = next(node for node in load(same_day.WORKFLOW)["nodes"] if node["name"] == same_day.TOKEN)
        own = self.nodes[same_day.TOKEN]
        self.assertEqual({**own, "id": "", "position": []}, {**other, "id": "", "position": []})

    def test_the_pages_never_ask_faster_than_shopify_allows(self):
        # 100 points a second on the smallest plan (shopify.dev, "GraphQL Admin API rate limits"); one page asks for some 400 at most.
        paging = self.nodes[same_day.PRICES]["parameters"]["options"]["pagination"]["pagination"]
        self.assertGreaterEqual(paging["requestInterval"], 4000)


    def test_the_last_look_is_the_newest_row_of_this_check_alone(self):
        """Row 178: an older row, or one of another check, would bring back what was told long ago, or forget it."""
        read = self.nodes[same_day.LAST_LOOK]
        self.assertEqual(read["parameters"], {
            "resource": "row", "operation": "get", "dataTableId": self.nodes[self.SAVE]["parameters"]["dataTableId"], "matchType": "allConditions",
            "filters": {"conditions": [{"keyName": "check_name", "condition": "eq", "keyValue": "small_markdowns"}]},
            "returnAll": False, "limit": 1, "orderBy": True, "orderByColumn": "id", "orderByDirection": "DESC"})
        self.assertEqual(self.nodes[self.SAVE]["parameters"]["columns"]["value"]["check_name"], "small_markdowns")
        self.assertIs(read["alwaysOutputData"], True)


class FourthExportTests(ExportRules, unittest.TestCase):
    PATH = same_day.FOURTH
    SHOP, URL = {}, r"^(=https://\{\{ \$\('Run Settings'\)\.first\(\)\.json\.SITE_DOMAIN \}\}/(collections)?|https://www\.google\.com/generate_204|https://www\.cloudflare\.com/cdn-cgi/trace)$"
    QUERIES, WORDS, NAMED = 0, set(), []
    WHEN, SETTINGS, KINDS = {"field": "minutes", "minutesInterval": 10}, {"SITE_DOMAIN": "REPLACE_WITH_WEBSITE_DOMAIN"}, {"wait", "stopAndError"}
    SENDERS, SAVE, CODE = ["Send Site Email", "Send Did-Not-Run Email", "Send Not-Written Email"], "Save This Look", [same_day.JUDGE_SITE]
    SAVE_FAILS, SAVE_AGAIN = "continueErrorOutput", same_day.SAVE_AGAIN

    def test_it_looks_as_politely_as_a_visitor(self):
        """Only GET, no key, a plain client name, no second try within a look, and a pause between the two pages of the shop."""
        for node in self.of_type("httpRequest"):
            asked = node["parameters"]
            self.assertEqual((asked["method"], asked["authentication"], "body" in json.dumps(asked).lower()), ("GET", "none", False), node["name"])
            self.assertEqual(asked["headerParameters"]["parameters"], [{"name": "User-Agent", "value": "Website-Uptime-Check/1.0"}])
            self.assertNotIn("retryOnFail", node)
        pause = self.nodes["Pause Between The Pages"]["parameters"]
        self.assertEqual((pause["unit"], pause["amount"] >= 10), ("seconds", True))

    def test_a_look_is_over_before_the_next_one_starts(self):
        waits = sum(node["parameters"]["options"]["timeout"] for node in self.of_type("httpRequest")) / 1000 + sum(node["parameters"]["amount"] for node in self.of_type("wait"))
        self.assertLess(waits, 120)

    def test_a_failed_save_is_tried_again_and_then_ends_the_run_as_failed(self):
        """#325 row 72: n8n never repeats a Data Table step that goes on after an error, so the second try is a step of its own."""
        save, again = self.nodes["Save This Look"], self.nodes[self.SAVE_AGAIN]
        self.assertEqual(save["parameters"], again["parameters"])
        self.assertNotIn("$json", json.dumps(again["parameters"]), "what comes in there is the error, not the row")
        for path in sorted(WF.glob("*.workflow.json")):
            for node in load(path)["nodes"]:
                if node["type"] == "n8n-nodes-base.dataTable" and node.get("onError"):
                    self.assertNotIn("retryOnFail", node, (path.name, node["name"], "it would never try again"))
        ways = self.workflow["connections"]
        self.assertEqual(ways["Save This Look"]["main"], [[], [{"node": "Wait Before Saving Again", "type": "main", "index": 0}]])
        self.assertEqual(ways["Wait Before Saving Again"]["main"], [[{"node": self.SAVE_AGAIN, "type": "main", "index": 0}]])
        self.assertEqual(ways[self.SAVE_AGAIN]["main"], [[], [{"node": "Outage Not Told", "type": "main", "index": 0}]])
        for step in ("Outage Not Told", "Send Not-Written Email"):
            self.assertEqual(ways[step]["main"][-1][0]["node"], "End Run As Failed")

    def test_the_rows_that_it_reads_reach_back_two_weeks(self):
        read = self.nodes["Read Earlier Looks"]["parameters"]
        self.assertEqual((read["orderByColumn"], read["orderByDirection"]), ("id", "DESC"))
        self.assertGreaterEqual(read["limit"], 14 * 24 * 6)


class SharedCodeTests(unittest.TestCase):
    def test_the_copies_in_the_steps_are_current(self):
        for script in ("generate_website_checks_code.py", "generate_email_render.py"):
            done = subprocess.run([sys.executable, str(WF / "scripts" / script), "--check"], capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_shared_code_knows_every_system_of_the_sender(self):
        code = next(n for n in load(same_day.SENDER)["nodes"] if n["name"] == "Validate Alert Request")["parameters"]["jsCode"]
        theirs = re.findall(r"'([^']+)'", re.search(r"const SYSTEMS = \[(.*?)\];", code).group(1))
        self.assertEqual(shared("XB_ALERT_SYSTEMS"), theirs)

    def test_what_an_answer_is_worth(self):
        for answer, code in [
                ({"data": {"orders": {}}}, ""),
                ({"data": {}, "errors": []}, ""),
                ({"data": None}, "no_answer"), ({}, "no_answer"), (None, "no_answer"), ("<html>", "no_answer"),
                ({"error": "connect ETIMEDOUT"}, "no_answer"),
                ({"error": {"message": "Request failed with status code 403"}}, "shop_refused"),
                ({"error": {"httpCode": "401", "message": "x"}}, "shop_refused"),
                ({"error": {"httpCode": "429"}}, "shop_busy"),
                ({"error": {"status": 502}}, "shop_error"),
                ({"errors": "[API] Invalid API key or access token"}, "shop_refused"),
                ({"data": {"orders": {}}, "errors": [{"message": "Access denied for orders field."}]}, "shop_refused"),
                ({"errors": [{"message": "x", "extensions": {"code": "THROTTLED"}}]}, "shop_busy"),
                ({"errors": [{"message": "Field 'x' doesn't exist"}]}, "shop_error"),
                ({"data": {"orders": {}}, "extensions": {"search": [{"warnings": [{"field": "status"}]}]}}, "search_ignored"),
                ({"data": {"orders": {}}, "extensions": {"search": [{"path": ["orders"]}]}}, "")]:
            with self.subTest(answer=answer):
                self.assertEqual(shared("xbShopProblem(%s)" % json.dumps(answer)), code)

    def test_text_of_the_shop_fits_the_sender(self):
        for value, text in [("Fake Tent", "Fake Tent"), (None, "none"), ("\u767b\u5c71", "none"), ("Caf\u00e9 \u2013 2\u00d73", "Cafe - 2x3"), ("C\u00f4te", "Cote"),
                            ("HEALTH bar", "Health bar"), ("A" * 40, "A" * 30 + "..."), ("two\n lines", "two lines")]:
            with self.subTest(value=value):
                self.assertEqual(shared("xbShopText(%s, 30, 'none')" % json.dumps(value)), text)


class RunbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = RUNBOOK.read_text(encoding="utf-8")

    def rows(self, heading):
        part = self.text[self.text.index(heading):]  # up to the next table
        return dict(re.findall(r"(?m)^\| `([a-z_]+)` \| (string|number|boolean) \|", part.split("\n\n**", 1)[0].split("\n## ", 1)[0]))

    def test_the_tables_are_the_ones_the_workflow_writes(self):
        self.assertEqual(self.rows("**`xb_website_check_runs`**"), same_day.RUNS)
        self.assertEqual(self.rows("**`xb_orders_no_stock`**"), same_day.ORDERS)
        nodes = {node["name"]: node for node in load(same_day.WORKFLOW)["nodes"]}
        nodes.update({node["name"]: node for node in load(same_day.SECOND)["nodes"] if node["name"] == "Save The Runs"})
        nodes["Save Of The Prices"] = next(node for node in load(same_day.THIRD)["nodes"] if node["name"] == "Save This Run")
        nodes.update({node["name"]: node for node in load(same_day.FOURTH)["nodes"] if node["name"] in (same_day.SAVE, same_day.SAVE_AGAIN)})
        for name, columns in ((same_day.SAVE, same_day.RUNS), (same_day.SAVE_AGAIN, same_day.RUNS), ("Save Of The Prices", same_day.RUNS), ("Save This Run", same_day.RUNS), ("Save The Runs", same_day.RUNS), ("Put New Order On List", same_day.ORDERS), ("Save Order First", same_day.ORDERS), ("Save Order After", same_day.ORDERS)):
            schema = {c["id"]: c["type"] for c in nodes[name]["parameters"]["columns"]["schema"]}
            # Only the price check and the site check remember in `told` what they told.
            not_theirs = ("cause",) if name in ("Save Of The Prices", same_day.SAVE, same_day.SAVE_AGAIN) else ("cause", "told")
            self.assertEqual(schema, {key: kind for key, kind in columns.items() if key not in not_theirs}, name)
            self.assertEqual(set(nodes[name]["parameters"]["columns"]["value"]), set(schema), name)

    def test_the_table_of_states_is_the_one_of_the_code(self):
        part = self.text[self.text.index("## The states of an order"):self.text.index("## When a check did not run")]
        listed = re.findall(r"(?m)^\| `([a-z]+)` \| ", part)
        code = "\n".join(node["parameters"].get("jsCode", "") for node in load(same_day.WORKFLOW)["nodes"])
        used = set(re.findall(r"state: (?:(?:reminder|order\.reminders) >= REMINDERS \? )?'([a-z]+)'", code)) | set(re.findall(r"state === '([a-z]+)'", code))
        self.assertEqual(sorted(set(listed)), sorted(used))
        self.assertIn("**14 days**", part)
        self.assertIn("const WATCH_DAYS = 14;", code)

    def test_every_code_has_a_row_and_words_for_the_email(self):
        listed = set(re.findall(r"(?m)^\| `([a-z0-9_]+)` \| ", self.text[self.text.index("## When a check did not run"):self.text.index("## The two tables")]))
        text = SHARED.read_text(encoding="utf-8")
        words = text[text.index("const XB_NOT_RUN_WORDS"):text.index("const xbNotRunAlert")]
        self.assertEqual(set(re.findall(r"(?m)^  ([a-z0-9_]+): '", words)), listed)
        nodes = [node for path in (same_day.WORKFLOW, same_day.SECOND, same_day.THIRD, same_day.FOURTH) for node in load(path)["nodes"]]
        code = "\n".join([text] + [node["parameters"]["jsCode"] for node in nodes if "jsCode" in node["parameters"]])
        used = set(re.findall(r"(?:stop|fault)\('([a-z0-9_]+)'", code)) | set(re.findall(r"return '([a-z]+_[a-z0-9_]+)'", code))
        used |= set(re.findall(r"[?:] '([a-z]+_[a-z]+)'", re.sub(r"(?m)^// .*$", "", text)))
        used |= {a["value"] for node in nodes for a in node["parameters"].get("assignments", {}).get("assignments", []) if a["name"] == "problem"}
        used |= {code for node in nodes for a in node["parameters"].get("assignments", {}).get("assignments", []) if a["name"] == "result"
                 for code in re.findall(r"code: (?:on \? )?'([a-z_]+)'", a["value"])}
        used |= {code for node in nodes for a in node["parameters"].get("assignments", {}).get("assignments", []) if a["name"] == "alert"
                 for code in re.findall(r"code: '([a-z_]+)'", a["value"])}
        self.assertEqual(used, listed)

    def test_the_apps_rights_and_customer_data_are_the_smallest(self):
        self.assertIn("exactly four rights: `read_orders`, `read_products`, `read_inventory` and `read_locations`", self.text)
        self.assertNotRegex(self.text, r"`write_\w+`|`read_all_orders`|`read_customers`")
        self.assertIn("**level 1** of protected customer data", self.text)
        self.assertIn("exactly one right: `read_reports`", self.text)
        self.assertIn("**level 2** of protected customer data", self.text)

    def test_the_limits_and_settings_of_the_second_workflow_are_the_ones_of_the_runbook(self):
        nodes = {node["name"]: node for node in load(same_day.SECOND)["nodes"]}
        part = self.text[self.text.index("## Settings"):self.text.index("## Live steps")]
        listed = set(re.findall(r"(?m)^\| `([A-Z_]+)` \| ", part))
        values = {a["name"]: a["value"] for a in nodes["Run Settings"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(listed, set(values) - {"STARTED_AT"} | {"SITE_DOMAIN"})
        self.assertIn("**%d or more** visitors at the checkout and no order" % values["COUNTRY_LIMIT"], self.text)
        self.assertIn("**more than %d** visitors at the checkout" % values["DAY_LIMIT"], self.text)
        self.assertIn("const JUDGE_FROM = 8;", nodes[same_day.TELL]["parameters"]["jsCode"])
        self.assertIn("from 08:00", self.text[self.text.index("## High-risk orders and checkouts"):])

    def test_the_log_is_shown_to_reach_back_as_far_as_the_second_workflow_reads(self):
        """#325 row 64: step C1 looks at the oldest row of the sender's log, and the check needs LATE_RISK_DAYS plus one day of it."""
        nodes = {node["name"]: node for node in load(same_day.SECOND)["nodes"]}
        values = {a["name"]: a["value"] for a in nodes["Run Settings"]["parameters"]["assignments"]["assignments"]}
        step = re.search(r"(?m)^\| C1 \| .*$", self.text).group(0)
        self.assertIn("it must be more than **%d days** old" % (values["LATE_RISK_DAYS"] + 1), step)
        self.assertNotIn("older than a week", self.text)

    def test_the_rules_of_the_site_check_are_the_ones_of_the_runbook(self):
        nodes = {node["name"]: node for node in load(same_day.FOURTH)["nodes"]}
        code = nodes[same_day.JUDGE_SITE]["parameters"]["jsCode"]
        part = self.text[self.text.index("## Site down"):self.text.index("## When a check did not run")]
        self.assertIn("const GAP = 35 * 60000;", code)
        self.assertIn("const BLOCKED = [403, 429, 430];", code)
        for words in ("every 10 minutes", "up to 30 minutes apart", "403, 429 or 430", "within about 20 minutes", "one row an hour", "waits five seconds and tries once more", "one email about missed looks a day for each code", "all n8n tables are full", "one leaves at once** (`row_not_saved`)",
                      "once a day for each code", "an outage would not be seen"):
            self.assertIn(words, part)
        self.assertIn("about two weeks", part)
        for says in re.findall(r"is\('(?:up|down|blocked)', '([^']+)'\)", code):
            self.assertIn("`%s`" % says, part)
        steps = re.findall(r"(?m)^\| (S\d) \| .* \| (.+) \|$", self.text)
        self.assertEqual([name for name, _ in steps], ["S1", "S2", "S3", "S4", "S5"])
        trial = re.search(r"(?m)^\| S3 \| .*$", self.text).group(0)
        self.assertIn("Delete the rows", trial, "an outage of the trial must not stay open")
        self.assertIn("one email `Site check did not run` with `no_internet`", trial, "this email must have left once before the switch-on")
        self.assertEqual(dict(steps)["S4"], "Undo HW5, then deactivate the workflow")

    def test_switching_one_check_off_again_keeps_the_others_watched(self):
        """`website_checks` `off` in the health settings stops the watch on all four, so no step switches it off on its own (#268 row 200)."""
        undo = dict(re.findall(r"(?m)^\| ([A-Z]\d) \| .* \| (.+) \|$", self.text))
        self.assertEqual({step: undo[step] for step in ("W9", "P4", "S4")},
                         {step: "Undo %s, then deactivate the workflow" % health for step, health in (("W9", "HW2"), ("P4", "HW4"), ("S4", "HW5"))})
        self.assertNotIn("`website_checks` to `off`", self.text)

    def test_the_health_check_can_learn_any_of_the_checks_first(self):
        """The no-stock check may still be off when the price check or the site check goes live; its entry then keeps the placeholder (#268 row 188)."""
        text = (ROOT / "docs" / "daily_health_check.md").read_text(encoding="utf-8")
        steps = {name: re.search(r"(?m)^\| %s \| .*website_checks\.md.*$" % name, text).group(0) for name in ("HW2", "HW4", "HW5")}
        self.assertIn("**When the no-stock check is not switched on yet,** its entry in the same copy reads `REPLACE_WITH_WEBSITE_CHECKS_WORKFLOW_ID` with `bind_later: true`", steps["HW4"])
        self.assertIn("what HW4 says about the no-stock check holds here too", steps["HW5"])
        for name in ("HW4", "HW5"):
            self.assertNotIn("on the day of HW2 when that comes later", steps[name])
        self.assertIn("with the ID of that workflow in place of `REPLACE_WITH_WEBSITE_CHECKS_WORKFLOW_ID`", steps["HW2"])
        self.assertIn("each check that is switched on has its workflow ID, and none is `''`", steps["HW2"])
        self.assertIn("set to `on` at step HW2, HW4 or HW5", text)

    def test_the_limits_of_the_price_check_are_the_ones_of_the_runbook(self):
        code = next(node for node in load(same_day.THIRD)["nodes"] if node["name"] == same_day.FIND)["parameters"]["jsCode"]
        part = self.text[self.text.index("## Small markdowns"):self.text.index("## When a check did not run")]
        self.assertIn("const MEMBER = 15;", code)
        self.assertIn("const BIRTHDAY = 20;", code)
        for words in ("Less than 15% lower", "15% to under 20% lower", "20% lower or more", "at 07:10"):
            self.assertIn(words, part)

    def test_the_words_of_the_price_check_are_the_ones_of_the_runbook(self):
        """Rows 172 and 173: the runbook's table has every wording of the email, and the owner's part has every step."""
        part = self.text[self.text.index("## Small markdowns"):self.text.index("### The sale label")]
        for words in (same_day.MEMBERS, same_day.BIRTHDAYS, same_day.LEFT, "0.00 too", same_day.BIG, "`%s" % same_day.BEHIND):
            self.assertIn(words, part)
        code = next(node for node in load(same_day.THIRD)["nodes"] if node["name"] == same_day.FIND)["parameters"]["jsCode"]
        self.assertIn("One email names %s at most" % re.search(r"const BIG_ROWS = (\d+);", code).group(1), part)
        # Row 184: what putting the small one back costs, and how step P3 proves that the check remembers.
        self.assertRegex(part, r"\*\*A product with both kinds,\*\* .*Until the big one ends, the size that was put back sells at its full price and gets no member discount\.")
        self.assertIn("When a big markdown was named, both rows hold the same text in `told`, and `xb_alert_email_log` has no `folded` row for it",
                      re.search(r"(?m)^\| P3 \| .*$", self.text).group(0))
        owner = self.text[self.text.index("**Prices that clash with the member discount:**"):self.text.index("**All of them:**")]
        back, empty, wait, left, big = (owner.index(words) for words in (
            "set each price that is lowered by less than 20% back to the old price", 'Empty "Compare-at price" on every size, except where 20% or more is off',
            "Make no automatic discount yet", '"not lowered":** only empty', "**%s:**" % same_day.BIG))
        self.assertEqual(sorted((back, empty, wait, left, big)), [back, empty, wait, left, big])

    def label(self):
        return self.text[self.text.index("### The sale label"):self.text.index("## Site down")]

    def step_p4(self):
        return re.search(r"(?m)^\| P4 \| .*$", self.text).group(0)

    def test_the_discount_is_made_before_the_sale_goes_on_the_labels_list(self):
        """Row 177: an entry on the list shows at once, so the other way round the page shows a price that the cart does not give."""
        steps = re.findall(r"(?m)^\d\. (.*)$", self.label())
        self.assertEqual([re.split(r"[:.]", step)[0] for step in steps], [
            'Make the automatic discount, with "combine with product discounts" on', "Then put the sale on the list of the sale label", "Put one of the items in the cart"])

    def test_the_runbook_says_what_staff_do_until_the_sale_label_is_live(self):
        """Rows 176, 178 and 179: no automatic discount yet, and a big markdown on some sizes only stays, with its product out of the member discount."""
        switch_on = self.step_p4()
        self.assertRegex(switch_on, r"Until \[the sale label\]\(#the-sale-label\) is live,\*\* staff leave out the automatic discount")
        self.assertIn("**A markdown of 20% or more on some sizes only stays as it is.** Its product stays out of the member discount as long as one of its sizes has an old price, "
                      "also after the label is live", switch_on)
        self.assertIn("**Big markdowns on some sizes only do not change on that day:**", self.label())
        self.assertNotRegex(self.text, r"until (\[)?the (sale )?label is live, and the check tells|no member discount until the label")
        # The day the label goes live, everything that says "not yet" has to change with it: named once, in the label's own part.
        for place in ("the email", "step P4", "[the part for the owner](#for-the-owner)"):
            self.assertIn(place, self.label())

    def test_the_health_check_learns_the_price_check_with_the_switch_on(self):
        """Row 171: nobody is told that the check stands still until its row is live, so the two go together."""
        self.assertIn("The same day step HW4 of the [daily health check](daily_health_check.md#website-checks)", self.step_p4())
        health = (ROOT / "docs" / "daily_health_check.md").read_text(encoding="utf-8")
        self.assertRegex(health, r"(?m)^\| HW4 \| On the day `XB Website Checks - Product Prices` is switched on \(\[website_checks\.md\]\(website_checks\.md#live-steps\), step P4\)")
        self.assertNotIn("does not watch it yet", self.text)

    def test_the_code_table_fits_the_daily_check_too(self):
        """Row 175: a step that is named exists in the workflow it is named for, and nobody waits an hour for a check of tomorrow."""
        rows = dict(re.findall(r"(?m)^\| `([a-z0-9_]+)` \| (.*) \|$", self.text[self.text.index("## When a check did not run"):self.text.index("## The two tables")]))
        self.assertIn("for small markdowns in `%s`" % same_day.PRICES, rows["search_ignored"])
        self.assertIn("product_status:active", json.dumps(next(node for node in load(same_day.THIRD)["nodes"] if node["name"] == same_day.PRICES)))
        self.assertIn("Small markdowns: run it by hand", rows["shop_busy"])
        paging = next(node for node in load(same_day.THIRD)["nodes"] if node["name"] == same_day.PRICES)["parameters"]["options"]["pagination"]["pagination"]
        self.assertIn("more than {:,} sizes".format(paging["maxRequests"] * 100), rows["answer_cut"])
        self.assertIn("added or archived during the read", rows["answer_cut"])
        self.assertIn("`%s`" % same_day.LAST_LOOK, rows["told_not_read"])

    def test_ci_runs_these_tests_when_a_part_changes(self):
        ci = CI.read_text(encoding="utf-8")
        for path in re.findall(r'(?m)^      - "([^"]+)"$', ci):
            self.assertTrue((ROOT / path).is_file(), path)
        for path in ("n8n-workflows/xb_website_checks_same_day.workflow.json", "n8n-workflows/shared/xb_website_checks.js",
                     "n8n-workflows/ops_alert_email.workflow.json", "tests/website_checks_world.js", "docs/website_checks.md"):
            self.assertIn('- "%s"' % path, ci)
        self.assertIn("python -m unittest tests.test_xb_website_checks tests.test_xb_website_checks_same_day -v", ci)


if __name__ == "__main__":
    unittest.main()
