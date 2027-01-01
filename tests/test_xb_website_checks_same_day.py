"""The website checks, walked as whole workflows (#325 row 49): web orders cancelled without stock, and in a workflow of
their own high-risk orders and unusual checkouts, both hourly; once a day small markdowns (#268 row 89); and every ten
minutes whether the website is up.

The committed workflows, the committed alert sender and their Code steps run offline the way n8n 3.6.4 runs them
(tests/intake_whole_run.js), against a made-up shop that answers a query with the fields it names and nothing else
(tests/website_checks_world.js). Every order, item and shop here is invented. No n8n, no Shopify, no email account.
"""

import base64
import datetime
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
SECOND = ROOT / "n8n-workflows" / "xb_website_checks_orders_checkouts.workflow.json"
THIRD = ROOT / "n8n-workflows" / "xb_website_checks_product_prices.workflow.json"
FOURTH = ROOT / "n8n-workflows" / "xb_website_checks_site_up.workflow.json"
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
WALKER = ROOT / "tests" / "intake_whole_run.js"
WORLD = ROOT / "tests" / "website_checks_world.js"
RUNBOOK = ROOT / "docs" / "website_checks.md"

TOKEN, LIST, ITEMS = "Get Shopify Access Token", "Read Cancelled Orders", "Read Items And Stock"
CHOOSE, DECIDE = "Choose Orders To Read", "Decide What To Do"
TELL = "Decide What To Tell"
RUNS_TABLE, ORDERS_TABLE = "REPLACE_WITH_WEBSITE_CHECK_RUNS_TABLE_ID", "REPLACE_WITH_ORDERS_NO_STOCK_TABLE_ID"
LOG_TABLE = "REPLACE_WITH_ALERT_LOG_TABLE_ID"
# Column -> type, as the runbook tells the reader to make the two tables.
RUNS = {"check_name": "string", "ran_at": "string", "day": "string", "result": "string", "found": "number",
        "looked_at": "number", "code": "string", "emailed": "boolean", "told": "string"}
ORDERS = {"order_id": "string", "order_name": "string", "cancelled_at": "string", "items": "string", "items_object": "string",
          "state": "string", "told_at": "string", "reminders": "number", "last_told_day": "string", "closed_at": "string",
          "cause": "string"}
LOG = {"system": "string", "key": "string", "severity": "string", "outcome": "string", "code": "string", "folded_count": "number", "sent_at": "string"}
FIRST = "Web order #9001 cancelled, no stock"
REMINDER = "Web order #9001: item still on the website"
NOT_SHOWN = "Web order #9001: Shopify no longer shows it"
DID_NOT_RUN = "No-stock check did not run"
NEXT = "Look for the item. If it is not there, set it to 0 in AutoCount."


def play(events, settings=None, path=WORKFLOW):
    """One story: a list of things that happen; every run gives one snapshot."""
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required: these tests run the committed workflow and may not be skipped")
    workflow = json.loads(path.read_text(encoding="utf-8"))
    code = next(n for n in json.loads(SENDER.read_text(encoding="utf-8"))["nodes"] if n["name"] == "Validate Alert Request")
    story = {"world": str(WORLD), "workflow": str(path), "sender": str(SENDER), "start": "Run Settings", "events": events,
             "settings": {"DRY_RUN": False, "SHOP_DOMAIN": "example.myshopify.com", **(settings or {})},
             "tables": {"runs": {"id": RUNS_TABLE, "columns": RUNS}, "orders": {"id": ORDERS_TABLE, "columns": ORDERS},
                        **({"log": {"id": LOG_TABLE, "columns": LOG}} if path == SECOND else {})}}
    assert workflow["name"] and code
    with tempfile.TemporaryDirectory() as tmp:
        plan = Path(tmp) / "plan.txt"
        plan.write_text(json.dumps({"runner": runtime.RUNNER_JS, "stories": [story]}), encoding="utf-8")
        done = subprocess.run([node, str(WALKER), str(plan)], capture_output=True, encoding="utf-8", timeout=120, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-3000:])
    return json.loads(done.stdout)[0]


def at(text):
    """Singapore time, "28 10:10" = 28 Dec 2026, 10:10, and "Jan 05 10:10" = 5 Jan 2027, 10:10."""
    month, day, clock = (["Dec"] + text.split(" "))[-3:]
    return ["at", "%s-%sT%s:00+08:00" % ({"Dec": "2026-12", "Jan": "2027-01"}[month], day, clock)]


def item(number, title="Fake Rain Jacket", size="M", code="FAKE-JKT-M", shops=None, **extra):
    return ["item", {"id": str(number), "title": title, "size": size, "code": code,
                     "shops": {"Fake Shop One": 1, "Fake Shop Two": 0} if shops is None else shops, **extra}]


def order(number, reason="INVENTORY", lines=(("71", 1),), when="2026-12-28T02:00:00Z", **extra):
    return ["order", {"id": "gid://shopify/Order/%d" % (500000 + number), "name": "#%d" % number, "cancelReason": reason,
                      "cancelledAt": when, "updatedAt": when, "createdAt": "2026-12-27T02:00:00Z", "lines": list(lines), **extra}]


# The shop also has an order that nobody cancelled: with no order at all the check would rightly say it did not run.
SHOP = [at("28 10:10"), order(9050, None, when=None, updatedAt="2026-12-28T02:00:00Z"), item(71), item(72, "Fake Stove", None, "FAKE-STOVE", {"Fake Shop One": 0, "Fake Shop Two": 0})]

# The same for the first half of January, when the orders above are too old for the check's own 14 days.
JANUARY = order(9051, None, when=None, createdAt="2027-01-05T02:00:00Z", updatedAt="2027-01-05T02:00:00Z")
ON, OFF = item(71), item(71, shops={"Fake Shop One": 0})
STOVE_ON, STOVE_OFF = (item(72, "Fake Stove", None, "FAKE-STOVE", {"Fake Shop One": count}) for count in (2, 0))
TWO = [("71", 1), ("72", 1)]


def runs(*hours):
    return [step for hour in hours for step in (at(hour), ["run"])]


def number(order_number):
    return "gid://shopify/Order/%d" % (500000 + order_number)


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
                                                           "found": found, "looked_at": looked_at, "emailed": emailed, "told": None})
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

    def test_an_order_whose_item_is_off_the_website_is_told_and_watched(self):
        for name, thing in {"at 0": OFF, "hidden": item(71, hidden=True), "draft": item(71, status="DRAFT"), "deleted": item(71, gone=True)}.items():
            with self.subTest(item=name):
                first, second = play([*SHOP, thing, order(9001), ["run"], at("29 09:10"), ["run"]])
                self.assertEqual(subjects(first), [subject(FIRST)])
                said = " ".join(text_of(emails(first)[0]).split())
                self.assertIn("The website does not offer the item now.", said)
                self.assertIn("Next: Wait for now. The check keeps looking until 11 Jan 2027 and emails you if the website offers the item again.", said)
                self.assertNotIn("Nothing to do", said)
                self.check_result(first, "found", found=1, looked_at=1)
                self.assertEqual((first["tables"]["orders"][0]["state"], first["tables"]["orders"][0]["closed_at"]), ("watch", ""))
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

    def test_an_item_on_two_lines_of_an_order_is_added_up(self):
        shot, = play([*SHOP, order(9001, lines=[("71", 1), ("72", 1), ("71", 2)]), ["run"]])
        row, = shot["tables"]["orders"]
        self.assertEqual(row["items"], "3 x Fake Rain Jacket, M; 1 x Fake Stove")
        self.assertEqual([thing["quantity"] for thing in json.loads(row["items_object"])], [3, 1])

    def test_a_shop_that_does_not_send_online_orders_is_left_out(self):
        shot, = play([*SHOP, item(71, shops={"Fake Shop One": 1, "Fake Store Room": 5}, offline=["Fake Store Room"]), order(9001), ["run"]])
        self.assertEqual([row["cells"] for row in shot["sent"][0]["request"]["report"]["sections"][0]["rows"]],
                         [["Fake Rain Jacket, M", "TO DO", "1", "Fake Shop One, code FAKE-JKT-M"]])
        self.assertNotIn("Fake Store Room", json.dumps(shot["tables"]["orders"]))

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

    def test_a_long_order_with_long_names_in_many_shops_is_still_told(self):
        shops = {"Fake Shop %d " % i + "S" * 60: 1 for i in range(4)}
        for count in (6, 40):
            with self.subTest(items=count):
                shop = [item(100 + i, "Fake Item %02d " % i + "N" * 80, code="C" * 60, shops=shops) for i in range(count)]
                shot, = play([*SHOP, *shop, order(9001, lines=[(str(100 + i), 1) for i in range(count)]), ["run"]])
                self.assertEqual(subjects(shot), [subject(FIRST)])
                lines = shot["sent"][0]["request"]["lines"]
                self.assertLessEqual(len("\n".join(lines)), 4000)
                self.assertRegex(lines[-2], r"^- And \d+ more")
                self.assertTrue(lines[-1].startswith("Next: "))
                self.check_result(shot, "found", found=1, looked_at=1)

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

    def test_an_email_whose_note_failed_is_sent_once_more(self):
        # One email too many is better than a lost one. Within the hour the sender itself holds the second one back.
        for next_run, again in (("28 10:40", 0), ("28 11:20", 1)):
            with self.subTest(next_run=next_run):
                first, second, third = play([*SHOP, order(9001), ["set", {"savesLeft": 2}], ["run"], ["set", {"savesLeft": 99}], *runs(next_run, "28 12:20")])
                self.assertEqual(subjects(first), [subject(FIRST), subject(DID_NOT_RUN)])
                self.check_did_not_run(first, "list_not_saved", found=1, looked_at=1)
                self.assertIn("Web order #9001", text_of(emails(first)[1]))
                self.assertEqual(first["tables"]["orders"][0]["state"], "new")
                self.assertEqual(subjects(second), [subject(FIRST)] * again)
                self.assertEqual(second["tables"]["orders"][0]["state"], "open")
                self.assertEqual(third["sent"], [])


class UnreadOrderTests(RunCase):
    MANY = item(73, "Fake Tent", shops={"Fake Shop %02d" % i: 1 for i in range(25)})  # more shops than one answer holds

    def test_an_order_is_on_the_list_before_its_items_are_read(self):
        shot, = play([*SHOP, order(9001), ["set", {"fault": {"step": ITEMS, "lost": True}}], ["run"]])
        row, = shot["tables"]["orders"]
        self.assertEqual({key: row[key] for key in ("order_id", "order_name", "cancelled_at", "state", "told_at", "reminders")},
                         {"order_id": "509001", "order_name": "#9001", "cancelled_at": "2026-12-28T02:00:00Z", "state": "new", "told_at": "", "reminders": 0})
        self.check_did_not_run(shot, "no_answer", found=1, looked_at=1)

    def test_the_email_names_the_order_and_nobody_forgets_it(self):
        shots = play([*SHOP, self.MANY, order(9002, lines=[("73", 1)]), *runs("28 10:20", "28 11:20", "29 09:20", "Jan 05 09:20"),
                      item(73, shops={"Fake Shop 01": 1}), *runs("Jan 05 10:20")])
        first, same_day, next_day, a_week_later, readable = shots
        for shot, looked_at in ((first, 1), (next_day, 1), (a_week_later, 0)):
            self.check_did_not_run(shot, "answer_cut", found=1, looked_at=looked_at)
            self.assertIn("Web order #9002", text_of(emails(shot)[0]))
        self.assertEqual(same_day["sent"], [])
        self.assertEqual(subjects(readable), ["[ Website Checks ] Web Order #9002 Cancelled, No Stock"])

    def test_the_email_names_ten_orders_and_counts_the_rest(self):
        shot, = play([*SHOP, self.MANY, *[order(9100 + i, lines=[("73", 1)]) for i in range(13)], ["run"]])
        said = text_of(emails(shot)[0])
        self.assertIn("Web order #9109", said)
        self.assertNotIn("Web order #9110", said)
        self.assertIn("And 3 more", said)

    def test_a_new_order_that_can_be_neither_written_nor_read_is_never_ok(self):
        shot, = play([*SHOP, order(9001), ["set", {"tablesDown": ["orders upsert"], "fault": {"step": ITEMS, "lost": True}}], ["run"]])
        self.check_did_not_run(shot, "no_answer", found=1, looked_at=1)
        self.assertIn("Web order #9001", text_of(emails(shot)[0]))

    def test_an_order_that_shopify_no_longer_shows_ends_after_one_clear_email(self):
        gone = ["no longer shown", number(9001)]
        unread, read = {"fault": {"step": ITEMS, "lost": True}}, {"fault": None}
        cases = {  # what happened before -> the email's next step
            "never read": ([["set", unread], ["run"], ["set", read]], "Open the order in Shopify's own pages and look for its items there."),
            "still offered": ([["run"]], "Look for the item one last time. If it is not there, set it to 0 in AutoCount."),
            "off the website": ([OFF, ["run"]], "Nothing to do.")}
        for name, (before, step) in cases.items():
            with self.subTest(before=name):
                shots = play([*SHOP, order(9001), *before, gone, *runs("29 09:20", "29 10:20", "30 09:20")])
                told, quiet, next_day = shots[-3:]
                self.assertEqual(subjects(told), [subject(NOT_SHOWN)])
                self.assertIn("Next: " + step, " ".join(text_of(emails(told)[0]).split()))
                self.check_result(told, "found", found=1)
                self.assertEqual(told["tables"]["orders"][0]["state"], "closed")
                self.assertNotEqual(told["tables"]["orders"][0]["closed_at"], "")
                for shot in (quiet, next_day):
                    self.assertEqual(shot["sent"], [])
                    self.check_result(shot, "ok")

    def test_an_order_is_only_given_up_when_the_answer_is_beyond_doubt(self):
        nothing = {"statusCode": 200, "body": {"data": {"order": None}}}
        # Shopify has just shown the order in the list of cancelled orders, so "no such order" cannot be right.
        shot, = play([*SHOP, order(9001), ["set", {"fault": {"step": ITEMS, "answer": nothing}}], ["run"]])
        self.check_did_not_run(shot, "order_not_read", found=1, looked_at=1)
        self.assertEqual(shot["tables"]["orders"][0]["state"], "new")

    def test_an_order_without_any_item_is_never_ok(self):
        shot, = play([*SHOP, order(9001, lines=[]), ["run"]])
        self.check_did_not_run(shot, "answer_cut", found=1, looked_at=1)
        self.assertEqual(shot["tables"]["orders"][0]["state"], "new")

    def test_the_email_names_an_order_that_is_unread_and_one_that_was_not_told(self):
        shot, = play([*SHOP, self.MANY, order(9002, lines=[("73", 1)]), order(9001), ["set", {"senderDown": "Send No-Stock Email"}], ["run"]])
        self.check_did_not_run(shot, "email_not_sent", found=2, looked_at=2)
        for name in ("#9001", "#9002"):
            self.assertIn("Web order " + name, text_of(emails(shot)[0]))

    def test_an_order_that_disappears_between_two_pages_does_not_end_another_one(self):
        # Shopify's "no such order" belongs to #9001, of which it had just given the first page. #9002 gave no answer at all.
        nothing = {"statusCode": 200, "body": {"data": {"order": None}}}
        faults = [{"step": ITEMS, "order": number(9001), "next_page": True, "answer": nothing}, {"step": ITEMS, "order": number(9002), "lost": True}]
        long = order(9001, lines=[("71", 1), *[(str(100 + i), 1) for i in range(6)]])
        for first, second in ((long, order(9002)), (order(9002), long)):
            _, unsure, sure = play([*SHOP, *[item(100 + i, "Fake Item %d" % i) for i in range(6)], first, second, *runs("28 10:10"),
                                    ["set", {"fault": faults}], *runs("Jan 02 07:20"), ["set", {"fault": None}], *runs("Jan 02 07:50")])
            self.assertEqual([row["state"] for row in unsure["tables"]["orders"]], ["open", "open"])
            self.assertEqual(subjects(unsure), [subject(DID_NOT_RUN)])
            for name in ("#9001", "#9002"):
                self.assertIn("Web order " + name, text_of(emails(unsure)[0]))
            self.assertEqual(sure["sent"], [])

    def test_an_order_is_not_given_up_while_another_one_cannot_be_read(self):
        lost = {"fault": {"step": ITEMS, "lost": True, "order": number(9002)}}
        _, unsure, sure = play([*SHOP, order(9001), order(9002), *runs("28 10:10"), ["no longer shown", number(9001)], ["set", lost], *runs("28 11:20"),
                                ["set", {"fault": None}], *runs("28 12:20")])
        self.check_did_not_run(unsure, "no_answer", found=2, looked_at=1)
        for name in ("#9001", "#9002"):
            self.assertIn("Web order " + name, text_of(emails(unsure)[0]))
        self.assertEqual([row["state"] for row in unsure["tables"]["orders"]], ["open", "open"])
        self.assertEqual(subjects(sure), [subject(NOT_SHOWN)])

    def test_an_answer_about_another_order_is_never_ok(self):
        page = {"nodes": [{"title": "Fake Stove", "variantTitle": None, "sku": "FAKE-STOVE", "quantity": 1, "variant": None}], "pageInfo": {"hasNextPage": False, "endCursor": "c0"}}
        answer = {"statusCode": 200, "body": {"data": {"order": {"id": number(9999), "lineItems": page}}}}
        shot, = play([*SHOP, order(9001), ["set", {"fault": {"step": ITEMS, "answer": answer}}], ["run"]])
        self.check_did_not_run(shot, "order_not_read", found=1, looked_at=1)

    def test_a_stock_number_that_is_missing_is_never_ok(self):
        for missing in ("all", "shop", "website", "online"):
            with self.subTest(missing=missing):
                shot, = play([*SHOP, item(71, missing=missing), order(9001), ["run"]])
                self.check_did_not_run(shot, "answer_cut", found=1, looked_at=1)
                self.assertEqual(shot["tables"]["orders"][0]["state"], "new")


