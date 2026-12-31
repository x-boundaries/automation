"""The two shared email senders walked as a whole, also when n8n cannot run one of their Code steps (#325 row 27).

n8n 3.6.4 (tests/intake_whole_run.js holds the model): when the task runner is busy, too slow or out of memory, a Code
step's error output stays empty and the step hands its INPUT on as if it were the result. An alert must then still be
sent, and a notice must end as not sent, with a row the daily health email reads, so its caller tries again. Made-up
data only; no n8n instance, Gmail account, Data Table or network is used.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import email_subjects as want  # noqa: E402
import n8n_code_runtime as runtime  # noqa: E402
from email_alert_samples import SAMPLES  # noqa: E402
from test_xb_email_subjects import STYLE_RE  # noqa: E402

WALKER = ROOT / "tests" / "intake_whole_run.js"
REPORTS = json.loads((ROOT / "tests" / "fixtures" / "email_reports.fake.fixture").read_text(encoding="utf-8"))
OPS, ACCOUNTS = (ROOT / "n8n-workflows" / (name + ".workflow.json") for name in ("ops_alert_email", "accounts_notice_email"))
COLUMNS = {"system": str, "key": str, "severity": str, "outcome": str, "code": str, "folded_count": int, "sent_at": str}
FALLBACK = "[ Automation Alerts ] Alert Sent Without Its Layout, Needs a Look"


def code_steps(path):
    return [node["name"] for node in json.loads(path.read_text(encoding="utf-8"))["nodes"]
            if node["type"] == "n8n-nodes-base.code"]


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def row(minutes, key, outcome="sent", system="SIMBA-INV"):
    return {"id": 1, "system": system, "key": key, "severity": "WARN", "outcome": outcome, "code": "", "folded_count": 0,
            "sent_at": ago(minutes)}


TITLE, REPORT = next(iter(REPORTS["AC2-STOCK"].items()))
# name -> (request, log rows of the last hour, a sentence of the alert, the subject on a good day)
ALERTS = {
    "lines": (SAMPLES["simba_review"]["request"], [], "A SIMBA bill needs a person to check it.", "[ SIMBA Bills ] A Bill Needs a Check"),
    "report": ({"system": "AC2-STOCK", "severity": "ERROR", "key": "sample:1", "short": "sample", "lines": [], "report": REPORT},
               [], REPORT["headline"], want.ALERT_TITLES["AC2-STOCK"][TITLE]),
    "log rows": (SAMPLES["simba_review"]["request"], [row(50 - n, "other_%d" % n) for n in range(5)],
                 "A SIMBA bill needs a person to check it.", "[ SIMBA Bills ] A Bill Needs a Check"),
    "heartbeat": (SAMPLES["heartbeat"]["request"], [], SAMPLES["heartbeat"]["request"]["lines"][0], None),
}
FLOOD = (SAMPLES["simba_review"]["request"], [row(50 - n, "other_%d" % n) for n in range(10)])
NOTICE = SAMPLES["trial_copy"]


def play(stories):
    """Each story is one call of a sender; the result has its answer, the emails and the log rows it added."""
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required: these tests run the committed workflows and may not be skipped")
    with tempfile.TemporaryDirectory() as tmp:
        plan = Path(tmp) / "plan.txt"
        plan.write_text(json.dumps({"runner": runtime.RUNNER_JS, "stories": stories}), encoding="utf-8")
        done = subprocess.run([node, str(WALKER), str(plan)], capture_output=True, text=True, timeout=120, encoding="utf-8")
    if done.returncode != 0:
        raise AssertionError(done.stderr[-3000:])
    return json.loads(done.stdout)


def alert(request, rows=(), **extra):
    return {"sender": str(OPS), "request": request, "rows": list(rows), **extra}


def notice(rows=(), **extra):
    return {"sender": str(ACCOUNTS), "request": NOTICE["request"], "settings": NOTICE["settings"], "rows": list(rows), **extra}


def read(raw):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


def text_of(message):
    return message.get_body(("plain",)).get_content().replace("\r\n", "\n")


# How a Code step can fail: n8n could not run it (its input goes on), or its own code stopped on an error.
def faults(step):
    return {"not run": {"step": step}, "own error": {"step": step, "error": True}}


class SenderCase(unittest.TestCase):
    def check_rows(self, rows, count):
        self.assertEqual(len(rows), count, rows)
        for one in rows:
            self.assertEqual({name: type(value) for name, value in one.items() if name != "id"}, COLUMNS, one)
            self.assertNotIn("", (one["system"], one["key"], one["severity"], one["outcome"], one["sent_at"]))

    def check_mail(self, got):
        """Exactly one real email was posted; gives it back."""
        self.assertEqual(len(got["emails"]), 1, got["steps"])
        self.assertTrue(got["emails"][0], "Gmail was called without a message")
        message = read(got["emails"][0])
        self.assertEqual(message.defects, [])
        self.assertRegex(str(message["Subject"]), STYLE_RE)
        return message


class OpsAlertFaultTests(SenderCase):
    def test_a_good_day(self):
        got = dict(zip(ALERTS, play([alert(request, rows) for request, rows, _, _ in ALERTS.values()])))
        for name, (_, _, sentence, subject) in ALERTS.items():
            with self.subTest(alert=name):
                message = self.check_mail(got[name])
                self.assertIn(sentence, text_of(message))
                if subject:
                    self.assertEqual(str(message["Subject"]), subject)
                self.assertEqual(got[name]["answer"], {"ok": True, "outcome": "sent", "code": ""})
                self.check_rows(got[name]["new_rows"], 1)
                self.assertEqual((got[name]["new_rows"][0]["outcome"], got[name]["new_rows"][0]["code"]), ("sent", ""))

    def test_an_alert_is_still_sent_when_any_code_step_fails(self):
        cases = {(name, step, how): alert(request, rows, runner=fault) for name, (request, rows, _, _) in ALERTS.items()
                 for step in [*code_steps(OPS), "every step"] for how, fault in faults(step).items()}
        got = dict(zip(cases, play(list(cases.values()))))
        good = {name: self.check_mail(one) for name, one in zip(ALERTS, play([alert(*a[:2]) for a in ALERTS.values()]))}
        for (name, step, how), one in got.items():
            with self.subTest(alert=name, step=step, how=how):
                request, _, sentence, _ = ALERTS[name]
                message = self.check_mail(one)
                self.assertIn(sentence, text_of(message))
                self.assertEqual(str(message["To"]), "REPLACE_WITH_OPERATIONS_INBOX")
                self.assertEqual(one["answer"], {"ok": True, "outcome": "sent", "code": ""})
                self.check_rows(one["new_rows"], 1)
                (logged,) = one["new_rows"]
                # The daily health email counts these rows, so a sender that keeps losing its layout is seen.
                self.assertEqual((logged["system"], logged["key"], logged["severity"], logged["outcome"], logged["code"]),
                                 (request["system"], request["key"], request["severity"], "sent", "render_failed"))
                # The last line has the shape the daily inbox check reads.
                last = text_of(message).rstrip().split("\n")[-1]
                self.assertTrue(last.startswith(request["system"] + " | "), last)
                if step == "Render Email":
                    # The decision was made: the same subject and text as always, only without the layout.
                    self.assertEqual(str(message["Subject"]), str(good[name]["Subject"]))
                    self.assertEqual(last, text_of(good[name]).rstrip().split("\n")[-1])
                else:
                    self.assertEqual(str(message["Subject"]), FALLBACK)
                    self.assertIn("Next: Forward this email to Claude.", text_of(message))
                    self.assertTrue(last.startswith(" | ".join((request["system"], request["severity"], request["key"]))), last)

    def test_the_flood_notice_stays_one_an_hour_when_a_step_fails(self):
        first, second = play([alert(*FLOOD, runner={"step": "Render Email"}),
                              alert(FLOOD[0], [*FLOOD[1], row(1, "alert_flood")], runner={"step": "Render Email"})])
        message = self.check_mail(first)
        self.assertEqual(str(message["Subject"]), "[ SIMBA Bills ] Too Many Alerts, the Rest Are Held Back")
        self.assertEqual(first["answer"], {"ok": True, "outcome": "folded_flood", "code": ""})
        self.check_rows(first["new_rows"], 2)
        self.assertEqual([(r["key"], r["outcome"], r["code"]) for r in first["new_rows"]],
                         [(FLOOD[0]["key"], "folded_flood", ""), ("alert_flood", "sent", "render_failed")])
        self.assertEqual(second["emails"], [])
        self.assertEqual(second["answer"], {"ok": True, "outcome": "folded_flood", "code": ""})

    def test_nothing_is_called_sent_when_gmail_fails_as_well(self):
        steps = [None, *code_steps(OPS), "every step"]
        for step, got in zip(steps, play([alert(ALERTS["lines"][0], runner=step and {"step": step}, gmail_down=True) for step in steps])):
            with self.subTest(step=step):
                self.assertEqual(got["answer"], {"ok": False, "outcome": "send_failed", "code": "http_503"})
                self.check_rows(got["new_rows"], 1)
                self.assertEqual((got["new_rows"][0]["outcome"], got["new_rows"][0]["code"]), ("send_failed", "http_503"))

    def test_an_unreadable_log_blocks_no_alert(self):
        steps = [None, *code_steps(OPS), "every step"]
        for step, got in zip(steps, play([alert(ALERTS["lines"][0], runner=step and {"step": step}, log_down=True) for step in steps])):
            with self.subTest(step=step):
                self.check_mail(got)
                decided = step in (None, "Render Email")
                self.assertEqual(got["answer"], {"ok": True, "outcome": "sent", "code": "log_read_failed" if decided else ""})

    def test_a_refused_request_and_a_repeat_send_nothing(self):
        request = ALERTS["lines"][0]
        refused, folded = play([alert({**request, "severity": "LOUD"}), alert(request, [row(5, request["key"])])])
        self.assertEqual((refused["emails"], refused["new_rows"], refused["answer"]),
                         ([], [], {"ok": False, "outcome": "rejected", "code": "OPS_ALERT_SEVERITY"}))
        self.assertEqual((folded["emails"], folded["answer"]), ([], {"ok": True, "outcome": "folded", "code": ""}))

    def test_an_unchecked_request_cannot_shape_the_email(self):
        # The step that checks the request did not run: what the caller sent is text at most, on one line each.
        odd = {"system": "X\r\nBcc: other@example.com", "severity": "LOUD", "key": "a b\nc", "short": 5,
               "lines": ["first\r\nBcc: other@example.com", 7, {"a": 1}, "caf\u00e9 " + "w" * 900, *["more"] * 60], "report": {"title": ["x"], "headline": "Top"}}
        empty = {"system": None, "severity": None, "key": None, "short": None, "lines": None, "report": None}
        for got in play([alert(value, runner={"step": "Validate Alert Request"}) for value in (odd, empty)]):
            message = self.check_mail(got)
            self.assertEqual(sorted(key.lower() for key in message.keys()),
                             ["content-transfer-encoding", "content-type", "date", "mime-version", "subject", "to"])
            self.assertEqual(str(message["Subject"]), FALLBACK)
            text = text_of(message)
            self.assertLess(len(text), 12000)
            self.assertRegex(text, r"\A[\x20-\x7E\n]*\Z")
            self.assertNotIn("\nBcc:", text)
            self.assertEqual(text.rstrip().split("\n")[-1].split(" | ")[:3], ["UNKNOWN", "ERROR", "unknown"])
            self.check_rows(got["new_rows"], 1)
            self.assertEqual([got["new_rows"][0][name] for name in ("system", "severity", "key")], ["UNKNOWN", "ERROR", "unknown"])


class AccountsNoticeFaultTests(SenderCase):
    def test_a_good_day_and_a_repeat(self):
        (first,) = play([notice()])
        self.check_mail(first)
        self.assertEqual(first["answer"], {"outcome": "sent", "reason": ""})
        self.check_rows(first["new_rows"], 1)
        (again,) = play([notice(first["rows"])])
        self.assertEqual((again["emails"], again["answer"]), ([], {"outcome": "held", "reason": "NOTICE_DUPLICATE"}))
        self.check_rows(again["new_rows"], 1)

    def test_a_notice_goes_once_however_many_came_after_it(self):
        """The whole sender: 1,100 other rows of a busy month lie over this notice's own row."""
        (first,) = play([notice()])
        old = [{**one, "sent_at": ago(60 * 24 * 20)} for one in first["rows"]]
        busy = [row(60 * 24 * 2, "ITEM_IMPORT:run:%d" % n, system="ACCOUNTS-TEST") for n in range(1100)]
        for story in ([*old, *busy], [*busy, *old]):
            (again,) = play([notice(story)])
            self.assertEqual((again["emails"], again["answer"]), ([], {"outcome": "held", "reason": "NOTICE_DUPLICATE"}))
        (other,) = play([notice(busy)])
        self.assertEqual((len(other["emails"]), other["answer"]["outcome"]), (1, "sent"))

    def test_a_notice_is_never_lost_silently_when_any_code_step_fails(self):
        # Staff get no half-made notice: it ends as not sent, somebody is told, and the next try sends it once.
        kind, ref = NOTICE["request"]["kind"], NOTICE["request"]["ref"]
        old = [row(60 * 24 * n, "AP_DUE:day:%d" % n, system="ACCOUNTS-TEST") for n in range(2, 7)]
        cases = {(step, how, len(rows)): notice(rows, runner=fault) for rows in ([], old)
                 for step in [*code_steps(ACCOUNTS), "every step"] for how, fault in faults(step).items()
                 # Only a kind with a list runs this step, and its fault costs no email (tests/test_item_results_mail_workflow.py).
                 if step != "Choose Recipients"}
        got = dict(zip(cases, play(list(cases.values()))))
        retried = dict(zip(got, play([notice(one["rows"]) for one in got.values()])))
        for case, one in got.items():
            with self.subTest(case=case):
                self.assertEqual(one["emails"], [])
                self.assertEqual(one["answer"], {"outcome": "send_failed", "reason": "NOTICE_INTERNAL"})
                self.check_rows(one["new_rows"], 1)
                (logged,) = one["new_rows"]
                self.assertEqual((logged["key"], logged["outcome"], logged["code"]), (kind + ":" + ref, "send_failed", "NOTICE_INTERNAL"))
                self.assertIn(logged["system"], ("ACCOUNTS", "ACCOUNTS-TEST"))
                self.check_mail(retried[case])
                self.assertEqual(retried[case]["answer"], {"outcome": "sent", "reason": ""})

    def test_a_refused_notice_keeps_its_reason(self):
        (got,) = play([{**notice(), "request": {**NOTICE["request"], "kind": "NOT_A_KIND"}}])
        self.assertEqual((got["emails"], got["new_rows"], got["answer"]), ([], [], {"outcome": "rejected", "reason": "NOTICE_KIND"}))


