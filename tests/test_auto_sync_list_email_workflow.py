"""Offline contract of the inactive "Auto-sync List - Daily Email" n8n export (#546 rows 3, 82, 84 to 86, 94 to 96,
99, 103, 105 and 106).

No n8n instance, Gmail account or AutoCount server. The committed Code node runs under the local Node runtime on the
event that the real job builds (tests/fixtures/auto_sync_list_event.fake.fixture, pinned by the job's own test), and a
valid result goes through the committed Code nodes of the shared sender XB Ops Alert Email. Every value is made up.
"""

import base64
import copy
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
for folder in (ROOT, ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import autocount_auto_sync_list as job  # noqa: E402
from tests.email_subjects import alert_subject  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "auto_sync_list_email.workflow.json"
TEMPLATE = ROOT / "n8n-workflows" / "ac2_arap_alert.workflow.json"
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
EVENT = json.loads((ROOT / "tests" / "fixtures" / "auto_sync_list_event.fake.fixture").read_text(encoding="utf-8"))
CODE_NODE = "Check List And Build Email"
SYSTEM = "AUTO-SYNC"
# This workflow's names -> the names in the reviewed AR/AP alert, whose shape it has.
NAMES = {"Auto-sync List Webhook": "AC2 ARAP Alert Webhook", CODE_NODE: "Validate Alert Event", "Send List Email": "Send Alert Email",
         "Email Was Sent": "Email Was Handled", "Respond Email Sent": "Respond Alert Sent"}
FRESH = {"state": "fresh", "reasons": [], "written_at": "2026-12-08T05:55", "linked": 900, "fell": 0, "without_product": 0, "rose": 0,
         "places_unknown": 0}
NO_COUNTS = {"in_stock": 0, "no_stock": 0, "no_item": 0, "switched_off": 0, "missing_place": 0, "pieces": 0, "wrong_link": 0}

HARNESS = r"""
const fs = require('fs');
const [workflowPath, senderPath, casesPath, system] = process.argv.slice(2);
const codeOf = (path, name) => JSON.parse(fs.readFileSync(path, 'utf8')).nodes.find((n) => n.name === name).parameters.jsCode;
const code = codeOf(workflowPath, 'Check List And Build Email');
const runNode = (name, items, refs) => new Function('$input', '$', codeOf(senderPath, name))(
  { all: () => items.map((json) => ({ json })) }, (ref) => ({ first: () => ({ json: refs[ref] }) }));
const results = JSON.parse(fs.readFileSync(casesPath, 'utf8')).map((body) => {
  const out = new Function('$input', code)({ all: () => [{ json: { body, headers: { 'x-xb-alert-token': 'FAKE-SECRET-NOT-READ' } } }] });
  if (out.length !== 1 || out[0].json.valid !== true) return { out };
  const { severity, key, short, lines, report } = out[0].json;
  const [checked] = runNode('Validate Alert Request', [{ system, severity, key, short, lines, report }], {});
  if (checked.json.valid !== true) return { out, checked: checked.json };
  const [plan] = runNode('Decide Fold Or Send', [{}], { 'Validate Alert Request': checked.json });
  const [mail] = runNode('Render Email', [], { 'Decide Fold Or Send': plan.json });
  return { out, checked: checked.json, subject: plan.json.mail.subject, raw: mail.json.raw, render_code: mail.json.render_code };
});
process.stdout.write(JSON.stringify(results));
"""


def nodes_of(path):
    return {node["name"]: node for node in json.loads(path.read_text(encoding="utf-8"))["nodes"]}


def edges_of(path):
    return {(source, index, link["node"]) for source, outputs in json.loads(path.read_text(encoding="utf-8"))["connections"].items()
            for index, branch in enumerate(outputs["main"]) for link in branch}


def event(**change):
    return {**copy.deepcopy(EVENT), **change}


def only(**change):
    """An event with nothing in it but ``change``."""
    empty = {"in_stock": [], "switched_off": [], "no_stock": [], "no_item": [], "space_code": [], "places_gone": [], "places_new": [], "source": FRESH,
             "missing_place": [], "wrong_link": [], "orders_unread": [], "goods": [],
             "counts": NO_COUNTS}
    return event(**{**empty, **change})


class ShapeTests(unittest.TestCase):
    def setUp(self):
        self.workflow, self.nodes = json.loads(WORKFLOW.read_text(encoding="utf-8")), nodes_of(WORKFLOW)

    def test_switched_off_saves_nothing_and_holds_no_live_id(self):
        self.assertIs(self.workflow["active"], False)
        self.assertEqual(self.workflow["name"], "Auto-sync List - Daily Email")
        self.assertEqual(self.workflow["settings"], json.loads(TEMPLATE.read_text(encoding="utf-8"))["settings"])
        self.assertIsNone(self.workflow["staticData"])
        for node in self.workflow["nodes"]:
            self.assertFalse({"credentials", "webhookId"} & set(node), node["name"])
        self.assertEqual(self.nodes["Auto-sync List Webhook"]["parameters"]["path"], "REPLACE_WITH_AUTO_SYNC_LIST_WEBHOOK_PATH")
        self.assertEqual(self.nodes["Auto-sync List Webhook"]["parameters"]["authentication"], "headerAuth")

    def test_same_graph_as_the_reviewed_arap_alert(self):
        self.assertEqual({(NAMES.get(s, s), i, NAMES.get(t, t)) for s, i, t in edges_of(WORKFLOW)}, edges_of(TEMPLATE))
        other = nodes_of(TEMPLATE)
        for name, node in self.nodes.items():
            twin = other[NAMES.get(name, name)]
            self.assertEqual((node["type"], node["typeVersion"], node.get("onError")), (twin["type"], twin["typeVersion"], twin.get("onError")), name)
            self.assertNotEqual(node["id"], twin["id"])

    def test_only_an_email_that_was_really_sent_answers_200(self):
        """The job counts items as told on a 200, so a folded or refused email must not give one."""
        def condition(name):
            return self.nodes[name]["parameters"]["conditions"]["conditions"][0]["leftValue"]

        self.assertEqual(condition("Email Was Sent"), "={{ $json.outcome === 'sent' }}")
        self.assertEqual(condition("Email Send Failed"), "={{ $json.outcome === 'send_failed' }}")
        codes = {name: node["parameters"]["options"]["responseCode"] for name, node in self.nodes.items() if name.startswith("Respond")}
        self.assertEqual(codes, {"Respond Email Sent": 200, "Respond Email Failed": 502, "Respond Event Rejected": 400, "Respond Internal Error": 500})
        self.assertIn(("Email Was Sent", 0, "Respond Email Sent"), edges_of(WORKFLOW))
        self.assertEqual([edge for edge in edges_of(WORKFLOW) if edge[2] == "Respond Email Sent"], [("Email Was Sent", 0, "Respond Email Sent")])

    def test_the_code_mirrors_the_words_of_the_job(self):
        code = self.nodes[CODE_NODE]["parameters"]["jsCode"]
        for word in (job.EVENT_SCHEMA, job.EVENT_NAME, *job.SOURCE_STATES):
            self.assertIn("'%s'" % word, code)
        for state, reasons in (("old", job.OLD_REASONS), ("unknown", job.UNKNOWN_REASONS)):
            for reason in reasons:
                self.assertIn("%s: '%s'" % (reason, state), code)
        self.assertIn("const MAX_NAMED = %d;" % job.MAX_NAMED, code)
        for change in job.GOODS_CHANGES:
            self.assertIn("  %s: [" % change, code)
        for name in ("MAX_FEW", "MAX_PLACES", "MAX_SHOPS", "MAX_MISSING", "MAX_LINKS", "MAX_SPACE"):
            self.assertIn("const %s = %d;" % (name, getattr(job, name)), code)
        self.assertNotIn("headers", re.sub(r"//.*", "", code))

    def test_system_and_notes(self):
        self.assertEqual(self.nodes["Send List Email"]["parameters"]["workflowInputs"]["value"]["system"], SYSTEM)
        notes = self.nodes["Start Here"]["parameters"]["content"] + self.nodes["Setup"]["parameters"]["content"]
        for text in ("REPLACE_WITH_AUTO_SYNC_LIST_WEBHOOK_PATH", "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "XB Ops Alert Email", SYSTEM, "Who acts"):
            self.assertIn(text, notes)
        self.assertIn("### auto_sync_list_email.workflow.json", (ROOT / "n8n-workflows" / "README.md").read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code node")
class EmailTests(unittest.TestCase):
    def run_cases(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness, path = Path(tmp) / "harness.js", Path(tmp) / "cases.json"
            harness.write_text(HARNESS, encoding="utf-8")
            path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SENDER), str(path), SYSTEM],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def mail(self, body, title):
        """(report, lines, html) of an event that must become an email with this title."""
        (result,) = self.run_cases([body])
        made = result["out"][0]["json"]
        self.assertIs(made["valid"], True, made)
        self.assertIs(result["checked"]["valid"], True, result["checked"])
        self.assertEqual((made["report"]["title"], result["render_code"]), (title, ""))
        self.assertEqual(result["subject"], alert_subject(SYSTEM, title))
        message = email.message_from_bytes(base64.urlsafe_b64decode(result["raw"] + "=" * (-len(result["raw"]) % 4)), policy=email.policy.default)
        return made["report"], made["lines"], message.get_body(("html",)).get_content()

    def test_the_jobs_own_event_becomes_one_email_with_the_numbers_on_top(self):
        report, lines, html = self.mail(event(), "3 items in stock not on auto-sync")
        self.assertEqual([(tile["label"], tile["value"], tile.get("note")) for tile in report["kpis"]],
                         [("In stock, not on auto-sync", "3", "10 pieces"), ("In stock, not at that place in SiteGiant", "1", None),
                          ("No stock, not on auto-sync", "1", None), ("In SiteGiant, not in AutoCount", "2", None)])
        self.assertEqual(report["notes"][1], "Open: 1 switched off, 1 wrong link.")
        self.assertEqual([(s["heading"], s["rows"][0]["cells"]) for s in report["sections"]], [
            ("In stock, not on auto-sync", ["Fake Rain Jacket Blue, L (1 on consignment)", "JKT-1", "7", "HQ 5, SHOP 2"]),
            ("In stock, but switched off on the item card", ["Fake Gift Card", "OFF-1", "4", "HQ 4"]),
            ("New: no stock for the shops yet, not on auto-sync", ["Fake Cap", "ZERO-1"]),
            ("New: in SiteGiant, not in AutoCount", ["Shop GHOST-1", "GHOST-1"]),
            ("To correct in SiteGiant", ["Fake Gloves", "ADD-1", "Not in the warehouse of SHOP 3", "Add it there, if that shop sells it. Then send its stock"]),
            ("Items may be missing from this list today, and the places of the shops changed",
             ["Unicart+'s list of SiteGiant products was last written on 7 Dec 2026, before the newest item in AutoCount",
              "Refresh the SiteGiant products in Unicart+."])])
        self.assertEqual([row["cells"][0] for row in report["sections"][0]["rows"][1:]],
                         ["Fake Tent (consignment stock only)", "Fake GONE-1, BLUE, M (not in SiteGiant's list today)"])
        self.assertTrue(report["sections"][4]["intro"].startswith("As of 7 Dec 2026. Add the item to that warehouse in SiteGiant."))
        self.assertEqual([row["cells"] for row in report["sections"][4]["rows"][1:]], [
            ["Fake Gloves XL", "ADD-2", "Shopee: linked to ADD-1 (Fake Gloves), last order 8 Dec 2026", "Link it to this code. If both are the same goods, leave it"],
            ["Shop JKT-1", '" JKT-1"', "The code starts with a space. In AutoCount it is JKT-1", "Take out the space"]])
        self.assertEqual(report["sections"][5]["rows"][1]["cells"],
                         ["THIRD (THIRD store) is gone: its stock no longer counts", "If this is a mistake, correct the places in Unicart+."])
        for part in ("tick auto-sync", "Import each item into AutoCount", "sold out", "JKT-1", "switch it on there and save", "Take out the space"):
            self.assertIn(part, html)
        self.assertLess(html.index("10 pieces"), html.index("JKT-1"))
        self.assertEqual(lines[0], "- Fake Rain Jacket Blue, L (1 on consignment) | JKT-1 | 7 | HQ 5, SHOP 2")
        self.assertNotIn("FAKE-SECRET", json.dumps(report))

    def test_the_title_says_the_most_urgent_part(self):
        counts = NO_COUNTS
        self.mail(only(no_stock=EVENT["no_stock"], counts={**counts, "no_stock": 3}), "new items to set up")
        report, _, _ = self.mail(only(no_item=[{"code": "SET-1", "name": "", "kit": True}], counts={**counts, "no_item": 2}), "new items to set up")
        self.assertEqual(report["sections"][0]["rows"][0]["cells"], ["- (kit)", "SET-1"])
        report, _, _ = self.mail(only(switched_off=EVENT["switched_off"], switched_off_waiting=1, no_stock=EVENT["no_stock"],
                                      counts={**counts, "no_stock": 1, "switched_off": 5}), "2 items in stock switched off")
        self.assertEqual((report["next"], report["sections"][0]["intro"]), (
            "Auto Sync is off on the item card in AutoCount. If that is a mistake, switch it on there and save.",) * 2)

    def test_a_code_with_a_space_in_front_is_never_to_be_imported(self):
        rows = [EVENT["space_code"][0], {"code": " GHOST-9", "name": "", "kit": True, "item": None}]
        report, lines, html = self.mail(only(space_code=rows, counts={**NO_COUNTS, "no_item": 2}), "SiteGiant codes to correct")
        self.assertEqual([row["cells"] for row in report["sections"][0]["rows"]],
                         [["Shop JKT-1", '" JKT-1"', "The code starts with a space. In AutoCount it is JKT-1", "Take out the space"],
                          ["- (kit)", '" GHOST-9"', "The code starts with a space. Not in AutoCount without it either", "Take out the space"]])
        self.assertIn("Correct the code in SiteGiant", report["next"])
        for text in (json.dumps(report), "\n".join(lines), html):
            self.assertNotRegex(text, r"(?i)\bimport")

    def test_an_item_that_sitegiant_does_not_have_at_a_place(self):
        counts = {**NO_COUNTS, "missing_place": 41}
        report, _, html = self.mail(only(missing_place=EVENT["missing_place"], missing_place_waiting=8, counts=counts), "9 items in stock to add in SiteGiant")
        self.assertEqual(report["headline"], "9 items have stock at a place where SiteGiant does not have them, so that shop shows them as sold out.")
        self.assertEqual([tile["value"] for tile in report["kpis"]], ["0", "41", "0", "0"])
        self.assertIn("Never type a stock number in SiteGiant.", report["next"])
        self.assertEqual(report["sections"][0]["intro"], "As of 8 Dec 2026. " + report["next"])
        self.assertEqual(report["sections"][0]["rows"][1]["cells"][0], "+8 more not in a warehouse, in the next email")
        self.assertIn("Add it there", html)

    def test_a_wrong_link(self):
        report, _, _ = self.mail(only(wrong_link=EVENT["wrong_link"], counts={**NO_COUNTS, "wrong_link": 1}), "1 shop link to check in SiteGiant")
        self.assertIn("booked as the wrong item", report["headline"])
        self.assertIn("If both are the same goods, leave it.", report["next"])
        self.assertEqual(report["sections"][0]["rows"][0]["cells"][:2], ["Fake Gloves XL", "ADD-2"])

    def test_no_email_asks_for_a_stock_number_in_sitegiant(self):
        """INT-AUT546-13: the number comes from AutoCount."""
        code = nodes_of(WORKFLOW)[CODE_NODE]["parameters"]["jsCode"]
        self.assertEqual(re.findall(r"(?i)[^'.]*\b(?:type|enter|key in)\b[^'.]*", "".join(line for line in code.splitlines() if not line.startswith("//"))),
                         [" Never type a stock number in SiteGiant"])

    def test_order_lines_that_cannot_be_read_are_said(self):
        report, _, _ = self.mail(only(orders_unread=[""]), "order lines could not be read")
        self.assertEqual(report["sections"][0]["rows"][0]["cells"][0], "No order line could be read in the last days, so wrong links cannot be seen")
        report, _, _ = self.mail(event(orders_unread=["Lazada", "Shopee"]), "3 items in stock not on auto-sync")
        self.assertIn("No order line of Lazada could be read in the last days, so wrong links cannot be seen", [row["cells"][0] for row in report["sections"][5]["rows"]])

    def test_a_change_in_how_consignment_stock_counts_is_said(self):
        rows = [{"change": "table_empty", "code": ""}, {"change": "place_out", "code": "SHOP"}, {"change": "place_in", "code": "HQ"}]
        report, _, _ = self.mail(only(goods=rows), "the places of the shops changed")
        self.assertEqual([row["cells"][0] for row in report["sections"][0]["rows"]], [
            "AutoCount has no consignment stock today: items with consignment stock only look sold out here",
            "SHOP: consignment stock no longer counts there", "HQ: consignment stock counts there from now"])
        self.assertEqual(report["next"], "If that cannot be true, look at the consignment stock in AutoCount.")

    def test_a_number_without_a_tile_stands_in_the_small_print(self):
        report, _, _ = self.mail(event(source={**FRESH, "fell": 1000000, "places_unknown": 1000000}, counts={**EVENT["counts"], "switched_off": 1000000, "wrong_link": 1000000}),
                                 "3 items in stock not on auto-sync")
        self.assertTrue(report["notes"][1].endswith("Open: 1000000 switched off, 1000000 wrong links, 1000000 without a known warehouse."))

    def test_a_changed_place_alone_is_an_email_and_says_nothing_about_missing_items(self):
        report, _, _ = self.mail(only(places_gone=EVENT["places_gone"], places_new=[{"code": "NEW", "name": ""}]), "the places of the shops changed")
        self.assertEqual([(s["heading"], [row["cells"][0] for row in s["rows"]]) for s in report["sections"]], [
            ("The places of the shops changed", ["THIRD (THIRD store) is gone: its stock no longer counts", "NEW is new: its stock counts from now"])])
        self.assertNotIn("may be missing", json.dumps(report))

    def test_every_reason_that_the_list_cannot_know_is_said_in_words(self):
        fell = {**FRESH, "fell": 17}
        for source, words in (
                ({**FRESH, "state": "unknown", "reasons": ["no_write_time"], "written_at": None}, ["Nobody can tell when"]),
                ({**FRESH, "state": "old", "reasons": ["older_than_limit"], "written_at": "2026-11-01T09:00"}, ["was last written on 1 Nov 2026"]),
                ({**fell, "state": "unknown", "reasons": ["list_fell"]}, ["has 17 products fewer than before (now 900)"]),
                ({**fell, "state": "unknown", "reasons": ["list_empty"], "linked": 0}, ["is empty today"]),
                ({**FRESH, "state": "unknown", "reasons": ["products_missing"], "without_product": 40, "rose": 15},
                 ["has no product for 15 more items than before (now 40)"]),
                ({**FRESH, "state": "unknown", "reasons": ["no_warehouses"], "places_unknown": 12}, ["For 12 items in stock nobody can tell which warehouses"]),
                ({**fell, "state": "unknown", "reasons": ["older_than_newest_item", "list_fell"]}, ["17 products fewer", "before the newest item"])):
            with self.subTest(source["reasons"]):
                report, _, _ = self.mail(only(source=source), "please refresh the SiteGiant products")
                self.assertIn("cannot say", report["headline"])
                rows = report["sections"][0]["rows"]
                self.assertEqual(len(rows), len(words))
                for row, word in zip(rows, words):
                    self.assertIn(word, row["cells"][0])
                # An empty list gives 0 for these two, and that would read as "nothing missing".
                self.assertEqual([tile["value"] for tile in report["kpis"][1:]], ["?", "?"] if source["linked"] == 0 else ["0", "0"])

    def test_the_list_is_said_to_be_short_of_something_in_every_email_of_such_a_day(self):
        (result,) = self.run_cases([event()])
        self.assertIn("may be missing", json.dumps(result["out"]))
        (result,) = self.run_cases([event(source=FRESH, places_gone=[], goods=[])])
        self.assertNotIn("may be missing", json.dumps(result["out"]))

    def test_a_small_fall_is_a_line_in_the_small_print(self):
        report, _, _ = self.mail(event(source={**FRESH, "fell": 1}, places_gone=[], goods=[]), "3 items in stock not on auto-sync")
        self.assertIn("has 1 product fewer than before (now 900).", report["notes"][1])
        self.assertNotIn("may be missing", json.dumps(report))

    def test_full_tables_with_long_names_fit_the_sender(self):
        name, code = "W" * 200, "C" * 200
        full = {"code": code, "name": name, "pieces": 9999999.5, "consigned": 9999999, "where": name, "linked": False}
        body = event(in_stock=[full] * 20, in_stock_waiting=5, in_stock_told=75, switched_off=[{**full, "consigned": 9999999.5}] * 10, switched_off_waiting=80,
                     no_stock=[{"code": code, "name": name}] * 20, no_stock_more=80, no_item=[{"code": code, "name": name, "kit": True}] * 20, no_item_more=30,
                     space_code=[{"code": " " + code[1:], "name": name, "kit": True, "item": code}] * 4, space_code_more=30,
                     missing_place=[full] * 12, missing_place_waiting=88, wrong_link=[{"channel": name, "code": code, "name": name, "linked_code": code,
                                                                                       "linked_name": name, "last_order": "2026-12-08"}] * 5, wrong_link_waiting=95,
                     orders_unread=[name] * 3, goods=[{"change": "place_out", "code": code}] * 5, goods_more=30,
                     places_gone=[{"code": code, "name": name}] * 5, places_new=[{"code": code, "name": name}] * 5, places_more=30,
                     source={"state": "unknown", "reasons": ["no_write_time", "list_fell", "products_missing", "no_warehouses"], "written_at": None,
                             "linked": 900000, "fell": 1000000, "without_product": 1000000, "rose": 1000000, "places_unknown": 1000000},
                     counts={"in_stock": 100, "no_stock": 100, "no_item": 100, "switched_off": 100, "missing_place": 100, "wrong_link": 100, "pieces": 900})
        report, lines, _ = self.mail(body, "100 items in stock not on auto-sync")
        self.assertEqual([len(section["rows"]) for section in report["sections"]], [22, 11, 21, 21, 24, 24])
        self.assertEqual(len(lines), 30)
        # What a full table leaves out is still said.
        self.assertEqual([section["rows"][-1]["cells"][0] for section in report["sections"][:5]],
                         ["+75 told in the last days, still open", "+80 more, in the next email", "+80 more", "+30 more", "+30 more codes with a space"])
        self.assertEqual([row["cells"][0] for row in report["sections"][4]["rows"][-3:-1]],
                         ["+88 more not in a warehouse, in the next email", "+95 more wrong links, in the next email"])
        self.assertEqual([row["cells"][0] for row in report["sections"][5]["rows"][17:24:6]],
                         ["30 more places changed", "30 more places changed for consignment stock"])

    def test_names_from_autocount_cannot_stop_the_email(self):
        names = ["Caf\u00e9 \u201cJacket\u201d \u2013 \u96e8\u8863", "HEALTH Bar ENERGYGRID", "<b>Bold</b> & co", "\u96e8\u8863"]
        body = event(in_stock=[{"code": "JKT-%d" % n, "name": name, "pieces": 1, "consigned": 0, "where": "HQ 1", "linked": True} for n, name in enumerate(names)],
                     counts={**EVENT["counts"], "in_stock": 4, "pieces": 4})
        report, _, html = self.mail(body, "4 items in stock not on auto-sync")
        self.assertEqual([row["cells"][0] for row in report["sections"][0]["rows"]], ['Cafe "Jacket" -', "Health Bar Energygrid", "<b>Bold</b> & co", "-"])
        self.assertNotIn("<b>Bold</b>", html)

    def test_the_small_print_promises_a_repeat_only_for_what_is_repeated(self):
        report, _, _ = self.mail(event(), "3 items in stock not on auto-sync")
        self.assertIn("An item in stock that is still not on auto-sync is told again after a week.", report["notes"][0])

    def test_two_runs_of_one_day_are_two_emails(self):
        first, second = self.run_cases([event(), event(run_id="f" * 32)])
        self.assertNotEqual(first["out"][0]["json"]["key"], second["out"][0]["json"]["key"])

    def test_everything_outside_the_contract_is_refused(self):
        def row(part, **change):
            body = event()
            body[part][0].update(change)
            return body

        source, counts = EVENT["source"], EVENT["counts"]
        cases = {
            "AUTO_SYNC_KEYS": [None, [], "text", {}, event(extra=1), {k: v for k, v in EVENT.items() if k != "source"}],
            "AUTO_SYNC_SCHEMA": [event(schema="xb.ac2.auto_sync_list_email.v2"), event(event="other")],
            "AUTO_SYNC_RUN_ID": [event(run_id="x"), event(run_id=None)],
            "AUTO_SYNC_DAY": [event(list_of="8 Dec"), event(list_of="2026-13-01"), event(list_of=20261208)],
            "AUTO_SYNC_COUNTS": [event(counts={**counts, "in_stock": -1}), event(counts={**counts, "in_stock": "1"}), event(counts={"in_stock": 1}),
                                 event(in_stock_told=1), event(in_stock_waiting=None), event(no_stock_more=5), event(no_item_more=5),
                                 event(switched_off_waiting=1), event(space_code_more=1), event(places_more=1), event(places_more=-1), event(counts={**counts, "switched_off": None}),
                                 event(counts={k: v for k, v in counts.items() if k != "switched_off"}),
                                 event(counts={**counts, "pieces": "7"}), event(missing_place_waiting=1), event(wrong_link_waiting=1), event(goods_more=1),
                                 event(counts={**counts, "missing_place": None}), event(counts={**counts, "wrong_link": 0})],
            "AUTO_SYNC_SOURCE": [event(source={**source, "state": "fresh"}), event(source={**source, "reasons": []}), event(source={**source, "reasons": ["x"]}),
                                 event(source={**source, "state": "stale"}), event(source={**source, "written_at": "yesterday"}),
                                 event(source={**source, "written_at": None}), event(source={**source, "path": "C:\\x"}),
                                 event(source={**source, "state": "unknown"}), event(source={**source, "reasons": ["constructor"]}), event(source={**source, "linked": 0}),
                                 event(source={**source, "reasons": source["reasons"] * 2}), event(source={**source, "fell": -1}),
                                 event(source={**source, "state": "unknown", "reasons": ["list_fell"]}), event(source={**source, "state": "unknown", "reasons": ["list_empty"]}),
                                 event(source={**source, "state": "unknown", "reasons": ["products_missing"]}), event(source={**source, "rose": 1}),
                                 event(source={**source, "without_product": -1}), event(source={k: v for k, v in source.items() if k != "rose"}),
                                 event(source={**source, "state": "unknown", "reasons": ["no_write_time"]}),
                                 event(source={**source, "state": "unknown", "reasons": ["no_warehouses"]}), event(source={**source, "places_unknown": None})],
            "AUTO_SYNC_ROWS": [row("in_stock", pieces=0), row("in_stock", pieces="7"), row("in_stock", name=""), row("in_stock", where="W" * 201),
                               row("in_stock", price=5), row("in_stock", linked="yes"), row("no_stock", code=" "), row("no_item", kit="T"), row("no_item", name=None),
                               event(no_item=["GHOST-1"]), event(no_item="GHOST-1"), event(in_stock=[EVENT["in_stock"][0]] * 21),
                               row("in_stock", consigned=8), row("in_stock", consigned=None), row("switched_off", pieces=0), row("switched_off", price=5),
                               row("space_code", item=""), row("space_code", item=False), row("places_gone", name=None), row("places_gone", code=""),
                               event(places_new=EVENT["places_gone"] * 6), event(space_code=EVENT["space_code"] * 5),
                               row("missing_place", pieces=0), row("missing_place", price=5), event(missing_place=EVENT["missing_place"] * 13),
                               row("wrong_link", last_order="8 Dec"), row("wrong_link", linked_name=""), row("wrong_link", order="1"),
                               event(wrong_link=EVENT["wrong_link"] * 6), event(orders_unread=[None]), event(orders_unread="Shopee"), event(orders_unread=["x"] * 4),
                               event(goods=[{"change": "other", "code": ""}]), event(goods=[{"change": "place_out", "code": ""}]),
                               event(goods=[{"change": "table_empty", "code": "HQ"}]), event(goods=EVENT["goods"] * 6),
                               event(switched_off=EVENT["switched_off"] * 11)],
            "AUTO_SYNC_NOTHING": [only()],
        }
        for reason, bodies in cases.items():
            for number, result in enumerate(self.run_cases(bodies)):
                with self.subTest(reason=reason, number=number):
                    self.assertEqual(result["out"], [{"json": {"valid": False, "reason": reason}}])


if __name__ == "__main__":
    unittest.main()
