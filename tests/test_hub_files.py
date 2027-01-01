"""Offline tests for the Hub's menu entry "Inputs" and its page "Monthly files" (dashboards/hub/hub_inputs.js, #292 and #520): the strict
reader and the line on Home with Node, and the page itself with headless Chrome at 1280 and 375 px. How files are sent is tested in test_hub_import.py. Made-up files only; no network, no
Google Drive. A missing Node or Chrome fails the tests."""

import copy
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "dashboards" / "hub"
LIST = json.loads((ROOT / "tests" / "fixtures" / "hub_month_files.fake.fixture").read_text(encoding="utf-8"))
NOW = "2027-02-05T10:41:00+08:00"
BEFORE, SEEN = "2027-02-05T01:00:00.480Z", "2027-02-05T09:00:00+08:00"        # one moment, before the list was written at 10:20: as Google Drive has it, and as the server PC writes it
SEP, OCT, SHORT = "Income.released.sg.20260901_20260930.xlsx", "Income.released.sg.20261001_20261031.xlsx", "Income.released.sg...._....xlsx"      # made up, in the way of Shopee's names; SHORT: as the server PC writes both
HAVE, WEEK, OTHER = "You already have this one. You can delete it.", "Only one week of October. Download the whole month.", "Not a file from this list."
STAYS = "If this stays, tell the owner."
UNSURE = ("Cannot be told", "The list does not say for sure which file this is. Keep it until the server PC has looked again. " + STAYS)
GONE = ("Not found in the folder", "This file is not in the folder any more. It leaves the list at the next look.")
CHANGED = ("Arrived, being checked", "This file has changed since the server PC looked at it, so it is checked again. " + STAYS)
UNREAD = ("Cannot be told", "The upload folder has not been read yet, so keep this file.")
WRONG = "export (2).csv has days of December and January. You can delete it."
TODO = ("missing", "wrong_file", "days_missing", "cannot_read", "does_not_add_up")
WORDS = {"not_yet": "Not yet, from 3 Mar", "missing": "Missing", "left_out": "Left out on purpose", "wrong_file": "Wrong file", "days_missing": "Days missing: 30 and 31 Jan",
         "waits": "In, waits for the Shopee income statement", "new_line": "In, not checked: new kind of line", "cannot_read": "In, cannot be read", "does_not_add_up": "Does not add up: 12 Jan", "checked": "In, checked", "not_checked": "In, not checked"}
SAYS = {"not_yet": "Nothing to do yet", "missing": "Choose 1 to 31 Jan 2027", "left_out": "Nothing to do", "wrong_file": "Choose 1 to 31 Jan 2027", "days_missing": "Download the whole month again. Choose 1 to 31 Jan 2027",
        "waits": "Nothing to do here", "new_line": "Nothing to do for you. It is looked into", "cannot_read": "Download it again. Choose 1 to 31 Jan 2027",
        "does_not_add_up": "Download it again. Choose 1 to 31 Jan 2027", "checked": "Nothing to do", "not_checked": "Nothing to do. The next look tries again. If this stays, tell the owner."}


