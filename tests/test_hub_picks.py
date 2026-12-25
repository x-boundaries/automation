"""Offline tests for what the Hub's filters open on (dashboards/hub/hub_picks.js, #292 row 115).

Owner, 24 Dec 2026: every filter that has an "All" choice opens on All, the Buying page's brand included, but for the
channel of Items and brands, which opens on Shopee and Lazada (INT-AUT520-030). Node runs the
real modules over made-up items; no network. A missing Node fails the tests.
"""

import json
import subprocess
import unittest
from pathlib import Path

HUB = Path(__file__).resolve().parents[1] / "dashboards" / "hub"
DRIVER = r"""
const P = require(process.argv[1] + '/hub_picks.js'), HB = require(process.argv[1] + '/hub_brands.js'), BV = require(process.argv[1] + '/hub_buying.js');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), out = { ids: P.IDS, start: { state: P.start('state'), top: P.start('top') }, filters: {} };
  P.IDS.forEach((id) => { out.filters[id] = { where: P.where(id), all: P.all(id), option: P.option(id) }; });
  const code = (f) => { try { return f(); } catch (e) { return { error: e.code || String(e) }; } };
  out.opens = P.IDS.map((id) => { const w = P.where(id); return [id, code(() => P.start(w.in, { [w.key]: 'ZZ' }))]; });
  out.rest = P.start('state', { page: 'home', bGrowth: 0 });
  out.lists = P.IDS.filter((id) => !Array.isArray(P.all(id))).map((id) => { const o = P.option(id); return [id, P.options(id, [{ value: 'x', label: 'X' }])[0], P.options(id, [{ value: o.value, label: 'Montbell first', a: 1 }, { value: 'x', label: 'X' }])]; });
  out.cleared = P.clear({ bBrand: 'A', bSize: 'M', bGrowth: 5 }, ['bBrand', 'bSize']);
  out.fromHome = code(() => P.fromHome({ channels: ['mg'], platform: 'Lazada', month: '2026-10', bBrand: 'A' }));
  const a = P.start('state'); a.channels.push('mg'); out.fresh = P.start('state').channels;
  out.settled = job.picks.map((p) => P.settleBuying(Object.assign(P.start('state'), p), job.items, job.channels));
  out.itemChannels = HB.channels({ groups: [{ key: 'mg', label: 'MG store' }] }, ['Shopee', 'Lazada'])[0];
  const day = (d) => Math.round(Date.parse(d) / 864e5);
  out.speed = BV.speedPeriods({ btModel: { dataFrom: day('2026-08-01'), dataTo: day('2026-11-30'), channels: [], rows: [] }, btIndex: { byCode: {} }, ac1: null, stockState: { day0: day('2026-08-01'), closeDay: day('2026-11-30') } })[0];
  process.stdout.write(JSON.stringify(out));
});
"""


def item(brand, gender, category, style):
    return {"brand": brand, "gender": gender, "category": category, "styleCode": style}


ITEMS = [item("TESTBRAND A", "MEN", "JACKETS", "TA1"), item("MONTBELL", "MEN", "JACKETS", "MB1"), item("MONTBELL", "WOMEN", "SOCKS", "MB2"), item("", "", "", "")]
BUYING = {"bBrand": "", "bGender": "", "bCategory": "", "bStyle": "", "bSize": "", "bColour": "", "bChan": "all", "bDates": "all"}
# Every filter of the Hub that has an All choice, where its pick is kept, and that choice. A new filter goes here too.
EXPECTED = {
    "channels": ("state", "channels", [], "All channels"), "platform": ("state", "platform", "all", "Shopee and Lazada"),
    "iChan": ("state", "iChan", "all", "All channels"), "iBrand": ("state", "itemBrand", "", "All brands"),
    "tChans": ("top", "chans", [], "All channels"), "hYear": ("state", "hYear", "", "All years"),
    "bChan": ("state", "bChan", "all", "All channels"), "bBrand": ("state", "bBrand", "", "All brands"),
    "bGender": ("state", "bGender", "", "All"), "bCategory": ("state", "bCategory", "", "All"),
    "bStyle": ("state", "bStyle", "", "All styles"), "bSize": ("state", "bSize", "", "All sizes"),
    "bColour": ("state", "bColour", "", "All colours"), "bDates": ("state", "bDates", "all", "All days"),
}

OPENS_ON = {"iChan": "marketplace"}