class RightsTests(RunCase):
    def test_the_rights_of_the_runbook_are_enough_and_each_is_needed(self):
        step = next(line for line in RUNBOOK.read_text(encoding="utf-8").splitlines() if line.startswith("| W2 |"))
        rights = re.findall(r"`(read_\w+)`", step)
        shot, = play([*SHOP, order(9001), ["set", {"rights": rights}], ["run"]])
        self.assertEqual(subjects(shot), [subject(FIRST)])
        self.assertEqual(len(rights), 4)
        for right in rights:
            with self.subTest(without=right):
                shot, = play([*SHOP, order(9001), ["set", {"rights": [one for one in rights if one != right]}], ["run"]])
                self.assertEqual(shot["tables"]["runs"][-1]["code"], "shop_refused")
                self.assertEqual(subjects(shot), [subject(DID_NOT_RUN)])


class ReminderTests(RunCase):
    def check_order(self, shot, state, reminders):
        row, = shot["tables"]["orders"]
        self.assertEqual((row["state"], row["reminders"], row["closed_at"] != ""), (state, reminders, state == "closed"))

    def test_an_item_set_to_0_gives_no_email_and_is_watched(self):
        _, shot = play([*SHOP, order(9001), ["run"], OFF, *runs("29 09:10")])
        self.assertEqual(shot["sent"], [])
        self.check_order(shot, "watch", 0)
        self.check_result(shot, "ok", looked_at=1)

    def test_an_item_that_comes_back_after_the_first_look_is_told_at_once_and_reminded(self):
        shots = play([*SHOP, OFF, order(9001), *runs("28 10:10"), ON, *runs("28 11:20", "28 12:20", "29 07:20", "29 08:20", "30 08:20", "31 08:20")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(FIRST)], [subject(REMINDER)], [], [], [subject(REMINDER)], [subject(REMINDER)], []])
        said = " ".join(text_of(emails(shots[1])[0]).split())
        for words in ("The website offers the item again: 1 left.", "Next: " + NEXT, "Reminder 1 of 3", "The check keeps looking until 11 Jan 2027"):
            self.assertIn(words, said)
        self.assertEqual([shot["tables"]["orders"][0]["state"] for shot in shots], ["watch", "open", "open", "open", "open", "monday", "monday"])

    def test_an_item_set_to_0_that_comes_back_the_same_day_is_told_at_once(self):
        shots = play([*SHOP, order(9001), *runs("28 10:10"), OFF, *runs("28 11:20"), ON, *runs("28 12:20")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(FIRST)], [], [subject(REMINDER)]])
        self.check_order(shots[-1], "open", 1)

    def test_one_of_two_items_that_comes_back_is_told(self):
        second = item(72, "Fake Stove", None, "FAKE-STOVE", {"Fake Shop One": 2})
        for name, start, states in (("both were off", OFF, ["watch", "open"]), ("the other never left", ON, ["open", "open"])):
            with self.subTest(before=name):
                shots = play([*SHOP, start, order(9001, lines=[("71", 1), ("72", 1)]), *runs("28 10:10"), second, *runs("28 11:20")])
                self.assertEqual([subjects(shot) for shot in shots], [[subject(FIRST)], [subject(REMINDER)]])
                self.assertEqual([shot["tables"]["orders"][0]["state"] for shot in shots], states)
                cells = [row["cells"] for row in shots[1]["sent"][0]["request"]["report"]["sections"][0]["rows"]]
                self.assertIn(["Fake Stove", "TO DO", "2", "Fake Shop One, code FAKE-STOVE"], cells)
                self.assertIn("An item is back: the website now offers %d of its 2 items." % (1 if start is OFF else 2), " ".join(text_of(emails(shots[1])[0]).split()))

    def test_one_of_two_items_set_to_0_and_back_again_is_told_again(self):
        two = item(72, "Fake Stove", None, "FAKE-STOVE", {"Fake Shop One": 2})
        shots = play([*SHOP, two, order(9001, lines=[("71", 1), ("72", 1)]), *runs("28 10:10"), OFF, *runs("28 11:20"), ON, *runs("28 12:20")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(FIRST)], [], [subject(REMINDER)]])

    def test_an_item_that_comes_and_goes_gives_one_email_a_day_at_most(self):
        shots = play([*SHOP, OFF, order(9001), *runs("28 10:10"), ON, *runs("28 11:20"), OFF, *runs("28 12:20"), ON, *runs("28 13:20", "28 23:20", "29 00:20", "29 08:20")])
        self.assertEqual([len(emails(shot)) for shot in shots], [1, 1, 0, 0, 0, 1, 0])
        self.check_order(shots[-1], "open", 1)

    def test_two_returns_around_midnight_are_both_told(self):
        # Less than an hour apart, so the sender would hold back the second one if it had the same key.
        shots = play([*SHOP, OFF, order(9001, lines=[("71", 1), ("72", 1)]), *runs("28 10:10"), ON, *runs("28 23:50"),
                      item(72, "Fake Stove", None, "FAKE-STOVE", {"Fake Shop One": 2}), *runs("29 00:10")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(FIRST)], [subject(REMINDER)], [subject(REMINDER)]])

    def test_an_hour_without_news_writes_only_the_row_of_the_run(self):
        for thing in (ON, OFF):
            _, shot = play([*SHOP, thing, order(9001), *runs("28 10:10", "28 11:20")])
            self.assertEqual([step for step in shot["steps"] if step.startswith(("Put", "Save"))], ["Save This Run"])

    def test_an_item_that_comes_back_on_the_last_day_is_told(self):
        shots = play([*SHOP, OFF, order(9001), *runs("28 10:10"), JANUARY, *runs("Jan 11 09:20"), ON, *runs("Jan 11 23:20", "Jan 12 09:20", "Jan 13 09:20"), OFF, *runs("Jan 13 10:20")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(FIRST)], [], [subject(REMINDER)], [subject(REMINDER)], [subject(REMINDER)], []])
        self.assertNotIn("keeps looking until", text_of(emails(shots[3])[0]))
        self.check_order(shots[1], "watch", 0)
        self.check_order(shots[-1], "monday", 3)

    def test_the_watch_ends_after_14_days_without_an_email(self):
        shots = play([*SHOP, OFF, order(9001), *runs("28 10:10"), JANUARY, *runs("Jan 11 23:20", "Jan 12 00:20"), ON, *runs("Jan 12 09:20")])
        self.check_order(shots[1], "watch", 0)
        self.check_order(shots[2], "closed", 0)
        self.assertEqual([shot["sent"] for shot in shots[1:]], [[], [], []])
        self.assertNotIn(ITEMS, shots[3]["steps"])

    def test_a_return_that_a_missed_run_hid_is_told_after_the_last_day(self):
        shots = play([*SHOP, OFF, order(9001), *runs("28 10:10"), JANUARY, ON, *runs("Jan 13 09:20")])
        self.assertEqual(subjects(shots[1]), [subject(REMINDER)])

    def test_an_item_set_to_0_after_the_14_days_ends_the_order(self):
        old = order(9001, when="2026-12-08T02:00:00Z")
        shots = play([*SHOP, old, ["run", {"LOOK_BACK_DAYS": 60}], OFF, *runs("28 11:20")])
        self.assertNotIn("keeps looking until", text_of(emails(shots[0])[0]))
        self.check_order(shots[1], "closed", 0)
        self.assertEqual(shots[1]["sent"], [])

    def test_a_first_look_after_the_14_days_at_an_item_that_is_off_needs_nothing(self):
        shot, = play([*SHOP, OFF, order(9001, when="2026-12-08T02:00:00Z"), ["run", {"LOOK_BACK_DAYS": 60}]])
        self.assertIn("Next: Nothing to do.", text_of(emails(shot)[0]))
        self.check_order(shot, "closed", 0)

    def test_never_a_fourth_reminder_but_an_item_that_left_and_came_back_is_told(self):
        days = ["29 08:20", "30 08:20", "31 08:20", "Jan 01 08:20", "Jan 02 08:20", "Jan 05 08:20"]
        shots = play([*SHOP, order(9001), *runs("28 10:10"), *runs(*days), JANUARY, OFF, *runs("Jan 06 08:20"), ON, *runs("Jan 07 08:20", "Jan 08 08:20", "Jan 09 08:20", "Jan 10 08:20", "Jan 12 08:20")])
        self.assertEqual([len(emails(shot)) for shot in shots], [1, 1, 1, 1, 0, 0, 0, 0, 1, 1, 1, 0, 0])
        self.assertEqual([shot["tables"]["orders"][0]["state"] for shot in shots], ["open"] * 3 + ["monday"] * 4 + ["watch", "open", "open"] + ["monday"] * 3)
        self.check_result(shots[5], "found", found=1)  # still for sale, so never "ok" while the check looks
        self.assertIn("Reminder 1 of 3", text_of(emails(shots[8])[0]))
        self.assertNotIn(ITEMS, shots[-1]["steps"])  # after the 14 days the order waits for the Monday email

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


class AfterTheLastDayTests(RunCase):
    """The last day of an order that was cancelled on 28 Dec is 11 Jan. A return that was seen is told, and nothing starts again after that day."""

    # Back on 9 Jan, so the third reminder leaves on the last day itself, at 08:20.
    THIRD_ON_LAST_DAY = [*SHOP, OFF, order(9001, lines=TWO), *runs("28 10:10"), JANUARY, ON, *runs("Jan 09 09:20", "Jan 10 08:20", "Jan 11 08:20")]

    def states(self, shots):
        return [shot["tables"]["orders"][0]["state"] for shot in shots]

    def offered(self, shot):
        return [thing["key"] for thing in json.loads(shot["tables"]["orders"][0]["items_object"]) if thing["offers"] != 0]

    def test_a_return_after_the_last_reminder_of_the_last_day_is_told_the_next_day(self):
        shots = play([*self.THIRD_ON_LAST_DAY, STOVE_ON, *runs("Jan 11 12:20", "Jan 11 13:20", "Jan 12 00:20", "Jan 12 08:20", "Jan 13 08:20")])
        self.assertEqual([subjects(shot) for shot in shots[3:]], [[subject(REMINDER)], [], [], [subject(REMINDER)], [], []])
        self.assertEqual(self.states(shots[3:]), ["monday", "back", "back", "monday", "monday", "monday"])
        self.check_result(shots[4], "found", found=1)
        said = " ".join(text_of(emails(shots[6])[0]).split())
        self.assertIn("An item is back: the website now offers 2 of its 2 items.", said)
        self.assertIn("The 14 days are over, so this is the last email about this order.", said)
        self.assertNotRegex(said, r"Reminder \d of 3|keeps looking until")
        self.assertNotIn(ITEMS, shots[-1]["steps"])

    def test_a_return_that_the_sender_could_not_mail_on_the_last_day_is_told_when_it_can(self):
        monday = [*SHOP, OFF, order(9001, lines=TWO), *runs("28 10:10"), JANUARY, ON, *runs("Jan 08 09:20", "Jan 09 08:20", "Jan 10 08:20")]
        shots = play([*monday, STOVE_ON, ["set", {"senderDown": True}], *runs("Jan 11 12:20", "Jan 12 09:20", "Jan 13 09:20"), ["set", {"senderDown": False}], *runs("Jan 13 10:20", "Jan 14 09:20")])
        for shot in shots[4:7]:
            self.assertEqual((shot["tables"]["runs"][-1]["result"], shot["tables"]["runs"][-1]["code"]), ("did_not_run", "email_not_sent"))
        self.assertEqual(self.states(shots[3:]), ["monday", "back", "back", "back", "monday", "monday"])
        self.assertEqual([subjects(shot) for shot in shots[7:]], [[subject(REMINDER)], []])

    def test_a_return_that_left_again_before_it_was_told_needs_no_email(self):
        for name, off, state in (("the other item is still offered", [STOVE_OFF], "monday"), ("nothing is offered", [STOVE_OFF, OFF], "closed")):
            with self.subTest(name):
                shots = play([*self.THIRD_ON_LAST_DAY, STOVE_ON, *runs("Jan 11 12:20"), *off, *runs("Jan 12 08:20", "Jan 13 08:20")])
                self.assertEqual(self.states(shots[4:]), ["back", state, state])
                self.assertEqual([shot["sent"] for shot in shots[4:]], [[], [], []])
                self.assertNotIn(ITEMS, shots[-1]["steps"])

    def test_a_held_back_return_that_left_goes_on_where_the_order_was(self):
        # Within the 14 days: one "still on the website" email was sent today, and a second item comes back and leaves again.
        shots = play([*SHOP, OFF, order(9001, lines=TWO), *runs("28 10:10"), ON, *runs("28 11:20"), STOVE_ON, *runs("28 12:20"), STOVE_OFF, *runs("28 13:20", "29 08:20")])
        self.assertEqual(self.states(shots), ["watch", "open", "back", "open", "open"])
        self.assertEqual([len(emails(shot)) for shot in shots], [1, 1, 0, 0, 1])
        self.assertIn("Reminder 2 of 3", text_of(emails(shots[-1])[0]))

    def test_two_items_that_take_turns_bring_no_email_for_weeks(self):
        days = ["Jan %02d 09:20" % day for day in range(6, 20)]
        turns = [step for i, day in enumerate(days) for step in ([ON, STOVE_OFF] if i % 2 else [OFF, STOVE_ON]) + runs(day)]
        shots = play([*SHOP, OFF, order(9001, lines=TWO), *runs("28 10:10"), JANUARY, *turns])
        told = [day for day, shot in zip(days, shots[1:]) if subjects(shot)]
        self.assertEqual(told, ["Jan %02d 09:20" % day for day in range(6, 13)])  # each return until the last day, then one last email
        self.assertIn("this is the last email about this order", " ".join(text_of(emails(shots[7])[0]).split()))
        self.assertEqual(self.states(shots)[-1], "monday")
        self.assertTrue(all(ITEMS not in shot["steps"] for shot in shots[8:]))

    def test_the_old_look_stays_when_the_email_about_a_return_did_not_leave(self):
        shots = play([*SHOP, OFF, order(9001), *runs("28 10:10"), ON, ["set", {"senderDown": True}], *runs("28 11:20"), ["set", {"senderDown": False}], *runs("28 12:20")])
        self.assertEqual([self.offered(shot) for shot in shots], [[], [], ["71"]])
        self.assertEqual(shots[1]["tables"]["orders"][0]["reminders"], 0)
        self.assertEqual(subjects(shots[2]), [subject(REMINDER)])

    def test_an_order_with_three_reminders_is_looked_at_until_the_end_of_its_last_day(self):
        shots = play([*SHOP, order(9001), *runs("28 10:10", "29 08:20", "30 08:20", "31 08:20"), JANUARY, OFF, *runs("Jan 11 23:20"), ON, *runs("Jan 11 23:50")])
        self.assertEqual(self.states(shots), ["open"] * 3 + ["monday", "watch", "open"])
        shots = play([*SHOP, order(9001), *runs("28 10:10", "29 08:20", "30 08:20", "31 08:20"), JANUARY, *runs("Jan 12 00:20")])
        self.assertNotIn(ITEMS, shots[-1]["steps"])

    def test_the_last_day_is_a_day_in_singapore(self):
        # Cancelled at 17:00 UTC, which is 01:00 the next day here: the last day is 12 Jan, not 11 Jan.
        late = order(9001, when="2026-12-28T17:00:00Z")
        shots = play([*SHOP, OFF, late, *runs("29 01:20"), JANUARY, *runs("Jan 12 23:20", "Jan 13 00:20")])
        self.assertIn("until 12 Jan 2027", " ".join(text_of(emails(shots[0])[0]).split()))
        self.assertEqual(self.states(shots), ["watch", "watch", "closed"])
        shots = play([*SHOP, late, *runs("29 01:20", "30 08:20", "31 08:20", "Jan 01 08:20"), JANUARY, OFF, *runs("Jan 12 23:20")])
        self.assertEqual(self.states(shots)[-2:], ["monday", "watch"])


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
                    self.assertEqual([row["state"] for row in shot["tables"]["orders"]], ["new"] if step == ITEMS else [])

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

    def test_a_did_not_run_email_that_the_sender_held_back_counts_as_not_sent(self):
        """The fault starts in the last run of a day. The run after midnight starts some seconds less than an hour later, so the
        sender takes its email for a repeat; the day still gets its own email an hour later."""
        shots = play([*SHOP, ["set", {"fault": {"step": LIST, "lost": True}}], *runs("28 23:20", "29 00:19", "29 01:20", "29 02:20", "29 09:20")])
        self.assertEqual([[sent["answer"]["outcome"] for sent in shot["sent"]] for shot in shots], [["sent"], ["folded"], ["sent"], [], []])
        self.assertEqual([shot["tables"]["runs"][-1]["emailed"] for shot in shots], [True, False, True, False, False])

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


# ---- the second workflow: high-risk orders and checkouts ---- #
TODAY_ROWS = ("high_risk", "checkouts")
COUNTS_TOKEN, COUNTS = "Get Token For Visitor Counts", "Read Visitor Counts"
ORDERS_TOKEN, NEW_ORDERS = "Get Token For Orders", "Read New Orders"
HIGH, HIGH_SENT = "Web order #9001: high risk, do not send yet", "Web order #9001: high risk, already sent"
CROWD, NO_ORDERS = "Unusual checkouts on 28 Dec 2026", "Two days with checkouts but no order"
ORDERS_FAILED, CHECKOUTS_FAILED = "High-risk order check did not run", "Checkout check did not run"
BOTH_FAILED = "Order and checkout checks did not run"


def look(events, **settings):
    """One story of the second workflow. Its second app may read visitor counts and nothing else."""
    return play([["set", {"apps": {COUNTS_TOKEN: ["read_reports"]}}], *events], {"HIGH_RISK_ON": True, "CHECKOUTS_ON": True, **settings}, SECOND)