def js(code, x=None):
    driver = "const I = require(process.argv[1]), H = require(process.argv[2]), P = require(process.argv[3]), x = JSON.parse(require('fs').readFileSync(0, 'utf8')); const out = (() => {" + code + "})(); process.stdout.write(JSON.stringify(out === undefined ? null : out));"
    p = subprocess.run(["node", "-e", driver, *(str(HUB / n) for n in ("hub_inputs.js", "hub_metrics.js", "hub_picks.js"))], input=json.dumps(x), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


def drive(title, no="", created=BEFORE, changed=BEFORE):
    """A file as Google Drive has it now. no: which made-up file it is; without it, one that no list knows."""
    return {"id": "MADE-UP-" + (no or "NEW-" + title), "title": title, "createdTime": created, "modifiedTime": changed}


def loose(name, no, code, words, changed=SEEN, reason="made_up"):
    """A file as the server PC saw it. no "": the PC has no id of it yet."""
    return {"name": name, "code": code, "reason": reason, "words": words, "id": no and "MADE-UP-" + no, "changed": no and changed}


def changed(change):
    d = copy.deepcopy(LIST)
    change(d)
    return d


def with_status(*codes, month="2027-01"):
    """One month, each file in the status given."""
    def change(d):
        d["months"] = [m for m in d["months"] if m["month"] == "2027-01"]
        d["months"][0]["month"], d["loose"] = month, []
        for i, (f, code) in enumerate(zip(d["months"][0]["files"], codes)):
            shopee = f["platform"] == "Shopee"
            for key in ("id", "changed"):
                f.pop(key, None)
            f.update(status=code, words=WORDS[code], why="", file="" if code in ("missing", "not_yet", "left_out") else "made-up.xlsx", choose="", path="", address="")
            if code in TODO:
                f.update(choose="1 to 31 Jan 2027", path="My Balance, Export", address="https://seller.shopee.sg/portal/finance/income?a=1" if shopee else "https://sellercenter.lazada.sg/")
            if code == "wrong_file":
                f.update(why="made-up.xlsx has days of December.", id=f"MADE-UP-WRONG-{i}", changed=SEEN)
    return changed(change)


class TheMenu(unittest.TestCase):
    def test_both_pages_have_an_address_and_the_old_one_of_the_sales_targets_still_opens_them(self):
        r = js("return { subs: I.SUBS, of: ['#inputs', '#inputs-files', '#inputs-targets', '#sales-targets', '#inputs-nonsense', '#sales-net', '#sales', '#home', '', '#inputsx', '#sales-targets-x'].map(I.subOf) };")
        self.assertEqual(r["subs"], [["files", "Monthly files"], ["targets", "Sales targets"]])
        self.assertEqual(r["of"], ["files", "files", "targets", "targets", "files", "", "", "", "", "", ""])

    def test_the_line_on_home_opens_the_page(self):
        r = js("const a = I.alert(I.read(x.list), x.now, 'now'), t = H.homeAttention([a]); return { a, item: t.items[0], to: P.OPENS[a.page] };", {"list": LIST, "now": NOW})
        self.assertEqual(r["a"]["title"], "3 files for January 2027 are missing", "the wrong file is one: the right one is not there")
        self.assertEqual(r["a"]["detail"], "Shopee income statement, PDF; Lazada income, CSV; Lazada balance list, Excel.")
        self.assertEqual((r["item"]["open"], r["to"]), ("Open Monthly files", {"page": "inputs", "sub": "files"}))
        self.assertEqual(r["item"]["ask"], "Which monthly files are missing, and what waits for them?")
        self.assertNotIn("export (2).csv", json.dumps(r["a"]), "no file name on Home")
        self.assertTrue(r["a"]["how"].endswith("This line shows while a file is missing or has to be downloaded again, and when the list is old, does not have a finished month, or has a status that is not known."), r["a"]["how"])

    def test_home_has_no_line_when_everything_is_in_or_nothing_is_asked(self):
        for codes in (["checked"] * 5, ["checked"] * 4 + ["left_out"], ["not_yet"] * 5, ["waits", "waits", "new_line", "checked", "checked"]):
            self.assertIsNone(js("return I.alert(I.read(x.list), x.now, 'now');", {"list": with_status(*codes), "now": NOW}), codes)

    def test_the_line_says_what_there_is_to_do(self):
        ask = lambda d: js("return I.alert(I.read(x.list), x.now, 'now');", {"list": d, "now": NOW})
        self.assertEqual(ask(with_status("missing", *["checked"] * 4))["title"], "1 file for January 2027 is missing")
        self.assertEqual(ask(with_status("cannot_read", *["checked"] * 4))["title"], "1 file for January 2027 has to be downloaded again")
        self.assertEqual(ask(with_status("days_missing", "does_not_add_up", *["checked"] * 3))["title"], "2 files for January 2027 have to be downloaded again")
        self.assertEqual(ask(with_status("days_missing", "missing", *["checked"] * 3))["title"], "2 files for January 2027 are missing or have to be downloaded again")
        two = with_status("missing", *["checked"] * 4)
        two["months"].append(copy.deepcopy(with_status("missing", "missing", *["checked"] * 3, month="2026-12")["months"][0]))
        self.assertEqual(ask(two)["title"], "3 monthly files are missing: 2 for December 2026 and 1 for January 2027")
        two["looked_at"] = "2027-02-05T07:00:00+08:00"
        self.assertIn(" The server PC last looked today at 7:00 am. New files wait until it is on again.", ask(two)["detail"], "an old list says how old it is")

    def test_a_page_with_figures_of_the_month_names_what_waits_and_leads_here(self):
        r = js("const l = I.read(x.list), e = (t) => '[' + t + ']'; return ['2027-01', '2026-12', '2027-02', '2020-01'].map((m) => I.waitsHtml(l, m, e, x.now));", {"list": LIST, "now": NOW})
        self.assertIn("Waiting for 3 files for January 2027:", r[0])
        self.assertIn("[Lazada's fees for each order] ([Lazada income, CSV])", r[0], "every word of the list goes through esc")
        self.assertIn('data-go="inputs" data-go-sub="files"', r[0])
        self.assertEqual(r[1:], ["", "", ""], "all in, not asked yet, not on the list")

    def test_a_report_without_a_sales_target_leads_to_where_it_is_typed(self):
        pace = lambda *cells: [{"key": "sales", "rows": [{"cells": ["No target typed yet"]}]}, {"key": "pace", "rows": [{"cells": [c]} for c in cells]}]
        r = js("return x.map(I.targetHtml);", [pace("Actual S$5", "No target typed yet for MG store."), pace("Not shown: no target typed for Shopee in Jul 2027."), pace("Actual S$5"), pace("No target shown: the Sales targets are not loaded")])
        self.assertTrue(all('data-go="inputs" data-go-sub="targets">Open Sales targets<' in h for h in r[:2]))
        self.assertEqual(r[2:], ["", ""], "not while they are still loading")


class TheReader(unittest.TestCase):
    def codes(self, lists):
        return js("return x.map((l) => { try { I.read(l); return 'read'; } catch (e) { return e.code || String(e); } });", lists)

    def test_a_newer_form_is_newer(self):
        self.assertEqual(self.codes([LIST] + [changed(lambda d: d.update(schema=f"xb.marketplace_files.v{n}")) for n in (2, 11)]), ["read", "files_newer", "files_newer"])

    def test_a_list_that_contradicts_itself_is_refused(self):
        def bad(month, row, **new):
            return changed(lambda d: d["months"][month]["files"][row].update(new))
        lists = {"checked without a file": bad(0, 0, file=""), "waits without a file": bad(4, 1, file=""), "missing with a file": bad(4, 0, file="a.pdf"), "not yet with a file": bad(5, 0, file="a.pdf"), "left out with a file": bad(1, 4, file="a.pdf"),
                 "missing, but In, checked": bad(4, 0, words="In, checked"), "waits, but In, checked": bad(4, 1, words="In, checked"), "missing, but In, waits": bad(4, 0, words="In, waits for something"), "checked, but Missing": bad(0, 0, words="Missing"),
                 "a month after the running one": changed(lambda d: d["months"][5].update(month="2027-03")), "a day that there is not": changed(lambda d: d.update(looked_at="2027-02-30T10:20:00+08:00"))}
        self.assertEqual(dict(zip(lists, self.codes(list(lists.values())))), dict.fromkeys(lists, "files_shape"))

    def test_a_list_that_names_one_file_of_google_drive_twice_is_refused(self):
        a = loose("a.csv", "A", "have_it", HAVE)
        row = {"id": "MADE-UP-A", "changed": SEEN}
        lists = {"two in the folder": changed(lambda d: d.update(loose=[a, loose("b.csv", "A", "less", "Fewer days.")])), "the same line twice": changed(lambda d: d.update(loose=[a, a])),
                 "the wrong file of a row": changed(lambda d: (d.update(loose=[a]), d["months"][4]["files"][3].update(row))), "two rows": changed(lambda d: [d["months"][m]["files"][0].update(row) for m in (0, 1)])}
        self.assertEqual(dict(zip(lists, self.codes(list(lists.values())))), dict.fromkeys(lists, "files_shape"))
        said = js("try { I.read(x); } catch (e) { return e.message; }", lists["two in the folder"])
        self.assertNotIn("MADE-UP", said, "the id is private")
        self.assertEqual(self.codes([changed(lambda d: d.update(loose=[loose("a.csv", "", "arriving", ""), loose("b.csv", "", "arriving", "")]))]), ["read"], "two that have no id yet")

    def test_every_status_and_code_of_the_page_can_be_written(self):
        """The job's table: each key of STATUS and of LOOSE, as list-form.md says it, is read as itself."""
        r = js("return [Object.keys(I.STATUS), Object.keys(I.LOOSE)];")
        self.assertEqual(r[0], [*WORDS, "?"])
        self.assertEqual(self.codes([with_status(*[c] * 5) for c in WORDS]), ["read"] * len(WORDS))
        d = changed(lambda d: d.update(loose=[loose(c + ".csv", c, c, "Made-up words.") for c in r[1]]))
        self.assertEqual(js("return I.read(x).loose.map((l) => l.code);", d), r[1])

    def test_anything_else_that_is_not_right_is_refused_whole(self):
        wrong = [None, [], {}, "x", 5]
        def spoil(change):
            wrong.append(changed(change))
        for key in ("schema", "looked_at", "folder", "months", "loose", "takes", "not_readable"):
            spoil(lambda d: d.pop(key))
        for bad in ("xb.marketplace_files", "xb.marketplace_files.v", "xb.marketplace_files.v0", "other.v1", 1):
            spoil(lambda d: d.update(schema=bad))
        for bad in ("", "yesterday", "2027-02-05", "2027-02-05T10:20:00Z", "2027-13-45T10:20:00+08:00", 1):
            spoil(lambda d: d.update(looked_at=bad))
        for key in ("id", "name", "link"):
            spoil(lambda d: d["folder"].pop(key))
        spoil(lambda d: d.update(months=[]))
        spoil(lambda d: d["months"][0].update(month="2026-13"))
        spoil(lambda d: d["months"][1].update(month="2026-09"))      # the same month twice
        spoil(lambda d: d["months"][0].update(files=[]))
        spoil(lambda d: d["months"][0]["files"][1].update(kind="shopee_statement"))   # the same kind twice
        spoil(lambda d: d["months"][0]["files"][0].update(platform="Other shop"))
        for key in ("kind", "name", "platform", "status", "words", "why", "choose", "address", "path", "waits", "file", "sha256"):
            spoil(lambda d: d["months"][4]["files"][0].pop(key))
        for key in ("words", "choose", "path", "waits"):              # a file to download needs its days and its menu path
            spoil(lambda d: d["months"][4]["files"][0].update({key: " "}))
        for key in ("why", "file"):                                   # a wrong file is named, with the reason
            spoil(lambda d: d["months"][4]["files"][3].update({key: ""}))
        for line in (lambda d: d["loose"][0], lambda d: d["months"][4]["files"][3]):      # which file it is: a key that is not there is a mistake
            for key in ("id", "changed"):
                spoil(lambda d: line(d).pop(key))
            for bad in ("", "2027-02-05T09:00+08:00", "2027-02-05T01:00:00Z", "2027-02-30T09:00:00+08:00", 5):
                spoil(lambda d: line(d).update(changed=bad))
        for bad in ([""], ["AB" * 32], ["ab"], "ab" * 32, [5]):
            spoil(lambda d: d["months"][0]["files"][0].update(sha256=bad))
        for bad in ({"endings": []}, {"endings": [".csv"]}, {"most_bytes": 0}, {"most_bytes": "25"}):
            spoil(lambda d: d["takes"].update(bad))
        good = {"have": 1, "of": 2, "sha256": "ab" * 32}
        for bad in (None, {**good, "have": 3}, {**good, "have": 0}, {**good, "of": "2"}, {**good, "sha256": "ab"}):
            spoil(lambda d: d["loose"][0].update(parts=bad))
        self.assertEqual(self.codes([changed(lambda d: d["loose"][0].update(parts=good))]), ["read"])
        for key in ("platform", "name", "code", "reason", "words"):
            spoil(lambda d: d.update(not_readable=[{k: "x" for k in ("platform", "name", "code", "reason", "words") if k != key}]))
        spoil(lambda d: d["loose"][0].pop("reason"))
        spoil(lambda d: d["loose"][0].pop("words"))
        spoil(lambda d: d["loose"][0].update(name=7))
        self.assertEqual(self.codes(wrong), ["files_shape"] * len(wrong))

    def test_only_three_addresses_open(self):
        good = [("https://seller.shopee.sg/portal/finance/income?dateStart=2027-01-01&dateEnd=2027-01-31", "Shopee"), ("https://sellercenter.lazada.sg/", "Lazada"), ("https://sellercenter.lazada.sg", "Lazada"),
                ("https://drive.google.com/drive/folders/abc_-1", "Drive")]
        bad = [("http://seller.shopee.sg/", "Shopee"), ("https://seller.shopee.sg.example.com/", "Shopee"), ("https://seller.shopee.sg@example.com/", "Shopee"), ("https://seller.shopee.sg:8443/", "Shopee"), ("https://example.com/seller.shopee.sg", "Shopee"),
               ("https://sellercenter.lazada.sg/", "Shopee"), ("https://drive.google.com/", "Lazada"), ("javascript:alert(1)", "Drive"), ("https://drive.google.com/\"onclick=", "Drive"), (" https://drive.google.com/", "Drive"), ("//drive.google.com/", "Drive"),
               ("https://DRIVE.google.com/", "Drive"), ("https://drive.google.com\\@example.com/", "Drive"), ("", "Drive"), ("https://drive.google.com/", "toString"), ("https://docs.google.com/", "Drive")]
        r = js("return { hosts: I.HOSTS, good: x.good.map((a) => I.opens(a[0], a[1])), bad: x.bad.map((a) => I.opens(a[0], a[1])) };", {"good": good, "bad": bad})
        self.assertEqual(sorted(r["hosts"].values()), ["drive.google.com", "seller.shopee.sg", "sellercenter.lazada.sg"])
        self.assertEqual(r["good"], [a for a, _ in good])
        self.assertEqual(r["bad"], [""] * len(bad))


# ---- The page itself. A made-up Google Drive: what the server PC wrote (list), and what is in the upload folder now (files).
PAGE = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --surface: #fff; --bg: #eee; --sunk: #ddd; --ink: #000; --muted: #666; --line: #ccc; --line-strong: #888; --accent: #00f; --accent-soft: #eef; --ok: #060; --ok-soft: #dfd;
  --warn: #850; --warn-soft: #fec; --crit: #b00; --crit-soft: #fdd; --action: #333; --on-action: #fff; --radius: 10px; --radius-control: 0; } * { box-sizing: border-box; } body { margin: 0; padding: 0 16px; font: 15px/1.55 Arial, sans-serif; } button { padding: 6px 12px; }
  table { width: 100%%; border-collapse: collapse; } td, th { text-align: left; padding: 7px 10px; } .pill { display: inline-flex; gap: 6px; padding: 2px 8px; white-space: nowrap; } section.panel { padding: 16px; display: grid; gap: 12px; }
%(css)s</style><div id="view"></div><script>%(js)s</script><script>
const I = window.XBHubInputs, x = %(x)s;
(async () => {
  const out = window.__xbt_result = {}, view = document.getElementById("view"), tick = () => new Promise((r) => setTimeout(r, 5)), errors = [];
  while (innerWidth + "px" !== frameElement.style.width) await tick();
  addEventListener("error", (e) => errors.push(e.message)); addEventListener("unhandledrejection", (e) => errors.push(String(e.reason && e.reason.stack || JSON.stringify(e.reason))));
  const world = { list: x.list, files: x.files || [], now: x.now, link: x.link || "", wrong: x.wrong || {}, asked: [], sent: [], on: "page", drawn: 0, changed: 0, limits: [], held: false, hold: (f) => f() }, held = async (p) => { world.held = true; await p; world.held = false; }, never = () => held(new Promise(() => {}));
  // The page's clock is made up: its steps pass at once, also while the browser still reads a picked file. So each step of a wait gives the browser real time too, and the wait ends with an error.
  const port = new MessageChannel(), breathe = () => new Promise((r) => { port.port1.onmessage = r; port.port2.postMessage(0); });
  const until = async (what, ready) => { for (let n = 0; !ready(); n++) { if (n === 1000) throw new Error("waited too long until " + what); await tick(); for (let i = 0; i < 200; i++) await breathe(); } };
  let sender; const makeSender = window.XBHubImport.make; window.XBHubImport.make = (env) => sender = makeSender(env);
  const read = () => { if (world.wrong.status) return { status: world.wrong.status, text: "Made-up reason.", ref: "HUB-MADE-UP", link: world.link }; if (!world.list) return { status: "absent", link: world.link };
    try { return { status: "ready", list: I.read(world.list), link: world.link }; } catch (e) { return e.code === "files_newer" ? { status: "newer", link: world.link } : { status: "failed", text: "Made-up reason.", ref: "HUB-MADE-UP", link: world.link }; } };
  let source = { ...read(), at: x.at || x.now }, drawn = () => {}, minute = () => {};
  const setEvery = window.setInterval; window.setInterval = (f, ms) => { if (ms === 60000) { minute = f; return 0; } return setEvery(f, ms); };   // the test's clock runs by hand
  const setLate = window.setTimeout; window.setTimeout = (f, ms, ...a) => ms > 5000 ? -world.limits.push(f) + 0 * (out.limit = ms) : setLate(f, ms, ...a); const over = async () => { world.limits.splice(0).forEach((f) => f()); await settle(); };
  const draw = () => { world.drawn += 1; view.innerHTML = page.html(); drawn(); };
  const page = I.make({ esc: (t) => String(t).replace(/[&<>"]/g, (c) => "&#" + c.charCodeAt(0) + ";"), now: () => world.now, draw: () => world.hold(draw), how: (n) => '<details class="how"><summary>How</summary>' + n.length + "</details>", source: () => source, onScreen: () => world.on,
    again: async (still) => { world.asked.push("list"); await tick(); if (world.wrong.hang === "list") await never(); if (world.wrong.late) { await world.wrong.late; if (!still()) return; } if (world.wrong.again) throw { code: "network" }; source = { ...read(), at: world.now }; }, changed: () => { world.changed += 1; },
    folders: async (name) => { world.asked.push("folder " + name); await tick(); if (world.wrong.hang === "folder") await never(); if (world.wrong.folder) throw { code: world.wrong.folder }; return world.wrong.unseen ? [{ id: "ANOTHER" }] : [{ id: "ANOTHER" }, { id: "FOLDER-MADE-UP" }]; },
    files: async (id, token) => { world.asked.push("files " + id); await tick(); if (world.wrong.hang === "files") await never(); if (world.wrong.files) throw { code: world.wrong.files }; const l = await world.files; return x.pages ? x.pages[+token || 0] : { files: l, next: "" }; },
    create: async (input) => { world.sent.push(input); await tick(); if (world.wrong.create) throw { code: world.wrong.create }; if (world.wrong.slow) await held(world.wrong.slow); const at = new Date(world.now).toISOString(), id = "MADE-UP-SENT-" + world.sent.length; world.files = world.files.concat({ id, title: input.title, createdTime: at, modifiedTime: at }); return { id, title: input.title }; }, cause: (e) => e.code === "folder_missing" ? "access" : "other" });
  const words = (e) => (e ? e.innerText : "").replace(/\\s+/g, " ").trim(), all = (q, e) => [...(e || view).querySelectorAll(q)], settle = async () => { for (let i = 0; i < 12; i++) await tick(); };
  const press = async (act, i) => { const b = all('[data-in="' + act + '"]')[i || 0]; if (!b) throw new Error("no button " + act); b.click(); await settle(); };
  addEventListener("focusin", (e) => { world.focus = words(e.target) + "|" + (e.target.getAttribute("data-inmonth") || ""); });     // the two frames take the focus from each other
  const pointer = (type, e, buttons) => e.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, buttons, pointerId: 1 }));
  const click = async (b) => { pointer("pointerup", b, 0); if (b.isConnected) b.click(); await settle(); }, find = (t) => all("button, a.in-btn").find((b) => words(b) === t);
  const pause = (ms) => new Promise((r) => setTimeout(r, ms)), comeBack = async () => { dispatchEvent(new Event("focus")); await pause(150); await settle(); }, tapped = async (b) => { pointer("pointerup", b, 0); await settle(); const same = b.isConnected; if (same) b.click(); await settle(); return same; }, later = async (now) => { world.now = now; minute(); await settle(); };
  const pick = async (...files) => { const box = document.querySelector("body > input[type=file]"), t = new DataTransfer(); files.forEach(([name, text, saved]) => t.items.add(new File([text], name, { lastModified: Date.parse(saved || x.now) }))); box.files = t.files; world.held = false; box.dispatchEvent(new Event("change")); await until("Google Drive keeps the press waiting, or it is done", () => world.held || done()); };
  // Every picked file has its end, and the look into the folder that follows is over.
  const done = () => !sender.sends() && !all('[data-in="look"][aria-disabled]').length, worked = () => until("every picked file is sent or refused", done);
  const mine = () => all("[data-insent] li").map((l) => [words(l.querySelector(".pill")), l.querySelector(".pill").className.replace("pill ", ""), words(l.querySelector("b")), words(l.querySelector(".in-small"))]);
  const look = () => ({ mine: mine(), told: words(view.querySelector("[data-insaid]")), home: page.home(), drawn: world.drawn, focus: world.focus, text: words(view), wide: document.documentElement.scrollWidth - innerWidth, green: all(".pill.ok").length, busy: all('[data-in="look"][aria-disabled]').length,
    banners: all(".banner").map((b) => [b.className.replace("banner ", ""), b.getAttribute("role"), words(b)]), cards: all("[data-incard]").map((c) => c.getAttribute("data-incard")), low: all("button, a.in-btn").filter((b) => !b.closest("details:not([open])") && b.getBoundingClientRect().height < 43.9).map(words),
    cut: all("td, li, button, a").filter((e) => e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== "inline").map(words),
    rows: all("tr[data-file]").map((r) => ({ file: r.dataset.file, status: r.dataset.status, pill: words(r.querySelector(".pill")), tone: r.querySelector(".pill").className.replace("pill ", ""), why: words(r.querySelector(".in-status .in-small")), notes: all(".in-status .in-small", r).map(words), say: words(r.querySelector(".in-do > span")), do: words(r.querySelector(".in-do")),
      wait: words(r.querySelector(".in-wait")), links: all("a", r).map((a) => [words(a), a.getAttribute("href"), a.target, a.rel]) })),
    months: all(".in-line").map(words), folder: all('[data-incard="folder"] .in-files li').map((l) => [words(l.querySelector(".pill")), l.querySelector(".pill").className.replace("pill ", ""), words(l.querySelector("b")), words(l.querySelector(".in-small"))]), code: all("script, img, i", view).length });
  drawn = page.mount(view);
  try {
    draw(); out.start = look(); await settle(); out.first = look();
%(steps)s
  } catch (e) { out.error = String(e.stack || e); }
  out.claude = page.asked(); out.asked = world.asked; out.errors = errors; window.__xbt_done = true;
})();
</script>"""


SCREENS = [("computer", 1280, 900), ("phone", 375, 800)]


def on_the_page(steps="", screens=SCREENS, **x):
    x.setdefault("now", NOW)
    x.setdefault("list", LIST)
    css = "".join((HUB / n).read_text(encoding="utf-8") for n in ("hub_look.css", "hub_inputs.css"))
    js_of = lambda n: (HUB / n).read_text(encoding="utf-8")
    page = PAGE % {"steps": steps, "x": json.dumps(x).replace("</", "<\\/"), "css": css, "js": "</script><script>".join(map(js_of, ("hub_place.js", "hub_import.js", "hub_inputs.js")))}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        r = {f["width"]: f["result"] for f in run_chrome(page, tmp, screens)}
    for where, got in r.items():
        if got.get("error") or got.get("errors"):
            raise AssertionError(str(where) + ": " + str(got.get("error") or got["errors"]))
    return r


class ThePage(unittest.TestCase):
    def test_what_is_missing_comes_first_and_a_finished_month_is_one_line(self):
        files = [drive("scan 0004.pdf", "SCAN"), drive("copy of income.xlsx", "COPY"), drive("export (2).csv", "WRONG"), drive("export (3).xlsx", "", "2027-02-05T02:31:00Z")]
        r = on_the_page("""    await press("show", 0); out.shown = look(); await press("show", 0); out.n = world.asked.length; await press("all"); out.all = look();""", files=files)
        for width, got in r.items():
            with self.subTest(width=width):
                f = got["first"]
                self.assertEqual(f["cards"], ["head", "import", "folder", "2027-01", "2027-02", "finished"])
                self.assertIn("3 files to do for January 2027. Download each file, then import it here.", f["text"])
                self.assertIn("Checked by the server PC today at 10:20 am. A new file is checked within about 15 minutes.", f["text"])
                self.assertEqual([(x["file"], x["status"]) for x in f["rows"][:5]], [("shopee_statement", "missing"), ("lazada_income", "wrong_file"), ("lazada_balance", "missing"), ("shopee_income", "waits"), ("shopee_balance", "new_line")])
                self.assertEqual(f["months"], ["January 2027 2 of 5 files in", "February 2027 Not yet, from 3 Mar Show", "December 2026 All 5 files in, checked Show", "November 2026 All 5 files in, checked Show", "October 2026 All 4 files in, checked, 1 left out on purpose Show"])
                self.assertIn("Show 1 older month", f["text"])
                self.assertEqual(f["rows"][1]["why"], WRONG)
                self.assertEqual(f["rows"][1]["links"], [["Download from Lazada", "https://sellercenter.lazada.sg/", "_blank", "noopener noreferrer"]])
                self.assertIn("Choose 25 Dec 2026 to 2 Feb 2027 My Balance, Export, Transactions details", f["rows"][2]["do"])
                self.assertIn("Lazada's payouts to the bank", f["rows"][2]["wait"])
                self.assertEqual(f["folder"], [["Not used", "warn", "scan 0004.pdf", "Not a file from this list. Move it to where it belongs, or delete it."], ["You have this one", "idle", "copy of income.xlsx", "You already have this one. You can delete it."],
                                               [GONE[0], "idle", "gone already.pdf", GONE[1]],
                                               ["Arrived, being checked", "info", "export (3).xlsx", "10:31 am"]], "the wrong file stands on its row")
                self.assertEqual(len(got["shown"]["rows"]), 10, "a month in one line opens")
                self.assertIn("September 2026 All 5 files in, checked Show", got["all"]["months"])
                self.assertEqual((got["n"], got["asked"]), (2, ["folder Upload here", "files FOLDER-MADE-UP"] * 2), "drawing again reads nothing again; the last press gives the window the focus, and that is a return")
                for at in ("first", "shown", "all"):
                    self.assertEqual((got[at]["wide"], got[at]["low"], got[at]["cut"]), (0, [], []), at)

    def test_every_status_has_its_words_its_colour_and_its_buttons(self):
        for codes in (("missing", "wrong_file", "days_missing", "cannot_read", "does_not_add_up"), ("not_yet", "left_out", "waits", "new_line", "checked"), ("not_checked", "waits", "checked", "missing", "checked")):
            for width, got in on_the_page(list=with_status(*codes)).items():
                rows = {x["status"]: x for x in got["first"]["rows"]}
                self.assertEqual(sorted(rows), sorted(set(codes)))
                for code in codes:
                    with self.subTest(width=width, status=code):
                        x, todo = rows[code], code in TODO
                        self.assertEqual((x["pill"], x["say"]), (WORDS[code], SAYS[code]))
                        self.assertEqual(x["tone"], "crit" if todo else {"checked": "ok", "waits": "info", "new_line": "info", "not_checked": "info"}.get(code, "idle"))
                        self.assertEqual([a[0] for a in x["links"]], [f"Download from {'Shopee' if 'seller.shopee.sg' in x['links'][0][1] else 'Lazada'}"] if todo else [])
                        self.assertEqual("Still the same after that? Tell the owner." in x["do"], code == "does_not_add_up")
                self.assertEqual((got["first"]["wide"], got["first"]["low"], got["first"]["cut"]), (0, [], []))

    def test_nothing_is_called_complete_before_every_file_is_checked(self):
        r = on_the_page(list=with_status("checked", "waits", "checked", "checked", "new_line"))[1280]["first"]
        self.assertEqual(r["months"], ["January 2027 5 of 5 files in"])
        self.assertIn("Nothing to download now.", r["text"])
        self.assertNotIn("Every file", r["text"])
        done = on_the_page(list=with_status(*["checked"] * 5))[1280]["first"]
        self.assertIn("Every file on the list is in, checked.", done["text"])
        self.assertEqual((done["months"], done["green"]), (["January 2027 All 5 files in, checked Show"], 1))

    def test_with_no_list_yet_it_is_not_switched_on_and_never_all_in(self):
        for width, got in on_the_page(list=None, link="https://drive.google.com/drive/folders/MADE-UP").items():
            f = got["first"]
            self.assertEqual(f["banners"], [["info", "status", "This list is not switched on yet. Until it is, this page cannot tell which files are in."]])
            self.assertIn("Open the folder", f["text"])
            self.assertEqual((f["rows"], f["green"], f["wide"], got["asked"]), ([], 0, 0, []), width)
            self.assertNotRegex(f["text"], r"(?i)all .*in\b|checked|missing")
        self.assertNotIn("Open the folder", on_the_page(list=None, link="https://example.com/x")[375]["first"]["text"])

    def test_a_list_older_than_two_hours_has_nothing_green(self):
        d = changed(lambda d: d.update(looked_at="2027-02-04T20:10:00+08:00"))
        for width, got in on_the_page("""    await press("show", 1); out.shown = look();""", list=d).items():
            self.assertEqual(got["first"]["banners"], [["warn", "status", "The server PC last looked on 4 Feb 2027 at 8:10 pm. New files wait until it is on again. If this stays, tell the owner."]])
            self.assertNotIn("within about 15 minutes", got["first"]["text"])
            self.assertEqual(got["shown"]["green"], 0, width)
            self.assertEqual({x["tone"] for x in got["shown"]["rows"] if x["status"] == "checked"}, {"idle"})
        f = on_the_page(list=d, files=[drive("export (9).csv", "", "2027-02-05T02:40:00Z")])[375]["first"]
        self.assertEqual(f["folder"][-1][0], "Arrived, not checked yet", "nobody checks while the PC is off")
        edge = lambda at: on_the_page(list=changed(lambda d: d.update(looked_at=at)))[1280]["first"]
        self.assertEqual(edge("2027-02-05T08:41:00+08:00")["banners"], [], "two hours are still fine")
        self.assertEqual(len(edge("2027-02-05T08:40:59+08:00")["banners"]), 1)

    def test_a_newer_list_and_a_damaged_one_show_nothing_of_it(self):
        r = on_the_page(list=changed(lambda d: d.update(schema="xb.marketplace_files.v2")))[375]["first"]
        self.assertEqual(r["banners"], [["crit", "alert", "This page is too old for the list. Load it again. Nothing of the list is shown until then."]])
        self.assertEqual((r["rows"], r["green"]), ([], 0))
        r = on_the_page(list=changed(lambda d: d["months"][0]["files"][0].pop("words")))[375]["first"]
        self.assertEqual(r["banners"], [["crit", "alert", "The list of files could not be loaded. Made-up reason. No file is shown as in or missing until it is. Reference: HUB-MADE-UP"]])
        self.assertEqual((r["rows"], r["green"]), ([], 0))

    def test_a_person_without_the_folder_is_told_and_gets_no_import_button(self):
        for wrong in ({"unseen": True}, {"folder": "folder_missing"}, {"files": "folder_missing"}):
            for width, got in on_the_page(wrong=wrong, files=[drive("x.csv")]).items():
                f = got["first"]
                self.assertEqual(f["banners"], [["crit", "alert", "Your Google account cannot open the upload folder. Ask the owner."]], wrong)
                self.assertEqual((f["green"], [x[2] for x in f["folder"]], f["wide"]), (0, ["scan 0004.pdf", "copy of income.xlsx", "gone already.pdf"], 0), width)
                self.assertIn("In the upload folder when the server PC looked", f["text"])
                self.assertNotIn("import", f["cards"])
        r = on_the_page(wrong={"folder": "network"})[1280]["first"]
        self.assertEqual([b[0] for b in r["banners"]], ["warn"], "a dropped connection is not called a missing right")
        self.assertIn("import", r["cards"])

    def test_an_address_outside_the_three_has_no_button_and_a_file_name_is_text(self):
        name = '<img src=x onerror="window.__bad=1"><script>1</script>.csv'
        def change(d):
            f = d["months"][4]["files"]
            f[0]["address"] = "https://example.com/portal/finance/income"
            f[3].update(address="javascript:alert(1)", file=name, why=name + " has days of December.")
            d["folder"]["link"] = "https://drive.google.com.example.com/x"
            d["loose"][0]["name"] = name + "2"
        for width, got in on_the_page("    out.bad = window.__bad || 0;", list=changed(change), files=[drive(name + "2", "SCAN"), drive(name, "WRONG"), drive("<i>new</i>.csv", "", "2027-02-05T02:30:00Z")]).items():
            f = got["first"]
            rows = {x["file"]: x for x in f["rows"][:5]}
            self.assertEqual((rows["shopee_statement"]["links"], rows["lazada_income"]["links"], [a[0] for a in rows["lazada_balance"]["links"]]), ([], [], ["Download from Lazada"]))
            self.assertIn("Open Shopee\u2019s seller page yourself", rows["shopee_statement"]["do"])
            self.assertIn("My Income, Income Statements, Monthly", rows["shopee_statement"]["do"], "the menu path stands there")
            self.assertEqual(rows["lazada_income"]["why"], name + " has days of December.")
            self.assertEqual([x[2] for x in f["folder"]], [name + "2", "copy of income.xlsx", "gone already.pdf", "<i>new</i>.csv"])
            self.assertEqual((f["code"], got["bad"], f["wide"]), (0, 0, 0), width)

    def test_look_again_reads_the_list_and_the_folder_and_says_so(self):
        steps = """    world.files = [{ title: "export (9).csv", createdTime: "2027-02-05T02:40:00Z" }]; await press("look"); out.new = look();
    world.list = JSON.parse(JSON.stringify(world.list)); Object.assign(world.list, { looked_at: "2027-02-05T10:41:00+08:00", loose: [] }); Object.assign(world.list.months[4].files[0], { status: "checked", words: "In, checked", file: "a.pdf" }); world.files = []; await press("look"); out.done = look();
    world.wrong.again = true; await press("look"); out.lost = look();"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["start"]["busy"], got["first"]["busy"]), (1, 0))
            self.assertIn("Looked again today at 10:41 am: a new file is in the folder.", got["new"]["text"])
            self.assertEqual(got["new"]["folder"][-1], ["Arrived, being checked", "info", "export (9).csv", "10:40 am"])
            self.assertIn("2 files to do for January 2027", got["done"]["text"])
            self.assertEqual(got["done"]["folder"], [])
            self.assertIn("The list could not be read again just now, so this is still the one from before. Try again in a minute.", got["lost"]["text"])
            self.assertEqual(len(got["lost"]["rows"]), 5, width)

    def test_it_looks_by_itself_when_the_person_comes_back_from_the_upload(self):
        steps = """    const back = async () => { await comeBack(); return world.asked.filter((a) => a === "list").length; };
    out.n = [await back()]; world.now = "2027-02-05T10:43:00+08:00"; world.files = [{ title: "export (9).csv", createdTime: "2027-02-05T02:42:00Z" }]; out.n.push(await back()); out.back = look(); out.n.push(await back());
    world.now = "2027-02-05T10:50:00+08:00"; world.on = ""; out.n.push(await back());"""
        for width, got in on_the_page(steps).items():
            self.assertEqual(got["n"], [0, 1, 1, 1], "once, not again at once, and only with this page open")
            self.assertEqual(got["back"]["folder"][-1][2], "export (9).csv", width)

    def test_a_quick_return_from_the_upload_shows_the_folder_as_it_is_now(self):
        """Within a minute of the last look: both old files were replaced under the same names, and nothing says any more that they can go."""
        late = "2027-02-05T02:41:20Z"
        old, new = [drive("sales.csv", "A"), drive("export (2).csv", "WRONG")], [drive("sales.csv", "", late, late), drive("export (2).csv", "", late, late)]
        steps = f"""    const n = (what) => world.asked.filter((a) => a.startsWith(what)).length, fresh = {json.dumps(new)};
    world.files = fresh; world.now = "2027-02-05T10:41:40+08:00"; await comeBack(); out.back = look(); out.n = [n("list"), n("files")];"""
        for width, got in on_the_page(steps, list=changed(lambda d: d.update(loose=[loose("sales.csv", "A", "have_it", HAVE)])), files=old).items():
            self.assertIn("You can delete it", got["first"]["text"])
            self.assertNotIn("You can delete it", got["back"]["text"], width)
            self.assertEqual([x[:3] for x in got["back"]["folder"]], [[GONE[0], "idle", "sales.csv"], ["Arrived, being checked", "info", "sales.csv"], ["Arrived, being checked", "info", "export (2).csv"]])
            self.assertEqual((got["back"]["rows"][1]["notes"], got["n"]), ([GONE[1]], [0, 2]), "the folder again, the list can wait")

    def test_a_return_that_the_page_could_not_follow_at_once_is_made_up_for(self):
        new = json.dumps([drive("new.csv", "", "2027-02-05T02:41:20Z", "2027-02-05T02:41:20Z")])
        steps = """    const n = (what) => world.asked.filter((a) => a.startsWith(what)).length, seen = () => view.innerText.includes("new.csv"), ask = world.files; let go;
    const slow = () => { world.now = "2027-02-05T10:41:20+08:00"; world.files = new Promise((r) => { go = r; }); dispatchEvent(new Event("focus")); };
    dispatchEvent(new Event("blur")); slow(); await settle(); dispatchEvent(new Event("focus")); go(ask); await settle(); out.once = n("files");
    slow(); await settle(); dispatchEvent(new Event("blur")); dispatchEvent(new Event("focus")); world.files = %s; go(ask); await settle(); out.during = [seen(), n("files")];
    world.on = ""; world.files = []; await comeBack(); out.away = n("files"); world.on = "page"; draw(); await settle(); out.opened = [seen(), n("files"), n("list")];""" % new
        got = on_the_page(steps)[1280]
        self.assertEqual(got["once"], 2, "the browser tells one return twice: one look")
        self.assertEqual(got["during"], [True, 4], "came back while it was looking: what that look saw can be from before the upload")
        self.assertEqual((got["away"], got["opened"]), (4, [False, 5, 0]), "came back to another page of the Hub: this one looks when it is opened")

    def test_look_again_reads_the_list_also_as_the_press_that_brings_the_window_back(self):
        steps = """    world.now = "2027-02-05T10:41:40+08:00"; dispatchEvent(new Event("focus")); find("Looking\u2026").click(); await settle(); await settle(); out.now = look();"""
        got = on_the_page(steps)[1280]
        self.assertEqual((got["asked"].count("list"), got["now"]["busy"]), (1, 0))
        self.assertIn("Looked again today at 10:41 am.", got["now"]["text"])

    TAB = """    let shown = "visible", end; Object.defineProperty(document, "visibilityState", { get: () => shown, configurable: true }); const tab = () => { for (shown of ["hidden", "visible"]) document.dispatchEvent(new Event("visibilitychange")); };
    const n = (what) => world.asked.filter((a) => a.startsWith(what)).length, was = world.files, slow = async () => { world.files = new Promise((r) => { end = r; }); dispatchEvent(new Event("focus")); await settle(); }; world.now = "2027-02-05T10:41:20+08:00";
"""

    def after_the_upload(self, steps):
        """The old file is replaced under the same name while the person is away. What the folder says then, how often it and the list were read, and the words after a press."""
        late = "2027-02-05T02:41:20Z"
        got = on_the_page(self.TAB + steps.replace("NEW", json.dumps([drive("sales.csv", "", late, late)])) + """
    await pause(150); await settle(); await settle(); out.now = [look().folder.map((f) => f[0]), n("files"), n("list"), words(view.querySelector(".in-said"))];""",
                          list=changed(lambda d: d.update(loose=[loose("sales.csv", "A", "have_it", HAVE)])), files=[drive("sales.csv", "A")])
        self.assertEqual(got[1280]["now"], got[375]["now"])
        return got[375]["now"]

    CHECKED_AGAIN = [GONE[0], "Arrived, being checked"]

    def test_a_return_that_the_browser_tells_by_the_tab_alone_reads_the_folder(self):
        """As on a phone."""
        self.assertEqual(self.after_the_upload("    world.files = NEW; tab();"), [self.CHECKED_AGAIN, 2, 0, ""])

    def test_a_tab_that_goes_away_while_the_page_looks_is_a_return_of_its_own(self):
        self.assertEqual(self.after_the_upload("    await slow(); tab(); world.files = NEW; end(was);"), [self.CHECKED_AGAIN, 3, 0, ""])

    def test_a_return_does_not_take_back_the_look_at_the_list_that_a_press_asked_for(self):
        steps = """    await slow(); find("Looking\u2026").click(); dispatchEvent(new Event("blur")); dispatchEvent(new Event("focus")); world.files = NEW; end(was);"""
        self.assertEqual(self.after_the_upload(steps), [self.CHECKED_AGAIN, 3, 1, "Looked again today at 10:41 am."])

    def test_a_new_file_is_still_named_after_the_second_of_two_looks(self):
        """The press on Look again brings the window back, so the folder is read twice. The words are about both; those of the next press are not."""
        steps = """    const said = () => words(view.querySelector(".in-said")); world.files = world.files.concat({ title: "export (9).csv", createdTime: "2027-02-05T02:41:00Z" });
    dispatchEvent(new Event("blur")); dispatchEvent(new Event("focus")); find("Looking\u2026").click(); await settle(); await settle(); out.both = [said(), world.asked.filter((a) => a.startsWith("files")).length]; await press("look"); out.next = said();"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["both"], got["next"]), (["Looked again today at 10:41 am: a new file is in the folder.", 3], "Looked again today at 10:41 am."), width)

    def test_look_again_is_answered_also_while_a_look_from_another_page_is_running(self):
        """Home reads the list only, and here it gets no answer. The person opens this page meanwhile and presses."""
        steps = """    const n = () => world.asked.filter((a) => a.startsWith("files")).length; let go; await press("look"); out.n = [n()];
    world.on = "line"; world.now = "2027-02-05T10:56:00+08:00"; world.wrong = { late: new Promise((r) => { go = r; }), again: true }; page.visit(); await settle(); world.on = "page"; draw(); await press("look"); out.n.push(n());
    go(); await tick(); world.wrong = {}; await settle(); out.n.push(n()); out.now = look();"""
        got = on_the_page(steps)[1280]
        self.assertEqual((got["n"], got["now"]["busy"]), ([2, 2, 3], 0))
        self.assertIn("Looked again today at 10:56 am.", got["now"]["text"])

    def test_a_good_list_keeps_its_green_when_the_person_comes_back(self):
        steps = """    world.now = "2027-02-05T10:41:40+08:00"; dispatchEvent(new Event("focus")); out.at = look().green; await settle(); out.then = look().green;"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["first"]["green"], got["at"], got["then"]), (3, 3, 3), width)

    def test_ask_claude_reads_the_statuses_and_no_file_name(self):
        got = on_the_page()[1280]["claude"]
        jan = [m for m in got["months"] if m["month"] == "January 2027"][0]
        self.assertEqual((jan["files"], jan["to_do"], jan["list"][0]["days_to_choose"], got["list_is_too_old"]), ("2 of 5 files in", 3, "1 to 31 Jan 2027", False))
        self.assertNotRegex(json.dumps(got), r"\.(csv|pdf|xlsx)")
        self.assertIsNone(on_the_page(list=None)[1280]["claude"])

    # ---- Which file is which: only Google Drive's id and the time of the last change say so. A reason that stands beside another file loses it.
    def folder(self, entries, files, wrong=None, **more):
        """entries: the loose files of the list; files: what is in the folder now -> the lines of the folder part, and what the row of the wrong file says."""
        def change(d):
            d["loose"] = entries
            d["months"][4]["files"][3].update(wrong or {})
        m = js("return I.model(I.read(x.list), { now: x.now, here: x.here, more: x.more, mine: x.mine });", {"list": changed(change), "now": NOW, "here": files, **more})
        return [(x["pill"], x["name"], x["words"]) for x in m["folder"]], [x["words"] for x in m["rows"]]

    def test_a_new_file_does_not_get_the_reason_of_the_deleted_one(self):
        """The three lines of the review: the new file came a minute before the list, the server PC had not seen it, and the old one was deleted."""
        late = "2027-02-05T02:19:00Z"
        sep, week = loose(SHORT, "A", "have_it", HAVE), loose(SHORT, "A", "wrong_days", WEEK)
        new = ("Arrived, being checked", OCT, "10:19 am")
        for entry in (sep, week):
            with self.subTest(entry["words"]):
                self.assertEqual(self.folder([entry], [drive(OCT, "", late, late)])[0], [(GONE[0], SHORT, GONE[1]), new])
        lines, row = self.folder([], [drive("export (2).csv", "", late, late)])
        self.assertEqual((lines, row), ([("Arrived, being checked", "export (2).csv", "10:19 am")], [GONE[1]]), "the row does not say delete, and the new file is there")
        for width, got in on_the_page(list=changed(lambda d: d.update(loose=[sep])), files=[drive(OCT, "", late, late), drive("export (2).csv", "", late, late)]).items():
            self.assertNotIn("delete it", got["first"]["text"])
            self.assertEqual([(x[0], x[2]) for x in got["first"]["folder"]], [(GONE[0], SHORT), new[:2], (new[0], "export (2).csv")])
            self.assertEqual((got["first"]["rows"][1]["notes"], got["first"]["wide"], got["first"]["cut"]), ([GONE[1]], 0, []), width)

    def test_a_file_replaced_under_the_same_name_is_checked_again(self):
        """Google Drive keeps the id and the first date. A file from a computer may bring an older time with it."""
        entry = [loose("sales.csv", "A", "have_it", HAVE)]
        for at in ("2027-02-05T02:30:00Z", "2027-02-05T01:00:03Z", "2027-01-31T01:00:00Z", ""):
            self.assertEqual(self.folder(entry, [drive("sales.csv", "A", changed=at)])[0], [(CHANGED[0], "sales.csv", CHANGED[1])], at)
            lines, row = self.folder([], [drive("export (2).csv", "WRONG", changed=at)])
            self.assertEqual((lines, row), ([(CHANGED[0], "export (2).csv", CHANGED[1])], [CHANGED[1]]), at)
        for at in ("2027-02-05T01:00:01.900Z", "2027-02-05T00:59:58.100Z"):
            self.assertEqual(self.folder(entry, [drive("sales.csv", "A", changed=at)])[0], [("You have this one", "sales.csv", HAVE)], "the same time, read twice")

    def test_a_folder_keeps_its_reason_when_its_time_differs(self):
        """The server PC and Google Drive give two different times for a folder, so its id is enough."""
        words = "This is a folder. Move the files out of it."
        entry, later = [loose("New folder", "A", "unknown", words)], "2027-02-05T01:40:00Z"
        folder = dict(drive("New folder", "A", changed=later), mimeType="application/vnd.google-apps.folder")
        self.assertEqual(self.folder(entry, [folder])[0], [("Not used", "New folder", words)])
        sheet = dict(folder, mimeType="application/vnd.google-apps.spreadsheet")
        self.assertEqual(self.folder(entry, [sheet])[0], [(CHANGED[0], "New folder", CHANGED[1])], "for a file, a Google Sheet too, the time counts")

    def test_a_renamed_file_keeps_its_reason_and_the_one_that_takes_its_name_does_not_get_it(self):
        late = "2027-02-05T02:30:00Z"
        entries = [loose("a.csv", "A", "have_it", HAVE), loose("b.csv", "B", "less", "Fewer days.")]
        self.assertEqual(self.folder(entries, [drive("b.csv", "A")])[0], [("You have this one", "b.csv", HAVE), (GONE[0], "b.csv", GONE[1])], "renamed to the name of a deleted one")
        self.assertEqual(self.folder(entries, [drive("b.csv", "A"), drive("a.csv", "B")])[0], [("You have this one", "b.csv", HAVE), ("Not used", "a.csv", "Fewer days.")])
        lines, row = self.folder([], [drive("old.csv", "WRONG"), drive("export (2).csv", "", late, late)])
        self.assertEqual((lines, row), ([("Arrived, being checked", "export (2).csv", "10:30 am")], ["old.csv has days of December and January. You can delete it."]), "the row says the name that the file has now")
        short = {"file": SHORT, "why": SHORT + " has days of September. You can delete it."}
        self.assertEqual(self.folder([], [drive(SEP, "WRONG"), drive(OCT, "", late, late)], short)[1], [SEP + " has days of September. You can delete it."], "and so in full")
        self.assertEqual(self.folder([], [drive(SEP, "WRONG")], {"file": SHORT, "why": "It is of September."})[1], [SEP + ": It is of September."])

    def test_two_months_with_one_name_on_the_list_have_each_their_own_reason(self):
        entries = [loose(SHORT, "A", "have_it", HAVE), loose(SHORT, "B", "wrong_days", WEEK)]
        sep, octo = ("You have this one", SEP, HAVE), ("Not used", OCT, WEEK)
        self.assertEqual(self.folder(entries, [drive(OCT, "B"), drive(SEP, "A")])[0], [sep, octo])
        self.assertEqual(self.folder(entries, [drive(OCT, "B")])[0], [(GONE[0], SHORT, GONE[1]), octo])
        self.assertEqual(self.folder(entries, [drive(SEP, "A")])[0], [sep, (GONE[0], SHORT, GONE[1])])

    def test_a_sheet_that_google_made_of_a_file_keeps_its_reason_and_its_second_copy_does_not_take_it(self):
        why = "Google changed this file into a Sheet. Turn off Convert uploads in Drive's settings and upload it again."
        entries = [loose("report.gsheet", "A", "changed", why), loose("report (1).gsheet", "B", "have_it", HAVE)]
        later = "2027-02-05T00:30:00Z"
        self.assertEqual(self.folder(entries, [drive("report", "A")])[0], [("Not used", "report", why), (GONE[0], "report (1).gsheet", GONE[1])])
        self.assertEqual(self.folder(entries, [drive("report", "B")])[0], [(GONE[0], "report.gsheet", GONE[1]), ("You have this one", "report", HAVE)])
        entries[1]["changed"] = "2027-02-05T08:30:00+08:00"
        two = " There are 2 files with this name. This is the one last changed today at "
        self.assertEqual(self.folder(entries, [drive("report", "A"), drive("report", "B", later, later)])[0], [("Not used", "report", why + two + "9:00 am."), ("You have this one", "report", HAVE + two + "8:30 am.")], "a person tells them apart by the time")

    def test_two_files_that_a_person_cannot_tell_apart_have_no_reason(self):
        two = [drive("a.csv", "A"), drive("a.csv", "B")]
        lines = self.folder([loose("a.csv", "A", "have_it", HAVE), loose("a (1).csv", "B", "less", "Fewer days.")], two)[0]
        self.assertEqual(lines, [(UNSURE[0], "a.csv", UNSURE[1])] * 2)
        same = "There are 2 files with this name. "
        self.assertEqual(self.folder([loose("a.csv", "A", "have_it", HAVE), loose("a (1).csv", "B", "have_it", HAVE)], two)[0], [("You have this one", "a.csv", HAVE + " " + same.strip())] * 2, "both may go")
        three = self.folder([loose("a.csv", "A", "have_it", HAVE), loose("a (1).csv", "B", "have_it", HAVE), loose("a (2).csv", "C", "less", "Fewer days.", "2027-02-05T08:30:00+08:00")], two + [drive("a.csv", "C", changed="2027-02-05T00:30:00Z")])[0]
        same = " There are 3 files with this name. "
        self.assertEqual([x[2] for x in three], [HAVE + same + "This is about the 2 last changed today at 9:00 am."] * 2 + ["Fewer days." + same + "This is the one last changed today at 8:30 am."], "both may go, the third may not")
        lines, row = self.folder([], [drive("export (2).csv", "WRONG"), drive("export  (2).csv")])
        self.assertEqual((lines, row), ([(UNSURE[0], "export (2).csv", UNSURE[1])] * 2, [UNSURE[1]]), "one is on its row, and the other is not on the list")

    def test_the_row_of_a_wrong_file_says_which_of_two_files_it_is_about(self):
        early = "2027-02-05T00:30:00Z"
        two = [drive("export (2).csv", "WRONG"), drive("export (2).csv", "B", early, early)]
        lines, row = self.folder([loose("export (2).csv", "B", "less", "Fewer days.", "2027-02-05T08:30:00+08:00")], two)
        which = " There are 2 files with this name. This is the one last changed today at "
        self.assertEqual((lines, row), ([("Not used", "export (2).csv", "Fewer days." + which + "8:30 am.")], [WRONG + which + "9:00 am."]))

    def test_two_ways_of_writing_an_accent_are_one_name(self):
        """A Mac writes the letter and its accent apart. A person sees two files with one name."""
        early = "2027-02-05T00:30:00Z"
        entries = [loose("a.csv", "A", "have_it", HAVE), loose("b.csv", "B", "less", "Fewer days.", "2027-02-05T08:30:00+08:00")]
        lines = self.folder(entries, [drive("caf\u00e9.csv", "A"), drive("cafe\u0301.csv", "B", early, early)])[0]
        self.assertEqual([x[1] for x in lines], ["caf\u00e9.csv"] * 2)
        self.assertTrue(all("There are 2 files with this name." in x[2] for x in lines), lines)

    def test_an_entry_without_an_id_gives_no_reason_to_any_file(self):
        late = "2027-02-05T02:30:00Z"
        entries = [loose("a.csv", "", "have_it", HAVE), loose("b.csv", "B", "less", "Fewer days.")]
        b, c = drive("b.csv", "B"), drive("c.csv", "", late, late)
        self.assertEqual(self.folder(entries, [drive("a.csv"), b, c])[0], [("Not used", "b.csv", "Fewer days."), (UNSURE[0], "a.csv", UNSURE[1]), ("Arrived, being checked", "c.csv", "10:30 am")], "the file that it can be, once")
        self.assertEqual(self.folder(entries, [b, c])[0], [(UNSURE[0], "a.csv", UNSURE[1]), ("Not used", "b.csv", "Fewer days."), ("Arrived, being checked", "c.csv", "10:30 am")], "no such file: the entry has its own line")
        lines, row = self.folder([], [drive("export (2).csv")], {"id": "", "changed": ""})
        self.assertEqual((lines, row), ([(UNSURE[0], "export (2).csv", UNSURE[1])], [UNSURE[1]]))

    def test_a_folder_with_more_files_than_the_page_can_see_calls_no_file_gone(self):
        files = [drive("%d.csv" % i, "", "2027-02-05T02:30:00Z") for i in range(12)]
        pages = lambda n: {"pages": [{"files": files, "next": str(i + 1)} for i in range(n - 1)] + [{"files": files, "next": ""}]}
        entry = [loose("a.csv", "A", "have_it", HAVE)]
        unseen = "The folder holds more files than this page can see, and this one is not among them. Keep it if it is there."
        for n, expect in ((11, ["Cannot be told", "idle", "a.csv", unseen]), (10, [GONE[0], "idle", "a.csv", GONE[1]]), (1, [GONE[0], "idle", "a.csv", GONE[1]])):
            got = on_the_page(screens=SCREENS[:1], list=changed(lambda d: d.update(loose=entry)), **pages(n))[1280]["first"]
            self.assertEqual((got["folder"][0], len(got["folder"])), (expect, 13), "a file that comes on two pages is one")
            self.assertEqual("The folder holds more files than fit here." in got["text"], n == 11)

    def test_every_page_of_the_folder_is_read(self):
        """Google Drive gave 5 of 12 files on its first page, although it was asked for 50. An empty page is the end, whatever it says."""
        pages = [{"files": [drive("a.csv", "A")], "next": "1"}, {"files": [drive("b.csv", "", "2027-02-05T02:30:00Z")], "next": "2"}, {"files": [], "next": "3"}, {"files": [drive("c.csv", "")], "next": ""}]
        got = on_the_page(screens=SCREENS[:1], list=changed(lambda d: d.update(loose=[loose("a.csv", "A", "have_it", HAVE)])), pages=pages)[1280]
        self.assertEqual([x[2] for x in got["first"]["folder"]], ["a.csv", "b.csv"])

    # ---- The parts of one file (hub_import.js), and what else the file desk says
    def parts(self, sha="ab" * 32, have=(1, 2, 3), said=(1, 2, 3), reason="cut_off", code="changed", words="The file is not whole. Download it again.", name="Order details.csv"):
        title = lambda n: f"{name}.{sha}.20270204-210507.{n}-of-3.xbpart"
        return ([{**loose(name, f"{sha[:2]}{n}", code, words, reason=reason), "parts": {"have": len(said), "of": 3, "sha256": sha}} for n in said], [drive(title(n), f"{sha[:2]}{n}") for n in have])

    def test_the_parts_of_one_file_are_one_line_with_its_own_name(self):
        entries, files = self.parts()
        others, more = self.parts(sha="cd" * 32, have=(1,), said=(1,), reason="parts_missing", code="unknown", words="Only 1 of 3 parts have arrived. Import the same file again.")
        lines = self.folder(entries + others, files + more)[0]
        self.assertEqual(lines, [("Not used", "Order details.csv", "The file is not whole. Download it again."), ("Parts missing", "Order details.csv", "Only 1 of 3 parts have arrived. Import the same file again.")])
        self.assertEqual(self.folder(entries + others, files + more, mine=["ab" * 32])[0], lines[1:], "one with a line beside the button stands only there")

    def test_parts_that_the_list_does_not_know_yet_or_not_any_more(self):
        """Somebody imports the file again while the list is still the one from before, or its parts were put away since."""
        for have, said in (((1, 2, 3), (1, 2)), ((3,), (1, 2, 3))):
            entries, files = self.parts(have=have, said=said, reason="parts_missing", code="unknown", words="Only 2 of 3 parts have arrived.")
            self.assertEqual(self.folder(entries, files)[0], [("Arrived, being checked", "Order details.csv", "")])
        entries, files = self.parts(have=())
        self.assertEqual(self.folder(entries, files)[0], [(GONE[0], "Order details.csv", GONE[1])])
        files = [{**f, "createdTime": "2027-02-05T02:30:00Z"} for f in self.parts()[1]]
        self.assertEqual(self.folder([], files)[0], [("Arrived, being checked", "Order details.csv", "10:30 am")], "nobody has looked at them yet")

    def test_files_that_are_in_and_cannot_be_read_have_their_own_part(self):
        """Also one that somebody else put there, and that no row of a month names."""
        own = [{"platform": "Shopee", "name": "", "code": "changed", "reason": "contradicts", "words": "Two of these files say different things about an order."},
               {"platform": "Lazada", "name": "Lazada_IncomeReport_made-up.csv", "code": "arriving", "reason": "in_use", "words": "Another program has it open. The next look tries again."}]
        for width, got in on_the_page("""    out.unread = all('[data-incard="unread"]').map(words);""", list=changed(lambda d: d.update(not_readable=own))).items():
            self.assertEqual(got["unread"], ["In, but cannot be read Cannot be read Shopee\u2019s income files together Two of these files say different things about an order. "
                                             "Cannot be read Lazada_IncomeReport_made-up.csv Lazada. Another program has it open. The next look tries again."])
            self.assertEqual((got["first"]["wide"], got["first"]["cut"]), (0, []), width)
        self.assertNotIn("unread", on_the_page(screens=SCREENS[:1])[1280]["first"]["cards"])

    def test_a_file_that_was_there_well_before_the_look_is_not_being_checked(self):
        files = [drive("old.csv", "", "2027-02-05T01:49:00Z"), drive("just before.csv", "", "2027-02-05T01:51:00Z"), drive("no time.csv", "", "", ""), drive("new.csv", "", "2027-02-05T02:21:00Z")]
        got = self.folder([], files)[0]
        self.assertEqual([x[:2] for x in got], [("Not on the list", "old.csv"), ("Arrived, being checked", "just before.csv"), ("Not on the list", "no time.csv"), ("Arrived, being checked", "new.csv")])
        self.assertEqual(got[0][2], "The list of 10:20 am does not name this file. One that you just moved here is checked within about 15 minutes. " + STAYS)

    def test_without_the_folder_no_file_has_a_reason_and_every_one_is_named(self):
        for wrong in ({"files": "network"}, {"files": "folder_missing"}):
            for width, got in on_the_page(wrong=wrong).items():
                f = got["first"]
                self.assertEqual([(x[0], x[2], x[3]) for x in f["folder"]], [(UNREAD[0], n, UNREAD[1]) for n in ("scan 0004.pdf", "copy of income.xlsx", "gone already.pdf")])
                self.assertEqual((f["rows"][1]["pill"], f["rows"][1]["notes"], f["wide"], f["cut"]), ("Wrong file", [UNREAD[1]], 0, []), width)
                self.assertIn("In the upload folder when the server PC looked", f["text"])

    def test_the_id_of_a_file_stands_nowhere_on_the_page(self):
        got = on_the_page("    out.all = view.innerHTML + page.home().detail + page.waits('2027-01');", files=[drive("scan 0004.pdf", "SCAN"), drive("x.csv", "X"), drive("export (2).csv", "WRONG")])[375]
        self.assertIn("scan 0004.pdf", got["all"])
        self.assertNotIn("MADE-UP-", got["all"].replace("FOLDER-MADE-UP", "") + json.dumps(got["claude"]))
        r = js("try { I.read(x); return ''; } catch (e) { return e.message; }", changed(lambda d: d["loose"][0].update(changed="soon")))
        self.assertEqual(r, "files_shape: loose 0 changed", "nor in the message about a damaged list")

    def test_a_status_or_code_that_the_page_does_not_know_has_its_own_line_and_hides_nothing(self):
        def change(d):
            d["months"][3]["files"][1].update(status="sleeping", words="In, checked", why="Made-up reason.")
            d["loose"][0].update(code="toString")
        for width, got in on_the_page("""    await press("show", 0); out.shown = look();""", list=changed(change), files=[drive("scan 0004.pdf", "SCAN")]).items():
            f = got["first"]
            row = [x for x in f["rows"] if x["status"] == "?"][0]
            self.assertEqual((row["pill"], row["tone"], row["say"], row["links"]), ("Not known, being looked into", "info", "Nothing to do for you. It is looked into", []), width)
            self.assertIn("December 2026 4 of 5 files in", f["months"], "it counts for nothing, also when its words say In, checked")
            self.assertEqual((f["folder"][0][0], f["folder"][0][3]), ("Not known, being looked into", "Not a file from this list. Move it to where it belongs, or delete it."))
            self.assertIn("3 files to do for January 2027.", f["text"])
            self.assertIn("The status of 1 file is not known.", f["text"])
            self.assertEqual((f["banners"], f["wide"], f["cut"]), ([], 0, []))
            self.assertIn("The status of 1 file is not known", f["home"]["detail"])

    def test_a_finished_month_that_is_not_on_the_list_is_named(self):
        d = with_status(*["checked"] * 5)
        d["months"][0]["month"] = "2026-11"
        for width, got in on_the_page("    out.report = ['2026-10', '2026-11', '2026-12', '2027-01', '2027-02'].map(page.waits);", list=d).items():
            f = got["first"]
            self.assertIn("Nothing to download now. The list does not have December 2026 and January 2027.", f["text"])
            self.assertNotIn("Every file", f["text"])
            self.assertEqual(f["months"], ["December 2026 Not on the list", "January 2027 Not on the list", "November 2026 All 5 files in, checked Show"], width)
            self.assertEqual((f["home"]["title"], f["home"]["word"]), ("The list of monthly files does not have December 2026 and January 2027", "Not known"))
            self.assertEqual(["does not have this month" in h for h in got["report"]], [False, False, True, True, False], "the month that still runs is not finished")
            self.assertEqual(got["claude"]["finished_months_not_on_the_list"], ["December 2026", "January 2027"])
        gap = changed(lambda d: d["months"].pop(2))
        r = on_the_page(list=gap)[375]["first"]
        self.assertIn("November 2026 Not on the list", r["months"], "a gap in the middle too")
        self.assertIn("The list of monthly files does not have November 2026.", r["home"]["detail"])

    def test_home_and_the_report_say_that_a_status_is_not_known(self):
        d = with_status(*["checked"] * 5)
        d["months"][0]["files"][2].update(status="sleeping", words="Made-up words.")
        f = on_the_page("    out.report = page.waits('2027-01'); out.other = page.waits('2027-02');", list=d)[1280]
        self.assertEqual((f["first"]["home"]["title"], f["first"]["home"]["word"], f["first"]["home"]["detail"]), ("The status of 1 file is not known", "Not known", "So this page cannot tell which files are missing. If this stays, tell the owner."))
        row = d["months"][0]["files"][2]
        self.assertIn(f"<b>Not known for January 2027:</b> The status is not known for {row['waits']} ({row['name']}).", f["report"].replace("&amp;", "&").replace("&#39;", "'"))
        self.assertEqual(f["other"], "")

    def test_home_says_that_the_list_is_old_also_when_every_file_was_in(self):
        d = with_status(*["checked"] * 5)
        d["looked_at"] = "2027-02-05T03:20:00+08:00"
        f = on_the_page(list=d)[1280]["first"]
        self.assertEqual((f["home"]["title"], f["home"]["word"], f["home"]["detail"]), ("The list of monthly files is old", "Old list", "The server PC last looked today at 3:20 am. New files wait until it is on again. If this stays, tell the owner."))
        self.assertIn("This list has nothing to download, but it is old.", f["text"])
        self.assertIsNone(on_the_page(list=with_status(*["checked"] * 5))[1280]["first"]["home"])

    def test_a_list_from_the_future_blames_a_clock_and_not_the_server_pc(self):
        f = on_the_page(list=changed(lambda d: d.update(looked_at="2027-02-06T10:20:00+08:00")))[1280]["first"]
        self.assertEqual(f["banners"][0][2], "The list has a time that is still to come: 6 Feb 2027 at 10:20 am. The clock of the server PC or of this computer is wrong. Tell the owner.")
        self.assertEqual(f["green"], 0)

    # ---- The page stays open
    def test_a_page_left_open_reads_again_and_has_nothing_green_on_an_old_list(self):
        steps = """    out.asked1 = world.asked.length; const quiet = world.drawn; await later("2027-02-05T11:41:00+08:00"); out.hour = look(); out.same = world.drawn === quiet;
    await later("2027-02-05T13:41:00+08:00"); out.off = look();
    world.list = JSON.parse(JSON.stringify(world.list)); world.list.looked_at = "2027-02-05T13:50:00+08:00"; await later("2027-02-05T13:55:00+08:00"); out.on = look();"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["asked1"], got["same"], got["hour"]["green"]), (2, True, 3), "nothing new: nothing is drawn")
            self.assertEqual(got["asked"].count("list"), 2, "read again before the server PC is called off")
            self.assertEqual((got["off"]["green"], [b[2] for b in got["off"]["banners"]]), (0, ["The server PC last looked today at 10:20 am. New files wait until it is on again. If this stays, tell the owner."]), width)
            self.assertNotIn("within about 15 minutes", got["off"]["text"].split("In the upload folder")[0])
            self.assertEqual((got["on"]["green"], got["on"]["banners"]), (3, []))

    def test_an_old_list_loses_its_green_before_the_page_looks_again(self):
        steps = """    world.now = "2027-02-05T13:41:00+08:00"; world.wrong.hang = "list"; const b = find("Show"); pointer("pointerdown", b, 1); await comeBack(); out.held = look(); out.same = b.isConnected; pointer("pointercancel", b, 0); await settle(); out.during = look();"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["held"]["green"], got["held"]["banners"], got["same"]), (0, [], True), "the green goes at once, the rest waits for a press")
            self.assertEqual((got["during"]["green"], got["during"]["busy"], got["during"]["banners"]), (0, 1, [["warn", "status", "This list is from today at 10:20 am. The page is looking for a newer one."]]), width)
            self.assertNotIn("within about 15 minutes", got["during"]["text"].split("In the upload folder")[0])
        steps = """    world.wrong.hang = "list"; world.now = "2027-02-05T10:43:00+08:00"; await comeBack(); out.busy = look(); world.now = "2027-02-05T13:41:00+08:00"; await comeBack(); out.again = look(); out.n = world.asked.filter((a) => a === "list").length;"""
        got = on_the_page(steps)[1280]
        self.assertEqual((got["busy"]["green"], got["again"]["green"], got["n"]), (3, 0, 1), "also when it was looking already when the person went away")
        steps = """    world.now = "2027-02-05T12:20:00+08:00"; await comeBack(); out.fresh = look(); world.now = "2027-02-05T12:20:30+08:00"; await comeBack(); out.old = look();"""
        got = on_the_page(steps)[375]
        self.assertEqual((got["fresh"]["green"], got["old"]["green"]), (3, 0), "and when the last look is less than a minute old")
        steps = """    world.now = "2027-02-05T12:19:00+08:00"; await comeBack(); out.fresh = look(); await later("2027-02-05T12:21:00+08:00"); out.old = look();"""
        got = on_the_page(steps)[1280]
        self.assertEqual((got["fresh"]["green"], got["old"]["green"]), (3, 0), "on an open page too, with a last look that is still good and nobody who comes back")
        self.assertEqual([b[2][:50] for b in got["old"]["banners"]], ["The server PC last looked today at 10:20 am. New f"])

    def test_a_look_that_gets_no_answer_ends(self):
        steps = """    world.now = "2027-02-05T13:41:00+08:00"; let answer; world.wrong.late = new Promise((r) => { answer = r; }); await comeBack(); await over(); out.lost = look(); delete world.wrong.late;
    world.list = JSON.parse(JSON.stringify(world.list)); world.list.looked_at = "2027-02-05T13:20:00+08:00"; answer(); await settle(); await later("2027-02-05T13:42:00+08:00"); out.late = look();
    await press("look"); out.on = look(); out.limits = world.limits.length;"""
        for width, got in on_the_page(steps).items():
            f = got["lost"]
            self.assertEqual((f["green"], f["busy"], f["banners"][0][2]), (0, 0, "This list is from today at 10:20 am. It could not be read again just now, so there may be a newer one."), width)
            self.assertIn("The list could not be read again just now, so this is still the one from before. Try again in a minute.", f["text"])
            self.assertIn("This list is from today at 10:20 am.", got["late"]["text"], "an answer that comes after the end changes nothing")
            self.assertEqual((got["on"]["green"], got["on"]["busy"], got["on"]["banners"]), (3, 0, []), "Look again works")
            self.assertEqual(got["limit"], 60000, "after one minute")
        for where in ("folder", "files"):
            got = on_the_page("""    out.before = look(); await over(); out.after = look();""", wrong={"hang": where})[375]
            self.assertEqual((got["before"]["busy"], got["after"]["busy"]), (1, 0), where)
            self.assertIn("The upload folder could not be read just now.", got["after"]["text"])
        got = on_the_page("""    world.on = "line"; world.now = "2027-02-05T13:41:00+08:00"; world.wrong.hang = "list"; page.visit(); await over(); out.home = page.home(); out.changed = world.changed;""")[1280]
        self.assertTrue(got["home"]["detail"].endswith("It could not be read again just now, so there may be a newer one."), "Home's line too")
        self.assertEqual(got["changed"], 1)

    def test_after_a_look_that_failed_it_does_not_ask_again_at_once(self):
        steps = """    const n = () => world.asked.filter((a) => a === "list").length; world.wrong.again = true; world.now = "2027-02-05T10:43:00+08:00"; await comeBack(); await comeBack(); draw(); await settle(); out.n = [n()];
    world.now = "2027-02-05T10:43:50+08:00"; await comeBack(); out.n.push(n()); world.now = "2027-02-05T10:44:10+08:00"; await comeBack(); out.n.push(n());"""
        self.assertEqual(on_the_page(steps)[1280]["n"], [1, 1, 2], "once a minute at most")

    def test_opened_from_the_menu_the_page_reads_again_when_the_last_look_is_old(self):
        steps = """    world.on = ""; world.now = "2027-02-05T13:41:00+08:00"; world.list = JSON.parse(JSON.stringify(world.list)); world.list.looked_at = "2027-02-05T13:20:00+08:00";
    world.list.months[4].files.forEach((f) => Object.assign(f, { status: "checked", words: "In, checked", why: "", file: "a.csv" })); world.on = "page"; draw(); out.flash = look(); await settle(); out.back = look(); draw(); await settle(); out.n = world.asked.filter((a) => a === "list").length;"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["flash"]["green"], got["flash"]["banners"][0][2]), (0, "This list is from today at 10:20 am. The page is looking for a newer one."), "the server PC is not blamed before the list was read again")
            self.assertIn("Nothing to download now.", got["back"]["text"])
            self.assertEqual((got["back"]["banners"], got["back"]["green"], got["back"]["home"], got["n"]), ([], 3, None, 1), width)

    def test_home_and_the_report_follow_a_newer_list(self):
        steps = """    world.on = "line"; world.now = "2027-02-05T13:41:00+08:00"; out.before = page.home(); world.list = JSON.parse(JSON.stringify(world.list)); world.list.looked_at = "2027-02-05T13:20:00+08:00"; Object.assign(world.list.months[4].files[0], { status: "checked", words: "In, checked", file: "a.csv" });
    await page.visit(); out.after = page.home(); out.changed = world.changed; await page.visit(); out.n = world.asked.filter((a) => a === "list").length;
    await later("2027-02-05T15:41:00+08:00"); out.off = page.home(); out.changed2 = world.changed;"""
        got = on_the_page(steps)[1280]
        self.assertTrue(got["before"]["detail"].endswith("This list is from today at 10:20 am. The page is looking for a newer one."))
        self.assertEqual((got["after"]["title"], got["changed"], got["n"]), ("2 files for January 2027 are missing", 1, 1), "read once, drawn once")
        self.assertTrue(got["off"]["detail"].endswith("The server PC last looked today at 1:20 pm. New files wait until it is on again. If this stays, tell the owner."))
        self.assertEqual(got["changed2"], 2)

    def test_after_a_damaged_list_nothing_of_the_old_one_is_left(self):
        steps = """    delete world.list.months[0].files[0].words; await press("look"); out.bad = look(); out.report = page.waits("2027-01");"""
        for width, got in on_the_page(steps).items():
            f = got["bad"]
            self.assertEqual(f["banners"], [["crit", "alert", "The list of files could not be loaded. Made-up reason. No file is shown as in or missing until it is. Reference: HUB-MADE-UP"]])
            self.assertEqual((f["rows"], f["months"], f["folder"], f["green"], f["home"]["word"]), ([], [], [], 0, "Not loaded"), width)
            self.assertNotIn("could not be read again", f["text"])
            self.assertIn("Not known which files are missing for January 2027:", got["report"])

    def test_a_list_that_cannot_be_read_again_is_not_the_server_pcs_fault(self):
        got = on_the_page("""    world.wrong.again = true; await later("2027-02-05T13:41:00+08:00"); out.lost = look();""")[375]["lost"]
        self.assertEqual(got["banners"][0][2], "This list is from today at 10:20 am. It could not be read again just now, so there may be a newer one.")
        self.assertEqual((got["green"], len(got["rows"])), (0, 5))

    # ---- A press is never lost
    def test_a_button_is_the_same_one_after_the_page_gets_the_focus(self):
        steps = """    world.now = "2027-02-05T10:43:00+08:00"; out.same = {}; world.files = [{ title: "export (9).csv", createdTime: "2027-02-05T02:42:00Z" }];
    let b = find("Show"); pointer("pointerdown", b, 1); await comeBack(); out.same.show = b.isConnected && find("Show") === b; out.during = look(); await click(b); out.after = look();
    world.now = "2027-02-05T10:46:00+08:00"; world.files = []; b = find("Download from Shopee"); let came = 0; b.addEventListener("click", (e) => { came += 1; e.preventDefault(); });
    pointer("pointerdown", b, 1); find("Look again").dispatchEvent(new FocusEvent("blur")); await settle(); await comeBack(); out.same.link = b.isConnected; await click(b); out.came = came; out.end = look();"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["same"], got["came"]), ({"show": True, "link": True}, 1), width)
            self.assertEqual(len(got["after"]["rows"]) - len(got["during"]["rows"]), 5, "the press opened the month")
            self.assertNotIn("export (9).csv", got["during"]["text"])
            self.assertIn("export (9).csv", got["after"]["text"], "the news comes right after the press")
            self.assertNotIn("export (9).csv", got["end"]["text"])

    def test_the_press_that_brings_the_window_back_finds_its_button(self):
        """The browser tells the page of the focus a moment before the press. On an old list the page has a new line at the top to draw, which moves every button."""
        steps = """    const at = () => JSON.stringify(all("button, a.in-btn").filter((b) => !b.dataset.in || b.dataset.in !== "look").map((b) => { const q = b.getBoundingClientRect(); return [q.top, q.left]; }));
    const back = async (name) => { const b = find("Show"), was = at(); dispatchEvent(new Event("focus")); const o = out[name] = { green: look().green, moved: at() !== was }; await tick(); pointer("pointerdown", b, 1); await pause(200); o.same = b.isConnected; o.banners = look().banners.length; await click(b); await settle(); o.after = look(); };
    world.now = "2027-02-05T12:20:00+08:00"; await comeBack(); world.now = "2027-02-05T12:20:30+08:00"; await back("quiet");
    world.list = JSON.parse(JSON.stringify(world.list)); world.list.looked_at = "2027-02-05T12:22:00+08:00"; world.now = "2027-02-05T12:25:00+08:00"; await comeBack(); await press("show", 0); out.green = look().green;
    world.now = "2027-02-05T15:41:00+08:00"; world.wrong.hang = "list"; await back("looks");"""
        for width, got in on_the_page(steps).items():
            self.assertEqual(got["green"], 3, "a new list between the two")
            for name in ("quiet", "looks"):       # the last look was a moment ago; a look begins and Google Drive is silent
                g = got[name]
                self.assertEqual((g["green"], g["moved"], g["same"], g["banners"]), (0, False, True, 0), (width, name))
                self.assertEqual((len(g["after"]["rows"]), len(g["after"]["banners"]), g["after"]["green"]), (10, 1, 0), "the press opened the month, and then the page says that the list is old")

    def test_the_buttons_stay_while_the_page_looks_and_when_nothing_is_new(self):
        steps = """    world.now = "2027-02-05T10:43:00+08:00"; const b = find("Show"), l = find("Look again"), n = world.drawn; dispatchEvent(new Event("focus")); out.busy = [words(l), l.getAttribute("aria-disabled"), l.isConnected]; await settle(); out.idle = [words(l), l.getAttribute("aria-disabled"), l.isConnected, b.isConnected, world.drawn - n];
    world.now = "2027-02-05T10:46:00+08:00"; dispatchEvent(new Event("focus")); l.click(); await settle(); out.told = look(); out.lists = world.asked.filter((a) => a === "list").length;"""
        got = on_the_page(steps)[1280]
        self.assertEqual((got["busy"], got["idle"]), (["Looking\u2026", "true", True], ["Look again", None, True, True, 0]))
        self.assertIn("Looked again today at 10:46 am.", got["told"]["text"], "pressed while it was looking already: the answer is told")
        self.assertEqual(got["lists"], 2, "and that look read the list, so no other one follows")

    def test_a_press_by_keyboard_or_let_go_outside_does_not_hold_the_page(self):
        steps = """    const news = async (now, title) => { world.now = now; world.files = [{ title, createdTime: "2027-02-05T02:42:00Z" }]; await comeBack(); return view.innerText.includes(title); }, key = (t, k) => find("Show").dispatchEvent(new KeyboardEvent(t, { key: k, bubbles: true }));
    key("keydown", " "); out.n = [await news("2027-02-05T10:43:00+08:00", "a.csv")]; key("keyup", " "); await settle(); out.n.push(view.innerText.includes("a.csv"));
    pointer("pointerdown", find("Show"), 1); out.n.push(await news("2027-02-05T10:46:00+08:00", "b.csv")); pointer("pointermove", view, 0); await settle(); out.n.push(view.innerText.includes("b.csv"));
    pointer("pointerdown", find("Show"), 1); dispatchEvent(new Event("blur")); await settle(); out.n.push(await news("2027-02-05T10:49:00+08:00", "c.csv"));"""
        self.assertEqual(on_the_page(steps)[1280]["n"], [False, True, False, True, True])

    def test_a_tap_arrives_on_its_button_also_when_the_click_comes_after_the_finger(self):
        """After a finger the browser sends the click a moment later. What came in meanwhile is drawn after that click."""
        steps = """    out.same = []; const news = (now, title) => { world.now = now; world.files = [{ title, createdTime: "2027-02-05T02:42:00Z" }]; };
    news("2027-02-05T10:43:00+08:00", "a.csv"); let b = find("Show"); pointer("pointerdown", b, 1); await comeBack(); out.same.push(await tapped(b)); out.show = look();
    let came = 0; const count = (e) => { came += 1; e.preventDefault(); }; news("2027-02-05T10:46:00+08:00", "b.csv"); b = find("Download from Shopee"); b.addEventListener("click", count); pointer("pointerdown", b, 1); await comeBack(); pointer("pointerup", b, 0); await tick();
    const c = find("Look again"); pointer("pointerdown", c, 1); out.same.push(b.isConnected); b.click(); await settle(); out.same.push(c.isConnected); out.held = look(); out.same.push(await tapped(c)); out.came = came; out.last = look();"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["same"], got["came"]), ([True] * 4, 1), width)
            self.assertEqual(len(got["show"]["rows"]), 10, "the tap opened the month")
            self.assertIn("a.csv", got["show"]["text"], "the news comes right after the click")
            self.assertNotIn("b.csv", got["held"]["text"], "the first tap's click does not draw under the next finger")
            self.assertIn("b.csv", got["last"]["text"])
            self.assertIn("Looked again today at 10:46 am", got["last"]["text"])

    def test_a_touch_that_is_no_tap_holds_the_page_for_a_moment_only(self):
        steps = """    const news = async (now, title) => { world.now = now; world.files = [{ title, createdTime: "2027-02-05T02:42:00Z" }]; pointer("pointerdown", find("Show"), 1); await comeBack(); }, seen = (t) => view.innerText.includes(t);
    await news("2027-02-05T10:43:00+08:00", "a.csv"); pointer("pointercancel", view, 0); await settle(); out.n = [seen("a.csv")];
    await news("2027-02-05T10:46:00+08:00", "b.csv"); pointer("pointerup", view, 0); await settle(); out.n.push(seen("b.csv")); const wait = () => new Promise((r) => setTimeout(r, 600)); await wait(); out.n.push(seen("b.csv"));
    await news("2027-02-05T10:49:00+08:00", "c.csv"); pointer("pointerup", view, 0); await tick(); pointer("pointerdown", find("Show"), 1); await wait(); out.n.push(seen("c.csv")); pointer("pointercancel", view, 0); await settle(); out.n.push(seen("c.csv"));"""
        self.assertEqual(on_the_page(steps)[375]["n"], [True, False, True, False, True], "a swipe has no click; a finger that lifts elsewhere may have one; the next finger on the screen holds the page again")

    def test_a_link_keeps_the_keyboard_focus_when_the_page_is_drawn_again(self):
        """Through the Hub's own way of drawing (hub_place.js), which finds a thing again by its data- marks."""
        steps = """    ["band", "tabs", "bar"].forEach((n) => { const e = document.createElement("div"); e.id = n; document.body.insertBefore(e, view); }); const by = (n) => document.getElementById(n);
    world.hold = XBHubPlace.make({ view, band: by("band"), tabs: by("tabs"), bar: by("bar"), root: document.documentElement, pages: () => [], now: () => ({}) }).hold; const at = () => { const e = document.activeElement, r = e.closest("tr"); return words(e) + "|" + (r ? r.dataset.file : ""); };
    out.at = []; let n = 43; for (const [i, j] of [[0, 0], [1, 0], [2, 0]]) { const e = all("a", all("tr[data-file]")[i])[j]; e.focus(); const was = at(), d = world.drawn; world.now = "2027-02-05T10:" + n + ":00+08:00"; world.files = [{ title: n + ".csv", createdTime: "2027-02-05T02:42:00Z" }]; n += 2; await comeBack(); out.at.push([was, at(), e.isConnected, world.drawn > d]); }
    find("Download from Lazada").focus(); world.now = "2027-02-05T10:52:00+08:00"; world.list = JSON.parse(JSON.stringify(world.list)); world.list.looked_at = "2027-02-05T10:51:00+08:00"; Object.assign(world.list.months[4].files[0], { status: "checked", words: "In, checked", file: "a.pdf" });
    out.was = at(); await comeBack(); out.up = [at(), all("tr[data-file]")[0].dataset.file];"""
        for screen in SCREENS:       # one at a time: two frames take the focus from each other
            width, got = on_the_page(steps, [screen]).popitem()
            self.assertEqual(got["at"], [[t, t, False, True] for t in ("Download from Shopee|shopee_statement", "Download from Lazada|lazada_income", "Download from Lazada|lazada_balance")], width)
            self.assertEqual((got["was"], got["up"]), ("Download from Lazada|lazada_income", ["Download from Lazada|lazada_income", "lazada_income"]), "also when a file above it is in now")

    def test_show_older_months_moves_on_to_the_first_one_that_it_added(self):
        for width, got in on_the_page("""    find("Show 1 older month").focus(); await press("all"); out.all = look();""").items():
            self.assertEqual(got["all"]["focus"], "Show|2026-09", width)

    def test_the_words_help_somebody_who_is_here_for_the_first_time(self):
        for width, got in on_the_page().items():
            f = got["first"]
            self.assertIn("Import files Any name is fine, and several at once. The server PC tells which file it is, checks it and names it. Import files Open the folder How to get the files", f["text"])
            self.assertIn("What waits for it", f["text"])
            self.assertNotRegex(f["text"], r"(?<!What w)(?<!what w)\bWaits for it", width)