class HubPicks(unittest.TestCase):
    def run_(self, *picks, items=ITEMS, channels=("all", "mg")):
        p = subprocess.run(["node", "-e", DRIVER, HUB.as_posix()], input=json.dumps({"picks": picks, "items": items, "channels": channels}),
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        return json.loads(p.stdout)

    def test_homes_open_buttons_put_every_channel_and_both_platforms_back(self):
        # Home counts the whole company, so the page it opens may not stay on a pick made earlier on another page.
        self.assertEqual(self.run_()["fromHome"], {"channels": [], "platform": "all", "month": "2026-10", "bBrand": "A"})

    def buying(self, got):
        return {k: got[k] for k in BUYING}

    def test_every_filter_with_an_all_choice_opens_on_it(self):
        out = self.run_()
        self.assertEqual(sorted(out["ids"]), sorted(EXPECTED))
        for fid, (where, key, all_, label) in EXPECTED.items():
            self.assertEqual(out["filters"][fid]["where"], {"in": where, "key": key}, fid)
            self.assertEqual(out["filters"][fid]["option"], {"value": all_, "label": label}, fid)
            self.assertEqual(out["start"][where][key], OPENS_ON.get(fid, all_), "%s opens on something else" % fid)
        self.assertEqual(sum(len(v) for v in out["start"].values()), len(EXPECTED))
        self.assertEqual(out["fresh"], [], "one page's pick must not change what the next start gives")

    def test_the_page_cannot_open_a_filter_on_something_else(self):
        out = self.run_()
        self.assertEqual(out["opens"], [[fid, {"error": "pick_owned"}] for fid in out["ids"]], "a start the page writes for a listed filter is refused")
        self.assertEqual((out["rest"]["page"], out["rest"]["bGrowth"], out["rest"]["bBrand"]), ("home", 0, ""))
        self.assertEqual(out["cleared"], {"bBrand": "", "bSize": "", "bGrowth": 5})

    def test_the_first_choice_of_every_filter_comes_from_the_list(self):
        lists = self.run_()["lists"]
        self.assertEqual(len(lists), len(EXPECTED) - 2, "the two filters that take several picks show the list's words as allLabel")
        for fid, first, twice in lists:
            option = {"value": EXPECTED[fid][2], "label": EXPECTED[fid][3]}
            self.assertEqual(first, option, fid)
            self.assertEqual(twice, [dict(option, a=1), {"value": "x", "label": "X"}], "%s: one All, in the list's words" % fid)

    def test_all_is_the_first_choice_the_other_modules_offer(self):
        out = self.run_()
        self.assertEqual(out["itemChannels"], out["filters"]["iChan"]["option"])
        self.assertEqual({k: out["speed"][k] for k in ("value", "label")}, out["filters"]["bDates"]["option"])

    def test_the_buying_page_opens_on_all_brands_when_montbell_is_in_the_list(self):
        self.assertEqual(self.buying(self.run_({})["settled"][0]), BUYING)
        self.assertEqual(self.buying(self.run_({}, items=ITEMS[1:3])["settled"][0]), BUYING, "also when it is the only brand")

    def test_a_pick_that_is_gone_after_a_reload_goes_back_to_all(self):
        gone, gender, category, style, channel = self.run_(
            {"bBrand": "OLD BRAND", "bGender": "MEN", "bCategory": "JACKETS", "bStyle": "TA1", "bSize": "M", "bColour": "RED"},
            {"bBrand": "TESTBRAND A", "bGender": "WOMEN"}, {"bGender": "WOMEN", "bCategory": "JACKETS"}, {"bBrand": "MONTBELL", "bStyle": "TA1"}, {"bChan": "jbm"})["settled"]
        self.assertEqual(self.buying(gone), BUYING, "never another brand, and nothing left of the old one")
        self.assertEqual(self.buying(gender), dict(BUYING, bBrand="TESTBRAND A"))
        self.assertEqual(self.buying(category), dict(BUYING, bGender="WOMEN"))
        self.assertEqual(self.buying(style), dict(BUYING, bBrand="MONTBELL"))
        self.assertEqual(self.buying(channel), BUYING)

    def test_a_viewers_own_pick_is_kept(self):
        for own in ({"bBrand": "MONTBELL", "bGender": "WOMEN", "bCategory": "SOCKS", "bStyle": "MB2", "bSize": "M", "bColour": "RED", "bChan": "mg", "bDates": "d|2026-10-01|2026-10-31"},
                    {"bBrand": "montbell"}, {"bStyle": "TA1"}):
            self.assertEqual(self.buying(self.run_(own)["settled"][0]), dict(BUYING, **own))


if __name__ == "__main__":
    unittest.main()
