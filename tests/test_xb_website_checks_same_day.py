"""The hourly website check "web order cancelled, no stock", walked as a whole workflow (#325 row 49).

The committed workflow, the committed alert sender and their Code steps run offline the way n8n 3.6.4 runs them
(tests/intake_whole_run.js), against a made-up shop that answers a query with the fields it names and nothing else
(tests/website_checks_world.js). Every order, item and shop here is invented. No n8n, no Shopify, no email account.
"""

import base64
import email
import email.policy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import email_subjects as want  # noqa: E402
import n8n_code_runtime as runtime  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "xb_website_checks_same_day.workflow.json"
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
WALKER = ROOT / "tests" / "intake_whole_run.js"
WORLD = ROOT / "tests" / "website_checks_world.js"
RUNBOOK = ROOT / "docs" / "website_checks.md"

TOKEN, LIST, ITEMS = "Get Shopify Access Token", "Read Cancelled Orders", "Read Items And Stock"
CHOOSE, DECIDE = "Choose Orders To Read", "Decide What To Do"
RUNS_TABLE, ORDERS_TABLE = "REPLACE_WITH_WEBSITE_CHECK_RUNS_TABLE_ID", "REPLACE_WITH_ORDERS_NO_STOCK_TABLE_ID"
# Column -> type, as the runbook tells the reader to make the two tables.
RUNS = {"check_name": "string", "ran_at": "string", "day": "string", "result": "string", "found": "number",
        "looked_at": "number", "code": "string", "emailed": "boolean"}
ORDERS = {"order_id": "string", "order_name": "string", "cancelled_at": "string", "items": "string", "items_object": "string",
          "state": "string", "told_at": "string", "reminders": "number", "last_told_day": "string", "closed_at": "string",
          "cause": "string"}
FIRST = "Web order #9001 cancelled, no stock"
REMINDER = "Web order #9001: item still on the website"
DID_NOT_RUN = "No-stock check did not run"
NEXT = "Look for the item. If it is not there, set it to 0 in AutoCount."


def play(events, settings=None):
    """One story: a list of things that happen; every run gives one snapshot."""
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required: these tests run the committed workflow and may not be skipped")
    workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    code = next(n for n in json.loads(SENDER.read_text(encoding="utf-8"))["nodes"] if n["name"] == "Validate Alert Request")
    story = {"world": str(WORLD), "workflow": str(WORKFLOW), "sender": str(SENDER), "start": "Run Settings", "events": events,
             "settings": {"DRY_RUN": False, "SHOP_DOMAIN": "example.myshopify.com", **(settings or {})},
             "tables": {"runs": {"id": RUNS_TABLE, "columns": RUNS}, "orders": {"id": ORDERS_TABLE, "columns": ORDERS}}}
    assert workflow["name"] and code
    with tempfile.TemporaryDirectory() as tmp:
        plan = Path(tmp) / "plan.txt"
        plan.write_text(json.dumps({"runner": runtime.RUNNER_JS, "stories": [story]}), encoding="utf-8")
        done = subprocess.run([node, str(WALKER), str(plan)], capture_output=True, encoding="utf-8", timeout=120, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-3000:])
    return json.loads(done.stdout)[0]


def at(text):
    """Singapore time, "28 10:10" = 28 Dec 2026, 10:10."""
    day, clock = text.split(" ")
    return ["at", "2026-12-%sT%s:00+08:00" % (day, clock)]


def item(number, title="Fake Rain Jacket", size="M", code="FAKE-JKT-M", shops=None, **extra):
    return ["item", {"id": str(number), "title": title, "size": size, "code": code,
                     "shops": {"Fake Shop One": 1, "Fake Shop Two": 0} if shops is None else shops, **extra}]


def order(number, reason="INVENTORY", lines=(("71", 1),), when="2026-12-28T02:00:00Z", **extra):
    return ["order", {"id": "gid://shopify/Order/%d" % (500000 + number), "name": "#%d" % number, "cancelReason": reason,
                      "cancelledAt": when, "updatedAt": when, "createdAt": "2026-12-27T02:00:00Z", "lines": list(lines), **extra}]