BAND = """<!doctype html><meta name="viewport" content="width=device-width"><style>* { box-sizing: border-box; } body { margin: 0; padding: 16px; font: 15px/1.55 Verdana, "DejaVu Sans", sans-serif; } button { font: inherit; padding: 6px 12px; }
%(css)s</style><div id="top"></div><script>%(js)s</script><script>
document.getElementById("top").innerHTML = window.XBDashTop.bandHtml({ title: "Made-up Hub", tabs: %(tabs)s, current: "inputs" });
setTimeout(function () { var n = document.querySelector(".xbt-tabs"); window.__xbt_result = { over: n.scrollWidth - n.clientWidth, names: [].map.call(n.children, function (b) { return b.innerText.trim(); }), inside: innerWidth - n.lastElementChild.getBoundingClientRect().right }; window.__xbt_done = true; }, 0);
</script>"""


class TheMenuOnAPhone(unittest.TestCase):
    def test_six_page_tabs_fit_side_by_side(self):
        """Inputs is the sixth: it stood outside the window at 375 px. The test's font is wider than the Hub's."""
        tabs = [{"id": "home", "label": "Home"}, {"id": "report", "label": "Marketplace report", "short": "Market"}, {"id": "sales", "label": "Sales & margin", "short": "Sales"}, {"id": "buying", "label": "Buying"},
                {"id": "consign", "label": "Consignment", "short": "Consign"}, {"id": "inputs", "label": "Inputs"}]
        shared = ROOT / "dashboards" / "shared"
        page = BAND % {"css": (shared / "xb_dash_top.css").read_text(encoding="utf-8") + (HUB / "hub_place.css").read_text(encoding="utf-8"), "js": (shared / "xb_dash_top.js").read_text(encoding="utf-8"), "tabs": json.dumps(tabs)}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            for f in run_chrome(page, tmp, [("phone", 375, 400), ("computer", 1280, 400)]):
                with self.subTest(width=f["width"]):
                    self.assertEqual(f["result"]["over"], 0)
                    self.assertGreaterEqual(f["result"]["inside"], 0)
                    self.assertEqual(f["result"]["names"][-1], "Inputs")


class TheWords(unittest.TestCase):
    def test_the_module_holds_no_second_list_and_says_accountant(self):
        s = (HUB / "hub_inputs.js").read_text(encoding="utf-8")
        for word in ("Income Overview", "Balance", "monthly_report", "Income.released", "PDF"):
            self.assertNotIn(word, s, "kinds, menu paths and file names come from the list")
        self.assertIsNone(re.search(r"finance", s + (HUB / "hub_inputs.css").read_text(encoding="utf-8"), re.I))
        self.assertIsNone(re.search(r"#[0-9a-f]{3,8}\b|font-family", (HUB / "hub_inputs.css").read_text(encoding="utf-8").replace("#520", ""), re.I), "colours and fonts are the page's own")


if __name__ == "__main__":
    unittest.main()