# No connection was made, so nothing was sent: the only faults a sender may try again after.
NO_CONNECTION = ("ENOTFOUND", "EAI_AGAIN", "ECONNREFUSED")
# Gmail may have the email already, or it answered no: never tried again. Fault -> the reason in the log row.
FINAL = {"ECONNABORTED": "no_answer", "ETIMEDOUT": "no_answer", "ECONNRESET": "no_answer", "EPIPE": "no_answer",
         "ENETUNREACH": "gmail_error", "401": "http_401", "429": "http_429", "503": "http_503"}
SENDERS = {
    # sender -> (a call of it, waits when every try fails, the answer after a send, the answer after a failed one)
    "alert": (lambda **extra: alert(ALERTS["lines"][0], **extra), [2, 2], lambda: {"ok": True, "outcome": "sent", "code": ""},
              lambda code: {"ok": False, "outcome": "send_failed", "code": code}),
    "heartbeat": (lambda **extra: alert(ALERTS["heartbeat"][0], **extra), [30, 30], lambda: {"ok": True, "outcome": "sent", "code": ""},
                  lambda code: {"ok": False, "outcome": "send_failed", "code": code}),
    "notice": (lambda **extra: notice(**extra), [2, 2], lambda: {"outcome": "sent", "reason": ""},
               lambda code: {"outcome": "send_failed", "reason": code}),
}