# The shop also has an order that nobody cancelled: with no order at all the check would rightly say it did not run.
SHOP = [at("28 10:10"), order(9050, None, when=None, updatedAt="2026-12-28T02:00:00Z"), item(71), item(72, "Fake Stove", None, "FAKE-STOVE", {"Fake Shop One": 0, "Fake Shop Two": 0})]


def emails(shot):
    """The emails that really left the committed sender in this run."""
    out = []
    for sent in shot["sent"]:
        for raw in sent["emails"]:
            out.append(email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default))
    return out


def subjects(shot):
    return [str(message["Subject"]) for message in emails(shot)]


def text_of(message):
    return message.get_body(("plain",)).get_content().replace("\r\n", "\n")


def html_of(message):
    return message.get_body(("html",)).get_content()


def subject(title):
    return want.ALERT_TITLES["WEBSITE"][title]


class RunCase(unittest.TestCase):
    maxDiff = None

    def check_result(self, shot, result, code="", found=0, looked_at=0, emailed=False):
        self.assertIsNone(shot["stopped_at"], shot["message"])
        row = {key: value for key, value in shot["tables"]["runs"][-1].items() if key != "id"}
        self.assertEqual({**row, "ran_at": "", "day": ""}, {"check_name": "no_stock", "ran_at": "", "day": "", "result": result, "code": code,
                                                           "found": found, "looked_at": looked_at, "emailed": emailed})
        self.assertRegex(row["ran_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        return row

    def check_did_not_run(self, shot, code, **counts):
        """Never "ok": a row that says so, and one email that says so."""
        self.check_result(shot, "did_not_run", code, emailed=True, **counts)
        self.assertEqual(subjects(shot)[-1], subject(DID_NOT_RUN))
        self.assertIn(code, text_of(emails(shot)[-1]))


class CancelledOrderTests(RunCase):
    def test_nine_cancelled_orders_give_an_email_for_the_two_without_stock(self):
        reasons = ["CUSTOMER", "INVENTORY", "DECLINED", "FRAUD", "OTHER", "INVENTORY", "STAFF", "CUSTOMER", "OTHER"]
        orders = [order(9001 + i, reason) for i, reason in enumerate(reasons)]
        shot, = play([*SHOP, *orders, ["run"]])
        self.assertEqual(subjects(shot), ["[ Website Checks ] Web Order #9002 Cancelled, No Stock",
                                          "[ Website Checks ] Web Order #9006 Cancelled, No Stock"])
        self.check_result(shot, "found", found=2, looked_at=9)
        self.assertEqual([row["order_name"] for row in shot["tables"]["orders"]], ["#9002", "#9006"])

    def test_the_email_names_the_order_the_item_its_code_the_shop_and_the_number(self):
        shot, = play([*SHOP, order(9001, lines=[("71", 1), ("72", 2)]), ["run"]])
        message, = emails(shot)
        self.assertEqual(str(message["Subject"]), subject(FIRST))
        self.assertEqual(str(message["To"]), "REPLACE_WITH_OPERATIONS_INBOX")
        for part in (text_of(message), re.sub(r"<[^>]+>", " ", html_of(message))):
            for words in ("#9001", "28 Dec 2026", "Fake Rain Jacket, M", "FAKE-JKT-M", "Fake Shop One", "Fake Stove", "FAKE-STOVE",
                          "The website still offers 1 of its 2 items."):
                self.assertIn(words, " ".join(part.split()))
        self.assertIn("Next: " + NEXT, text_of(message))
        table = shot["sent"][0]["request"]["report"]["sections"][0]
        self.assertEqual([row["cells"] for row in table["rows"]], [
            ["Fake Rain Jacket, M", "TO DO", "1", "Fake Shop One, code FAKE-JKT-M"],
            ["Fake Stove", "OK", "0", "Code FAKE-STOVE"]])
        row, = shot["tables"]["orders"]
        self.assertEqual((row["state"], row["reminders"], row["closed_at"], row["cause"]), ("open", 0, "", None))
        self.assertEqual(json.loads(row["items_object"])[0]["shops"], [{"shop": "Fake Shop One", "count": 1}, {"shop": "Fake Shop Two", "count": 0}])

    def test_an_order_whose_item_is_off_the_website_already_needs_nothing(self):
        for name, thing in {"at 0": item(71, shops={"Fake Shop One": 0}), "hidden": item(71, hidden=True), "draft": item(71, status="DRAFT"),
                            "deleted": item(71, gone=True)}.items():
            with self.subTest(item=name):
                first, second = play([*SHOP, thing, order(9001), ["run"], at("29 09:10"), ["run"]])
                self.assertEqual(subjects(first), [subject(FIRST)])
                self.assertIn("Nothing to do", text_of(emails(first)[0]))
                self.assertEqual(first["tables"]["orders"][0]["state"], "closed")
                self.check_result(second, "ok", looked_at=1)
                self.assertEqual(second["sent"], [])

    def test_an_item_sold_without_a_stock_limit_says_so(self):
        for extra in ({"oversell": True}, {"untracked": True}):
            shot, = play([*SHOP, item(71, shops={"Fake Shop One": 0}, **extra), order(9001), ["run"]])
            cells = shot["sent"][0]["request"]["report"]["sections"][0]["rows"][0]["cells"]
            self.assertEqual(cells, ["Fake Rain Jacket, M", "TO DO", "No limit", "Code FAKE-JKT-M"])
            self.assertIn("0 in AutoCount does not stop it", text_of(emails(shot)[0]))

    def test_every_page_of_a_long_list_and_of_a_long_order_is_read(self):
        many = [order(9100 + i, "CUSTOMER") for i in range(230)] + [order(9001, lines=[("72", 1)] * 12 + [("71", 1)])]
        shot, = play([*SHOP, *many, ["run"]])
        self.check_result(shot, "found", found=1, looked_at=231)
        self.assertIn("Fake Rain Jacket, M", text_of(emails(shot)[0]))
        self.assertLessEqual(shot["cost"], 1000)

    def test_a_strange_item_name_never_stops_the_email(self):
        titles = {"Fake HEALTH Bar \u2013 60\u00b0": "Fake Health Bar - 60", "\u767b\u5c71": "Item without a readable name", "W" * 300: "W" * 80}
        for title, shown in titles.items():
            with self.subTest(title=title[:20]):
                shot, = play([*SHOP, item(71, title=title, code="C" * 200), order(9001), ["run"]])
                self.assertEqual(len(emails(shot)), 1, shot["sent"])
                self.assertIn(shown, text_of(emails(shot)[0]))

    def test_an_order_with_more_items_than_the_email_table_holds_is_still_told(self):
        shop = [item(100 + i, "Fake Item %02d" % i) for i in range(40)]
        shot, = play([*SHOP, *shop, order(9001, lines=[(str(100 + i), 1) for i in range(40)]), ["run"]])
        self.assertEqual(subjects(shot), [subject(FIRST)])
        self.assertIn("16 more", text_of(emails(shot)[0]))

    def test_an_old_cancellation_that_somebody_touches_again_is_not_new(self):
        old = order(9001, when="2026-12-10T02:00:00Z", updatedAt="2026-12-28T02:00:00Z")
        shot, = play([*SHOP, old, ["run"]])
        self.assertEqual(shot["sent"], [])
        self.check_result(shot, "ok", looked_at=1)


class NeverTwiceTests(RunCase):
    def test_the_same_order_one_hour_later_sends_nothing(self):
        first, second = play([*SHOP, order(9001), ["run"], at("28 11:10"), ["run"]])
        self.assertEqual(len(emails(first)), 1)
        self.assertEqual(second["sent"], [])
        self.check_result(second, "found", found=1, looked_at=1)

    def test_an_order_of_a_time_when_five_runs_were_missed_is_found_by_the_next_one(self):
        quiet, late = play([*SHOP, ["run"], order(9001, when="2026-12-28T02:30:00Z"), at("28 16:10"), ["run"]])
        self.check_result(quiet, "ok")
        self.assertEqual(subjects(late), [subject(FIRST)])

    def test_an_email_that_did_not_leave_is_sent_by_the_next_run(self):
        first, second = play([*SHOP, order(9001), ["set", {"senderDown": True}], ["run"], ["set", {"senderDown": False}], at("28 11:10"), ["run"]])
        self.check_result(first, "did_not_run", "email_not_sent", found=1, looked_at=1)
        self.assertEqual(first["tables"]["orders"][0]["state"], "new")
        self.assertEqual(subjects(second), [subject(FIRST)])
        self.check_result(second, "found", found=1, looked_at=1)

    def test_an_order_that_cannot_be_written_down_is_not_mailed_and_the_check_did_not_run(self):
        for echo in (False, True):
            with self.subTest(input_handed_on=echo):
                shot, = play([*SHOP, order(9001), ["set", {"tablesDown": ["orders upsert"], "echo": echo}], ["run"]])
                self.assertEqual(subjects(shot), [subject(DID_NOT_RUN)])
                self.check_did_not_run(shot, "list_not_saved", found=1, looked_at=1)

    def test_one_order_that_cannot_be_read_does_not_hold_up_the_others(self):
        shops = {"Fake Shop %02d" % i: 1 for i in range(25)}  # more shops than one answer holds
        shot, = play([*SHOP, item(73, shops=shops), order(9002, lines=[("73", 1)]), order(9001), ["run"]])
        self.assertEqual(subjects(shot), [subject(FIRST), subject(DID_NOT_RUN)])
        self.check_did_not_run(shot, "answer_cut", found=2, looked_at=2)


class ReminderTests(RunCase):
    def test_an_item_set_to_0_closes_the_order_without_an_email(self):
        _, shot = play([*SHOP, order(9001), ["run"], item(71, shops={"Fake Shop One": 0}), at("29 09:10"), ["run"]])
        self.assertEqual(shot["sent"], [])
        row, = shot["tables"]["orders"]
        self.assertEqual((row["state"], row["reminders"]), ("closed", 0))
        self.assertNotEqual(row["closed_at"], "")
        self.check_result(shot, "ok", looked_at=1)

    def test_an_item_still_offered_gives_one_reminder_each_next_morning_and_three_in_all(self):
        hours = ["28 10:10", "28 23:10", "29 00:10", "29 07:10", "29 08:10", "29 09:10", "30 08:10", "30 20:10", "31 08:10", "31 09:10"]
        shots = play([*SHOP, order(9001), *[step for hour in hours for step in (at(hour), ["run"])]])
        self.assertEqual({hour: subjects(shot) for hour, shot in zip(hours, shots) if shot["sent"]}, {
            "28 10:10": [subject(FIRST)], "29 08:10": [subject(REMINDER)], "30 08:10": [subject(REMINDER)], "31 08:10": [subject(REMINDER)]})
        self.assertIn("Reminder 3 of 3", text_of(emails(shots[8])[0]))
        self.assertIn(NEXT, text_of(emails(shots[8])[0]))
        self.assertEqual((shots[-1]["tables"]["orders"][0]["state"], shots[-1]["tables"]["orders"][0]["reminders"]), ("monday", 3))

    def test_a_cause_that_another_job_wrote_down_stays(self):
        # The list is shared: #730 fills "cause", this workflow never writes it.
        for node in json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]:
            if node["type"].endswith("dataTable") and node["parameters"]["operation"] != "get":
                self.assertNotIn("cause", node["parameters"]["columns"]["value"])


SAY = {"message": "x"}
SHOP_ANSWERS = {
    "refused": ({"statusCode": 403, "body": {"errors": "[API] This action requires merchant approval for read_orders scope."}}, "shop_refused"),
    "refused, status 200": ({"statusCode": 200, "body": {"data": None, "errors": [{"message": "This app is not approved to access the Order object.",
                                                                                  "extensions": {"code": "ACCESS_DENIED"}}]}}, "shop_refused"),
    "too busy": ({"statusCode": 429, "body": {"errors": "Exceeded 2 calls per second for api client."}}, "shop_busy"),
    "too busy, status 200": ({"statusCode": 200, "body": {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]}}, "shop_busy"),
    "an error beside data": ({"statusCode": 200, "body": {"errors": [{"message": "Internal error"}],
                                                         "data": {"orders": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}},
                                                                  "recent": {"nodes": [{"id": "x", "createdAt": "2026-12-28T01:00:00Z"}]},
                                                                  "order": None}}}, "shop_error"),
    "down": ({"statusCode": 502, "body": "<html>Bad gateway</html>"}, "no_answer"),
    "empty": ({"statusCode": 200, "body": {}}, "no_answer"),
    "no fields": ({"statusCode": 200, "body": {"data": {}}}, "answer_cut"),
}


