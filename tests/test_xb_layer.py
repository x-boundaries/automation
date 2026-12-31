"""The one pop-up of the staff pages (dashboards/shared/xb_layer.js and .css, #292 row 276): the real module on a page in headless Chrome at
a computer's and a phone's size. The page draws itself again after a press, as the Hub does. Made-up words; no network. A missing Chrome fails."""

import re
import tempfile
import unittest
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

SHARED = Path(__file__).resolve().parents[1] / "dashboards" / "shared"

PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>
* { box-sizing: border-box; } :root { --surface: #ffffff; --bg: #f6f4ee; --ink: #1c1d1d; --line: #e3dfd2; --accent: #0f1e3d; --navy: #0f1e3d; --radius: 10px; }
body { margin: 0; padding: 0 16px; font: 16px/1.5 sans-serif; color: var(--ink); } table { border-collapse: collapse; } #far { height: 1500px; } #end { height: 1500px; } .tall { height: 1400px; }
__CSS__</style><p id="far">Far from the top</p><div id="view"></div><p id="end">The end</p><script>__JS__</script><script>
(async () => {
  const out = window.__xbt_result = {}, errors = [], tick = () => new Promise((r) => setTimeout(r, 30)), view = document.getElementById("view"), q = (s) => view.querySelector(s), all = (s) => [...view.querySelectorAll(s)];
  addEventListener("error", (e) => errors.push(e.message));
  while (innerWidth + "px" !== frameElement.style.width) await tick();
  const words = (e) => e ? e.innerText.replace(/\\s+/g, " ").trim() : "";
  const st = { month: "", order: "", more: false, narrow: false, drawn: 0 };
  const draw = () => {
    st.drawn++;
    const on = document.activeElement && document.activeElement.id;
    view.innerHTML = '<details class="how"><summary>How this is worked out</summary><ul><li>Sales less <button id="again" type="button">draw again</button></li></ul><div class="scroll" style="overflow-x: auto"><table style="height: 900px"><tbody><tr><td>An example</td></tr></tbody></table></div><details class="deep"><summary>Each column</summary><p>Units: pieces</p></details></details>' +
      '<button id="oct" type="button" aria-expanded="' + (st.month === "oct") + '">Oct</button><button id="nov" type="button" aria-expanded="' + (st.month === "nov") + '">Nov</button>' +
      (st.month ? '<div class="month sc-month"><h4>Month ' + st.month + '</h4><p>All of ' + st.month + '</p><div class="tall"></div><button id="more" type="button">' + (st.more ? "Less" : "More") + "</button></div>" : "") +
      '<table><tbody><tr id="a1" tabindex="0" aria-expanded="' + (st.order === "a1") + '"><td>A-1</td></tr>' + (st.order ? '<tr class="opened"><td><div class="inrow"><p>Card of ' + st.order + "</p></div></td></tr>" : "") + '<tr id="a2"><td>A-2</td></tr></tbody></table>' +
      '<details class="how"><summary>How this is worked out</summary><p>The second one</p></details><details class="own"><summary>Stays</summary><p>in the page</p></details>';
    layer.sync();
    const back = on && document.getElementById(on); if (back) back.focus({ preventScroll: true });
  };
  const layer = XBLayer.make({ root: view, boxes: "details.how", parts: [
    { is: ".month", opener: () => q('button[aria-expanded="true"]'), title: () => "Month " + st.month, when: () => !st.stays },
    { is: ".opened .inrow", opener: (e) => e.closest("tr").previousElementSibling, title: () => "Order " + st.order }] });
  view.addEventListener("click", (e) => {
    const id = (e.target.closest("[id]") || {}).id;
    if (id === "oct" || id === "nov") { st.month = st.month === id ? "" : id; draw(); }
    if (id === "a1") { st.order = st.order ? "" : "a1"; draw(); }
    if (id === "more") { st.more = !st.more; draw(); }
    if (id === "again") draw();
  });
  const now = () => { const d = q("dialog"); if (d) d.getAnimations().forEach((a) => a.finish()); const r = d && d.getBoundingClientRect(); return { open: all("dialog").length, modal: !!d && d.matches(":modal"), title: d ? words(d.querySelector("h2")) : "", named: d ? d.getAttribute("aria-labelledby") === d.querySelector("h2").id : null, body: d ? words(d.lastChild) : "", focus: document.activeElement.id || words(document.activeElement), y: Math.round(scrollY), high: document.documentElement.scrollHeight,
    entry: !!(history.state && history.state.xbLayer), box: r && { left: r.left, right: r.right, top: r.top, bottom: r.bottom }, tall: innerHeight, wide: innerWidth, over: document.documentElement.scrollWidth - innerWidth }; };
  const esc = () => { const d = q("dialog"); if (d.dispatchEvent(new Event("cancel", { cancelable: true }))) d.close(); }, close = () => q(".xb-layer-x").click(), back = async () => { history.back(); await tick(); await tick(); };
  try {
    draw(); scrollTo(0, 1300); await tick(); out.shut = now();
    q("details.how summary").click(); await tick(); out.box = now(); out.slide = [q("dialog .scroll").getBoundingClientRect().height, q("dialog .scroll > table").getBoundingClientRect().height]; out.boxes = all("details.how").map((d) => d.open); q("details.deep summary").click(); await tick(); out.deep = [q("details.deep").open, all("dialog").length, words(q("details.deep"))];
    q("#again").focus(); q("#again").click(); await tick(); out.redrawn = now(); close(); await tick(); await tick(); out.closed = now(); out.after = all("details.how").map((d) => [d.open, d.children.length]);
    const second = all("details.how")[1].firstChild; second.click(); await tick(); out.second = now(); draw(); out.secondAgain = now(); esc(); await tick(); await tick(); out.escaped = now(); out.focused = document.activeElement === all("details.how")[1].firstChild;
    q("#nov").focus(); q("#nov").click(); await tick(); await tick(); out.month = now(); q(".xb-layer-body").scrollTop = 200; q(".xb-layer-body").dispatchEvent(new Event("scroll")); q("#more").focus(); q("#more").click(); out.kept = Object.assign(now(), { at: q(".xb-layer-body").scrollTop, still: q("dialog").classList.contains("still"), more: words(q("#more")) }); await back(); out.back = Object.assign(now(), { month: st.month });
    q("#a1").click(); await tick(); out.order = now(); out.rows = [q("#a1").getBoundingClientRect().bottom, q("#a2").getBoundingClientRect().top]; close(); await tick(); await tick(); out.orderShut = Object.assign(now(), { order: st.order });
    q("details.own summary").click(); await tick(); out.own = [q("details.own").open, all("dialog").length]; q("details.own summary").click();
    st.stays = true; q("#oct").click(); await tick(); out.stays = [all("dialog").length, words(q(".month p"))]; q("#oct").click(); st.stays = false;
    q("#oct").click(); await tick(); const d = q("dialog"), ev = (t, x, y) => d.dispatchEvent(new PointerEvent(t, { clientX: x, clientY: y, bubbles: true })); out.closedby = d.getAttribute("closedby"); st.month = ""; draw(); await tick(); await tick(); out.gone = now();
    // To another page from inside a pop-up: a box of the same name there stays shut, and Back leads to the page before.
    history.replaceState({ page: "first" }, ""); q("details.how summary").click(); await tick(); layer.shut(true); out.moved = now(); history.replaceState({ page: "second" }, ""); draw(); await tick(); await tick(); out.still = all("dialog").length; await back(); out.before = [history.state && history.state.page, all("dialog").length];
  } catch (e) { out.error = String(e.stack || e); }
  out.errors = errors; window.__xbt_done = true;
})();</script>"""


# A picked line in the pop-up (xb_charts.js): its head runs over the room at both sides of the body, to the edge and no further.
PICKED = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>:root { --bg: #f6f4ee; --surface: #fff; --ink: #1c1d1d; --line: #e3dfd2; --accent: #0f1e3d; --navy: #0f1e3d; --radius: 12px; --font-body: sans-serif; } * { box-sizing: border-box; }
__CSS__</style><dialog class="xb-layer"><div class="xb-layer-head"><h2>Made-up line</h2></div><div class="xb-layer-body"><section class="xbc-panel"><div class="xbc-panel-head">Units</div><div class="xbc-detail">Words</div></section></div></dialog><script>
(async () => { while (innerWidth + "px" !== frameElement.style.width) await new Promise((r) => setTimeout(r, 20)); const d = document.querySelector("dialog"); d.showModal(); d.getAnimations().forEach((a) => a.finish());
  const b = d.lastChild, h = b.querySelector(".xbc-panel-head"), at = b.getBoundingClientRect(), to = h.getBoundingClientRect(), before = b.scrollLeft; b.scrollLeft = 50;
  window.__xbt_result = { sideways: b.scrollLeft - before, left: to.left - at.left, right: at.right - to.right }; window.__xbt_done = true; })();</script>"""


class APickedLine(unittest.TestCase):
    def test_its_head_is_as_wide_as_the_pop_up_and_nothing_moves_sideways(self):
        page = PICKED.replace("__CSS__", (SHARED / "xb_layer.css").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            for r in run_chrome(page, tmp, [(str(w), w, 800) for w in (375, 640, 641, 1280)], "picked"):
                with self.subTest(width=r["scenario"]):
                    self.assertEqual(r["result"], {"sideways": 0, "left": 0, "right": 0})


class OnAPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        page = PAGE.replace("__CSS__", (SHARED / "xb_layer.css").read_text(encoding="utf-8")).replace("__JS__", (SHARED / "xb_layer.js").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cls.r = {n: run_chrome(page, tmp, [(n, w, 800)], n)[0]["result"] for n, w in (("computer", 1280), ("phone", 375))}
        for where, r in cls.r.items():
            if r.get("error") or r["errors"]:
                raise AssertionError(where + ": " + str(r.get("error") or r["errors"]))

    def each(self):
        return self.r.items()

    def test_a_closed_box_opens_over_the_page_and_the_page_behind_stays_as_it_is(self):
        for _, r in self.each():
            self.assertEqual((r["shut"]["open"], r["box"]["open"], r["box"]["modal"], r["box"]["title"], r["box"]["named"]), (0, 1, True, "How this is worked out", True))
            self.assertIn("Sales less", r["box"]["body"])
            self.assertEqual((r["box"]["y"], r["box"]["high"]), (r["shut"]["y"], r["shut"]["high"]), "nothing moved and nothing got longer")
            self.assertEqual(r["box"]["focus"], "Close")
            self.assertEqual(r["deep"], [True, 1, "Each column Units: pieces"], "a box in it opens in its own place")

    def test_a_table_keeps_its_height_in_a_pop_up_that_is_higher_than_the_window(self):
        # The example under "How this is worked out" had no rows on a phone: its box gave up its whole height.
        for where, r in self.each():
            self.assertGreaterEqual(r["slide"][1], 900, where)
            self.assertGreaterEqual(r["slide"][0], r["slide"][1], where)

    def test_it_stands_in_the_middle_of_a_wide_window_and_at_the_bottom_of_a_phone(self):
        for where, r in self.each():
            b = r["month"]["box"]
            self.assertLessEqual(r["month"]["over"], 0)
            self.assertGreaterEqual(b["top"], 0)
            if where == "phone":
                self.assertEqual((b["left"], b["right"], b["bottom"]), (0, 375, 800))
            else:
                self.assertAlmostEqual(b["left"], r["month"]["wide"] - b["right"], delta=1)
                self.assertGreater(b["top"], 20)
                self.assertLess(b["bottom"], 780)

    def test_close_esc_and_back_shut_it_and_the_focus_returns_to_what_was_pressed(self):
        for _, r in self.each():
            for k in ("closed", "escaped", "back", "orderShut"):
                self.assertEqual((r[k]["open"], r[k]["entry"], r[k]["y"], r[k]["high"]), (0, False, r["shut"]["y"], r["shut"]["high"]), k)
            self.assertEqual(r["after"], [[False, 4], [False, 2]], "each box has its words back")
            self.assertTrue(r["focused"], "the line of the second box, not of the first of the same name")
            self.assertEqual((r["back"]["month"], r["back"]["focus"]), ("", "nov"), "the page knows that it is shut")
            self.assertEqual((r["orderShut"]["order"], r["orderShut"]["focus"]), ("", "a1"))

    def test_it_stays_open_as_it_was_when_the_page_draws_itself_again(self):
        for _, r in self.each():
            self.assertEqual((r["redrawn"]["open"], r["redrawn"]["modal"], r["redrawn"]["focus"]), (1, True, "again"))
            self.assertEqual((r["second"]["body"], r["secondAgain"]["body"]), ("The second one", "The second one"))
            self.assertEqual((r["kept"]["open"], r["kept"]["at"], r["kept"]["still"], r["kept"]["more"], r["kept"]["focus"]), (1, 200, True, "Less", "more"))

    def test_what_a_press_draws_in_the_page_opens_over_it(self):
        for _, r in self.each():
            self.assertEqual((r["month"]["title"], r["month"]["high"], r["month"]["y"], r["month"]["entry"]), ("Month nov", r["shut"]["high"], r["shut"]["y"], True))
            self.assertTrue(r["month"]["body"].startswith("All of nov"), "the title names the month, so its own heading rests")
            self.assertEqual((r["order"]["title"], r["order"]["body"], r["order"]["high"]), ("Order a1", "Card of a1", r["shut"]["high"]))
            self.assertAlmostEqual(r["rows"][0], r["rows"][1], delta=1, msg="the opened row takes no room in the table")

    def test_a_part_that_has_its_place_stays_there(self):
        for _, r in self.each():
            self.assertEqual((r["own"], r["stays"]), ([True, 0], [0, "All of oct"]))

    def test_it_goes_with_the_part_when_the_page_leaves(self):
        for _, r in self.each():
            self.assertEqual((r["gone"]["open"], r["gone"]["entry"], r["closedby"]), (0, False, "any"))

    def test_from_a_pop_up_to_another_page_and_back(self):
        for _, r in self.each():
            self.assertEqual((r["moved"]["open"], r["moved"]["entry"], r["still"], r["before"]), (0, False, 0, ["first", 0]))


class Files(unittest.TestCase):
    def test_the_look_has_no_colour_and_no_font_of_its_own_and_moves_only_where_that_is_wanted(self):
        text = re.sub(r"/\*.*?\*/", "", (SHARED / "xb_layer.css").read_text(encoding="utf-8"), flags=re.S)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(|url\(|@import|font-family", text), [])
        self.assertLess(text.index("prefers-reduced-motion: no-preference"), text.index("transition:"))
        self.assertEqual(text.count("transition:"), 1)


if __name__ == "__main__":
    unittest.main()
