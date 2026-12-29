"""Offline tests for the Hub's menu entry "Inputs" and its page "Monthly files" (dashboards/hub/hub_inputs.js, #292 and #520): the strict
reader and the line on Home with Node, and the page itself with headless Chrome at 1280 and 375 px. Made-up files only; no network, no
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
TODO = ("missing", "wrong_file", "days_missing", "cannot_read", "does_not_add_up")
WORDS = {"not_yet": "Not yet, from 3 Mar", "missing": "Missing", "left_out": "Left out on purpose", "wrong_file": "Wrong file", "days_missing": "Days missing: 30 and 31 Jan",
         "waits": "In, waits for the Shopee income statement", "new_line": "In, not checked: new kind of line", "cannot_read": "In, cannot be read", "does_not_add_up": "Does not add up: 12 Jan", "checked": "In, checked"}
SAYS = {"not_yet": "Nothing to do yet", "missing": "Choose 1 to 31 Jan 2027", "left_out": "Nothing to do", "wrong_file": "Choose 1 to 31 Jan 2027", "days_missing": "Download the whole month again. Choose 1 to 31 Jan 2027",
        "waits": "Nothing to do here", "new_line": "Nothing to do for you. It is looked into", "cannot_read": "Download it again. Choose 1 to 31 Jan 2027",
        "does_not_add_up": "Download it again. Choose 1 to 31 Jan 2027", "checked": "Nothing to do"}


def js(code, x=None):
    driver = "const I = require(process.argv[1]), H = require(process.argv[2]), P = require(process.argv[3]), x = JSON.parse(require('fs').readFileSync(0, 'utf8')); const out = (() => {" + code + "})(); process.stdout.write(JSON.stringify(out === undefined ? null : out));"
    p = subprocess.run(["node", "-e", driver, *(str(HUB / n) for n in ("hub_inputs.js", "hub_metrics.js", "hub_picks.js"))], input=json.dumps(x), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


def changed(change):
    d = copy.deepcopy(LIST)
    change(d)
    return d


def with_status(*codes, month="2027-01"):
    """One month, each file in the status given."""
    def change(d):
        d["months"] = [m for m in d["months"] if m["month"] == "2027-01"]
        d["months"][0]["month"], d["loose"] = month, []
        for f, code in zip(d["months"][0]["files"], codes):
            shopee = f["platform"] == "Shopee"
            f.update(status=code, words=WORDS[code], why="", file="made-up.xlsx", choose="", path="", address="")
            if code in TODO:
                f.update(choose="1 to 31 Jan 2027", path="My Balance, Export", address="https://seller.shopee.sg/portal/finance/income?a=1" if shopee else "https://sellercenter.lazada.sg/")
            if code == "wrong_file":
                f.update(why="made-up.xlsx has days of December.")
    return changed(change)


class TheMenu(unittest.TestCase):
    def test_both_pages_have_an_address_and_the_old_one_of_the_sales_targets_still_opens_them(self):
        r = js("return { subs: I.SUBS, of: ['#inputs', '#inputs-files', '#inputs-targets', '#sales-targets', '#inputs-nonsense', '#sales-net', '#sales', '#home', '', '#inputsx', '#sales-targets-x'].map(I.subOf) };")
        self.assertEqual(r["subs"], [["files", "Monthly files"], ["targets", "Sales targets"]])
        self.assertEqual(r["of"], ["files", "files", "targets", "targets", "files", "", "", "", "", "", ""])

    def test_the_line_on_home_opens_the_page(self):
        r = js("const a = I.alert(I.read(x.list), x.now), t = H.homeAttention([a]); return { a, item: t.items[0], to: P.OPENS[a.page] };", {"list": LIST, "now": NOW})
        self.assertEqual(r["a"]["title"], "3 files for January 2027 are missing", "the wrong file is one: the right one is not there")
        self.assertEqual(r["a"]["detail"], "Shopee income statement, PDF; Lazada income, CSV; Lazada balance list, Excel.")
        self.assertEqual((r["item"]["open"], r["to"]), ("Open Monthly files", {"page": "inputs", "sub": "files"}))
        self.assertEqual(r["item"]["ask"], "Which monthly files are missing, and what waits for them?")
        self.assertNotIn("export (2).csv", json.dumps(r["a"]), "no file name on Home")

    def test_home_has_no_line_when_everything_is_in_or_nothing_is_asked(self):
        for codes in (["checked"] * 5, ["checked"] * 4 + ["left_out"], ["not_yet"] * 5, ["waits", "waits", "new_line", "checked", "checked"]):
            self.assertIsNone(js("return I.alert(I.read(x.list), x.now);", {"list": with_status(*codes), "now": NOW}), codes)

    def test_the_line_says_what_there_is_to_do(self):
        ask = lambda d: js("return I.alert(I.read(x.list), x.now);", {"list": d, "now": NOW})
        self.assertEqual(ask(with_status("missing", *["checked"] * 4))["title"], "1 file for January 2027 is missing")
        self.assertEqual(ask(with_status("cannot_read", *["checked"] * 4))["title"], "1 file for January 2027 has to be downloaded again")
        self.assertEqual(ask(with_status("days_missing", "does_not_add_up", *["checked"] * 3))["title"], "2 files for January 2027 have to be downloaded again")
        self.assertEqual(ask(with_status("days_missing", "missing", *["checked"] * 3))["title"], "2 files for January 2027 are missing or have to be downloaded again")
        two = with_status("missing", *["checked"] * 4)
        two["months"].append(copy.deepcopy(with_status("missing", "missing", *["checked"] * 3, month="2026-12")["months"][0]))
        self.assertEqual(ask(two)["title"], "3 monthly files are missing: 2 for December 2026 and 1 for January 2027")
        two["looked_at"] = "2027-02-05T07:00:00+08:00"
        self.assertTrue(ask(two)["detail"].endswith(" The server PC last looked today at 7:00 am."), "an old list says how old it is")

    def test_a_page_with_figures_of_the_month_names_what_waits_and_leads_here(self):
        r = js("const l = I.read(x), e = (t) => '[' + t + ']'; return ['2027-01', '2026-12', '2027-02', '2020-01'].map((m) => I.waitsHtml(l, m, e));", LIST)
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

    def test_a_newer_form_or_a_status_nobody_told_the_page_is_newer(self):
        def set_(path, value):
            def go(d):
                for k in path[:-1]:
                    d = d[k]
                d[path[-1]] = value
            return changed(go)
        self.assertEqual(self.codes([LIST, set_(["schema"], "xb.marketplace_files.v2"), set_(["schema"], "xb.marketplace_files.v11"), set_(["months", 0, "files", 0, "status"], "sleeping"), set_(["loose", 0, "code"], "toString")]),
                         ["read"] + ["files_newer"] * 4)

    def test_anything_else_that_is_not_right_is_refused_whole(self):
        wrong = [None, [], {}, "x", 5]
        def spoil(change):
            wrong.append(changed(change))
        for key in ("schema", "looked_at", "folder", "months", "loose"):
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
        for key in ("kind", "name", "platform", "status", "words", "why", "choose", "address", "path", "waits", "file"):
            spoil(lambda d: d["months"][4]["files"][0].pop(key))
        for key in ("words", "choose", "path", "waits"):              # a file to download needs its days and its menu path
            spoil(lambda d: d["months"][4]["files"][0].update({key: " "}))
        for key in ("why", "file"):                                   # a wrong file is named, with the reason
            spoil(lambda d: d["months"][4]["files"][3].update({key: ""}))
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
  const world = { list: x.list, files: x.files || [], now: x.now, link: x.link || "", wrong: x.wrong || {}, asked: [], on: true };
  const read = () => { if (world.wrong.status) return { status: world.wrong.status, text: "Made-up reason.", ref: "HUB-MADE-UP", link: world.link }; if (!world.list) return { status: "absent", link: world.link };
    try { return { status: "ready", list: I.read(world.list), link: world.link }; } catch (e) { return e.code === "files_newer" ? { status: "newer", link: world.link } : { status: "failed", text: "Made-up reason.", ref: "HUB-MADE-UP", link: world.link }; } };
  let source = read(), drawn = () => {};
  const draw = () => { view.innerHTML = page.html(); drawn(); };
  const page = I.make({ esc: (t) => String(t).replace(/[&<>"]/g, (c) => "&#" + c.charCodeAt(0) + ";"), now: () => world.now, draw, how: (n) => '<details class="how"><summary>How</summary>' + n.length + "</details>", source: () => source, onScreen: () => world.on,
    again: async () => { world.asked.push("list"); await tick(); if (world.wrong.again) throw { code: "network" }; source = read(); },
    folders: async (name) => { world.asked.push("folder " + name); await tick(); if (world.wrong.folder) throw { code: world.wrong.folder }; return world.wrong.unseen ? [{ id: "ANOTHER" }] : [{ id: "ANOTHER" }, { id: "FOLDER-MADE-UP" }]; },
    files: async (id) => { world.asked.push("files " + id); await tick(); if (world.wrong.files) throw { code: world.wrong.files }; return world.files; }, cause: (e) => e.code === "folder_missing" ? "access" : "other" });
  const words = (e) => (e ? e.innerText : "").replace(/\\s+/g, " ").trim(), all = (q, e) => [...(e || view).querySelectorAll(q)], settle = async () => { for (let i = 0; i < 12; i++) await tick(); };
  const press = async (act, i) => { const b = all('[data-in="' + act + '"]')[i || 0]; if (!b) throw new Error("no button " + act); b.click(); await settle(); };
  const look = () => ({ text: words(view), wide: document.documentElement.scrollWidth - innerWidth, green: all(".pill.ok").length, busy: all('[data-in="look"][aria-disabled]').length,
    banners: all(".banner").map((b) => [b.className.replace("banner ", ""), b.getAttribute("role"), words(b)]), cards: all("[data-incard]").map((c) => c.getAttribute("data-incard")), low: all("button, a.in-btn").filter((b) => b.getBoundingClientRect().height < 43.9).map(words),
    cut: all("td, li, button, a").filter((e) => e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== "inline").map(words),
    rows: all("tr[data-file]").map((r) => ({ file: r.dataset.file, status: r.dataset.status, pill: words(r.querySelector(".pill")), tone: r.querySelector(".pill").className.replace("pill ", ""), why: words(r.querySelector(".in-status .in-small")), say: words(r.querySelector(".in-do > span")), do: words(r.querySelector(".in-do")),
      wait: words(r.querySelector(".in-wait")), links: all("a", r).map((a) => [words(a), a.getAttribute("href"), a.target, a.rel]) })),
    months: all(".in-line").map(words), folder: all(".in-files li").map((l) => [words(l.querySelector(".pill")), l.querySelector(".pill").className.replace("pill ", ""), words(l.querySelector("b")), words(l.querySelector(".in-small"))]), code: all("script, img, i", view).length });
  drawn = page.mount(view);
  try {
    draw(); out.start = look(); await settle(); out.first = look();
%(steps)s
  } catch (e) { out.error = String(e.stack || e); }
  out.claude = page.asked(); out.asked = world.asked; out.errors = errors; window.__xbt_done = true;
})();
</script>"""