class SendAgainTests(SenderCase):
    """A send is tried again only when no connection to Gmail was made (#325 row 41, the lost heartbeat of 27 Dec 2026)."""

    def test_an_email_goes_out_once_after_a_moment_without_a_connection(self):
        cases = {(name, fault, lost): call(gmail=[fault] * lost + [""]) for name, (call, *_) in SENDERS.items()
                 for fault in NO_CONNECTION for lost in (1, 2)}
        for (name, fault, lost), got in zip(cases, play(list(cases.values()))):
            with self.subTest(sender=name, fault=fault, lost=lost):
                _, waits, sent, _ = SENDERS[name]
                self.check_mail(got)
                self.assertEqual((got["tries"], got["waits"]), (lost + 1, waits[:lost]))
                self.assertEqual(got["answer"], sent())
                self.check_rows(got["new_rows"], 1)
                self.assertEqual((got["new_rows"][0]["outcome"], got["new_rows"][0]["code"]), ("sent", ""))

    def test_the_second_try_sends_the_same_email(self):
        for name, (call, *_) in SENDERS.items():
            with self.subTest(sender=name):
                first, second = (read(got["emails"][0]) for got in play([call(), call(gmail=["EAI_AGAIN", ""])]))
                self.assertEqual((second["Subject"], second["To"]), (first["Subject"], first["To"]))
                clean = lambda message: re.sub(r"\d\d:\d\d", "", text_of(message))  # noqa: E731
                self.assertEqual(clean(second), clean(first))

    def test_three_tries_at_most_and_one_row_that_says_why(self):
        for name, (call, waits, _, failed) in SENDERS.items():
            for fault, got in zip(NO_CONNECTION, play([call(gmail=[fault]) for fault in NO_CONNECTION])):
                with self.subTest(sender=name, fault=fault):
                    self.assertEqual((got["emails"], got["tries"], got["waits"]), ([], 3, waits))
                    self.assertEqual(got["answer"], failed("no_connection"))
                    self.check_rows(got["new_rows"], 1)
                    self.assertEqual((got["new_rows"][0]["outcome"], got["new_rows"][0]["code"]), ("send_failed", "no_connection"))

    def test_an_email_that_may_have_been_sent_is_never_sent_again(self):
        for name, (call, _, _, failed) in SENDERS.items():
            for (fault, code), got in zip(FINAL.items(), play([call(gmail=[fault, ""]) for fault in FINAL])):
                with self.subTest(sender=name, fault=fault):
                    self.assertEqual((len(got["emails"]), got["tries"], got["waits"]), (1, 1, []))
                    self.assertEqual(got["answer"], failed(code))
                    self.check_rows(got["new_rows"], 1)
                    self.assertEqual((got["new_rows"][0]["outcome"], got["new_rows"][0]["code"]), ("send_failed", code))

    def test_a_dropped_line_on_the_second_try_ends_it(self):
        for name, (call, waits, _, failed) in SENDERS.items():
            with self.subTest(sender=name):
                (got,) = play([call(gmail=["ENOTFOUND", "ECONNRESET", ""])])
                self.assertEqual((len(got["emails"]), got["tries"], got["waits"]), (1, 2, waits[:1]))
                self.assertEqual(got["answer"], failed("no_answer"))
                self.assertEqual([(one["outcome"], one["code"]) for one in got["new_rows"]], [("send_failed", "no_answer")])

    def test_the_caller_has_its_answer_within_ten_seconds(self):
        # The server jobs that call a webhook give up after 10 seconds. One that gave up would ask for the same alert again
        # next time. A good send takes 1 to 2.3 seconds (live log, Dec 2026). The heartbeat has no such limit.
        for name in ("alert", "notice"):
            call = SENDERS[name][0]
            slow = (0.1, 1, 2, 3.5, 3.9, 4.1, 9)
            for seconds, lost, sent in zip(slow, play([call(gmail=["EAI_AGAIN"], slow=s) for s in slow]),
                                           play([call(gmail=["EAI_AGAIN", ""], slow=s) for s in slow])):
                with self.subTest(sender=name, seconds=seconds):
                    self.assertLess(lost["took"], 10)
                    if sent["emails"]:
                        self.assertLess(sent["took"] + 2.3, 10)
                    self.assertEqual(sent["tries"], 2 if seconds < 4 else 1)
        (heartbeat,) = play([SENDERS["heartbeat"][0](gmail=["EAI_AGAIN"], slow=9)])
        self.assertEqual((heartbeat["tries"], heartbeat["waits"]), (3, [30, 30]))

    def test_an_alert_is_sent_when_a_step_and_the_first_try_both_fail(self):
        steps = [*code_steps(OPS), "every step"]
        for step, got in zip(steps, play([alert(ALERTS["heartbeat"][0], runner={"step": step}, gmail=["ENOTFOUND", ""]) for step in steps])):
            with self.subTest(step=step):
                self.check_mail(got)
                self.assertEqual(got["answer"], {"ok": True, "outcome": "sent", "code": ""})
                self.check_rows(got["new_rows"], 1)


if __name__ == "__main__":
    unittest.main()