class DidNotRunTests(RunCase):
    def test_a_refusing_busy_or_broken_shop_is_never_ok(self):
        for step in (LIST, ITEMS):
            for name, (answer, code) in SHOP_ANSWERS.items():
                with self.subTest(step=step, answer=name):
                    shot, = play([*SHOP, order(9001), ["set", {"fault": {"step": step, "answer": answer}}], ["run"]])
                    if step == ITEMS:
                        self.check_did_not_run(shot, code, found=1, looked_at=1)
                    else:
                        self.check_did_not_run(shot, code)
                    self.assertEqual(shot["tables"]["orders"], [])

    def test_no_answer_at_all_is_never_ok(self):
        for step, code in ((TOKEN, "could_not_sign_in"), (LIST, "no_answer"), (ITEMS, "no_answer")):
            with self.subTest(step=step):
                shot, = play([*SHOP, order(9001), ["set", {"fault": {"step": step, "lost": True}}], ["run"]])
                self.assertEqual(shot["tables"]["runs"][-1]["code"], code)
                self.assertEqual(subjects(shot), [subject(DID_NOT_RUN)])

    def test_a_refused_sign_in_is_never_ok(self):
        for answer in ({"statusCode": 401, "body": {"errors": "Invalid"}}, {"statusCode": 200, "body": {"error": "invalid_client"}}, {"statusCode": 200, "body": {}}):
            shot, = play([*SHOP, ["set", {"fault": {"step": TOKEN, "answer": answer}}], ["run"]])
            self.check_did_not_run(shot, "could_not_sign_in")

    def test_a_code_step_that_n8n_could_not_run_is_never_ok(self):
        # n8n then hands the step's input on as its result; the run row and the email need no Code step.
        for step in (CHOOSE, DECIDE, "every step"):
            for error in (False, True):
                for listed in ([], [["run"], at("28 11:10")]):  # with an empty list and with an order on it
                    with self.subTest(step=step, own_error=error, listed=bool(listed)):
                        shot = play([*SHOP, order(9001), *listed, ["set", {"runner": {"step": step, "error": error}}], ["run"]])[-1]
                        self.check_did_not_run(shot, "step_not_run")

    def test_no_order_at_all_for_14_days_is_never_ok(self):
        shot, = play([*SHOP, ["set", {"recentOrders": False}], ["run"]])
        self.check_did_not_run(shot, "no_orders_14_days")

    def test_a_search_that_shopify_ignored_is_never_ok(self):
        shot, = play([*SHOP, order(9001), ["set", {"ignoreSearch": True}], ["run"]])
        self.check_did_not_run(shot, "search_ignored")
        # Also without a warning: an order in the answer that was not cancelled proves it.
        answer = {"statusCode": 200, "body": {"data": {
            "orders": {"nodes": [{"id": "gid://shopify/Order/1", "name": "#1", "cancelledAt": None, "cancelReason": None, "updatedAt": "2026-12-28T01:00:00Z"}],
                       "pageInfo": {"hasNextPage": False, "endCursor": "c0"}}, "recent": {"nodes": [{"id": "x", "createdAt": "2026-12-28T01:00:00Z"}]}}}}
        shot, = play([*SHOP, ["set", {"fault": {"step": LIST, "answer": answer}}], ["run"]])
        self.check_did_not_run(shot, "search_ignored")

    def test_a_list_longer_than_the_page_limit_is_never_ok(self):
        # The HTTP step stops after 40 pages: the last page then still says that there is more.
        more = {"pageInfo": {"hasNextPage": True, "endCursor": "c"}}
        orders = {**more, "nodes": [{"id": "gid://shopify/Order/1", "name": "#1", "cancelledAt": "2026-12-28T01:00:00Z", "cancelReason": "CUSTOMER",
                                     "updatedAt": "2026-12-28T01:00:00Z"}]}
        lines = {**more, "nodes": [{"title": "Fake Stove", "variantTitle": None, "sku": "FAKE-STOVE", "quantity": 1, "variant": None}]}
        for step, data, seen in (
                (LIST, {"orders": orders, "recent": {"nodes": [{"id": "x", "createdAt": "2026-12-28T01:00:00Z"}]}}, {}),
                (ITEMS, {"order": {"id": "gid://shopify/Order/509001", "lineItems": lines}}, {"found": 1, "looked_at": 1})):
            with self.subTest(step=step):
                shot, = play([*SHOP, order(9001), ["set", {"fault": {"step": step, "answer": {"statusCode": 200, "body": {"data": data}}}}], ["run"]])
                self.check_did_not_run(shot, "answer_cut", **seen)

    def test_a_list_that_cannot_be_read_is_never_ok(self):
        for echo in (False, True):
            with self.subTest(input_handed_on=echo):
                shot, = play([*SHOP, order(9001), ["set", {"tablesDown": ["orders get"], "echo": echo}], ["run"]])
                self.check_did_not_run(shot, "list_not_read")

    def test_one_email_a_day_then_again_the_next_day(self):
        fault = ["set", {"fault": {"step": LIST, "lost": True}}]
        first, second, third, after = play([*SHOP, fault, ["run"], at("28 12:10"), ["run"], at("29 09:10"), ["run"], ["set", {"fault": None}], at("29 10:10"), ["run"]])
        self.assertEqual([subjects(shot) for shot in (first, second, third, after)], [[subject(DID_NOT_RUN)], [], [subject(DID_NOT_RUN)], []])
        self.check_result(second, "did_not_run", "no_answer")
        self.check_result(after, "ok")

    def test_a_did_not_run_email_that_failed_is_tried_again_the_next_hour(self):
        down, up = play([*SHOP, ["set", {"fault": {"step": LIST, "lost": True}, "senderDown": True}], ["run"], ["set", {"senderDown": False}], at("28 11:10"), ["run"]])
        self.check_result(down, "did_not_run", "no_answer", emailed=False)
        self.check_did_not_run(up, "no_answer")

    def test_a_broken_table_of_runs_never_sends_the_email_every_hour(self):
        shots = play([*SHOP, ["set", {"fault": {"step": LIST, "lost": True}, "tablesDown": ["runs"]}], ["run"], at("28 11:20"), ["run"],
                      at("29 08:20"), ["run"], at("29 09:20"), ["run"], at("29 10:20"), ["run"]])
        self.assertEqual([subjects(shot) for shot in shots], [[], [], [], [subject(DID_NOT_RUN)], []])
        self.assertEqual({shot["stopped_at"] for shot in shots}, {"Save This Run"})

    def test_a_run_that_cannot_be_written_down_ends_as_failed(self):
        # No row: the daily health check says so after three hours.
        shot, = play([*SHOP, ["set", {"tablesDown": ["runs"]}], ["run"]])
        self.assertEqual(shot["stopped_at"], "Save This Run")


class DryRunTests(RunCase):
    def test_a_dry_run_shows_what_it_found_and_writes_and_sends_nothing(self):
        for setting in (True, "false", None):
            with self.subTest(setting=setting):
                shot, = play([*SHOP, order(9001), order(9002, "CUSTOMER"), ["run", {"DRY_RUN": setting}]])
                self.assertEqual((shot["sent"], shot["tables"]), ([], {"runs": [], "orders": []}))
                self.assertIsNone(shot["stopped_at"], shot["message"])
                self.assertNotIn("Save This Run", shot["steps"])
                self.assertEqual(shot["answer"]["run"]["result"], "found")

    def test_the_60_day_trial_reads_60_days(self):
        old = order(9001, when="2026-11-05T02:00:00Z", updatedAt="2026-11-05T02:00:00Z")
        shot, = play([*SHOP, old, ["run", {"DRY_RUN": True, "LOOK_BACK_DAYS": 60}]])
        self.assertEqual((shot["answer"]["run"]["found"], shot["answer"]["run"]["looked_at"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