def on_the_page(steps="", **x):
    x.setdefault("now", NOW)
    x.setdefault("list", LIST)
    css = "".join((HUB / n).read_text(encoding="utf-8") for n in ("hub_look.css", "hub_inputs.css"))
    page = PAGE % {"steps": steps, "x": json.dumps(x).replace("</", "<\\/"), "css": css, "js": (HUB / "hub_inputs.js").read_text(encoding="utf-8")}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        r = {f["width"]: f["result"] for f in run_chrome(page, tmp, [("computer", 1280, 900), ("phone", 375, 800)])}
    for where, got in r.items():
        if got.get("error") or got.get("errors"):
            raise AssertionError(str(where) + ": " + str(got.get("error") or got["errors"]))
    return r


class ThePage(unittest.TestCase):
    def test_what_is_missing_comes_first_and_a_finished_month_is_one_line(self):
        files = [{"title": "scan 0004.pdf", "createdTime": "2027-02-05T01:00:00Z"}, {"title": "copy of income.xlsx", "createdTime": "2027-02-05T01:00:00Z"}, {"title": "export (2).csv", "createdTime": "2027-02-05T01:00:00Z"}, {"title": "export (3).xlsx", "createdTime": "2027-02-05T02:31:00Z"}]
        r = on_the_page("""    await press("show", 0); out.shown = look(); await press("show", 0); await press("all"); out.all = look();""", files=files)
        for width, got in r.items():
            with self.subTest(width=width):
                f = got["first"]
                self.assertEqual(f["cards"], ["head", "folder", "2027-01", "2027-02", "finished"])
                self.assertIn("3 files to do for January 2027. Download a file, then upload it.", f["text"])
                self.assertIn("Checked by the server PC today at 10:20 am. A new file is checked within about 15 minutes.", f["text"])
                self.assertEqual([(x["file"], x["status"]) for x in f["rows"][:5]], [("shopee_statement", "missing"), ("lazada_income", "wrong_file"), ("lazada_balance", "missing"), ("shopee_income", "waits"), ("shopee_balance", "new_line")])
                self.assertEqual(f["months"], ["January 2027 2 of 5 files in", "February 2027 Not yet, from 3 Mar Show", "December 2026 All 5 files in, checked Show", "November 2026 All 5 files in, checked Show", "October 2026 All 4 files in, checked, 1 left out on purpose Show"])
                self.assertIn("Show 1 older month", f["text"])
                self.assertEqual(f["rows"][1]["why"], "export (2).csv has days of December and January. You can delete it.")
                self.assertEqual(f["rows"][1]["links"], [["Download from Lazada", "https://sellercenter.lazada.sg/", "_blank", "noopener noreferrer"], ["Upload the file", "https://drive.google.com/drive/folders/FOLDER-MADE-UP", "_blank", "noopener noreferrer"]])
                self.assertIn("Choose 25 Dec 2026 to 2 Feb 2027 My Balance, Export, Transactions details", f["rows"][2]["do"])
                self.assertIn("Lazada's payouts to the bank", f["rows"][2]["wait"])
                self.assertEqual(f["folder"], [["Not used", "warn", "scan 0004.pdf", "Not a file from this list. Move it to where it belongs, or delete it."], ["You have this one", "idle", "copy of income.xlsx", "You already have this one. You can delete it."],
                                               ["Arrived, being checked", "info", "export (3).xlsx", "10:31 am"]], "the wrong file stands on its row, and a file that was deleted is gone")
                self.assertEqual(len(got["shown"]["rows"]), 10, "a month in one line opens")
                self.assertIn("September 2026 All 5 files in, checked Show", got["all"]["months"])
                self.assertEqual(got["asked"], ["folder Upload here", "files FOLDER-MADE-UP"], "drawing again reads nothing again")
                for at in ("first", "shown", "all"):
                    self.assertEqual((got[at]["wide"], got[at]["low"], got[at]["cut"]), (0, [], []), at)

    def test_every_status_has_its_words_its_colour_and_its_buttons(self):
        for codes in (("missing", "wrong_file", "days_missing", "cannot_read", "does_not_add_up"), ("not_yet", "left_out", "waits", "new_line", "checked")):
            for width, got in on_the_page(list=with_status(*codes)).items():
                rows = {x["status"]: x for x in got["first"]["rows"]}
                self.assertEqual(sorted(rows), sorted(codes))
                for code in codes:
                    with self.subTest(width=width, status=code):
                        x, todo = rows[code], code in TODO
                        self.assertEqual((x["pill"], x["say"]), (WORDS[code], SAYS[code]))
                        self.assertEqual(x["tone"], "crit" if todo else {"checked": "ok", "waits": "info", "new_line": "info"}.get(code, "idle"))
                        self.assertEqual([a[0] for a in x["links"]], [f"Download from {'Shopee' if 'seller.shopee.sg' in x['links'][0][1] else 'Lazada'}", "Upload the file"] if todo else [])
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
            self.assertEqual(got["first"]["banners"], [["warn", "status", "The server PC last looked on 4 Feb 2027 at 8:10 pm. New files wait until it is on again."]])
            self.assertNotIn("within about 15 minutes", got["first"]["text"])
            self.assertEqual(got["shown"]["green"], 0, width)
            self.assertEqual({x["tone"] for x in got["shown"]["rows"] if x["status"] == "checked"}, {"idle"})
        f = on_the_page(list=d, files=[{"title": "export (9).csv", "createdTime": "2027-02-05T02:40:00Z"}])[375]["first"]
        self.assertEqual(f["folder"][0][0], "Arrived, not checked yet", "nobody checks while the PC is off")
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

    def test_a_person_without_the_folder_is_told_and_gets_no_upload_button(self):
        for wrong in ({"unseen": True}, {"folder": "folder_missing"}, {"files": "folder_missing"}):
            for width, got in on_the_page(wrong=wrong, files=[{"title": "x.csv"}]).items():
                f = got["first"]
                self.assertEqual(f["banners"], [["crit", "alert", "Your Google account cannot open the upload folder. Ask the owner."]], wrong)
                self.assertEqual((f["green"], f["folder"], f["wide"]), (0, [], 0), width)
                self.assertNotIn("Upload the file", f["text"])
        r = on_the_page(wrong={"folder": "network"})[1280]["first"]
        self.assertEqual([b[0] for b in r["banners"]], ["warn"], "a dropped connection is not called a missing right")
        self.assertIn("Upload the file", r["text"])

    def test_an_address_outside_the_three_has_no_button_and_a_file_name_is_text(self):
        name = '<img src=x onerror="window.__bad=1"><script>1</script>.csv'
        def change(d):
            f = d["months"][4]["files"]
            f[0]["address"] = "https://example.com/portal/finance/income"
            f[3].update(address="javascript:alert(1)", file=name, why=name + " has days of December.")
            d["folder"]["link"] = "https://drive.google.com.example.com/x"
            d["loose"][0]["name"] = name + "2"
        for width, got in on_the_page("    out.bad = window.__bad || 0;", list=changed(change), files=[{"title": name + "2"}, {"title": "<i>new</i>.csv"}]).items():
            f = got["first"]
            rows = {x["file"]: x for x in f["rows"][:5]}
            self.assertEqual((rows["shopee_statement"]["links"], rows["lazada_income"]["links"], [a[0] for a in rows["lazada_balance"]["links"]]), ([], [], ["Download from Lazada"]))
            self.assertIn("Open Shopee\u2019s seller page yourself", rows["shopee_statement"]["do"])
            self.assertIn("My Income, Income Statements, Monthly", rows["shopee_statement"]["do"], "the menu path stands there")
            self.assertEqual(rows["lazada_income"]["why"], name + " has days of December.")
            self.assertEqual([x[2] for x in f["folder"]], [name + "2", "<i>new</i>.csv"])
            self.assertEqual((f["code"], got["bad"], f["wide"]), (0, 0, 0), width)

    def test_look_again_reads_the_list_and_the_folder_and_says_so(self):
        steps = """    world.files = [{ title: "export (9).csv", createdTime: "2027-02-05T02:40:00Z" }]; await press("look"); out.new = look();
    world.list = JSON.parse(JSON.stringify(world.list)); world.list.looked_at = "2027-02-05T10:41:00+08:00"; world.list.months[4].files[0].status = "checked"; world.list.months[4].files[0].words = "In, checked"; world.files = []; await press("look"); out.done = look();
    world.wrong.again = true; await press("look"); out.lost = look();"""
        for width, got in on_the_page(steps).items():
            self.assertEqual((got["start"]["busy"], got["first"]["busy"]), (1, 0))
            self.assertIn("Looked again today at 10:41 am: a new file is in the folder.", got["new"]["text"])
            self.assertEqual(got["new"]["folder"], [["Arrived, being checked", "info", "export (9).csv", "10:40 am"]])
            self.assertIn("2 files to do for January 2027", got["done"]["text"])
            self.assertEqual(got["done"]["folder"], [])
            self.assertIn("Google Drive did not answer, so this is still the list from before.", got["lost"]["text"])
            self.assertEqual(len(got["lost"]["rows"]), 5, width)

    def test_it_looks_by_itself_when_the_person_comes_back_from_the_upload(self):
        steps = """    const back = async () => { dispatchEvent(new Event("focus")); await settle(); return world.asked.filter((a) => a === "list").length; };
    out.n = [await back()]; world.now = "2027-02-05T10:43:00+08:00"; world.files = [{ title: "export (9).csv", createdTime: "2027-02-05T02:42:00Z" }]; out.n.push(await back()); out.back = look(); out.n.push(await back());
    world.now = "2027-02-05T10:50:00+08:00"; world.on = false; out.n.push(await back());"""
        for width, got in on_the_page(steps).items():
            self.assertEqual(got["n"], [0, 1, 1, 1], "once, not again at once, and only with this page open")
            self.assertEqual([x[2] for x in got["back"]["folder"]], ["export (9).csv"], width)

    def test_ask_claude_reads_the_statuses_and_no_file_name(self):
        got = on_the_page()[1280]["claude"]
        jan = [m for m in got["months"] if m["month"] == "January 2027"][0]
        self.assertEqual((jan["files"], jan["to_do"], jan["list"][0]["days_to_choose"], got["list_is_too_old"]), ("2 of 5 files in", 3, "1 to 31 Jan 2027", False))
        self.assertNotRegex(json.dumps(got), r"\.(csv|pdf|xlsx)")
        self.assertIsNone(on_the_page(list=None)[1280]["claude"])

    def test_a_file_that_comes_back_under_a_known_name_is_new_again(self):
        r = on_the_page(files=[{"title": "scan 0004.pdf", "createdTime": "2027-02-05T02:30:00Z"}, {"title": "scan 0004.pdf", "createdTime": "2027-02-04T02:30:00Z"}])[1280]["first"]
        self.assertEqual([x[0] for x in r["folder"]], ["Arrived, being checked", "Not used"])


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