def risky(order_number, level="HIGH", when="2026-12-28T01:00:00Z", advice="NONE", status="UNFULFILLED", risk=None, **extra):
    risk = risk or {"recommendation": advice, "assessments": [{"riskLevel": level, "facts": "a buyer's detail"}]}
    return order(order_number, None, when=None, createdAt=when, updatedAt=when, displayFulfillmentStatus=status, risk=risk, **extra)


def visits(day, *crowds, checkouts=9, orders=2):
    """The visitors of one day: people from Fakeland who look and buy as usual, and crowds of (country, checkouts, orders) of bots."""
    day = ("2026-12-" if int(day) > 9 else "2027-01-0") + day.lstrip("0")
    return ["visits", [{"day": day, "country": "Fakeland", "visitors": 400, "checkouts": checkouts, "orders": orders},
                       *({"day": day, "country": country, "visitors": count + 5, "checkouts": count, "orders": bought, "bot": True}
                         for country, count, bought in crowds)]]


# An order that is not risky, and ordinary visitors on every day that the check looks at.
QUIET = [at("28 10:40"), item(71), risky(9050, "LOW"), *(visits(str(day)) for day in range(20, 32)), *(visits("%02d" % day) for day in range(1, 6))]


class SecondCase(RunCase):
    def newest(self, shot):
        """{check: (result, code, found, looked_at)} of this run. Both checks always write a row."""
        self.assertIsNone(shot["stopped_at"], shot["message"])
        rows = shot["tables"]["runs"][-2:]
        self.assertEqual([row["check_name"] for row in rows], list(TODAY_ROWS))
        return {row["check_name"]: (row["result"], row["code"], row["found"], row["looked_at"]) for row in rows}

    def words(self, shot):
        return " ".join(" ".join(text_of(message) for message in emails(shot)).split())

    def failed(self, shot, title, **codes):
        rows = self.newest(shot)
        self.assertEqual({name: row[1] for name, row in rows.items() if row[0] == "did_not_run"}, codes)
        self.assertEqual(subjects(shot), [subject(title)])
        for code in codes.values():
            self.assertIn("(%s)" % code, self.words(shot))


class HighRiskOrderTests(SecondCase):
    def test_an_open_high_risk_order_is_told_and_a_cancelled_one_is_not(self):
        shot, = look([*QUIET, risky(9001), risky(9002, cancelledAt="2026-12-28T02:00:00Z"), risky(9003, "MEDIUM"), risky(9004, "PENDING"), ["run"]])
        self.assertEqual(subjects(shot), [subject(HIGH)])
        self.assertEqual(self.newest(shot), {"high_risk": ("found", "", 1, 5), "checkouts": ("ok", "", 0, 4)})
        table = shot["sent"][0]["request"]["report"]["sections"][0]
        self.assertEqual([row["cells"] for row in table["rows"]], [["Web order #9001, 28 Dec 2026", "TO DO", "No", "Hold it. Check the payment first"]])
        self.assertIn("Next: Do not send it yet. Open the order in Shopify and read the fraud analysis.", self.words(shot))

    def test_shopifys_advice_to_cancel_counts_as_high_risk(self):
        shot, = look([*QUIET, risky(9001, "MEDIUM", advice="CANCEL"), risky(9002, "MEDIUM", advice="INVESTIGATE"), ["run"]])
        self.assertEqual(subjects(shot), [subject(HIGH)])

    def test_an_order_is_told_once_and_a_mark_that_comes_later_is_seen(self):
        shots = look([*QUIET, risky(9001), *runs("28 10:40", "28 11:40"), risky(9002, "PENDING"), *runs("28 12:40"), risky(9002), *runs("28 13:40", "29 10:40")])
        self.assertEqual([len(emails(shot)) for shot in shots], [1, 0, 0, 1, 0])
        self.assertIn("#9002", subjects(shots[3])[0])
        self.assertNotIn("#9001", self.words(shots[3]))
        self.assertEqual(self.newest(shots[4])["high_risk"], ("found", "", 2, 3))

    def test_an_order_that_is_already_sent_gets_other_advice(self):
        shot, = look([*QUIET, risky(9001, status="FULFILLED"), ["run"]])
        self.assertEqual(subjects(shot), [subject(HIGH_SENT)])
        self.assertIn("try to stop the parcel", self.words(shot))
        self.assertNotIn("Do not send it yet", self.words(shot))
        shot, = look([*QUIET, risky(9001, status="PARTIALLY_FULFILLED"), ["run"]])
        self.assertEqual(subjects(shot), [subject(HIGH)])
        self.assertIn("Hold the rest", self.words(shot))

    def test_many_high_risk_orders_share_emails_and_each_is_told_once(self):
        shots = look([*QUIET, *(risky(9001 + i, id="gid://shopify/Order/%d" % (5550000009001 + i)) for i in range(40)), *runs("28 10:40", "28 12:40")])
        self.assertLess(len(emails(shots[0])), 8)
        named = re.findall(r"#(90\d\d), 28 Dec", " ".join(json.dumps(sent["request"]["report"]) for sent in shots[0]["sent"]))
        self.assertEqual(sorted(named), [str(9001 + i) for i in range(40)])
        self.assertTrue(all(len(sent["request"]["key"]) <= 120 for sent in shots[0]["sent"]))
        self.assertEqual(self.newest(shots[0])["high_risk"][:3], ("found", "", 40))
        self.assertEqual(shots[1]["sent"], [])

    def test_an_order_of_a_time_when_runs_were_missed_is_found(self):
        shot, = look([*QUIET, risky(9001, when="2026-12-25T04:00:00Z"), *runs("28 10:40")])
        self.assertEqual(subjects(shot), [subject(HIGH)])

    def test_an_advice_to_cancel_without_a_high_mark_is_seen_for_three_days(self):
        """Shopify's search knows only the mark, so these orders are found by their date alone."""
        for when, told in (("2026-12-25T02:41:00Z", True), ("2026-12-25T02:39:00Z", False)):
            with self.subTest(when):
                shot, = look([*QUIET, risky(9001, "MEDIUM", when=when, advice="CANCEL"), *runs("28 10:40")], CHECKOUTS_ON=False)
                self.assertEqual(subjects(shot), [subject(HIGH)] if told else [])

    def test_an_email_that_another_run_has_just_sent_did_leave(self):
        """A run by hand sends it while the hourly run has read the log already. The sender holds the second one back as a repeat."""
        shots = look([*QUIET, risky(9001), *runs("28 10:39"), ["set", {"logReadAt": "2026-12-28T02:39:00.000Z"}], *runs("28 10:40")], CHECKOUTS_ON=False)
        self.assertEqual([[sent["answer"]["outcome"] for sent in shot["sent"]] for shot in shots], [["sent"], ["folded"]])
        self.assertEqual(self.newest(shots[1])["high_risk"][:2], ("found", ""))

    def test_a_mark_that_comes_days_after_the_order_is_told_once(self):
        """Placed on 28 Dec as low risk, marked high on 2 Jan, when the order is no longer one of the last three days."""
        shots = look([*QUIET, risky(9001, "LOW"), *runs("28 10:40", "Jan 02 09:40"), risky(9001), *runs("Jan 02 10:40", "Jan 02 11:40", "Jan 05 10:40")], CHECKOUTS_ON=False)
        self.assertEqual([subjects(shot) for shot in shots], [[], [], [subject(HIGH)], [], []])
        self.assertEqual([self.newest(shot)["high_risk"] for shot in shots[1:3]], [("ok", "", 0, 0), ("found", "", 1, 1)])

    def test_a_late_mark_is_looked_for_until_14_days_after_the_order(self):
        for when, told in (("2026-12-14T02:41:00Z", True), ("2026-12-14T02:39:00Z", False)):
            with self.subTest(when):
                shot, = look([*QUIET, risky(9001, when=when), *runs("28 10:40")], CHECKOUTS_ON=False)
                self.assertEqual(subjects(shot), [subject(HIGH)] if told else [])

    def test_a_late_mark_on_a_cancelled_order_is_not_told(self):
        shot, = look([*QUIET, risky(9001, when="2026-12-20T01:00:00Z", cancelledAt="2026-12-21T01:00:00Z"), *runs("28 10:40")], CHECKOUTS_ON=False)
        self.assertEqual((subjects(shot), self.newest(shot)["high_risk"][0]), ([], "ok"))

    def test_the_trial_of_the_search_finds_what_the_long_look_back_finds(self):
        """Step C2: 60 days of all orders, then 60 days by the search for the mark alone, must name the same orders."""
        story = [*QUIET, risky(9001, when="2026-11-10T01:00:00Z"), risky(9002, "LOW", when="2026-11-11T01:00:00Z"), risky(9003, when="2026-12-05T01:00:00Z"), ["set", {"show": TELL}], ["run"]]
        named = [[item["alert"]["key"] for item in look(story, DRY_RUN=True, CHECKOUTS_ON=False, **days)[0]["shown"]] for days in ({"LOOK_BACK_DAYS": 60}, {"LATE_RISK_DAYS": 60})]
        self.assertEqual(named[0], ["high_risk:509001+509003"])
        self.assertEqual(named[1], named[0])

    # ---- L3: rules that held already and had no test ---- #
    def test_an_order_on_a_later_page_of_the_list_is_seen(self):
        shot, = look([*QUIET, *(risky(9100 + i, "LOW") for i in range(110)), risky(9001), ["run"]], CHECKOUTS_ON=False)
        self.assertEqual(subjects(shot), [subject(HIGH)])
        self.assertEqual(self.newest(shot)["high_risk"][2:], (1, 112))

    def test_one_high_mark_beside_a_low_one_is_enough(self):
        for levels in (["LOW", "HIGH"], ["HIGH", "LOW"]):
            with self.subTest(levels):
                shot, = look([*QUIET, risky(9001, risk={"recommendation": "NONE", "assessments": [{"riskLevel": level} for level in levels]}), ["run"]])
                self.assertEqual(subjects(shot), [subject(HIGH)])

    def test_a_search_that_is_ignored_without_a_word_is_never_ok(self):
        shot, = look([*QUIET, risky(9001, "LOW", when="2026-11-10T01:00:00Z"), ["set", {"ignoreSearch": "silently"}], ["run"]], CHECKOUTS_ON=False)
        self.assertEqual(self.newest(shot)["high_risk"][:2], ("did_not_run", "search_ignored"))

    def test_an_email_that_the_sender_held_back_or_refused_did_not_leave(self):
        for name, event, outcome in (("Gmail refused it", ["gmail", ["503"]], "send_failed"), ("the sender refused it", ["sender does not know WEBSITE", True], "rejected")):
            with self.subTest(name):
                shot, = look([*QUIET, risky(9001), event, ["run"]], CHECKOUTS_ON=False)
                self.assertEqual({sent["answer"]["outcome"] for sent in shot["sent"]}, {outcome})
                self.assertEqual(self.newest(shot)["high_risk"][:2], ("did_not_run", "email_not_sent"))
                self.assertEqual([row["emailed"] for row in shot["tables"]["runs"]], [False, False])
        # Held back: the sender lets 10 emails an hour out. The rest leaves when it can, and each order is named once.
        shots = look([*QUIET, *(risky(9100 + i, id="gid://shopify/Order/%d" % (5550000009100 + i)) for i in range(100)), *runs("28 10:40", "28 11:41", "28 12:42")], CHECKOUTS_ON=False)
        self.assertIn("folded_flood", {sent["answer"]["outcome"] for sent in shots[0]["sent"]})
        self.assertEqual(self.newest(shots[0])["high_risk"][:2], ("did_not_run", "email_not_sent"))
        keys = [unit for shot in shots for sent in shot["sent"] if sent["answer"]["outcome"] == "sent" and sent["request"]["key"].startswith("high_risk:")
                for unit in sent["request"]["key"][10:].split("+")]
        self.assertEqual((len(keys), len(set(keys))), (100, 100))

    def test_an_email_that_did_not_leave_is_sent_by_the_next_run(self):
        shots = look([*QUIET, risky(9001), ["set", {"senderDown": "Send Website Email"}], ["run"], ["set", {"senderDown": False}], *runs("28 11:40", "28 12:40")])
        self.failed(shots[0], ORDERS_FAILED, high_risk="email_not_sent")
        self.assertIn(HIGH, self.words(shots[0]))
        self.assertEqual([subjects(shot) for shot in shots[1:]], [[subject(HIGH)], []])
        self.assertEqual(self.newest(shots[1])["high_risk"][0], "found")

    def test_a_word_about_risk_that_we_do_not_know_is_never_ok(self):
        for name, strange in {"level": risky(9001, "VERY_HIGH"), "advice": risky(9001, "LOW", advice="WAIT"), "no list": risky(9001, risk={"recommendation": "NONE", "assessments": None})}.items():
            with self.subTest(name):
                shot, = look([*QUIET, strange, ["run"]])
                self.failed(shot, ORDERS_FAILED, high_risk="answer_cut")


class CheckoutTests(SecondCase):
    def test_a_country_with_20_checkouts_and_no_order_is_told_and_the_limits_are_exact(self):
        for crowds, told in [([("Faraway", 20, 0)], True), ([("Faraway", 19, 0)], False), ([("Faraway", 20, 1)], False), ([("Faraway", 41, 1)], False), ([("Faraway", 42, 1)], True)]:
            with self.subTest(crowds):  # 9 checkouts of ordinary people come on top, so 41 more are 50 in all
                shot, = look([*QUIET, visits("28", *crowds), ["run"]])
                self.assertEqual(subjects(shot), [subject(CROWD)] if told else [])
                self.assertEqual(self.newest(shot)["checkouts"], ("found", "", 1, 4) if told else ("ok", "", 0, 4))

    def test_the_email_says_where_how_many_and_what_to_do(self):
        shot, = look([*QUIET, visits("28", ("Faraway", 60, 0), ("C\u00f4te-Fake", 25, 0), (None, 21, 0)), ["run"]])
        self.assertEqual(subjects(shot), [subject(CROWD)])
        table = shot["sent"][0]["request"]["report"]["sections"][0]
        self.assertEqual([column["label"] for column in table["columns"]], ["Visitors from", "Status", "At the checkout", "Orders"])
        self.assertEqual([row["cells"] for row in table["rows"]], [["All countries", "TO DO", "115", "2 bought"], ["Faraway", "TO DO", "60", "Nobody bought"],
                                                                   ["Cote-Fake", "TO DO", "25", "Nobody bought"], ["Country not known", "TO DO", "21", "Nobody bought"]])
        self.assertIn("115 visitors went to the checkout on 28 Dec 2026, far more than on a normal day.", self.words(shot))
        shot, = look([*QUIET, visits("28", ("Faraway", 25, 0)), ["run"]])
        self.assertIn("25 visitors from Faraway went to the checkout on 28 Dec 2026 and nobody bought.", self.words(shot))

    def test_a_trial_of_90_days_names_the_days_of_every_burst_and_no_other(self):
        """Made-up crowds of bots, some for one day and some for a few. People alone stay far below both limits on every one of these days."""
        start = 1  # 1 Oct 2026 is day 1
        name = lambda number: (datetime.date(2026, 10, 1) + datetime.timedelta(days=number - start)).isoformat()
        bursts = {3: ("Faraway", 24, 0), 4: ("Faraway", 31, 0), 12: ("Otherland", 70, 3), 18: ("Otherland", 33, 0), 19: ("Faraway", 58, 4), 25: ("Faraway", 20, 0), 47: ("Otherland", 45, 1),
                  61: ("Faraway", 90, 0), 62: ("Faraway", 160, 0), 63: ("Otherland", 44, 2), 65: ("Faraway", 22, 0), 66: ("Otherland", 55, 1)}
        days = []
        for number in range(1, 90):
            crowd = [bursts[number]] if number in bursts else [("Faraway", 19, 0)] if number % 7 == 0 else []
            days.append(["visits", [dict(one, day=name(number)) for one in visits("28", *crowd, orders=0 if number in (20, 40, 58) else 2)[1]]])
        shot, = look([at("28 10:40"), item(71), risky(9050, "LOW"), *days, ["set", {"show": TELL}], ["run"]], DRY_RUN=True, LOOK_BACK_DAYS=88)
        told = [item["alert"]["key"].split(":")[1] for item in shot["shown"]]
        self.assertEqual(told, [name(number) for number in bursts])
        self.assertEqual((shot["sent"], shot["tables"]["runs"]), ([], []))

    def test_a_line_is_told_once_a_day_and_a_new_one_is_told_when_it_comes(self):
        shots = look([*QUIET, visits("28", ("Faraway", 22, 0)), *runs("28 10:40"), visits("28", ("Faraway", 35, 0)), *runs("28 11:40"),
                      visits("28", ("Faraway", 35, 0), ("Otherland", 30, 0)), *runs("28 12:40", "28 13:40"), visits("29", ("Faraway", 28, 0)), *runs("29 09:40", "29 11:40")])
        self.assertEqual([[row["cells"][0] for sent in shot["sent"] for row in sent["request"]["report"]["sections"][0]["rows"]] for shot in shots],
                         [["Faraway"], [], ["All countries", "Otherland"], [], ["Faraway"], []])
        self.assertEqual(self.newest(shots[3])["checkouts"], ("found", "", 3, 4))

    def test_a_crowd_of_the_last_days_that_no_run_saw_is_told(self):
        shot, = look([*QUIET, visits("25", ("Faraway", 30, 0)), visits("24", ("Faraway", 30, 0)), *runs("28 10:40")])
        self.assertEqual([sent["request"]["key"] for sent in shot["sent"]], ["checkouts:2026-12-25:faraway"])

    def test_a_crowd_from_many_countries_is_told_whole(self):
        crowds = [("Fake Country With A Rather Long Name %02d" % i, 25, 0) for i in range(12)]
        shots = look([*QUIET, visits("28", *crowds), *runs("28 10:40", "28 12:40")])
        rows = [row["cells"][0] for sent in shots[0]["sent"] for row in sent["request"]["report"]["sections"][0]["rows"]]
        self.assertEqual((len(rows), len(set(rows))), (13, 13))
        self.assertEqual([sent["answer"]["outcome"] for sent in shots[0]["sent"]], ["sent"] * len(shots[0]["sent"]))
        self.assertEqual(shots[1]["sent"], [])


