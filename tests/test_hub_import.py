"""Offline tests for the Hub's import button (dashboards/hub/hub_import.js, #520): what goes to Google Drive, what happens when Google Drive
does not answer, and what a person reads. With Node against a made-up Google Drive, and on the page itself with headless Chrome. Made-up files
only; no network. That the server PC takes what the page sends is tested in test_marketplace_file_desk.py."""

import base64
import hashlib
import json
import re
import subprocess
import unittest

from tests.test_hub_files import HUB, LIST, NOW, SCREENS, changed, loose, on_the_page

PART = 720 * 1024
WIDE = ("wide computer", 1536, 900)
SAID_BY_CLAUDE = ("needs_reauth", "server_not_connected", "server_not_found", "selection_required", "not_in_manifest", "blocked_by_policy", "approval_required", "consent_required", "tool_error",
                  "bad_request", "rate_limited", "capability_disabled", "capability_removed", "transform_error", "not_granted", "held_export")      # it was not done, for sure
NOBODY_KNOWS = ("server_unavailable", "upstream_error", "response_too_large", "cancelled")

DRIVE = """
const M = require(process.argv[1]), x = JSON.parse(require("fs").readFileSync(0, "utf8")), late = global.setTimeout, waits = [];
global.setTimeout = (f, ms, ...a) => { waits.push(ms); return late(f, 0, ...a); };      // nobody waits in a test
// plan: what happens to each call: "ok", "lost <code>" (it is there, and the answer did not come), "gone <code>" (nothing happened), "never" (no answer at all), "odd" (an answer without an id)
const world = { files: [], sent: [], looks: 0, plan: [], list: {}, folder: "", takes: { endings: ["csv", "pdf", "xlsx"], most: 26214400 }, seen: [], done: 0 };
const put = (input) => world.files.push({ id: "MADE-UP-" + world.files.length, title: input.title });
const s = M.make({ esc: (t) => t, now: () => x.now, takes: () => world.takes, changed: () => world.seen.push(lines()), done: () => { world.done += 1; },
  told: (sha, since) => world.list[sha] && (world.list[sha].isIn || since) ? world.list[sha] : null,
  folder: async () => { world.looks += 1; if (world.folder) throw { code: world.folder }; return { id: "FOLDER-MADE-UP", files: world.files.slice() }; },
  create: async (input) => { world.sent.push(input); if (world.onSend) world.onSend(); const [what, code] = (world.plan.shift() || "ok").split(" "); if (what === "never") return new Promise(() => {}); if (what !== "gone") put(input); if (code) throw { code, retryAfterMs: 7000 }; return what === "odd" ? { note: "made up" } : { id: "MADE-UP", title: input.title }; } });
const lines = () => [...s.html().matchAll(/<li><span class="pill (\\w+)">(.*?)<\\/span><span><b>(.*?)<\\/b>(?:<span class="in-small">(.*?)<\\/span>)?/g)].map((m) => [m[3], m[2], m[4] || "", m[1]]);
const file = (name, size, saved, fill) => new File([new Uint8Array(size).map((_, i) => (i * 7 + (fill || 0)) % 251)], name, { lastModified: Date.parse(saved || x.now) });
const shaOf = async (f) => Buffer.from(await crypto.subtle.digest("SHA-256", await f.arrayBuffer())).toString("hex"), P = M.PART;
(async () => { %s })().then((out) => { process.stdout.write(JSON.stringify(out === undefined ? null : out)); process.exit(0); }, (e) => { console.error(e); process.exit(1); });
"""