class NoOrderTests(SecondCase):
    NONE = {"orders": 0}

    def test_two_days_with_checkouts_and_no_order_are_told_and_one_is_not(self):
        shot, = look([*QUIET, visits("27", **self.NONE), *runs("28 10:40")])
        self.assertEqual(subjects(shot), [])
        shot, = look([*QUIET, visits("25", **self.NONE), visits("27", **self.NONE), *runs("28 10:40")])
        self.assertEqual(subjects(shot), [])
        shot, = look([*QUIET, visits("26", **self.NONE), visits("27", **self.NONE), *runs("28 10:40")])
        self.assertEqual(subjects(shot), [subject(NO_ORDERS)])
        self.assertEqual(self.newest(shot)["checkouts"], ("found", "", 1, 4))
        self.assertIn("On 26 Dec 2026 and 27 Dec 2026 visitors went to the checkout and nobody bought.", self.words(shot))

    def test_two_days_that_no_morning_run_saw_are_told_at_any_hour(self):
        """No run on 27 Dec. The first one after it is before 08:00, and 27 Dec had orders again."""
        shot, = look([*QUIET, visits("25", **self.NONE), visits("26", **self.NONE), *runs("28 00:40")])
        self.assertEqual([sent["request"]["key"] for sent in shot["sent"]], ["no_orders:2026-12-26"])

    def test_a_day_that_is_not_over_does_not_count(self):
        shot, = look([*QUIET, visits("27", **self.NONE), visits("28", **self.NONE), *runs("28 22:40")])
        self.assertEqual(subjects(shot), [])

    def test_a_day_without_anybody_at_the_checkout_does_not_count(self):
        shot, = look([*QUIET, visits("26", **self.NONE), visits("27", checkouts=0, orders=0), *runs("28 10:40")])
        self.assertEqual(subjects(shot), [])

    def test_it_waits_for_the_morning_and_comes_once_a_day_while_it_lasts(self):
        shots = look([*QUIET, visits("26", **self.NONE), visits("27", **self.NONE), visits("28", **self.NONE), *runs("28 07:40", "28 08:40", "28 09:40", "29 07:40", "29 08:40", "30 08:40")])
        self.assertEqual([subjects(shot) for shot in shots], [[], [subject(NO_ORDERS)], [], [], [subject(NO_ORDERS)], []])


class SwitchTests(SecondCase):
    BUSY = [*QUIET, risky(9001), visits("28", ("Faraway", 30, 0))]

    def test_each_check_runs_without_the_other(self):
        off = ("off", "", 0, 0)
        for settings, steps, titles in [
                ({"CHECKOUTS_ON": False}, {ORDERS_TOKEN, NEW_ORDERS}, [HIGH]),
                ({"HIGH_RISK_ON": False}, {COUNTS_TOKEN, COUNTS}, [CROWD]),
                ({"HIGH_RISK_ON": False, "CHECKOUTS_ON": False}, set(), [])]:
            with self.subTest(settings):
                shot, = look([*self.BUSY, ["run"]], **settings)
                self.assertEqual({one["step"] for one in shot["requests"]}, steps)
                self.assertEqual(subjects(shot), [subject(title) for title in titles])
                for name, on in zip(TODAY_ROWS, (settings.get("HIGH_RISK_ON", True), settings.get("CHECKOUTS_ON", True))):
                    self.assertEqual(self.newest(shot)[name] == off, not on)

    def test_each_app_needs_only_its_own_right(self):
        shot, = look([*self.BUSY, ["set", {"rights": ["read_orders"]}], ["run"]])
        self.assertEqual([row[0] for row in self.newest(shot).values()], ["found", "found"])
        shot, = look([*self.BUSY, ["set", {"apps": {COUNTS_TOKEN: ["read_orders"]}}], ["run"]])
        self.assertEqual(self.newest(shot)["checkouts"][:2], ("did_not_run", "shop_refused"))
        shot, = look([*self.BUSY, ["set", {"rights": ["read_products"]}], ["run"]])
        self.assertEqual(self.newest(shot)["high_risk"][:2], ("did_not_run", "shop_refused"))

    def test_a_dry_run_writes_and_sends_nothing(self):
        shot, = look([*self.BUSY, ["set", {"show": TELL}], ["run"]], DRY_RUN=True)
        self.assertEqual((shot["sent"], shot["tables"]["runs"], shot["tables"]["log"]), ([], [], []))
        self.assertEqual([item["alert"]["report"]["title"] for item in shot["shown"]], [HIGH, CROWD])


class SecondDidNotRunTests(SecondCase):
    BUSY = SwitchTests.BUSY

    def test_a_fault_of_one_check_never_stops_the_other(self):
        for step, title, other, name in ((NEW_ORDERS, ORDERS_FAILED, CROWD, "high_risk"), (COUNTS, CHECKOUTS_FAILED, HIGH, "checkouts")):
            for fault, code in [({"lost": True}, "no_answer"), ({"answer": {"statusCode": 403, "body": {"errors": "[API] Invalid API key or access token"}}}, "shop_refused"),
                                ({"answer": {"statusCode": 200, "body": {"errors": [{"message": "Throttled"}]}}}, "shop_busy"),
                                ({"answer": {"statusCode": 200, "body": {"data": {}}}}, "answer_cut")]:
                with self.subTest(step=step, code=code):
                    shot, = look([*self.BUSY, ["set", {"fault": {"step": step, **fault}}], ["run"]])
                    self.assertEqual(subjects(shot), [subject(other), subject(title)])
                    self.assertEqual(self.newest(shot)[name][:2], ("did_not_run", code))

    def test_a_refused_sign_in_is_never_ok(self):
        faults = [{"step": step, "answer": {"statusCode": 200, "body": {"error": "x"}}} for step in (ORDERS_TOKEN, COUNTS_TOKEN)]
        shot, = look([*self.BUSY, ["set", {"fault": faults}], ["run"]])
        self.failed(shot, BOTH_FAILED, high_risk="could_not_sign_in", checkouts="could_not_sign_in")

    def test_visitor_counts_that_cannot_be_right_are_never_ok(self):
        table = {"columns": [], "rows": []}
        for name, change, code in [
                ("not understood", ["set", {"countsWith": {"parseErrors": ["Line 1"], "tableData": None}}], "query_refused"),
                ("a warning", ["set", {"countsWith": {"parseWarnings": ["Line 1"]}}], "query_refused"),
                ("no day at all", ["set", {"countsWith": {"tableData": table}}], "answer_cut"),
                ("no table", ["set", {"countsWith": {"tableData": None}}], "answer_cut"),
                ("a day is missing", ["set", {"loseDay": "2026-12-26"}], "answer_cut"),
                ("a number is not one", ["visits", [{"day": "2026-12-26", "country": "Fakeland", "visitors": 400, "checkouts": 1.5, "orders": 0}]], "answer_cut"),
                ("a day without a visitor", ["visits", [{"day": "2026-12-26", "country": "Fakeland", "visitors": 0, "checkouts": 0, "orders": 0}]], "no_visitors"),
                ("more lines than asked for", visits("26", *(("Fakeland %d" % i, 30, 0) for i in range(500))), "answer_cut")]:
            with self.subTest(name):
                shot, = look([*QUIET, change, ["run"]])
                self.failed(shot, CHECKOUTS_FAILED, checkouts=code)

    def test_just_after_midnight_today_may_be_empty(self):
        shot, = look([*QUIET, visits("29", checkouts=0, orders=0), ["visits", [{"day": "2026-12-29", "country": "Fakeland", "visitors": 0, "checkouts": 0, "orders": 0}]], *runs("29 00:40")])
        self.assertEqual(self.newest(shot)["checkouts"], ("ok", "", 0, 4))

    def test_no_order_for_14_days_and_an_ignored_search_are_never_ok(self):
        shot, = look([*QUIET, ["set", {"recentOrders": False}], ["run"]])
        self.assertEqual(self.newest(shot)["high_risk"][:2], ("did_not_run", "no_orders_14_days"))
        shot, = look([*QUIET, ["set", {"ignoreSearch": True}], ["run"]])
        self.assertEqual(self.newest(shot)["high_risk"][:2], ("did_not_run", "search_ignored"))

    def test_a_code_step_that_n8n_could_not_run_is_never_ok(self):
        shot, = look([*self.BUSY, ["set", {"runner": {"step": TELL}}], ["run"]])
        self.failed(shot, BOTH_FAILED, high_risk="step_not_run", checkouts="step_not_run")
        shot, = look([*self.BUSY, ["set", {"runner": {"step": TELL}}], ["run"]], CHECKOUTS_ON=False)
        self.failed(shot, ORDERS_FAILED, high_risk="step_not_run")
        self.assertEqual(self.newest(shot)["checkouts"][0], "off")

    def test_without_the_senders_log_nobody_is_told_twice_and_the_check_says_so_once(self):
        for echo in (False, True):
            with self.subTest(input_handed_on=echo):
                shots = look([*self.BUSY, ["set", {"tablesDown": ["log"], "echo": echo}], *runs("28 08:40", "28 09:40", "28 10:40"), ["set", {"tablesDown": []}], *runs("28 11:40")])
                self.assertEqual([subjects(shot) for shot in shots], [[], [subject(BOTH_FAILED)], [], [subject(HIGH), subject(CROWD)]])
                self.assertEqual({row[1] for shot in shots[:3] for row in self.newest(shot).values()}, {"told_not_read"})

    def test_an_unreadable_log_never_names_a_check_that_is_switched_off(self):
        for settings, title, off in (({"CHECKOUTS_ON": False}, ORDERS_FAILED, "checkouts"), ({"HIGH_RISK_ON": False}, CHECKOUTS_FAILED, "high_risk"),
                                     ({"CHECKOUTS_ON": False, "HIGH_RISK_ON": False}, None, "checkouts")):
            with self.subTest(settings):
                shot, = look([*self.BUSY, ["set", {"tablesDown": ["log"]}], *runs("28 09:40")], **settings)
                self.assertEqual(subjects(shot), [subject(title)] if title else [])
                self.assertEqual(self.newest(shot)[off], ("off", "", 0, 0))

    def test_a_log_that_was_emptied_sends_once_again_and_is_never_silent(self):
        shots = look([*self.BUSY, *runs("28 10:40", "28 11:40"), ["log cleaned", "2027-02-01"], *runs("28 12:40", "28 13:40")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(HIGH), subject(CROWD)], [], [subject(HIGH), subject(CROWD)], []])

    def test_a_log_that_keeps_one_day_more_than_the_look_back_repeats_nothing(self):
        """Cleaned before every run: down to LATE_RISK_DAYS plus one for the orders, LOOK_BACK_DAYS plus one for the checkouts. With fewer days an email comes twice."""
        story = [*QUIET, risky(9001, when="2026-12-28T15:30:00Z"), risky(9051, "LOW", when="2027-01-04T15:30:00Z"), visits("28", ("Faraway", 30, 0)), visits("26", orders=0), visits("27", orders=0)]
        hours = [(day, hour) for day in range(28, 32) for hour in ("00:40", "08:40", "23:40")] + [("Jan %02d" % day, hour) for day in range(1, 14) for hour in ("00:40", "23:40")]
        for settings, last, kinds, kept, repeats in [({"CHECKOUTS_ON": False}, 99, ["high_risk"], 15, False), ({"CHECKOUTS_ON": False}, 99, ["high_risk"], 5, True),
                                                     ({"HIGH_RISK_ON": False}, 20, ["checkouts", "no_orders"], 4, False), ({"HIGH_RISK_ON": False}, 20, ["checkouts", "no_orders"], 2, True)]:
            events = []
            for day, hour in hours[:last]:
                date = datetime.date(2026, 12, day) if isinstance(day, int) else datetime.date(2027, 1, int(day[-2:]))
                cut = datetime.datetime.fromisoformat("%sT%s:00" % (date, hour)) - datetime.timedelta(days=kept, hours=8)
                events += [["log cleaned", cut.isoformat() + ".000Z"], *runs("%s %s" % (day, hour))]
            with self.subTest(settings, days_kept=kept):
                keys = [sent["request"]["key"] for shot in look([*story, *events], **settings) for sent in shot["sent"]]
                self.assertEqual(sorted({key.split(":")[0] for key in keys}), kinds)
                self.assertEqual(len(keys) > len(set(keys)), repeats)

    def test_a_sender_that_cannot_write_its_log_repeats_the_email_and_never_hides_it(self):
        shots = look([*self.BUSY, ["sender cannot log", True], *runs("28 10:40", "28 11:40"), ["sender cannot log", False], *runs("28 12:40", "28 13:40")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(HIGH), subject(CROWD)]] * 3 + [[]])

    def test_the_day_of_a_did_not_run_email_is_a_day_in_singapore(self):
        # 06:40 here is still the day before in UTC.
        shots = look([*QUIET, ["set", {"fault": {"step": COUNTS, "lost": True}}], *runs("29 06:40", "29 08:40", "29 12:40")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(CHECKOUTS_FAILED)], [], []])

    def test_a_did_not_run_email_that_the_sender_held_back_counts_as_not_sent(self):
        # The run after midnight starts some seconds less than an hour after the one before it, so the sender takes its email for a repeat.
        shots = look([*QUIET, ["set", {"fault": {"step": COUNTS, "lost": True}}], *runs("28 23:40", "29 00:39", "29 01:40", "29 02:40")])
        self.assertEqual([[sent["answer"]["outcome"] for sent in shot["sent"]] for shot in shots], [["sent"], ["folded"], ["sent"], []])
        self.assertEqual([shot["tables"]["runs"][-1]["emailed"] for shot in shots], [True, False, True, False])

    def test_one_email_a_day_for_each_check_that_did_not_run(self):
        broken = lambda *steps: ["set", {"fault": [{"step": step, "lost": True} for step in steps]}]
        shots = look([*QUIET, broken(COUNTS), *runs("28 10:40", "28 11:40"), broken(COUNTS, NEW_ORDERS), *runs("28 12:40", "28 13:40", "29 00:40")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(CHECKOUTS_FAILED)], [], [subject(ORDERS_FAILED)], [], [subject(BOTH_FAILED)]])
        self.assertEqual([[row["emailed"] for row in shot["tables"]["runs"][-2:]] for shot in shots], [[False, True], [False, False], [True, False], [False, False], [True, True]])

    def test_a_did_not_run_email_that_failed_is_tried_again_the_next_hour(self):
        shots = look([*QUIET, ["set", {"fault": {"step": COUNTS, "lost": True}, "senderDown": True}], *runs("28 10:40"), ["set", {"senderDown": False}], *runs("28 11:40")])
        self.assertEqual([shot["tables"]["runs"][-1]["emailed"] for shot in shots], [False, True])

    def test_a_run_that_cannot_be_written_down_ends_as_failed(self):
        shot, = look([*QUIET, ["set", {"tablesDown": ["runs insert"]}], ["run"]])
        self.assertEqual(shot["stopped_at"], "Save The Runs")


# ---- the third workflow: small markdowns ---- #
PRICES, FIND = "Read Prices Of Active Products", "Find Small Markdowns"
CLASH, PRICES_FAILED = "Prices that clash with the member discount", "Small markdown check did not run"
MEMBERS, BIRTHDAYS = "Members pay too much", "Birthday members pay too much"
LEFT = "An old price is still filled in, so members get nothing off"
EMPTY_ONLY = 'Empty "Compare-at price" on every size of these products in Shopify. Leave the price as it is.'
SET_BACK = 'Lowered by less than 20%: set the price back to the old one. Then empty "Compare-at price" on every size, except where 20% or more is off.'
NOT_YET = "Make no automatic discount yet: it waits for the sale label, see the runbook."
BIG = "Big markdowns on some sizes only"
HALF = "1 size is at full price, and members get nothing off"
BEHIND = "Old price left behind: "
EMPTY_THERE = 'Where an old price was left behind, empty "Compare-at price" on each size that is not lowered.'
LAST_LOOK = "Read Last Look"


def product(number, *sizes, title="Fake Rain Jacket", status="ACTIVE"):
    """A product with its sizes, each (name, price, old price or None)."""
    return ["product", {"number": number, "title": title, "status": status, "sizes": [list(one) for one in sizes]}]


def size(price, was=None, name="M"):
    return (name, price, was)


# A product at its usual price, so that the shop is never empty.
SHELF = [at("28 07:10"), product(1, size("49.90"), title="Fake Tent")]


def prices(events, **settings):
    return play([*SHELF, *events], settings, THIRD)


class PriceCase(RunCase):
    def rows(self, shot, title=CLASH):
        """The product rows of the one email of this run."""
        self.assertEqual(subjects(shot), [subject(title)])
        (sent,) = shot["sent"]
        return [row["cells"] for row in sent["request"]["report"]["sections"][0]["rows"]]

    def check_row(self, shot, result, code="", found=0, looked_at=0, emailed=False):
        self.assertIsNone(shot["stopped_at"], shot["message"])
        row = shot["tables"]["runs"][-1]
        self.assertEqual({key: row[key] for key in ("check_name", "result", "code", "found", "looked_at", "emailed")},
                         {"check_name": "small_markdowns", "result": result, "code": code, "found": found, "looked_at": looked_at, "emailed": emailed})

    def check_failed(self, shot, code, **counts):
        """Never "ok" and never silent: a row that says so, and one email that says so."""
        self.check_row(shot, "did_not_run", code, emailed=True, **counts)
        self.assertEqual(subjects(shot), [subject(PRICES_FAILED)])
        said = " ".join(text_of(emails(shot)[0]).split())
        self.assertIn("(%s)" % code, said)
        self.assertIn("It looks again tomorrow morning.", said)
        self.assertNotIn("every hour", said)


class SmallMarkdownTests(PriceCase):
    def test_which_prices_are_named(self):
        """The table of the runbook (#268, rows 89 and 172): under 15% members pay too much, under 20% birthday members do, from 20%
        nobody. An old price that is not higher keeps the product out of the member discount as well, whatever it is. 20% or more on
        some sizes only is the big markdown that stays, with an email of its own (row 178)."""
        half = HALF
        cases = {
            "under 0.1% lower": ([size("999.99", "1000.00")], ("under 0.1%", MEMBERS)),
            "10% on every size": ([size("90.00", "100.00", "S"), size("45.00", "50.00")], ("10%", MEMBERS)),
            "14.99%": ([size("850.10", "1000.00")], ("14.9%", MEMBERS)),
            "15% exactly": ([size("85.00", "100.00")], ("15%", BIRTHDAYS)),
            "15% rounded up to a cent": ([size("84.92", "99.90")], ("14.9%", BIRTHDAYS)),
            "a cent more than 15% rounded": ([size("84.93", "99.90")], ("14.9%", MEMBERS)),
            "19%": ([size("81.00", "100.00")], ("19%", BIRTHDAYS)),
            "19.99%": ([size("800.10", "1000.00")], ("19.9%", BIRTHDAYS)),
            "20% exactly": ([size("80.00", "100.00")], None),
            "20% rounded up to a cent": ([size("39.93", "49.91")], None),
            "a cent more than 20% rounded": ([size("39.94", "49.91")], ("19.9%", BIRTHDAYS)),
            "44%": ([size("56.00", "100.00")], None),
            "no old price": ([size("49.90")], None),
            "old price the same": ([size("49.90", "49.90")], ("not lowered", LEFT)),
            "old price lower, a typing error": ([size("49.90", "39.90")], ("not lowered", LEFT)),
            "old price 0": ([size("49.90", "0.00")], ("not lowered", LEFT)),
            "old price the same on every size": ([size("49.90", "49.90", "S"), size("59.90", "59.90")], ("not lowered", LEFT)),
            "old price the same on one size of two": ([size("49.90", "49.90", "S"), size("49.90")], ("not lowered", LEFT)),
            "40% on one size, old price the same on the other": ([size("60.00", "100.00", "S"), size("100.00", "100.00")], ("40%", half + ". " + BEHIND + "M", BIG)),
            "40% on one size, old price lower on the other": ([size("60.00", "100.00", "S"), size("100.00", "90.00")], ("40%", half + ". " + BEHIND + "M", BIG)),
            "40% on one size, old price 0 on one of the others": ([size("60.00", "100.00", "S"), size("100.00", "0.00"), size("100.00", None, "L")],
                                                                 ("40%", "2 sizes are at full price, and members get nothing off. " + BEHIND + "M", BIG)),
            "40% on one size of two": ([size("60.00", "100.00", "S"), size("100.00")], ("40%", half, BIG)),
            "20% exactly on one size of two": ([size("80.00", "100.00", "S"), size("100.00")], ("20%", half, BIG)),
            "20% rounded up to a cent on one size of two": ([size("39.93", "49.91", "S"), size("49.91")], ("19.9%", half, BIG)),
            "a cent more than 20% on one size of two": ([size("39.94", "49.91", "S"), size("49.91")], ("19.9%", BIRTHDAYS + ". " + half)),
            "40% and 10% beside a full price": ([size("60.00", "100.00", "S"), size("90.00", "100.00"), size("100.00", None, "L")], ("10% to 40%", MEMBERS + ". " + half)),
            "19% on one size of two": ([size("81.00", "100.00", "S"), size("100.00")], ("19%", BIRTHDAYS + ". " + half)),
            "8% on one size of four": ([size("8.90", "9.70", "S"), size("2.90"), size("2.90", None, "L"), size("3.90", "3.90", "XL")],
                                       ("8.2%", MEMBERS + ". 3 sizes are at full price, and members get nothing off")),
            "10% and 30%": ([size("90.00", "100.00", "S"), size("70.00", "100.00")], ("10% to 30%", MEMBERS)),
            "amounts without cents": ([size("90", "100")], ("10%", MEMBERS)),
        }
        for name, (sizes, wanted) in cases.items():
            with self.subTest(case=name):
                shot, = prices([product(2, *sizes), ["run"]])
                if wanted is None:
                    self.assertEqual(shot["sent"], [])
                    self.check_row(shot, "ok", looked_at=2)
                else:
                    told = [was is not None and (float(was) > float(price) or wanted[1] == LEFT) for _, price, was in sizes]
                    big = wanted[2:] == (BIG,)
                    names = "" if all(told) else ": " + ", ".join(name for (name, _, _), one in zip(sizes, told) if one)
                    self.assertEqual(self.rows(shot, BIG if big else CLASH), [["Fake Rain Jacket" + names, "INFO" if big else "TO DO", *wanted[:2]]])
                    self.check_row(shot, "found", found=1, looked_at=2)

    def test_the_email_says_what_is_wrong_and_what_to_do(self):
        shot, = prices([product(2, size("92.00", "100.00")), ["run"]])
        message, = emails(shot)
        self.assertEqual(str(message["To"]), "REPLACE_WITH_OPERATIONS_INBOX")
        for part in (text_of(message), re.sub(r"<[^>]+>", " ", html_of(message)).replace("&quot;", '"')):
            for words in ("Fake Rain Jacket", "8%", MEMBERS, SET_BACK, NOT_YET, "Runbook: docs/website_checks.md"):
                self.assertIn(words, " ".join(part.split()))
        said = " ".join(text_of(message).split())
        self.assertIn("1 product has a price that is lowered by less than 20%. An old price keeps a product out of the member discount.", said)
        self.assertNotIn("Not lowered", said)

    def test_nobody_is_told_to_make_the_automatic_discount_before_the_sale_label_is_live(self):
        """Row 176: every word of every kind of email, the text that n8n sends without a layout included."""
        small, left, big = product(2, size("92.00", "100.00")), product(3, size("49.90", "49.90")), product(4, size("60.00", "100.00", "S"), size("100.00"))
        for name, given, count in (("lowered", [small], 1), ("both", [small, left], 1), ("left behind", [left], 0), ("big", [big], 0)):
            with self.subTest(products=name):
                shot, = prices([*given, ["run"]])
                (sent,), (message,) = shot["sent"], emails(shot)
                for said in (text_of(message), json.dumps(sent["request"])):
                    said = " ".join(said.replace(NOT_YET, "").split())
                    self.assertNotRegex(said, r"(?i)automatic|combine")
                self.assertEqual(" ".join(text_of(message).split()).count(NOT_YET), count)

    def test_an_old_price_that_is_left_behind_is_only_to_be_emptied(self):
        """Such an old price can be lower than the price: nobody may be told to put the price "back" to it."""
        shot, = prices([product(2, size("49.90", "39.90")), ["run"]])
        self.assertEqual(subjects(shot), [subject(CLASH)])
        said = " ".join(text_of(emails(shot)[0]).split())
        self.assertIn("1 product still has an old price but is not lowered. An old price keeps a product out of the member discount.", said)
        self.assertIn(EMPTY_ONLY, said)
        for words in ("back to the old one", "automatic discount", "lowered by less"):
            self.assertNotIn(words, said)

    def test_who_puts_the_price_back_and_forgets_the_old_price_hears_it_the_next_morning(self):
        """Row 173: the advice says both steps. Who does only the first is told the second one."""
        shots = prices([product(2, size("92.00", "100.00", "S"), size("100.00")), ["run"],
                        product(2, size("100.00", "100.00", "S"), size("100.00")), *runs("29 07:10"),
                        product(2, size("100.00", None, "S"), size("100.00")), *runs("30 07:10")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(CLASH)], [subject(CLASH)], []])
        first, second = (" ".join(text_of(emails(shot)[0]).split()) for shot in shots[:2])
        self.assertIn(SET_BACK, first)
        self.assertEqual(self.rows(shots[1]), [["Fake Rain Jacket: S", "TO DO", "not lowered", LEFT]])
        self.assertIn(EMPTY_ONLY, second)
        self.check_row(shots[2], "ok", looked_at=2)

    def test_a_long_list_of_old_prices_left_behind_stays_readable(self):
        """The first live run may find dozens. The lowered ones stay on top, both kinds are counted, and the advice tells them apart."""
        left = [product(100 + number, size("49.90", "49.90"), title="Fake Item %02d" % number) for number in range(1234)]
        shot, = prices([*left, product(2, size("90.00", "100.00"), title="Fake Zipper Bag"), ["run"]])
        rows = self.rows(shot)
        self.assertEqual((rows[0], rows[1], len(rows), rows[-1][0]),
                         (["Fake Zipper Bag", "TO DO", "10%", MEMBERS], ["Fake Item 00", "TO DO", "not lowered", LEFT], 25, "And 1211 more"))
        said = " ".join(text_of(emails(shot)[0]).split())
        self.assertIn("1 product has a price that is lowered by less than 20%. 1234 products still have an old price but are not lowered.", said)
        self.assertIn(SET_BACK + " Not lowered: only empty that box.", said)
        self.check_row(shot, "found", found=1235, looked_at=1236)

    def test_nothing_wrong_sends_no_email(self):
        shot, = prices([["run"]])
        self.assertEqual(shot["sent"], [])
        self.check_row(shot, "ok", looked_at=1)

    def test_only_active_products_are_named(self):
        small = size("92.00", "100.00")
        shot, = prices([product(2, small, status="DRAFT"), product(3, small, status="ARCHIVED"), ["run"]])
        self.assertEqual(shot["sent"], [])
        self.check_row(shot, "ok", looked_at=1)

    def test_every_page_is_read_and_a_product_across_two_pages_is_one(self):
        # 100 sizes a page: the first page ends inside product 3, whose only lowered size is on the last one.
        many = [size("10.00", None, "Size %d" % number) for number in range(90)]
        shot, = prices([product(2, *many), product(3, *many, *many, size("8.10", "10.00", "Last")), product(4, size("9.00", "10.00"), title="Fake Stove"), ["run"]])
        self.assertEqual(self.rows(shot), [["Fake Stove", "TO DO", "10%", MEMBERS],
                                           ["Fake Rain Jacket: Last", "TO DO", "19%", BIRTHDAYS + ". 180 sizes are at full price, and members get nothing off"]])
        self.check_row(shot, "found", found=2, looked_at=4)
        self.assertEqual(len([one for one in shot["requests"] if one["step"] == PRICES]), 3)
        self.assertLessEqual(shot["cost"], 1000)

    def test_the_worst_come_first_and_a_long_list_is_counted_whole(self):
        small = [product(100 + number, size("81.00", "100.00"), title="Fake Item %02d" % number) for number in range(30)]
        shot, = prices([*small, product(2, size("95.00", "100.00"), title="Fake Worst"), ["run"]])
        rows = self.rows(shot)
        self.assertEqual((rows[0][0], len(rows), rows[-1][0]), ("Fake Worst", 25, "And 7 more"))
        self.assertIn("31 products have a price that is lowered", " ".join(text_of(emails(shot)[0]).split()))
        self.check_row(shot, "found", found=31, looked_at=32)

    def test_strange_and_long_names_never_stop_the_email(self):
        names = [size("90.00", "100.00", "S" * 90 + str(number)) for number in range(9)]
        shot, = prices([product(2, *names, size("5.00"), title="W" * 300), product(3, size("90.00", "100.00"), title="\u767b\u5c71"),
                        product(4, size("90.00", "100.00"), title="Fake HEALTH Bar \u2013 60\u00b0"), ["run"]])
        rows = self.rows(shot)
        self.assertEqual([row[0] for row in rows[:2]], ["Fake Health Bar - 60", "Product 3"])
        self.assertRegex(rows[2][0], r"^W{50}\.\.\.: S{20}\.\.\., S{20}\.\.\. and 7 more$")

    def test_it_comes_each_morning_while_it_lasts_and_ends_when_it_is_right(self):
        small, right = product(2, size("92.00", "100.00")), product(2, size("100.00"))
        shots = prices([small, ["run"], *runs("29 07:10"), right, *runs("30 07:10")])
        self.assertEqual([subjects(shot) for shot in shots], [[subject(CLASH)], [subject(CLASH)], []])
        self.check_row(shots[-1], "ok", looked_at=2)
        self.assertEqual([shot["sent"][0]["request"]["key"] for shot in shots[:2]], ["small_markdowns:2026-12-28", "small_markdowns:2026-12-29"])
        self.assertEqual([row["day"] for row in shots[-1]["tables"]["runs"]], ["2026-12-28", "2026-12-29", "2026-12-30"])

    def test_a_second_run_by_hand_within_the_hour_is_no_fault(self):
        _, again = prices([product(2, size("92.00", "100.00")), ["run"], *runs("28 07:30")])
        self.assertEqual(([sent["answer"]["outcome"] for sent in again["sent"]], subjects(again)), (["folded"], []))
        self.check_row(again, "found", found=1, looked_at=2)

    def test_a_dry_run_shows_what_it_found_and_writes_and_sends_nothing(self):
        for setting in (True, "false", None):
            with self.subTest(setting=setting):
                shot, = prices([product(2, size("92.00", "100.00")), ["run", {"DRY_RUN": setting}]])
                self.assertEqual((shot["sent"], shot["tables"]["runs"]), ([], []))
                self.assertEqual(shot["steps"][-1], "Real Run")
                self.assertEqual(shot["answer"]["run"], {"result": "found", "code": "", "found": 1, "looked_at": 2, "told": []})
                self.assertEqual(shot["answer"]["alert"]["report"]["sections"][0]["rows"][0]["cells"], ["Fake Rain Jacket", "TO DO", "8%", MEMBERS])