def js(steps, /, **x):
    p = subprocess.run(["node", "-e", DRIVE.replace("%s", steps), str(HUB / "hub_import.js")], input=json.dumps({"now": NOW, **x}), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class WhatIsSent(unittest.TestCase):
    def test_a_large_file_goes_in_parts_that_make_it_again(self):
        size = 2 * PART + 5
        got = js("await s.add([file('Order details (3).csv', x.size, '2027-02-04T21:05:07.9+08:00')]); return { sent: world.sent, looks: world.looks, lines: lines(), said: s.said() };", size=size)
        whole = bytes((i * 7) % 251 for i in range(size))
        pieces = [base64.b64decode(call["base64Content"]) for call in got["sent"]]
        self.assertEqual((b"".join(pieces) == whole, [len(p) for p in pieces]), (True, [PART, PART, 5]))
        self.assertTrue(all(len(json.dumps(call)) < 1024 * 1024 for call in got["sent"]), "a call holds 1 MiB")
        name = f"Order details (3).csv.{hashlib.sha256(whole).hexdigest()}.20270204-210507"
        for n, call in enumerate(got["sent"], 1):
            call.pop("base64Content")
            self.assertEqual(call, {"title": f"{name}.{n}-of-3.xbpart", "parentId": "FOLDER-MADE-UP", "contentMimeType": "application/octet-stream", "disableConversionToGoogleType": True})
        self.assertEqual((got["looks"], got["said"]), (1, "1 file sent."))
        self.assertEqual(got["lines"], [["Order details (3).csv", "Sent, being checked", "The server PC looks at it within about 15 minutes.", "info"]])

    def test_a_small_file_is_one_part_so_its_time_and_its_sha256_go_along(self):
        for size, parts in ((1, 1), (PART, 1), (PART + 1, 2)):
            titles = js("await s.add([file('a.pdf', x.size)]); return world.sent.map((c) => c.title);", size=size)
            self.assertEqual([re.search(r"\.20270205-104100\.(\d-of-\d)\.xbpart$", t)[1] for t in titles], [f"{n}-of-{parts}" for n in range(1, parts + 1)])

    def test_six_files_at_once_go_one_after_the_other(self):
        got = js("await s.add([1, 2, 3, 4, 5, 6].map((n) => file(n + '.csv', 10, '', n))); return { sent: world.sent.map((c) => c.title[0]), looks: world.looks, first: world.seen[1], lines: lines().map((l) => l[1]), said: s.said(), done: world.done };")
        self.assertEqual((got["sent"], got["looks"], got["said"], got["done"]), (list("123456"), 1, "6 files sent.", 1))
        self.assertEqual([line[1] for line in got["first"]], ["Sending"] + ["Waits its turn"] * 5)
        self.assertEqual(got["lines"], ["Sent, being checked"] * 6)

    def test_a_file_that_is_in_is_not_sent(self):
        got = js("const f = file('again.csv', 10); world.list[await shaOf(f)] = { isIn: true, tone: 'ok', pill: 'In, checked', words: 'It is the December 2026 file of: made up.' }; await s.add([f]); return { sent: world.sent.length, lines: lines(), said: s.said() };")
        self.assertEqual(got, {"sent": 0, "lines": [["again.csv", "In, checked", "You have this one already, so it was not sent. It is the December 2026 file of: made up.", "ok"]], "said": ""})

    def test_only_the_parts_that_are_not_there_are_sent(self):
        """Also when the others went under another name of the same file. One that was saved at another time is not there: the desk goes by that time."""
        got = js("""const f = file('mine.csv', 2 * P + 5), sha = await shaOf(f), at = f.lastModified; world.files = [1, 3].map((n) => ({ id: "x" + n, title: M.partName("renamed.csv", sha, at, n, 3) }));
            world.files.push({ id: "y", title: M.partName("mine.csv", "ab".repeat(32), at, 2, 3) }, { id: "z", title: M.partName("mine.csv", sha, at, 2, 4) }, { id: "v", title: M.partName("mine.csv", sha, at - 1000, 2, 3) }, { id: "w", title: "mine.csv" });
            await s.add([f]); const n = world.sent.length; await s.add([f]); return { sent: world.sent.map((c) => c.title.slice(-14)), n, lines: lines().length };""")
        self.assertEqual(got, {"sent": [".2-of-3.xbpart"], "n": 1, "lines": 1}, "a second press sends nothing twice, and one file is one line")

    def test_a_browser_that_does_not_know_when_a_file_was_saved(self):
        """Row 269. It says the time of now, another one each time that it is asked. So the page asks once, and finds its own parts again."""
        for plan, sent in ((["ok", "lost server_unavailable", "ok"], [1, 2, 3]), (["ok", "gone server_unavailable", "ok", "ok"], [1, 2, 2, 3])):
            got = js("""world.plan = x.plan; let now = Date.parse(x.now); const f = file('photo app.csv', 2 * P + 5); Object.defineProperty(f, 'lastModified', { get: () => (now += 4000) });
                await s.add([f]); if (s.html().includes('Try again')) await s.again();
                return { sent: world.sent.map((c) => M.partOf(c.title).n), times: new Set(world.sent.map((c) => M.partOf(c.title).saved)).size, files: world.files.length, lines: lines().map((l) => l[1]) };""", plan=plan)
            self.assertEqual(got, {"sent": sent, "times": 1, "files": 3, "lines": ["Sent, being checked"]}, plan)

    def test_the_same_content_saved_later_is_sent(self):
        """The first one was refused for its time, and nothing has changed at the platform since."""
        got = js("""await s.add([file('a.csv', P + 5, '2027-01-31T18:00:00+08:00')]); await s.add([file('a (1).csv', P + 5, '2027-02-03T09:00:00+08:00')]);
            return { sent: world.sent.map((c) => c.title.replace(/[0-9a-f]{64}/, "SHA")), lines: lines().map((l) => l.slice(0, 2)) };""")
        self.assertEqual(got, {"sent": [f"{name}.SHA.{at}.{n}-of-2.xbpart" for name, at in (("a.csv", "20270131-180000"), ("a (1).csv", "20270203-090000")) for n in (1, 2)],
                               "lines": [["a (1).csv", "Sent, being checked"]]})

    def test_the_same_file_picked_twice_is_one_line(self):
        got = js("await s.add([file('a.csv', 10), file('copy of a.csv', 10)]); return { sent: world.sent.length, lines: lines().map((l) => l[0]) };")
        self.assertEqual(got, {"sent": 1, "lines": ["copy of a.csv"]})

    def test_what_the_server_pc_would_not_take_is_not_sent(self):
        got = js("""await s.add([file('photo.jpg', 10), file('no ending', 10), file('a.csv.crdownload', 10), file('empty.pdf', 0), file('large.xlsx', 26214401), file('GOOD.CSV', 10)]);
            return { sent: world.sent.map((c) => c.title.slice(0, 8)), lines: lines(), said: s.said(), again: s.html().includes("Try again") };""")
        other = "Not a file from this list: those end in .csv, .pdf or .xlsx."
        self.assertEqual([line[:3] for line in got["lines"]], [
            ["photo.jpg", "Not sent", other], ["no ending", "Not sent", other], ["a.csv.crdownload", "Not sent", "The download was not finished. Download the file again."],
            ["empty.pdf", "Not sent", "The file is empty. Download it again."], ["large.xlsx", "Not sent", "It is too large for a file from this list: more than 25 MB."],
            ["GOOD.CSV", "Sent, being checked", "The server PC looks at it within about 15 minutes."]])
        self.assertEqual((got["sent"], got["said"], got["again"]), (["GOOD.CSV"], "1 file sent. 5 files not sent.", False), "sending those again would change nothing")

    def test_a_file_that_the_computer_cannot_read_stops_no_other(self):
        got = js("const bad = file('moved.csv', 10); bad.arrayBuffer = async () => { throw new Error('made up'); }; await s.add([bad, file('b.csv', 10)]); return lines().map((l) => l.slice(0, 3));")
        self.assertEqual(got, [["moved.csv", "Not sent", "This computer could not read the file. It was moved, changed or is open in another program. Pick it again."],
                               ["b.csv", "Sent, being checked", "The server PC looks at it within about 15 minutes."]])


class WhenGoogleDriveDoesNotTakeIt(unittest.TestCase):
    def test_no_answer_and_it_is_there(self):
        """The part went in, and only the answer was lost. The folder says so, and nothing goes twice."""
        for code in NOBODY_KNOWS:
            got = js("world.plan = ['ok', 'lost ' + x.code]; await s.add([file('a.csv', 2 * P + 5)]); return { sent: world.sent.length, looks: world.looks, line: lines()[0][1] };", code=code)
            self.assertEqual(got, {"sent": 3, "looks": 2, "line": "Sent, being checked"}, code)

    def test_no_answer_and_it_is_not_there(self):
        """It is not sent again by itself: it can still be on its way. After a press only what is missing goes."""
        for step in ("gone upstream_error", "never", "odd"):
            got = js("""world.plan = ['ok', x.step]; if (x.step === 'odd') { const f = world.files.push; world.files.push = function (r) { return world.sent.length === 2 ? 0 : f.call(this, r); }; }
                await s.add([file('a.csv', 2 * P + 5), file('b.csv', 10)]); const first = { sent: world.sent.length, lines: lines().map((l) => l.slice(0, 3)), said: s.said(), again: s.html().includes("Try again") };
                await s.again(); return { first, sent: world.sent.map((c) => c.title.slice(0, 5) + c.title.slice(-13, -7)), last: lines().map((l) => l[1]), said: s.said() };""", step=step)
            self.assertEqual(got["first"], {"sent": 2, "said": "1 file not sure. 1 file not sent.", "again": True, "lines": [
                ["a.csv", "Not sure", "Google Drive did not answer in time, so a part may be missing. Press Try again: only what is not there is sent."],
                ["b.csv", "Not sent", "It was not its turn yet, because the file before it could not be sent."]]}, step)
            self.assertEqual((got["sent"], got["last"], got["said"]), (["a.csv1-of-3", "a.csv2-of-3", "a.csv2-of-3", "a.csv3-of-3", "b.csv1-of-1"], ["Sent, being checked"] * 2, "2 files sent."), step)

    def test_no_answer_and_the_folder_cannot_be_read_either(self):
        got = js("world.plan = ['lost cancelled']; world.onSend = () => { world.folder = 'upstream_error'; }; await s.add([file('a.csv', 10)]); return [world.sent.length, lines()[0][1]];")
        self.assertEqual(got, [1, "Not sure"])

    def test_a_file_that_is_not_sure_is_counted_as_that(self):
        """It may well be there, so the line for all may not say that it was not sent."""
        got = js("""world.plan = ['ok', 'gone upstream_error']; await s.add([file('a.csv', 10), file('b.csv', 10, '', 1), file('photo.jpg', 10)]); const one = s.said(); await s.again(); return [one, s.said()];""")
        self.assertEqual(got, ["1 file sent. 1 file not sure. 1 file not sent.", "2 files sent. 1 file not sent."])

    def test_too_many_requests_are_waited_for(self):
        """Google Drive did not look at the call at all, so the same part goes again, and only then."""
        got = js("""world.plan = ['gone rate_limited', 'gone rate_limited', 'ok']; await s.add([file('a.csv', 10)]); const ok = [world.sent.length, lines()[0][1], waits.filter((w) => w === 7000).length];
            world.plan = ['gone rate_limited', 'gone rate_limited', 'gone rate_limited', 'ok']; await s.add([file('b.csv', 10, '', 3)]); return { ok, then: [world.sent.length, lines()[1].slice(1, 3)] };""")
        self.assertEqual(got, {"ok": [3, "Sent, being checked", 2], "then": [6, ["Not sent", "Google Drive had too many requests. Wait a minute. Then press Try again."]]})

    def test_a_refusal_ends_the_press_and_the_next_press_asks_anew(self):
        for code in (*[c for c in SAID_BY_CLAUDE if c != "rate_limited"], "a_new_code"):
            got = js("""world.plan = ['gone ' + x.code]; await s.add([file('a.csv', 10), file('b.csv', 10, '', 1), file('c.csv', 10, '', 2)]); const first = lines(), sent = world.sent.length;
                await s.again(); return { first, sent, then: lines().map((l) => l[1]), looks: world.looks };""", code=code)
            self.assertEqual((got["sent"], [line[1] for line in got["first"]]), (1, ["Not sent"] * 3), code)
            self.assertRegex(got["first"][0][2], r"Try again|owner")
            self.assertNotIn(code, json.dumps(got["first"]))
            self.assertEqual((got["then"], got["looks"]), (["Sent, being checked"] * 3, 2), code)

    def test_nothing_is_sent_into_a_folder_that_cannot_be_read(self):
        for code, words in (("no_folder", "Your Google account cannot open the upload folder. Ask the owner."), ("upstream_error", "The upload folder could not be read, so nothing was sent. Wait a minute. Then press Try again."),
                            ("not_in_manifest", "This page may not add files to Google Drive for you. Allow it in the page's permissions. Then press Try again."), ("timeout", "The upload folder could not be read, so nothing was sent. Wait a minute. Then press Try again.")):
            self.assertEqual(js("world.folder = x.code; await s.add([file('a.csv', 10)]); return [world.sent.length, lines()[0][1], lines()[0][2]];", code=code), [0, "Not sent", words])


class WhatItSays(unittest.TestCase):
    def test_nothing_is_called_in_before_the_list_says_so(self):
        got = js("""const f = file('a.csv', 10), sha = await shaOf(f); await s.add([f]); const out = [JSON.stringify(world.seen) + s.said(), s.waits()];
            world.list[sha] = { isIn: false, tone: "warn", pill: "Not used", words: "Made-up reason." }; out.push(lines()[0], s.waits());
            world.list[sha] = { isIn: true, tone: "ok", pill: "In, checked", words: "Made-up month." }; out.push(lines()[0]); return out;""")
        self.assertNotRegex(got[0], r"(?i)\bin,|\bthere\b|\barrived\b")
        self.assertEqual(got[1:], [True, ["a.csv", "Not used", "Made-up reason.", "warn"], False, ["a.csv", "In, checked", "Made-up month.", "ok"]])

    def test_an_answer_is_awaited_for_45_minutes(self):
        """Then the page stops asking Google Drive each minute, also when it stays open for days."""
        got = js("""await s.add([file('a.csv', 10)]); const at = Date.parse(x.now), out = []; for (const m of [44, 46, 3000]) { x.now = new Date(at + m * 60000).toISOString(); out.push(s.waits()); } return out;""")
        self.assertEqual(got, [True, False, False])

    def test_what_is_settled_makes_room_for_the_next_files(self):
        got = js("""const f = file('in.csv', 10); await s.add([f, file('photo.jpg', 3), file('sent.csv', 10, '', 5)]); world.list[await shaOf(f)] = { isIn: true, tone: "ok", pill: "In, checked", words: "" };
            await s.add([file('new.csv', 10, '', 9)]); return lines().map((l) => l[0]);""")
        self.assertEqual(got, ["sent.csv", "new.csv"])

    def test_files_picked_while_it_sends_wait_their_turn(self):
        got = js("const a = s.add([file('a.csv', 10)]), b = s.add([file('b.csv', 10, '', 4)]); const during = [s.sends(), s.said()]; await a; await b; return { during, last: lines().map((l) => l[1]), sends: s.sends(), done: world.done };")
        self.assertEqual(got, {"during": [True, "Sending: 2 files to go. Leave this page open until it is done."], "last": ["Sent, being checked"] * 2, "sends": False, "done": 1})

    def test_every_word_goes_through_esc(self):
        self.assertIn("env.esc(x.name)", (HUB / "hub_import.js").read_text(encoding="utf-8"))
        got = on_the_page("""    await pick(['<img src=x onerror="window.__bad=1">.csv', "x"]); out.now = look(); out.bad = window.__bad || 0;""", SCREENS[:1])[1280]
        self.assertEqual((got["now"]["code"], got["bad"], got["now"]["mine"][0][2]), (0, 0, '<img src=x onerror="window.__bad=1">.csv'))


class OnThePage(unittest.TestCase):
    """In Chrome: the picking of files, the lines, and the server PC's answer on the list."""

    FILES = '["Order details.csv", "a;b\\n1;2", "2027-02-04T21:05:07+08:00"], ["export (4).xlsx", "made up", "2027-02-04T21:06:00+08:00"]'

    def test_from_the_press_to_the_answer(self):
        """Every width. The page stays as it is while it sends, and the answer comes by itself."""
        steps = """    const at = () => Math.round(find("Import files").getBoundingClientRect().top), was = at(), drawn = world.drawn; let go; world.wrong.slow = new Promise((r) => { go = r; });
    await pick(%s); out.during = look(); out.place = [at() - was, world.drawn - drawn]; world.wrong = {}; go(); for (let i = 0; i < 6; i++) await settle(); out.sent = look(); out.titles = world.sent.map((c) => [c.title, atob(c.base64Content), c.parentId]);
    const sha = world.sent.map((c) => c.title.split(".")[2]), l = JSON.parse(JSON.stringify(world.list)); l.looked_at = "2027-02-05T10:55:00+08:00";
    Object.assign(l.months[4].files[3], { status: "waits", words: "In, waits for a made-up file", why: "", file: "made-up.csv", sha256: [sha[0]], id: undefined, changed: undefined }); delete l.months[4].files[3].id; delete l.months[4].files[3].changed;
    const f = world.files[world.files.length - 1]; l.loose = [{ name: "export (4).xlsx", code: "changed", reason: "cut_off", words: "The file is not whole. Download it again.", id: f.id, changed: "2027-02-05T10:41:00+08:00", parts: { have: 1, of: 1, sha256: sha[1] } }];
    world.list = l; const n = world.asked.length; await later("2027-02-05T10:56:00+08:00"); await settle(); out.answer = look(); const m = world.asked.length; out.asked2 = m - n; await later("2027-02-05T10:57:00+08:00"); out.asked3 = world.asked.length - m;""" % self.FILES
        for width, got in on_the_page(steps, [*SCREENS, WIDE]).items():
            with self.subTest(width=width):
                self.assertEqual([m[:3] for m in got["during"]["mine"]], [["Sending", "info", "Order details.csv"], ["Waits its turn", "idle", "export (4).xlsx"]])
                self.assertEqual((got["during"]["told"], got["place"]), ("Sending: 2 files to go. Leave this page open until it is done.", [0, 0]), "the button keeps its place, and nothing else is drawn")
                self.assertEqual([m[0] for m in got["sent"]["mine"]], ["Sent, being checked"] * 2)
                self.assertEqual((got["sent"]["told"], got["sent"]["folder"]), ("2 files sent.", got["first"]["folder"]), "they stand beside the button, not a second time in the folder")
                self.assertRegex(got["titles"][0][0], r"^Order details\.csv\.[0-9a-f]{64}\.20270204-210507\.1-of-1\.xbpart$")
                self.assertEqual(got["titles"][0][1:], ["a;b\n1;2", "FOLDER-MADE-UP"])
                self.assertEqual([m for m in got["answer"]["mine"]], [
                    ["In, waits for a made-up file", "info", "Order details.csv", "It is the January 2027 file of: Lazada income, CSV."], ["Not used", "warn", "export (4).xlsx", "The file is not whole. Download it again."]])
                self.assertEqual((got["asked2"], got["asked3"]), (3, 0), "it asks each minute until the server PC has answered for every file")
                for at in ("during", "sent", "answer"):
                    self.assertEqual((got[at]["wide"], got[at]["low"], got[at]["cut"]), (0, [], []), at)

    def test_not_sent_and_try_again(self):
        steps = """    world.wrong.create = "tool_error"; await pick(%s); out.no = look(); world.wrong = {}; all('[data-in="again"]')[0].focus(); await press("again"); for (let i = 0; i < 4; i++) await settle(); out.yes = look(); out.at = world.focus;""" % self.FILES
        for screen in SCREENS:
            width, got = on_the_page(steps, [screen]).popitem()
            self.assertEqual([m[:2] for m in got["no"]["mine"]], [["Not sent", "crit"]] * 2)
            self.assertEqual(got["no"]["mine"][0][3], "Google Drive refused it. Your Google account may have no right to add files to this folder. Ask the owner.")
            self.assertEqual((got["no"]["told"], got["no"]["low"], got["no"]["wide"]), ("2 files not sent.", [], 0), width)
            self.assertEqual(([m[0] for m in got["yes"]["mine"]], got["at"]), (["Sent, being checked"] * 2, "Import files|"), "the button is gone, so the keyboard goes on from the other one")

    def test_no_right_to_the_folder_is_told_apart(self):
        """Another folder of the same name is not the list's, and only a missing right is the owner's business. Only the look of the press fails here, so its line stays to be read."""
        steps = """    const from = world.asked.length, first = () => world.asked.slice(from).filter((a) => a.startsWith("folder ")).length === 1;
    world.wrong = Object.defineProperty({}, x.what, { get: () => first() ? x.value : undefined }); await pick(%s); for (let i = 0; i < 4; i++) await settle(); out.no = look(); out.sent = world.sent.length;""" % self.FILES
        no_right, no_look = "Your Google account cannot open the upload folder. Ask the owner.", "The upload folder could not be read, so nothing was sent. Wait a minute. Then press Try again."
        for what, value, words in (("unseen", True, no_right), ("folder", "folder_missing", no_right), ("files", "folder_missing", no_right), ("folder", "network", no_look)):
            got = on_the_page(steps, SCREENS[:1], what=what, value=value)[1280]
            self.assertEqual((got["sent"], got["no"]["mine"][0][0], got["no"]["mine"][0][3]), (0, "Not sent", words), (what, value))

    def test_after_a_press_the_page_reads_the_folder_again(self):
        """Once to see what is there, and once more when it is done: then the parts stand on the page also after it was opened anew."""
        steps = """    const n = () => world.asked.filter((a) => a.startsWith("folder ")).length, was = n(); await pick(%s); for (let i = 0; i < 4; i++) await settle(); out.looks = n() - was;""" % self.FILES
        self.assertEqual(on_the_page(steps, SCREENS[:1])[1280]["looks"], 2)

    def test_a_look_into_the_folder_that_never_ends_ends_the_press(self):
        steps = """    world.wrong.hang = x.where; await pick(%s); out.during = look(); world.wrong = {}; await over(); for (let i = 0; i < 4; i++) await settle(); out.after = look(); out.sent = world.sent.length;
    await press("again"); for (let i = 0; i < 4; i++) await settle(); out.again = look();""" % self.FILES
        for where in ("folder", "files"):
            got = on_the_page(steps, SCREENS[:1], where=where)[1280]
            self.assertEqual((got["during"]["mine"][0][0], got["sent"], got["after"]["mine"][0][0], got["after"]["mine"][0][3], got["after"]["told"]),
                             ("Sending", 0, "Not sent", "The upload folder could not be read, so nothing was sent. Wait a minute. Then press Try again.", "2 files not sent."), where)
            self.assertEqual([m[0] for m in got["again"]["mine"]], ["Sent, being checked"] * 2, "Try again works")

    def test_the_reader_goes_to_another_page_while_it_sends(self):
        steps = """    let go; world.wrong.slow = new Promise((r) => { go = r; }); await pick(%s); world.on = "line"; view.innerHTML = "<p>Home</p>"; go(); for (let i = 0; i < 6; i++) await settle(); out.home = view.innerHTML; world.on = "page"; draw(); await settle(); out.back = look();""" % self.FILES
        got = on_the_page(steps, SCREENS[:1])[1280]
        self.assertEqual((got["home"], [m[0] for m in got["back"]["mine"]]), ("<p>Home</p>", ["Sent, being checked"] * 2))

    def test_the_press_opens_the_browsers_own_window(self):
        steps = """    const box = document.querySelector("body > input[type=file]"); let n = 0; box.click = () => { n += 1; }; await press("import"); out.n = [n, box.multiple, box.hidden, box.accept];"""
        self.assertEqual(on_the_page(steps, SCREENS[:1])[1280]["n"], [1, True, True, ""], "a phone greys out good files when the page names endings")

    def test_there_is_no_button_without_a_list_or_a_folder(self):
        for more in ({"list": None}, {"wrong": {"status": "failed"}}, {"wrong": {"unseen": True}}, {"list": changed(lambda d: d.update(schema="xb.marketplace_files.v2"))}):
            self.assertNotIn("Import files", on_the_page(screens=SCREENS[:1], **more)[1280]["first"]["text"], more)
        old = on_the_page(screens=SCREENS[:1], list=changed(lambda d: d.update(looked_at="2027-02-04T10:20:00+08:00")))[1280]["first"]
        self.assertIn("Import files", old["text"], "a file can wait for the server PC")

    def test_the_guide_beside_the_button(self):
        """Which files, where to click and for which days: all of it out of the list, for the oldest month with something to do."""
        steps = """    const g = view.querySelector("details.in-guide"); g.open = true; await settle(); out.guide = { line: words(g.querySelector("summary")), title: g.querySelector("summary").dataset.title, items: all("li", g).map(words), links: all("a", g).map((a) => a.getAttribute("href")), box: g.className }; out.open = look();"""
        for width, got in on_the_page(steps, [*SCREENS, WIDE]).items():
            jan = LIST["months"][4]["files"]
            asked = [f for f in jan if f["path"] and f["choose"]]
            self.assertEqual((got["guide"]["line"], got["guide"]["title"]), ("How to get the files", "How to get the files for January 2027"))
            self.assertEqual(got["guide"]["items"], [f"{f['name']} {f['path']} Days: {f['choose']} Open {f['platform']}" for f in asked])
            self.assertIn("how-box", got["guide"]["box"], "the Hub shows it as its one pop-up")
            self.assertEqual((got["open"]["wide"], got["open"]["low"], got["open"]["cut"]), (0, [], []), width)


class TheAnswerOfTheServerPc(unittest.TestCase):
    """told() in hub_inputs.js: only a look after the sending knows the parts."""

    SHA = "ab" * 32

    def told(self, change, since="2027-02-05T10:00:00+08:00", now=NOW):
        from tests.test_hub_files import js as page_js
        return page_js("return I.told(I.read(x.list), x.sha, x.since, x.now);", {"list": changed(change), "sha": self.SHA, "since": since, "now": now})

    def part(self, reason="parts_arriving", code="arriving", words="Arriving: 1 of 2 parts are here.", have=1):
        return lambda d: d.update(loose=[{**loose("a.csv", "A", code, words, reason=reason), "parts": {"have": have, "of": 2, "sha256": self.SHA}}])

    def test_a_reason_from_before_the_sending_is_about_the_parts_of_then(self):
        self.assertEqual(self.told(self.part())["words"], "Arriving: 1 of 2 parts are here.")
        self.assertIsNone(self.told(self.part(), since="2027-02-05T10:30:00+08:00"))
        self.assertIsNone(self.told(self.part(), since=""), "before it is sent, only a file that is in counts")

    def test_a_file_that_nobody_names(self):
        nothing = lambda d: None
        self.assertIsNone(self.told(nothing), "20 minutes: the parts can still be on their way to the server PC")
        self.assertEqual(self.told(nothing, since="2027-02-05T09:40:00+08:00")["pill"], "Not on the list")

    def test_a_file_that_is_in_is_not_green_on_an_old_list(self):
        def is_in(d):
            d["months"][3]["files"][0]["sha256"] = [self.SHA]
        self.assertEqual(self.told(is_in, since=""), {"isIn": True, "tone": "ok", "pill": "In, checked", "words": "It is the December 2026 file of: Shopee income statement, PDF."})
        self.assertEqual(self.told(is_in, since="", now="2027-02-05T15:00:00+08:00")["tone"], "idle")


if __name__ == "__main__":
    unittest.main()