class BigMarkdownTests(PriceCase):
    """Row 178: 20% or more on some sizes only stays as it is. It is told once, and again when its sizes or prices change."""
    TWO_SIZES = size("60.00", "100.00", "S"), size("100.00")
    JACKET = product(2, *TWO_SIZES)
    ROW = ["Fake Rain Jacket: S", "INFO", "40%", HALF]

    def told(self, *shots):
        return [subjects(shot) for shot in shots]

    def test_it_is_told_once_and_the_row_goes_on_naming_it(self):
        first, *later = prices([self.JACKET, ["run"], *runs("28 07:30", "29 07:10", "30 07:10", "Jan 05 07:10")])
        self.assertEqual(self.rows(first, BIG), [self.ROW])
        self.assertEqual([shot["sent"] for shot in later], [[]] * 4)
        for shot in (first, *later):
            self.check_row(shot, "found", found=1, looked_at=2)
            self.assertRegex(shot["tables"]["runs"][-1]["told"], r"^2:[0-9a-z]+$")

    def test_the_email_says_that_it_stays_and_what_that_means(self):
        shot, = prices([self.JACKET, ["run"]])
        said = " ".join(text_of(emails(shot)[0]).split())
        for words in ("1 product is lowered by 20% or more on some sizes only. That may stay. It stays out of the member discount as long as one of its sizes has an old price.",
                      "Leave these prices as they are. If one is a mistake, put it right in Shopify.", "told once, and again when its sizes or prices change"):
            self.assertIn(words, said)
        for words in ("back to the old one", "empty", "tomorrow", "sale label", "until"):
            self.assertNotIn(words, said.replace("Empty", "empty"))
        self.assertEqual(shot["sent"][0]["request"]["severity"], "INFO")

    def test_an_old_price_left_behind_beside_it_is_named_with_what_to_do(self):
        """Row 181: the big markdown stays, and the size beside it is only to be emptied. Told once, as the big markdown is."""
        both = product(2, *self.TWO_SIZES[:1], size("100.00", "100.00"))
        shots = prices([both, product(3, *self.TWO_SIZES, title="Fake Stove"), ["run"], *runs("29 07:10")])
        self.assertEqual(self.rows(shots[0], BIG), [["Fake Rain Jacket: S", "INFO", "40%", HALF + ". " + BEHIND + "M"], ["Fake Stove: S", "INFO", "40%", HALF]])
        for part in (text_of(emails(shots[0])[0]), re.sub(r"<[^>]+>", " ", html_of(emails(shots[0])[0])).replace("&quot;", '"')):
            said = " ".join(part.split())
            self.assertIn("Leave these prices as they are. If one is a mistake, put it right in Shopify. " + EMPTY_THERE, said)
        self.assertEqual(shots[1]["sent"], [])
        # Two of them in one product: the first by its name, the other as a number.
        two, = prices([product(2, *self.TWO_SIZES[:1], size("100.00", "100.00"), size("100.00", "90.00", "L")), ["run"]])
        self.assertEqual(self.rows(two, BIG), [["Fake Rain Jacket: S", "INFO", "40%", "2 sizes are at full price, and members get nothing off. " + BEHIND + "M and 1 more"]])
        # When the big markdown ends and the old price is still there, it is a price to put right, as before.
        ended = prices([both, ["run"], product(2, size("100.00", None, "S"), size("100.00", "100.00")), *runs("29 07:10")])
        self.assertEqual(self.rows(ended[1]), [["Fake Rain Jacket: M", "TO DO", "not lowered", LEFT]])

    def test_every_change_of_its_sizes_or_prices_is_told_again(self):
        s, m = self.TWO_SIZES
        for name, sizes in {"the lowered price": (size("59.99", "100.00", "S"), m), "the old price": (size("60.00", "100.01", "S"), m),
                            "the full price": (s, size("101.00")), "one more size": (s, m, size("100.00", None, "L")),
                            "an old price on the other size": (s, size("100.00", "100.00")), "the other size is lowered": (size("100.00", None, "S"), size("60.00", "100.00"))}.items():
            with self.subTest(changed=name):
                shots = prices([self.JACKET, ["run"], product(2, *sizes), *runs("29 07:10", "30 07:10")])
                self.assertEqual(self.told(*shots), [[subject(BIG)], [subject(BIG)], []])

    def test_one_that_ended_and_comes_back_the_same_is_told_again(self):
        for name, meanwhile in {"right again": product(2, size("100.00", None, "S"), size("100.00")), "a draft": product(2, *self.TWO_SIZES, status="DRAFT")}.items():
            with self.subTest(meanwhile=name):
                shots = prices([self.JACKET, ["run"], meanwhile, *runs("29 07:10"), self.JACKET, *runs("30 07:10", "31 07:10")])
                self.assertEqual(self.told(*shots), [[subject(BIG)], [], [subject(BIG)], []])

    def test_only_the_new_one_is_told_when_another_joins_it(self):
        shots = prices([self.JACKET, ["run"], product(3, size("30.00", "100.00", "L"), size("100.00"), title="Fake Stove"), *runs("29 07:10", "30 07:10")])
        self.assertEqual(self.rows(shots[1], BIG), [["Fake Stove: L", "INFO", "70%", HALF]])
        self.assertEqual(shots[2]["sent"], [])
        self.assertEqual(len(shots[2]["tables"]["runs"][-1]["told"].split()), 2)

    def test_another_one_within_the_hour_is_not_held_back_as_a_repeat(self):
        """The sender holds back the same key for an hour. What it holds back counts as told, so another list needs another key."""
        _, second = prices([self.JACKET, ["run"], product(3, size("30.00", "100.00", "L"), size("100.00"), title="Fake Stove"), *runs("28 07:30")])
        self.assertEqual(self.rows(second, BIG), [["Fake Stove: L", "INFO", "70%", HALF]])

    def test_everything_else_still_comes_each_morning(self):
        """Nothing else is left out by this: a smaller markdown and an old price left behind beside a big markdown, also in the same product."""
        beside = [product(3, size("92.00", "100.00"), title="Fake Stove"), product(4, size("49.90", "49.90"), title="Fake Pole")]
        shots = prices([self.JACKET, *beside, ["run"], *runs("29 07:10", "30 07:10")])
        self.assertEqual(self.told(*shots), [[subject(CLASH), subject(BIG)], [subject(CLASH)], [subject(CLASH)]])
        for shot in shots[1:]:
            self.assertEqual([row[0] for row in self.rows(shot)], ["Fake Stove", "Fake Pole"])
            self.check_row(shot, "found", found=3, looked_at=4)
        mixed = prices([product(2, *self.TWO_SIZES, size("90.00", "100.00", "L")), ["run"], *runs("29 07:10")])
        self.assertEqual(self.told(*mixed), [[subject(CLASH)]] * 2)

    def test_who_follows_the_advice_about_a_product_with_both_kinds_ends_with_the_big_one_only(self):
        shots = prices([product(2, size("60.00", "100.00", "S"), size("90.00", "100.00")), ["run"], self.JACKET, *runs("29 07:10", "30 07:10")])
        self.assertIn(SET_BACK, " ".join(text_of(emails(shots[0])[0]).split()))
        self.assertEqual(self.told(*shots), [[subject(CLASH)], [subject(BIG)], []])

    def test_a_bad_morning_in_between_forgets_nothing_and_tells_its_fault(self):
        lost = {"the shop": {"fault": {"step": PRICES, "lost": True}}, "the sign-in": {"fault": {"step": TOKEN, "lost": True}},
                "a Code step": {"runner": {"step": FIND, "error": False}}, "a Code step with an error": {"runner": {"step": FIND, "error": True}}}
        for name, given in lost.items():
            with self.subTest(lost=name):
                shots = prices([self.JACKET, ["run"], ["set", given], *runs("29 07:10", "30 07:10"), ["set", {"fault": None, "runner": None}], *runs("31 07:10")])
                self.assertEqual(self.told(*shots), [[subject(BIG)], [subject(PRICES_FAILED)], [subject(PRICES_FAILED)], []])

    def test_an_email_that_did_not_leave_is_not_told(self):
        """Also when only one of the two emails did not leave: then only that one counts as not told."""
        small = product(3, size("92.00", "100.00"), title="Fake Stove")
        for name, given in (("alone", []), ("with the other email", [small])):
            with self.subTest(case=name):
                shots = prices([self.JACKET, *given, ["set", {"senderDown": "Send Price Email"}], ["run"], ["set", {"senderDown": False}], *runs("29 07:10")])
                self.check_failed(shots[0], "email_not_sent", found=1 + len(given), looked_at=2 + len(given))
                self.assertEqual(shots[0]["tables"]["runs"][-1]["told"], "")
                self.assertIn(BIG, " ".join(text_of(emails(shots[0])[0]).split()))
                self.assertIn(subject(BIG), subjects(shots[1]))

    def test_one_of_the_two_emails_that_did_not_leave(self):
        """Gmail refuses one of the two: the other one counts as told, and the fault is told."""
        small = product(3, size("92.00", "100.00"), title="Fake Stove")
        for name, faults, missing, left in (("the first", ["refuse"], CLASH, [[subject(CLASH)]]), ("the second", [None, "refuse"], BIG, [[subject(CLASH), subject(BIG)]])):
            with self.subTest(refused=name):
                shots = prices([self.JACKET, small, ["sender drops", faults], ["run"], ["sender drops", []], *runs("29 07:10")])
                self.assertEqual(shots[0]["tables"]["runs"][-1]["code"], "email_not_sent")
                self.assertEqual(subjects(shots[0])[-1], subject(PRICES_FAILED))
                self.assertIn("- %s | WAITING" % missing, shots[0]["sent"][-1]["request"]["lines"][1])
                self.assertEqual(self.told(shots[1]), left)

    def test_when_the_last_look_cannot_be_read_it_is_told_again_and_so_is_the_fault(self):
        for echo in (False, True):
            for name, given in (("a big one", [self.JACKET]), ("nothing wrong", [])):
                with self.subTest(echo=echo, shop=name):
                    first, bad, after = prices([*given, ["run"], ["set", {"tablesDown": ["runs get"], "echo": echo}], *runs("29 07:10"), ["set", {"tablesDown": []}], *runs("30 07:10")])
                    self.assertEqual(subjects(bad), [subject(BIG)] * len(given) + [subject(PRICES_FAILED)])
                    self.check_row(bad, "did_not_run", "told_not_read", emailed=True, found=len(given), looked_at=1 + len(given))
                    said = " ".join(text_of(emails(bad)[-1]).split())
                    self.assertIn("The prices were read, but not the note of the last look", said)
                    self.assertIn("The row of the last look in n8n could not be read (told_not_read)", said)
                    self.assertNotIn("nobody knows whether the prices are right", said)
                    self.assertEqual(after["sent"], [])

    def test_a_row_of_an_older_version_without_the_note_is_no_fault(self):
        shots = prices([["run"], ["set", {"forgetTold": True}], self.JACKET, *runs("29 07:10")])
        self.assertEqual(self.told(*shots), [[], [subject(BIG)]])
        self.check_row(shots[1], "found", found=1, looked_at=2)

    def test_when_the_row_cannot_be_written_it_is_told_once_more(self):
        shots = prices([self.JACKET, ["set", {"tablesDown": ["runs insert"]}], ["run"], *runs("28 07:20"), ["set", {"tablesDown": []}], *runs("29 07:10", "30 07:10")])
        self.assertEqual(self.told(*shots), [[subject(BIG)], [], [subject(BIG)], []])
        self.assertEqual(shots[1]["sent"][0]["answer"]["outcome"], "folded")

    def test_a_long_list_is_told_in_parts_and_each_one_once(self):
        """Longest names and texts too: the email holds 13, and only those that it names count as told."""
        many = [product(100 + number, *[size("60.10", "100.00", "S" * 90 + str(one)) for one in range(9)], size("20.10", "100.00", "T" * 90), *[size("100.00", "100.00", "F" * 90 + str(one)) for one in range(980)],
                        title="W" * 60 + " %d" % number) for number in range(4)] + [product(200 + number, size("60.10", "100.00", "S" * 90), size("100.00", "100.00", "F" * 90), title="W" * 60 + " %d" % number) for number in range(36)]
        shots = prices([*many, ["run"], *runs("29 07:10", "30 07:10", "31 07:10", "Jan 01 07:10")])
        rows = [self.rows(shot, BIG) for shot in shots[:4]]
        self.assertEqual([len(one) for one in rows], [13, 13, 13, 1])
        self.assertEqual([len(shot["sent"][0]["request"]["lines"]) for shot in shots[:4]], [14, 14, 14, 2])
        self.assertEqual([len(shot["tables"]["runs"][-1]["told"].split()) for shot in shots], [13, 26, 39, 40, 40])
        self.assertEqual(shots[4]["sent"], [])
        first, last = (" ".join(text_of(emails(shots[at])[0]).split()) for at in (0, 3))
        self.assertIn("40 products are lowered by 20% or more on some sizes only.", first)
        self.assertIn("27 more will be named tomorrow morning.", first)
        self.assertNotIn("tomorrow", last)

    def test_a_dry_run_shows_it_and_remembers_nothing(self):
        dry, real = prices([self.JACKET, ["run", {"DRY_RUN": True}], *runs("28 07:20")])
        self.assertEqual((dry["sent"], dry["tables"]["runs"], dry["answer"]["alert"]["report"]["title"]), ([], [], BIG))
        self.assertEqual(self.rows(real, BIG), [self.ROW])


class PricesDidNotRunTests(PriceCase):
    SMALL = product(2, size("92.00", "100.00"))

    def test_a_refusing_busy_or_broken_shop_is_never_silent(self):
        for name, (answer, code) in SHOP_ANSWERS.items():
            with self.subTest(answer=name):
                shot, = prices([["set", {"fault": {"step": PRICES, "answer": answer}}], ["run"]])
                self.check_failed(shot, code)

    def test_no_answer_and_a_refused_sign_in_are_never_silent(self):
        refused = {"statusCode": 401, "body": {"errors": "Invalid"}}
        for fault, code in (({"step": TOKEN, "lost": True}, "could_not_sign_in"), ({"step": TOKEN, "answer": refused}, "could_not_sign_in"),
                            ({"step": PRICES, "lost": True}, "no_answer")):
            with self.subTest(fault=fault):
                shot, = prices([["set", {"fault": fault}], ["run"]])
                self.check_failed(shot, code)

    def test_a_later_page_that_cannot_be_read_is_never_silent(self):
        many = product(3, *[size("10.00", None, "Size %d" % number) for number in range(150)])
        for name, (answer, code) in SHOP_ANSWERS.items():
            with self.subTest(answer=name):
                shot, = prices([self.SMALL, many, ["set", {"fault": {"step": PRICES, "next_page": True, "answer": answer}}], ["run"]])
                self.check_failed(shot, code)

    def test_a_size_or_a_product_that_is_missing_is_never_silent(self):
        for name, given in {"a size": {"lostSizes": [3001]}, "a product": {"lostSizes": [1000]}, "count not exact": {"countWith": {"precision": "AT_LEAST"}}}.items():
            with self.subTest(missing=name):
                shot, = prices([product(3, size("10.00", None, "S"), size("9.00", "10.00")), ["set", given], ["run"]])
                self.check_failed(shot, "answer_cut")

    def test_a_shop_without_any_active_product_is_never_silent(self):
        shot, = prices([product(1, size("49.90"), status="DRAFT"), ["run"]])
        self.check_failed(shot, "answer_cut")

    def test_a_list_longer_than_the_page_limit_is_never_silent(self):
        crowd = [product(number, *[size("10.00", None, "Size %d" % one) for one in range(100)]) for number in range(10, 161)]
        shot, = prices([*crowd, ["run"]])
        self.check_failed(shot, "answer_cut")

    def test_a_search_that_shopify_ignored_is_never_silent(self):
        shot, = prices([product(2, size("92.00", "100.00"), status="DRAFT"), ["set", {"ignoreSearch": "silently"}], ["run"]])
        self.check_failed(shot, "search_ignored")

    def test_a_price_that_is_not_an_amount_is_never_silent(self):
        for wrong in (size(None), size("free"), size("9.999", "10.00"), size("9.00", "ten")):
            with self.subTest(price=wrong):
                shot, = prices([product(2, wrong), ["run"]])
                self.check_failed(shot, "answer_cut")

    def test_a_code_step_that_n8n_could_not_run_is_never_silent(self):
        for error in (False, True):
            with self.subTest(own_error=error):
                shot, = prices([self.SMALL, ["set", {"runner": {"step": FIND, "error": error}}], ["run"]])
                self.check_failed(shot, "step_not_run")

    def test_an_email_that_did_not_leave_is_told_and_comes_again_the_next_day(self):
        first, second = prices([self.SMALL, ["set", {"senderDown": "Send Price Email"}], ["run"], ["set", {"senderDown": False}], *runs("29 07:10")])
        self.check_failed(first, "email_not_sent", found=1, looked_at=2)
        self.assertIn(CLASH, " ".join(text_of(emails(first)[0]).split()))
        self.assertEqual(subjects(second), [subject(CLASH)])

    def test_a_did_not_run_email_that_did_not_leave_is_on_the_row(self):
        shot, = prices([["set", {"senderDown": True, "fault": {"step": PRICES, "lost": True}}], ["run"]])
        self.check_row(shot, "did_not_run", "no_answer")

    def test_a_run_that_cannot_be_written_down_still_sends_its_email_and_ends_as_failed(self):
        shot, = prices([self.SMALL, ["set", {"tablesDown": ["runs insert"]}], ["run"]])
        self.assertEqual((subjects(shot), shot["stopped_at"]), ([subject(CLASH)], "Save This Run"))

    def test_the_app_needs_only_the_right_to_read_products(self):
        right, = prices([self.SMALL, ["set", {"rights": ["read_products"]}], ["run"]])
        self.check_row(right, "found", found=1, looked_at=2)
        wrong, = prices([self.SMALL, ["set", {"rights": ["read_orders", "read_inventory", "read_locations"]}], ["run"]])
        self.check_failed(wrong, "shop_refused")


# ---- the fourth workflow: is the website up ---- #
HOME, COLLECTIONS, GOOGLE, CLOUDFLARE = "Open Home Page", "Open Collections Page", "Ask Google", "Ask Cloudflare"
JUDGE_SITE = "Decide What To Tell"
SAVE, SAVE_AGAIN = "Save This Look", "Save This Look Again"
DOWN, PARTLY, BACK, SITE_FAILED = "Website is down", "Website is partly down", "Website is back", "Site check did not run"
UP, LOST = ["pages", {}], ["pages", {"/": "lost", "/collections": "lost"}]
NO_INTERNET, INTERNET = ["set", {"internet": False}], ["set", {"internet": True}]
OFFLINE, ONLINE = [NO_INTERNET, ["gmail", ["ENOTFOUND"] * 9]], [INTERNET, ["gmail", [""]]]  # without internet no email leaves either
ONE_PAGE, REFUSED = ["pages", {"/collections": 503}], ["pages", {"/": 429, "/collections": 429}]


def site(events, **settings):
    return play([at("28 10:00"), *events], {"SITE_DOMAIN": "shop.example.com", **settings}, FOURTH)


def every_ten(first, count):
    """`count` looks, ten minutes apart, from "28 10:00" on."""
    start = datetime.datetime.strptime("2026-12-" + first, "%Y-%m-%d %H:%M")
    return runs(*[(start + datetime.timedelta(minutes=10 * i)).strftime("%d %H:%M") for i in range(count)])


class SiteCase(RunCase):
    def told(self, shots):
        """The subject of every email of these looks, with the number of the look it left in."""
        return [(at_look, title) for at_look, shot in enumerate(shots) for title in subjects(shot)]

    def said(self, shot):
        (message,) = emails(shot)
        return " ".join(text_of(message).split())

    def check_look(self, shot, result, code="", found=0, looked_at=2, emailed=False):
        self.assertIsNone(shot["stopped_at"], shot["message"])
        row = shot["tables"]["runs"][-1]
        self.assertEqual({key: row[key] for key in ("check_name", "result", "code", "found", "looked_at", "emailed")},
                         {"check_name": "site_up", "result": result, "code": code, "found": found, "looked_at": looked_at, "emailed": emailed})


class SiteUpTests(SiteCase):
    def test_one_look_that_fails_is_not_an_outage(self):
        for name, broken in {"both pages": LOST, "one page": ["pages", {"/": "lost"}], "an error": ["pages", {"/": 503}]}.items():
            with self.subTest(broken=name):
                shots = site([["run"], broken, *runs("28 10:10"), UP, *every_ten("28 10:20", 3)])
                self.assertEqual(self.told(shots), [])
                self.assertEqual([row["result"] for row in shots[-1]["tables"]["runs"]], ["ok", "found", "ok"])

    def test_two_failed_looks_in_a_row_give_one_email_and_one_more_when_it_is_back(self):
        shots = site([["run"], LOST, *every_ten("28 10:10", 12), UP, *every_ten("28 12:10", 3)])
        self.assertEqual(self.told(shots), [(2, subject(DOWN)), (13, subject(BACK))])
        self.check_look(shots[1], "found", found=2)
        self.check_look(shots[2], "found", found=2, emailed=True)
        self.check_look(shots[3], "found", found=2)
        self.check_look(shots[13], "ok", emailed=True)
        down, back = self.said(shots[2]), self.said(shots[13])
        self.assertIn("The website does not open for customers, first seen at 28 Dec 2026, 10:10 and again at 28 Dec 2026, 10:20.", down)
        self.assertIn("Next: Open the website on a phone, without our own wifi.", down)
        self.assertIn("The website opens again, seen at 28 Dec 2026, 12:10. The trouble began at 28 Dec 2026, 10:10.", back)
        self.assertIn("Next: Nothing to do.", back)
        self.assertEqual([sent["request"]["severity"] for shot in (shots[2], shots[13]) for sent in shot["sent"]], ["WARN", "INFO"])
        for shot in (shots[2], shots[13]):
            self.assertEqual(str(emails(shot)[0]["To"]), "REPLACE_WITH_OPERATIONS_INBOX")
            self.assertNotIn("shop.example.com", html_of(emails(shot)[0]))

    def test_what_a_visitor_gets_on_a_page(self):
        """The table of the runbook. `None`: the page counts as open; `blocked`: the look did not work; else the words of the email."""
        cases = {200: None, 503: "Shows an error", 500: "Shows an error", 404: "Shows an error", 402: "Shows an error", 423: "Shows an error", 204: "Shows an error",
                 302: "Sends visitors to another page", 301: "Sends visitors to another page", "lost": "No answer",
                 "<html>This domain is for sale</html>": "Shows a page that is not our shop", "": "Shows a page that is not our shop",
                 403: "blocked", 429: "blocked", 430: "blocked"}
        for does, wanted in cases.items():
            with self.subTest(does=does):
                first, second = site([["pages", {"/": does}], *every_ten("28 10:00", 2)])
                if wanted is None:
                    self.check_look(first, "ok")
                elif wanted == "blocked":
                    self.check_look(first, "did_not_run", "check_blocked")
                    self.assertEqual(subjects(second), [subject(SITE_FAILED)])
                else:
                    self.assertEqual(subjects(second), [subject(PARTLY)])
                    answer = str(does) if isinstance(does, int) else "-" if does == "lost" else "200"
                    self.assertEqual([row["cells"] for row in second["sent"][0]["request"]["report"]["sections"][0]["rows"]],
                                     [["Home page", "FAIL", answer, wanted], ["Collections", "OK", "200", "Opens"]])
                    self.assertIn("A page of the website does not open for customers", self.said(second))

    def test_a_challenge_page_is_not_an_outage(self):
        shots = site([["set", {"pageHeaders": {"cf-mitigated": "challenge"}}], ["pages", {"/": 503}], *every_ten("28 10:00", 2)])
        self.check_look(shots[0], "did_not_run", "check_blocked")
        self.assertEqual(self.told(shots), [(1, subject(SITE_FAILED))])

    def test_a_page_that_is_down_beside_one_that_turns_us_away_is_told(self):
        _, second = site([["pages", {"/": 503, "/collections": 429}], *every_ten("28 10:00", 2)])
        self.assertEqual(subjects(second), [subject(PARTLY)])
        self.assertEqual([row["cells"][1] for row in second["sent"][0]["request"]["report"]["sections"][0]["rows"]], ["FAIL", "WARN"])

    def test_two_failed_looks_far_apart_are_two_first_looks(self):
        shots = site([LOST, ["run"], *runs("28 15:00", "28 15:10")])
        self.assertEqual(self.told(shots), [(2, subject(DOWN))])
        self.assertIn("first seen at 28 Dec 2026, 15:00", self.said(shots[2]))
        missed_one = site([LOST, *runs("28 10:00", "28 10:20")])
        self.assertEqual(self.told(missed_one), [(1, subject(DOWN))])

    def test_a_second_outage_within_the_hour_is_told_too(self):
        shots = site([LOST, *every_ten("28 10:00", 2), UP, *runs("28 10:20"), LOST, *every_ten("28 10:30", 2), UP, *runs("28 10:50")])
        self.assertEqual(self.told(shots), [(1, subject(DOWN)), (2, subject(BACK)), (4, subject(DOWN)), (5, subject(BACK))])

    def test_two_missed_looks_in_between_do_not_part_an_outage(self):
        """A look starts some milliseconds late, now more and now less. Exactly thirty minutes must not be a matter of luck."""
        for second in ("29", "30"):
            shots = play([UP, *runs("28 10:00"), LOST, *runs("28 10:10"), REFUSED, *runs("28 10:20", "28 10:30"), LOST, ["at", "2026-12-28T10:40:%s+08:00" % second], ["run"]],
                         {"SITE_DOMAIN": "shop.example.com"}, FOURTH)
            self.assertIn(subject(DOWN), subjects(shots[-1]), second)

    def test_a_look_that_saw_the_website_up_counts_although_its_email_did_not_leave(self):
        mail_off, mail_on = ["set", {"senderDown": "Send Site Email"}], ["set", {"senderDown": False}]
        shots = site([ONE_PAGE, *every_ten("28 10:00", 2), LOST, *runs("28 10:20"), mail_off, UP, *runs("28 10:30"), mail_on, LOST, *runs("28 10:40", "28 10:50")])
        self.assertEqual(self.told(shots), [(1, subject(PARTLY)), (5, subject(DOWN))])  # one failed look after a good one is not told yet

    def test_two_single_failed_looks_two_hours_apart_are_no_outage(self):
        shots = site([LOST, *runs("28 10:00"), UP, *runs("28 11:50"), LOST, *runs("28 12:00"), UP, *runs("28 12:10")])
        self.assertEqual(self.told(shots), [])
        self.assertEqual(self.told(site([LOST, *runs("28 10:00", "28 12:00"), UP, *runs("28 12:10")])), [])  # n8n was off in between

    def test_partly_down_that_becomes_fully_down_is_told_once_more(self):
        shots = site([["run"], ONE_PAGE, *every_ten("28 10:10", 2), LOST, *every_ten("28 10:30", 12), UP, *runs("28 12:30")])
        self.assertEqual(self.told(shots), [(2, subject(PARTLY)), (4, subject(DOWN)), (15, subject(BACK))])
        worse = self.said(shots[4])
        self.assertIn("No page of the website opens now, seen at 28 Dec 2026, 10:30 and again at 28 Dec 2026, 10:40. It was partly down from 28 Dec 2026, 10:10.", worse)
        self.assertIn("The trouble began at 28 Dec 2026, 10:10.", self.said(shots[15]))
        keys = [sent["request"]["key"].split(":")[0] for shot in shots for sent in shot["sent"]]
        self.assertEqual(keys, ["site_down", "site_all_down", "site_back"])

    def test_one_look_at_which_the_other_page_fails_too_is_not_told_again(self):
        shots = site([ONE_PAGE, *every_ten("28 10:00", 3), LOST, *runs("28 10:30"), ONE_PAGE, *runs("28 10:40"), LOST, *every_ten("28 10:50", 1), ONE_PAGE, *runs("28 11:00")])
        self.assertEqual(self.told(shots), [(1, subject(PARTLY))])
        # Fully down first, then partly, then fully again: the first email said it all.
        shots = site([LOST, *every_ten("28 10:00", 3), ONE_PAGE, *every_ten("28 10:30", 8), LOST, *every_ten("28 11:50", 3)])
        self.assertEqual(self.told(shots), [(1, subject(DOWN))])

    def test_the_start_of_an_outage_is_remembered_past_a_loss_of_internet(self):
        shots = site([ONE_PAGE, *every_ten("28 10:00", 2), *OFFLINE, *every_ten("28 10:20", 6), *ONLINE, LOST, *every_ten("28 11:20", 2), UP, *runs("28 11:40")])
        self.assertIn("It was partly down from 28 Dec 2026, 10:00.", self.said(shots[9]))
        self.assertIn("The trouble began at 28 Dec 2026, 10:00.", self.said(shots[10]))

    def test_the_end_of_a_long_outage_is_told_after_more_than_two_days_of_refusals(self):
        shots = site([LOST, *every_ten("28 10:00", 3), REFUSED, *every_ten("28 10:30", 310), UP, *runs("30 14:10")])
        told = [title for _, title in self.told(shots)]
        self.assertEqual((told.count(subject(DOWN)), told.count(subject(BACK))), (1, 1), told)
        self.assertIn("The trouble began at 28 Dec 2026, 10:00.", self.said(shots[-1]))

    def test_n8n_was_off_while_the_website_came_back(self):
        shots = site([LOST, *every_ten("28 10:00", 2), UP, *runs("29 08:00")])
        self.assertEqual(self.told(shots), [(1, subject(DOWN)), (2, subject(BACK))])

    def test_a_quiet_day_writes_one_row_an_hour(self):
        shots = site(every_ten("28 10:00", 13))
        self.assertEqual(self.told(shots), [])
        self.assertEqual([row["ran_at"][11:16] for row in shots[-1]["tables"]["runs"]], ["02:00", "03:00", "04:00"])

    def test_it_only_opens_public_pages_and_says_nothing_about_us(self):
        shot, = site([["run"]])
        self.assertEqual([(one["step"], one["url"], one.get("body")) for one in shot["requests"]], [
            (HOME, "https://shop.example.com/", None), (COLLECTIONS, "https://shop.example.com/collections", None),
            (GOOGLE, "https://www.google.com/generate_204", None), (CLOUDFLARE, "https://www.cloudflare.com/cdn-cgi/trace", None)])
        for one in shot["requests"]:
            self.assertEqual(one["headers"], {"User-Agent": "Website-Uptime-Check/1.0"})
        self.assertLess(shot["steps"].index(HOME), shot["steps"].index("Pause Between The Pages"))
        self.assertLess(shot["steps"].index("Pause Between The Pages"), shot["steps"].index(COLLECTIONS))

    def test_a_dry_run_writes_and_sends_nothing(self):
        for setting in (True, "false", None):
            with self.subTest(setting=setting):
                shots = site([LOST, *[["run", {"DRY_RUN": setting}]] * 2])
                self.assertEqual([(shot["sent"], shot["tables"]["runs"], shot["steps"][-1]) for shot in shots], [([], [], "Real Run")] * 2)
                self.assertEqual(shots[0]["answer"]["run"], {"result": "found", "code": "", "found": 2, "looked_at": 2})


class SiteCheckDidNotRunTests(SiteCase):
    def test_no_internet_here_is_never_an_outage_and_is_told_when_it_is_back(self):
        """Without internet no email can leave either, so the sender is down for the same looks."""
        shots = site([["run"], NO_INTERNET, ["gmail", ["ENOTFOUND"]], *every_ten("28 10:10", 6), INTERNET, ["gmail", [""]], *every_ten("28 11:10", 3)])
        for shot in shots[1:7]:
            self.check_look(shot, "did_not_run", "no_internet")
        self.assertEqual(self.told(shots), [(7, subject(SITE_FAILED))])
        self.check_look(shots[7], "ok")
        said = self.said(shots[7])
        self.assertIn("Between 28 Dec 2026, 10:10 and 28 Dec 2026, 11:00 the check could not see the website at 6 looks. It works again now.", said)
        self.assertIn("This computer had no internet (no_internet)", said)
        self.assertNotIn("does not open", said)

    def test_one_look_without_internet_is_not_told(self):
        shots = site([["run"], NO_INTERNET, *runs("28 10:10"), INTERNET, *every_ten("28 10:20", 2)])
        self.assertEqual(self.told(shots), [])
        self.assertEqual([row["code"] for row in shots[-1]["tables"]["runs"]], ["", "no_internet", ""])

    def test_one_well_known_site_that_answers_is_enough(self):
        for lost in ("www.google.com", "www.cloudflare.com"):
            with self.subTest(lost=lost):
                shots = site([["pages", {**LOST[1], lost: "lost"}], *every_ten("28 10:00", 2)])
                self.assertEqual(self.told(shots), [(1, subject(DOWN))])
        both = {"www.google.com": "lost", "www.cloudflare.com": "lost"}
        neither, _ = site([["pages", {**LOST[1], **both}], *every_ten("28 10:00", 2)])
        self.check_look(neither, "did_not_run", "no_internet")
        # A login page of a hotel or a router answers for every site, but not with the right answer.
        for wrong in ({"www.google.com": 200, "www.cloudflare.com": 302},):
            self.check_look(site([["pages", {**LOST[1], **wrong}], ["run"]])[0], "did_not_run", "no_internet")
        # An error page of the shop is an answer: the internet is there.
        self.assertEqual(self.told(site([["pages", {"/": 503, "/collections": 503, **both}], *every_ten("28 10:00", 2)])), [(1, subject(DOWN))])

    def test_the_internet_goes_away_in_the_middle_of_an_outage(self):
        shots = site([LOST, *every_ten("28 10:00", 2), NO_INTERNET, *every_ten("28 10:20", 5), INTERNET, *runs("28 11:10"), UP, *runs("28 11:20")])
        self.assertEqual(self.told([shots[1], shots[8]]), [(0, subject(DOWN)), (1, subject(BACK))])
        self.assertNotIn(subject(DOWN), subjects(shots[7]))
        self.assertIn("The trouble began at 28 Dec 2026, 10:00.", self.said(shots[8]))

    def test_a_look_that_did_not_work_twice_is_told_once_a_day(self):
        blocked = ["pages", {"/": 429, "/collections": 429}]
        shots = site([blocked, *every_ten("28 10:00", 12), *runs("29 08:00", "29 08:10"), UP, *runs("29 09:30")])
        self.assertEqual(self.told(shots), [(1, subject(SITE_FAILED)), (12, subject(SITE_FAILED))])
        self.check_look(shots[14], "ok")
        self.check_look(shots[1], "did_not_run", "check_blocked", emailed=True)
        said = self.said(shots[1])
        self.assertIn("(check_blocked)", said)
        self.assertIn("The check of the website did not work twice in a row, last at 28 Dec 2026, 10:10. An outage would not be seen now. It tries again every 10 minutes; "
                      "this is the only email about this fault today.", said)
        self.assertIn("Next: Open the website yourself, then forward this email to Claude.", said)
        self.assertNotIn("every hour", said)

    def test_a_code_step_that_n8n_could_not_run_is_never_silent(self):
        for error in (False, True):
            with self.subTest(own_error=error):
                shots = site([["set", {"runner": {"step": JUDGE_SITE, "error": error}}], *every_ten("28 10:00", 3)])
                self.check_look(shots[0], "did_not_run", "step_not_run", looked_at=0)
                self.assertEqual(self.told(shots), [(1, subject(SITE_FAILED))])

    def test_another_fault_on_the_same_day_is_told_at_once(self):
        broken, fine = ["set", {"runner": {"step": JUDGE_SITE, "error": True}}], ["set", {"runner": None}]
        shots = site([broken, *every_ten("28 08:00", 3), REFUSED, fine, *every_ten("28 08:30", 12), broken, *every_ten("28 10:30", 3)])
        self.assertEqual(self.told(shots), [(1, subject(SITE_FAILED)), (3, subject(SITE_FAILED))])
        self.assertIn("(step_not_run)", self.said(shots[1]))
        self.assertIn("(check_blocked)", self.said(shots[3]))

    def test_a_loss_of_internet_is_told_after_another_fault_of_that_day(self):
        shots = site([REFUSED, *every_ten("28 08:00", 2), UP, *runs("28 08:20"), *OFFLINE, *every_ten("28 11:00", 3), *ONLINE, *every_ten("28 11:30", 2)])
        self.assertEqual(self.told(shots)[0], (1, subject(SITE_FAILED)))
        self.assertIn("Between 28 Dec 2026, 11:00 and 28 Dec 2026, 11:20", self.said(shots[6]))
        self.assertEqual(emails(shots[7]), [])

    def test_a_missed_look_never_takes_away_what_was_seen_or_told(self):
        """Row 65. The email about missed looks stays due, and the look keeps its own result and its own note about the site email."""
        first, leaves = [["run"], ["set", {"senderDown": "Send Did-Not-Run Email"}]], ["set", {"senderDown": False}]
        with self.subTest("a new outage right after the website is back"):
            shots = site([*first, LOST, *every_ten("28 10:10", 2), *OFFLINE, *every_ten("28 10:30", 2), *ONLINE, *runs("28 10:50"), *OFFLINE, *every_ten("28 11:00", 2),
                          *ONLINE, UP, *runs("28 11:20"), leaves, LOST, *every_ten("28 11:30", 12)])
            self.check_look(shots[8], "ok", "email_not_sent", emailed=True)
            self.assertEqual([one for one in self.told(shots) if one[1] != subject(SITE_FAILED)], [(2, subject(DOWN)), (8, subject(BACK)), (10, subject(DOWN))])
        with self.subTest("the end of an outage"):
            shots = site([*first, *OFFLINE, *every_ten("28 10:10", 2), *ONLINE, LOST, *runs("28 10:30"), *OFFLINE, *every_ten("28 10:40", 2), *ONLINE, *runs("28 10:55"), leaves, UP, *every_ten("28 11:10", 12)])
            self.check_look(shots[6], "found", "email_not_sent", found=2, emailed=True)
            told = [title for _, title in self.told(shots)]
            self.assertEqual((told.count(subject(DOWN)), told.count(subject(BACK))), (1, 1), told)
        with self.subTest("one failed look, a good one, one failed look"):
            shots = site([*first, *OFFLINE, *every_ten("28 10:10", 2), *ONLINE, *runs("28 10:30"), *OFFLINE, *every_ten("28 10:40", 2), *ONLINE, LOST, *runs("28 11:00"), UP, *runs("28 11:10"),
                          LOST, *runs("28 11:20"), leaves, UP, *every_ten("28 11:30", 3)])
            self.check_look(shots[7], "ok", "email_not_sent")
            self.assertEqual({title for _, title in self.told(shots)}, {subject(SITE_FAILED)})

    def test_an_email_that_gmail_did_not_send_or_the_sender_held_back_is_not_an_email_that_left(self):
        shots = site([LOST, *runs("28 10:00"), ["gmail", ["503"] * 9], *runs("28 10:10"), ["gmail", [""]], *runs("28 10:20")])
        self.check_look(shots[1], "did_not_run", "email_not_sent", found=2)
        self.assertEqual(shots[1]["sent"][0]["answer"]["outcome"], "send_failed")
        self.assertIn(subject(DOWN), subjects(shots[2]))
        # The sender lets ten emails an hour through; after that it holds back, whatever it is.
        many = [{"system": "WEBSITE", "key": "sample:%d" % i, "severity": "WARN", "outcome": "sent", "sent_at": "2026-12-28T02:0%d:00.000Z" % i, "channel": "email"} for i in range(10)]
        shots = site([LOST, *runs("28 10:00"), ["log", many], *every_ten("28 10:10", 8)])
        self.assertEqual(shots[1]["sent"][0]["answer"]["outcome"], "folded_flood")
        self.check_look(shots[1], "did_not_run", "email_not_sent", found=2)
        self.assertEqual([title for _, title in self.told(shots)].count(subject(DOWN)), 1)

    def test_an_email_about_the_check_is_not_an_email_about_the_website(self):
        """The row of a look whose site email did not leave, but whose "did not run" email did: the outage is still not told."""
        shots = site([LOST, *runs("28 10:00"), ["set", {"senderDown": "Send Site Email"}], *every_ten("28 10:10", 2), ["set", {"senderDown": False}], *runs("28 10:30")])
        self.check_look(shots[2], "did_not_run", "email_not_sent", found=2, emailed=True)
        self.assertEqual(self.told(shots), [(2, subject(SITE_FAILED)), (3, subject(DOWN))])
        shots = site([LOST, *every_ten("28 10:00", 2), UP, ["set", {"senderDown": "Send Site Email"}], *every_ten("28 10:20", 2), ["set", {"senderDown": False}], *runs("28 10:40")])
        self.assertEqual(self.told(shots), [(1, subject(DOWN)), (3, subject(SITE_FAILED)), (4, subject(BACK))])

    def test_a_site_email_that_left_does_not_silence_the_email_about_the_check(self):
        shots = site([["run"], *OFFLINE, *every_ten("28 10:10", 2), *ONLINE, ["set", {"senderDown": "Send Did-Not-Run Email"}], LOST, *every_ten("28 10:30", 2),
                      ["set", {"senderDown": "Send Site Email"}], UP, *every_ten("28 10:50", 2)])
        self.check_look(shots[4], "found", "email_not_sent", found=2, emailed=True)
        self.assertEqual(self.told(shots), [(4, subject(DOWN)), (6, subject(SITE_FAILED))])
        self.assertIn("(email_not_sent)", self.said(shots[6]))

    def test_one_failed_look_after_a_good_one_is_not_told_while_an_email_is_still_due(self):
        shots = site([["run"], *OFFLINE, *every_ten("28 10:10", 2), INTERNET, *runs("28 10:30"), *ONLINE, REFUSED, *runs("28 10:40"), UP, *runs("28 10:50")])
        self.check_look(shots[3], "ok", "email_not_sent")
        self.assertEqual(self.told(shots), [(5, subject(SITE_FAILED))])
        self.assertIn("at 3 looks", self.said(shots[5]))

    def test_the_same_fault_later_that_day_shows_in_the_rows_only(self):
        shots = site([REFUSED, *every_ten("28 08:00", 2), UP, *runs("28 08:20"), REFUSED, *every_ten("28 10:00", 3), UP, *runs("28 10:30")])
        self.assertEqual(self.told(shots), [(1, subject(SITE_FAILED))])

    def test_missed_looks_that_were_told_before_midnight_are_not_told_again_when_it_works(self):
        blocked = ["pages", {"/": 429, "/collections": 429}]
        shots = site([blocked, *runs("28 22:30", "28 22:40"), UP, *runs("29 00:10")])
        self.assertEqual(self.told(shots), [(1, subject(SITE_FAILED))])

    def test_an_email_that_did_not_leave_is_sent_by_the_next_look(self):
        broken, fine = ["set", {"senderDown": "Send Site Email"}], ["set", {"senderDown": False}]
        shots = site([LOST, *runs("28 10:00"), broken, *runs("28 10:10"), fine, *runs("28 10:20"), UP, broken, *runs("28 10:30"), fine, *every_ten("28 10:40", 2)])
        self.check_look(shots[1], "did_not_run", "email_not_sent", found=2)
        self.assertEqual(self.told(shots), [(2, subject(DOWN)), (4, subject(BACK))])
        self.check_look(shots[3], "did_not_run", "email_not_sent")
        for shot in (shots[2], shots[4]):
            self.assertIn("28 Dec 2026, 10:00", self.said(shot))

    def test_an_outage_whose_email_cannot_leave_for_hours_is_told_as_an_outage(self):
        shots = site([LOST, *runs("28 10:00"), ["set", {"senderDown": True}], *every_ten("28 10:10", 8), ["set", {"senderDown": False}], *runs("28 11:30")])
        self.assertEqual(self.told(shots), [(9, subject(DOWN))])
        self.assertIn("first seen at 28 Dec 2026, 10:00", self.said(shots[9]))
        # When only the site email fails, the "did not run" email names it.
        shots = site([LOST, *runs("28 10:00"), ["set", {"senderDown": "Send Site Email"}], *every_ten("28 10:10", 3)])
        self.assertEqual(self.told(shots), [(2, subject(SITE_FAILED))])
        self.assertIn(DOWN, self.said(shots[2]))

    def test_an_email_about_missed_looks_that_did_not_leave_stays_due(self):
        shots = site([NO_INTERNET, ["set", {"senderDown": True}], *every_ten("28 10:00", 3), INTERNET, *runs("28 10:30"), ["set", {"senderDown": False}], *every_ten("28 10:40", 2)])
        self.check_look(shots[3], "ok", "email_not_sent")
        self.assertEqual(self.told(shots), [(4, subject(SITE_FAILED))])
        self.assertIn("Between 28 Dec 2026, 10:00 and 28 Dec 2026, 10:20 the check could not see the website at 3 looks.", self.said(shots[4]))
        self.check_look(shots[5], "ok")

    def test_an_outage_is_told_although_no_row_can_be_written(self):
        """Row 70: without rows no look knows of the one before, so the first one that sees a page down says so."""
        broken = ["set", {"tablesDown": ["runs insert"]}]
        shot, = site([broken, *runs("28 10:00")])
        self.assertEqual((shot["stopped_at"], shot["sent"]), ("End Run As Failed", []))  # the website is up, so there is nothing to tell
        shots = site([["run"], broken, *every_ten("28 10:10", 3), LOST, *every_ten("28 11:00", 13)])
        self.assertEqual({shot["stopped_at"] for shot in shots[4:]}, {"End Run As Failed"})  # until then no row was due
        self.assertEqual(self.told(shots), [(4, subject(SITE_FAILED)), (11, subject(SITE_FAILED))])
        said = self.said(shots[4])
        self.assertIn("The website did not open at 28 Dec 2026, 11:00, and the check cannot write that down in n8n, so it cannot tell whether this is one lost answer. "
                      "While both last, it says so once an hour at most.", said)
        self.assertIn("(row_not_saved)", said)
        self.assertIn("Next: Open the website yourself, then forward this email to Claude.", said)

    def test_a_table_that_is_busy_for_a_moment_costs_nothing(self):
        """Row 72: n8n never repeats a Data Table step that has an error output, so a second step writes the same row five seconds later."""
        shots = site([["set", {"insertsLost": 1}], ["run"], LOST, ["set", {"insertsLost": 1}], *runs("28 10:10"), UP, *runs("28 10:20")])
        self.check_look(shots[0], "ok")
        self.check_look(shots[1], "found", found=2)
        self.assertEqual((self.told(shots), [len(shot["tables"]["runs"]) for shot in shots]), ([], [1, 2, 3]))
        self.assertEqual([shot["steps"].count(SAVE_AGAIN) for shot in shots], [1, 1, 0])
        steps = shots[1]["steps"]
        self.assertEqual(steps[steps.index(SAVE):], [SAVE, "Wait Before Saving Again", SAVE_AGAIN])
        # Busy for longer: the second step fails too, the page that is down is told, and the run ends as failed.
        shot, = site([LOST, ["set", {"insertsLost": 2}], ["run"]])
        self.assertEqual((shot["stopped_at"], self.told([shot]), shot["tables"]["runs"]), ("End Run As Failed", [(0, subject(SITE_FAILED))], []))

    def test_when_no_row_can_be_read_or_written_one_look_sends_one_email(self):
        """Row 73. The email that nothing could be read says already that a page is down, also when the sender held a repeat of it back."""
        shots = site([["set", {"tablesDown": ["runs"]}], LOST, *runs("28 10:05"), *every_ten("28 10:10", 7)])
        self.assertEqual({shot["stopped_at"] for shot in shots}, {"End Run As Failed"})
        self.assertEqual(self.told(shots), [(0, subject(SITE_FAILED)), (7, subject(SITE_FAILED))])
        self.assertIn("The website did not open at 28 Dec 2026, 10:05", self.said(shots[0]))
        # When that email did not leave, the other one is still tried.
        shots = site([["set", {"tablesDown": ["runs"], "senderDown": "Send Did-Not-Run Email"}], LOST, ["run"]])
        self.assertEqual(self.told(shots), [(0, subject(SITE_FAILED))])
        self.assertIn("(row_not_saved)", self.said(shots[0]))

    def test_a_bad_line_gives_one_email_about_missed_looks_a_day(self):
        """Row 74: the first loss of internet of a day is told when it is over; the others stand in the rows only."""
        def loss(first, looks=3):
            return [*OFFLINE, *every_ten(first, looks), *ONLINE, *every_ten(first[:-2] + "%d0" % looks, 2)]
        shots = site([["run"], *[step for hour in ("11", "13", "15", "17", "19", "21") for step in loss("28 %s:00" % hour)], *loss("29 09:00"), *loss("29 12:00")])
        self.assertEqual(self.told(shots), [(4, subject(SITE_FAILED)), (34, subject(SITE_FAILED))])
        self.assertIn("Between 28 Dec 2026, 11:00 and 28 Dec 2026, 11:20", self.said(shots[4]))
        self.assertIn("Between 29 Dec 2026, 09:00 and 29 Dec 2026, 09:20", self.said(shots[34]))
        rows = shots[-1]["tables"]["runs"]
        self.assertEqual([row["code"] for row in rows].count("no_internet"), 24)
        self.assertEqual([row["told"] for row in rows if row["told"]], ["no_internet"] * 2)
        # Two looks lost every half hour, from noon until past midnight: one email for each of the two days.
        shots = site([["run"], *[step for at in range(24) for step in loss("28 %02d:%d0" % (12 + at // 2, at % 2 * 3), 2)[:-2]], *loss("29 00:00")])
        self.assertEqual([title for _, title in self.told(shots)], [subject(SITE_FAILED)] * 2)
        self.assertIn("29 Dec 2026, 00:00", self.said(shots[-2]))

    def test_missed_looks_for_another_reason_get_their_own_email_the_same_day(self):
        """Once a day for each code, also within the hour in which the sender holds the same email back."""
        silent = ["set", {"senderDown": "Send Did-Not-Run Email"}]
        shots = site([["run"], *OFFLINE, *every_ten("28 11:00", 2), *ONLINE, *runs("28 11:20"), REFUSED, silent, *every_ten("28 11:30", 2),
                      ["set", {"senderDown": False}], UP, *every_ten("28 11:50", 3)])
        self.assertEqual(self.told(shots), [(3, subject(SITE_FAILED)), (6, subject(SITE_FAILED))])
        self.assertIn("(no_internet)", self.said(shots[3]))
        self.assertIn("(check_blocked)", self.said(shots[6]))
        self.assertEqual([row["told"] for row in shots[-1]["tables"]["runs"] if row["told"]], ["no_internet", "check_blocked"])

    def test_a_page_that_goes_down_after_the_morning_email_is_told_at_once(self):
        """#268 row 186: the email of 09:00 that earlier looks cannot be read says nothing of an outage, so it holds no email about one back."""
        for broken in (["runs get"], ["runs"]):
            with self.subTest(tables_down=broken):
                shots = site([["set", {"tablesDown": broken}], *runs("28 09:00"), LOST, *runs("28 09:12"), *every_ten("28 09:20", 7)])
                self.assertEqual(self.told(shots), [(0, subject(SITE_FAILED)), (1, subject(SITE_FAILED)), (8, subject(SITE_FAILED))])
                self.assertNotIn("did not open", self.said(shots[0]))
                for shot, clock in ((shots[1], "09:12"), (shots[8], "10:20")):
                    self.assertIn("The website did not open at 28 Dec 2026, %s, and the check cannot read what it saw before." % clock, self.said(shot))

    def test_an_email_that_it_works_again_does_not_hide_that_it_stops_again(self):
        """#268 row 187: the email at 10:30 says "works again now". When the same fault comes back to stay, that is news, once that day."""
        silent, leaves = ["set", {"senderDown": "Send Did-Not-Run Email"}], ["set", {"senderDown": False}]
        shots = site([["run"], REFUSED, silent, *every_ten("28 10:10", 2), leaves, UP, *every_ten("28 10:30", 3), REFUSED, *every_ten("28 13:00", 12),
                      UP, *runs("28 15:00"), REFUSED, *every_ten("28 16:00", 3), UP, *runs("28 16:30")])
        self.assertEqual(self.told(shots), [(3, subject(SITE_FAILED)), (7, subject(SITE_FAILED))])
        self.assertIn("It works again now.", self.said(shots[3]))
        self.assertIn("The check of the website did not work twice in a row, last at 28 Dec 2026, 13:10. An outage would not be seen now.", self.said(shots[7]))

    def test_a_late_email_whose_row_was_lost_is_told_once_beside_one_failed_page(self):
        """The look at 11:20 tells of the missed looks and sees one page fail; its row is lost. The next good look tells neither."""
        shots = site([["run"], *OFFLINE, *every_ten("28 11:00", 2), *ONLINE, ONE_PAGE, ["set", {"insertsLost": 2}], *runs("28 11:20"), UP, *every_ten("28 11:30", 9)])
        self.assertEqual([at_look for at_look, _ in self.told(shots[:3])], [])
        self.assertIn("Between 28 Dec 2026, 11:00 and 28 Dec 2026, 11:10", " ".join(text_of(emails(shots[3])[0]).split()))
        self.assertEqual(self.told(shots[4:]), [])

    def test_a_fault_that_goes_on_past_midnight_is_told_on_the_new_day_too(self):
        """The sender holds the repeat back for an hour. Held back is not told, so the email of the new day leaves after it."""
        shots = site([["run"], REFUSED, *runs("28 23:30", "28 23:45"), *every_ten("28 23:50", 10)])
        self.assertEqual(self.told(shots), [(2, subject(SITE_FAILED)), (9, subject(SITE_FAILED))])
        self.check_look(shots[4], "did_not_run", "check_blocked")

    def test_an_email_about_missed_looks_is_not_sent_again_when_its_row_was_lost(self):
        shots = site([["run"], *OFFLINE, *every_ten("28 11:00", 2), *ONLINE, ["set", {"tablesDown": ["runs insert"]}], *runs("28 11:20"), ["set", {"tablesDown": []}], *every_ten("28 11:30", 9)])
        self.assertEqual(self.told(shots), [(3, subject(SITE_FAILED))])
        self.check_look(shots[4], "ok")
        self.assertEqual(shots[4]["tables"]["runs"][-1]["told"], "no_internet")
        # Just before midnight: the sender's hour goes past it, and the new day still gets its own email.
        shots = site([["run"], *OFFLINE, *every_ten("28 23:10", 2), *ONLINE, *runs("28 23:30"), *OFFLINE, *every_ten("28 23:50", 2), *ONLINE, *runs("29 00:10")])
        self.assertEqual(self.told(shots), [(3, subject(SITE_FAILED)), (6, subject(SITE_FAILED))])

    def test_a_look_that_could_not_read_its_rows_still_saw_the_website_open(self):
        """Row 75: down once, open (while nothing could be read), down once: the website never failed twice in a row."""
        unread, read = ["set", {"tablesDown": ["runs get"]}], ["set", {"tablesDown": []}]
        shots = site([["run"], LOST, *runs("28 10:10"), UP, unread, *runs("28 10:20"), read, LOST, *runs("28 10:30"), UP, *every_ten("28 10:40", 2)])
        self.check_look(shots[2], "did_not_run", "runs_not_read")
        self.assertEqual(self.told(shots), [])

    def test_a_row_that_cannot_be_written_fails_the_run_and_the_email_comes_once_an_hour_at_most(self):
        shots = site([LOST, *runs("28 10:00"), ["set", {"tablesDown": ["runs insert"]}], *every_ten("28 10:10", 6), ["set", {"tablesDown": []}], *runs("28 11:00")])
        self.assertEqual({shot["stopped_at"] for shot in shots[1:7]}, {"End Run As Failed"})
        self.assertEqual(self.told(shots), [(1, subject(DOWN)), (4, subject(SITE_FAILED))])  # from 10:40 on no row tells of the look before

    def test_an_email_that_the_sender_holds_back_as_a_repeat_counts_as_left(self):
        """The email left at 10:10, only its row was not written: the next look writes that down, and nothing is told twice."""
        shots = site([LOST, *runs("28 10:00"), ["set", {"tablesDown": ["runs insert"]}], *runs("28 10:10"), ["set", {"tablesDown": []}], *every_ten("28 10:20", 8)])
        self.assertEqual(self.told(shots), [(1, subject(DOWN))])
        self.check_look(shots[2], "found", found=2, emailed=True)

    def test_earlier_looks_that_cannot_be_read_are_never_silent(self):
        for echo in (False, True):
            unread = ["set", {"tablesDown": ["runs get"], "echo": echo}]
            with self.subTest(input_handed_on=echo):
                # All well: once a day, at 09:00, because nobody knows what was told.
                quiet = site([unread, *runs("28 08:50"), *every_ten("28 09:00", 3)])
                self.check_look(quiet[0], "did_not_run", "runs_not_read")
                self.assertEqual(self.told(quiet), [(1, subject(SITE_FAILED))])
                # The website does not open: at once, and again once more than an hour has passed.
                shots = site([unread, LOST, *every_ten("28 10:00", 8)])
                self.check_look(shots[0], "did_not_run", "runs_not_read", found=2, emailed=True)
                self.assertEqual(self.told(shots), [(0, subject(SITE_FAILED)), (7, subject(SITE_FAILED))])
                self.assertIn("The website did not open at 28 Dec 2026, 10:00, and the check cannot read what it saw before.", self.said(shots[0]))
                # The table answers again: the look before did see the page, so this second one tells.
                shots = site([unread, LOST, *runs("28 10:00"), ["set", {"tablesDown": []}], *runs("28 10:10")])
                self.assertEqual(self.told(shots), [(0, subject(SITE_FAILED)), (1, subject(DOWN))])


if __name__ == "__main__":
    unittest.main()
