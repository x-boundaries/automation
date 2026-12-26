"""Tenant Bill source (#226 V3 G1, #227 binding): HTTP sign-in and list, render binding, PDF check.

Synthetic data only. No network and no real credential: the HTTP transport, the credential reader and
the renderer are replaced by local fakes. Only `RenderPageTests` starts a browser, on a made-up portal
page that is answered inside the test.
"""

from __future__ import annotations

import base64
import copy
import json
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from energygrid_bill_downloader import portal as portal_module
from energygrid_bill_downloader import tenant_source as tenant
from energygrid_bill_downloader.errors import ConfigError, SourceContractError
from energygrid_bill_downloader.invoice import Stream
from energygrid_bill_downloader.naming import display_filename

try:
    import playwright.sync_api as playwright_api  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - CI installs it, so these tests always run there
    playwright_api = None

TENANT_ID = "SYNTHETIC-TENANT-77"
LABEL_NEW = "TN_SYN-2026-08-00002"
LABEL_OLD = "TN_SYN-2026-07-00001"
REPO_ROOT = Path(__file__).resolve().parents[2]


def list_body() -> dict:
    return {
        "svcClaimDto": {"user_id": 501, "username": "synthetic.user", "role_id": 9, "role_name": "tp_user",
                        "perm_request_list": [{"res_label": "ems.billingManager.billList", "operation": "read"}]},
        "request": {"item_kind": "bill", "max_rows_per_page": "5", "current_page": "1", "get_count_only": "false",
                    "filter_value_info": {"tenant_id": TENANT_ID}},
    }


def raw_config(root: Path, **changes) -> dict:
    raw = {
        "schema": tenant.TENANT_CONFIG_SCHEMA,
        "login_url": "https://login.invalid/login",
        "list_url": "https://service.invalid/item/list",
        "portal_type": "synthetic-portal",
        "list_body": list_body(),
        "service_headers": {"X-Synthetic-Service": "synthetic"},
        "render_request_path": "/synthetic/bill-view",
        "credential_path": str(root / "cred.clixml"),
        "browser_config_path": str(root / "browser.json"),
    }
    raw.update(changes)
    return raw


def settings(root: Path) -> tenant.TenantSettings:
    return tenant.load_tenant_settings(raw_config(root), private_path=lambda value, _label: Path(value))


def row(label: str, cycle: str, *, row_id: str = "100", status: str = "released", tenant_id: str = TENANT_ID) -> dict:
    return {"id": row_id, "audit_label": label, "cycle_str": cycle, "lc_status": status, "tenant_id": tenant_id,
            "billed_total_amount": "1.00"}


def list_document(items: list[dict], count=None) -> dict:
    return {"success": True, "data": {"result_key": "item_list_result", "result": {"item_list_result": {
        "item_list": items, "count": str(len(items)) if count is None else count, "list_config": []}}}}


def login_document(*, user_id=501, username="synthetic.user", roles=("9",), error=None, enabled=True) -> dict:
    return {"token": "SYNTHETIC-TOKEN", "error": error, "user_id": None, "status_code": None,
            "user_info": {"id": user_id, "username": username, "enabled": enabled,
                          "role_list": [{"id": role, "name": "tp_user"} for role in roles]}}


class FakeService:
    """Records each POST and answers from a queue of (document, content type)."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[dict] = []

    def __call__(self, url, payload, *, accept, max_bytes, stage, oversize_ref, count, extra_headers=None):
        count()
        self.calls.append({"url": url, "payload": copy.deepcopy(payload), "stage": stage,
                           "headers": dict(extra_headers or {})})
        document, content_type = self.answers.pop(0)
        return json.dumps(document).encode("utf-8"), content_type


def source(root: Path, *answers, credentials=("synthetic.user", "SYNTHETIC-PASSWORD")):
    service = FakeService(*answers)
    http = tenant.TenantHttpSource(settings(root), lambda: credentials, 5, 1)
    http._post = service
    return http, service


def tounicode_pdf(*texts: str, unmapped_after_first: bool = False) -> bytes:
    """A small Identity-H style PDF: two-byte codes, one ToUnicode map (bfchar and bfrange).

    `unmapped_after_first` puts one code that is not in the map after the first character of each run.
    """
    chars = sorted({char for text in texts for char in text})
    codes = {char: index + 1 for index, char in enumerate(chars)}
    half = len(chars) // 2
    bfchar = "".join(f"<{codes[c]:04X}> <{ord(c):04X}>\n" for c in chars[:half])
    bfrange = "".join(f"<{codes[c]:04X}> <{codes[c]:04X}> <{ord(c):04X}>\n" for c in chars[half:])
    cmap = (f"/CIDInit /ProcSet findresource begin begincmap\n{len(chars[:half])} beginbfchar\n{bfchar}endbfchar\n"
            f"{len(chars[half:])} beginbfrange\n{bfrange}endbfrange\nendcmap end").encode("ascii")

    def run(text: str) -> bytes:
        hex_codes = [f"{codes[c]:04X}" for c in text]
        if unmapped_after_first:
            hex_codes.insert(1, "FFFE")
        return "".join(hex_codes).encode("ascii")

    content = b"BT /F1 9 Tf " + b" ".join(b"[<" + run(text) + b">] TJ" for text in texts) + b" ET"
    parts = [b"%PDF-1.5\n"]
    for number, data in ((1, cmap), (2, content)):
        packed = zlib.compress(data)
        parts.append(b"%d 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n" % (number, len(packed))
                     + packed + b"\nendstream\nendobj\n")
    parts.append(b"%%EOF\n")
    return b"".join(parts)


class ConfigTests(unittest.TestCase):
    def test_a_closed_config_loads_and_hides_its_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            loaded = settings(Path(directory))
            self.assertEqual("synthetic-portal", loaded.portal_type)
            self.assertNotIn("invalid", repr(loaded))
            self.assertNotIn(TENANT_ID, repr(loaded))

    def test_shape_drift_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            body_without_tenant = list_body()
            body_without_tenant["request"]["filter_value_info"] = {}
            other_kind = list_body()
            other_kind["request"]["item_kind"] = "meter"
            bad = [
                raw_config(root, schema="energygrid.tenant.v0"),
                {**raw_config(root), "extra": 1},
                raw_config(root, list_body=body_without_tenant),
                raw_config(root, list_body=other_kind),
                raw_config(root, list_body={"request": {}}),
                raw_config(root, portal_type="PAG EMS"),
                raw_config(root, login_url="https://user:secret@login.invalid/login"),
                raw_config(root, service_headers={"Content-Type": "text/plain"}),
                raw_config(root, service_headers={"Bad Name": "x"}),
                raw_config(root, service_headers=["X-A"]),
                raw_config(root, render_request_path="https://host.invalid/x"),
            ]
            for raw in bad:
                with self.subTest(raw=sorted(raw)):
                    with self.assertRaises(ConfigError):
                        tenant.load_tenant_settings(raw, private_path=lambda value, _label: Path(value))

    def test_the_public_example_has_the_closed_shape_and_only_placeholders(self) -> None:
        example = Path(__file__).parents[1] / "config" / "energygrid.tenant.example.json"
        raw = json.loads(example.read_text(encoding="utf-8"))
        loaded = tenant.load_tenant_settings(raw, private_path=lambda value, _label: Path(value))
        self.assertEqual("bill", loaded.list_body["request"]["item_kind"])
        self.assertIn("REPLACE_WITH", loaded.login_url)
        self.assertIn("REPLACE_WITH", loaded.list_body["request"]["filter_value_info"]["tenant_id"])

    def test_private_paths_go_through_the_outside_git_check(self) -> None:
        from energygrid_bill_downloader import native_bridge as bridge

        raw = raw_config(REPO_ROOT / "energygrid-bill-downloader")
        with self.assertRaises(ConfigError):
            tenant.load_tenant_settings(raw, private_path=lambda value, label: bridge._private_path(value, label, REPO_ROOT))


class HttpSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_one_sign_in_then_one_list_returns_the_released_rows(self) -> None:
        items = [row(LABEL_NEW, "2026-08", row_id="2"), row(LABEL_OLD, "2026-07", row_id="1"),
                 row("TN_SYN-2026-09-00003", "2026-09", row_id="3", status="draft")]
        http, service = source(self.root, (login_document(), "application/json"),
                               (list_document(items), "application/json; charset=utf-8"))
        rows = http.inventory(50)
        self.assertEqual([(LABEL_NEW, "2026-08", "2"), (LABEL_OLD, "2026-07", "1")],
                         [(item.invoice_no, item.cycle, item.row_id) for item in rows])
        login, listing = service.calls
        self.assertEqual(("login", "list"), (login["stage"], listing["stage"]))
        # The password goes to the sign-in call only, and the list carries the portal's service header.
        self.assertEqual("SYNTHETIC-PASSWORD", login["payload"]["password"])
        self.assertEqual({"username", "password", "email", "authProvider", "portal_type"}, set(login["payload"]))
        self.assertNotIn("SYNTHETIC-PASSWORD", json.dumps(listing))
        self.assertEqual({}, login["headers"])
        self.assertEqual({"X-Synthetic-Service": "synthetic"}, listing["headers"])
        # One page large enough for the whole inventory; the count proves completeness.
        self.assertEqual(("1", "51", "false"), tuple(listing["payload"]["request"][key] for key in
                                                      ("current_page", "max_rows_per_page", "get_count_only")))
        self.assertEqual((1, 1), (http.login_calls, http.list_calls))
        self.assertNotIn(LABEL_NEW, repr(rows))

    def test_sign_in_failures_fail_closed_before_any_list(self) -> None:
        cases = [
            (login_document(error="bad credentials"), tenant.REF_LOGIN_REJECTED),
            (login_document(enabled=False), tenant.REF_LOGIN_REJECTED),
            ({**login_document(), "token": ""}, tenant.REF_LOGIN_REJECTED),
            ({**login_document(), "user_info": {"id": "501", "username": "x", "role_list": []}}, tenant.REF_LOGIN_SCHEMA),
            (login_document(user_id=502), tenant.REF_CLAIM_MISMATCH),
            (login_document(username="someone.else"), tenant.REF_CLAIM_MISMATCH),
            (login_document(roles=("8",)), tenant.REF_CLAIM_MISMATCH),
        ]
        for document, ref in cases:
            with self.subTest(ref=ref):
                http, service = source(self.root, (document, "application/json"))
                with self.assertRaises(SourceContractError) as caught:
                    http.inventory(50)
                self.assertEqual(ref, caught.exception.support_ref)
                self.assertEqual(1, len(service.calls), "no list call after a failed sign-in")
                self.assertNotIn("SYNTHETIC-PASSWORD", str(caught.exception))

    def test_list_contract_drift_fails_closed(self) -> None:
        good = row(LABEL_NEW, "2026-08")
        cases = [
            (list_document([good], count="2"), tenant.REF_LIST_INCOMPLETE),
            (list_document([good], count=None) | {"success": False}, tenant.REF_LIST_NOT_SUCCESS),
            ({"success": True, "data": {"result_key": "other", "result": {}}}, tenant.REF_LIST_SCHEMA),
            (list_document([good], count="many"), tenant.REF_LIST_SCHEMA),
            (list_document([row(LABEL_NEW, "2026-08", tenant_id="NEIGHBOUR")]), tenant.REF_LIST_TENANT_MISMATCH),
            (list_document([row("../escape", "2026-08")]), tenant.REF_LIST_ROW_SCHEMA),
            (list_document([row(LABEL_NEW, "2026-13")]), tenant.REF_LIST_ROW_SCHEMA),
            (list_document([row(LABEL_NEW, "2026-08", row_id="2a")]), tenant.REF_LIST_ROW_SCHEMA),
            (list_document([{"id": "1", "audit_label": LABEL_NEW}]), tenant.REF_LIST_ROW_SCHEMA),
            (list_document([]), tenant.REF_LIST_EMPTY),
            (list_document([row(LABEL_NEW, "2026-08", status="draft")]), tenant.REF_LIST_EMPTY),
            (list_document([good, good, good]), tenant.REF_LIST_CEILING),
        ]
        for document, ref in cases:
            with self.subTest(ref=ref):
                http, _service = source(self.root, (login_document(), "application/json"), (document, "application/json"))
                with self.assertRaises(SourceContractError) as caught:
                    http.inventory(2)
                self.assertEqual(ref, caught.exception.support_ref)

    def test_a_non_json_answer_is_refused(self) -> None:
        http, _service = source(self.root, (login_document(), "text/html"))
        with self.assertRaises(SourceContractError) as caught:
            http.inventory(5)
        self.assertEqual(tenant.REF_JSON_INVALID, caught.exception.support_ref)

    def test_the_transport_refuses_to_replace_a_fixed_header(self) -> None:
        http = tenant.TenantHttpSource(settings(self.root), lambda: ("u", "p"), 5, 1)
        with self.assertRaises(ValueError):
            http._attempt("https://service.invalid/x", b"{}", "application/json", 10, "list", "EG_X",
                          {"content-type": "text/plain"})


class FakeRenderer:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.rendered: list[str] = []

    def render(self, item, destination: Path) -> None:
        self.rendered.append(item.row_id)
        with destination.open("xb") as handle:
            handle.write(self.data)


class AdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def adapter(self, pdf: bytes) -> tuple[tenant.TenantBillAdapter, FakeRenderer]:
        items = [row(LABEL_NEW, "2026-08", row_id="2"), row(LABEL_OLD, "2026-07", row_id="1")]
        http, _service = source(self.root, (login_document(), "application/json"), (list_document(items), "application/json"))
        renderer = FakeRenderer(pdf)
        return tenant.TenantBillAdapter(http, renderer), renderer

    def test_candidates_use_the_invoice_number_and_the_billing_month(self) -> None:
        adapter, renderer = self.adapter(tounicode_pdf(LABEL_NEW))
        snapshot = adapter.inventory(50)
        self.assertEqual(Stream.TENANT_BILL, snapshot.stream)
        newest = max(snapshot.candidates, key=lambda item: item.day_ordinal)
        self.assertEqual((f"{LABEL_NEW}.pdf", "2026-08-01"), (newest.source_filename, newest.invoice_date.isoformat()))
        self.assertEqual(f"AUG 2026 - EnergyGrid - Tenant Bill - {LABEL_NEW}.pdf",
                         display_filename(newest.source_filename, newest.invoice_date, stream="TENANT_BILL"))
        self.assertEqual([], renderer.rendered, "listing never renders")

    def test_acquire_renders_the_issued_row_and_checks_its_invoice_number(self) -> None:
        adapter, renderer = self.adapter(tounicode_pdf("TAX INVOICE", LABEL_NEW, "Balance Due"))
        snapshot = adapter.inventory(50)
        newest = max(snapshot.candidates, key=lambda item: item.day_ordinal)
        destination = self.root / "tenant.pdf"
        self.assertEqual(f"{LABEL_NEW}.pdf", adapter.acquire(newest, destination))
        self.assertEqual(["2"], renderer.rendered)

    def test_a_render_of_another_bill_is_refused(self) -> None:
        adapter, _renderer = self.adapter(tounicode_pdf("TAX INVOICE", LABEL_OLD))
        newest = max(adapter.inventory(50).candidates, key=lambda item: item.day_ordinal)
        with self.assertRaises(SourceContractError) as caught:
            adapter.acquire(newest, self.root / "tenant.pdf")
        self.assertEqual(tenant.REF_PDF_INVOICE_MISMATCH, caught.exception.support_ref)

    def test_a_non_pdf_download_is_refused(self) -> None:
        adapter, _renderer = self.adapter(b"<html>not a bill</html>")
        newest = adapter.inventory(50).candidates[0]
        with self.assertRaises(SourceContractError) as caught:
            adapter.acquire(newest, self.root / "tenant.pdf")
        self.assertEqual(tenant.REF_RENDER_DOWNLOAD_UNEXPECTED, caught.exception.support_ref)

    def test_a_handle_from_an_earlier_inventory_is_refused(self) -> None:
        from fixtures.synthetic_dual_stream import candidate

        adapter, renderer = self.adapter(tounicode_pdf(LABEL_NEW))
        adapter.inventory(50)
        foreign = candidate(Stream.TENANT_BILL, name=f"{LABEL_NEW}.pdf", invoice_date="2026-08-01")
        with self.assertRaises(SourceContractError) as caught:
            adapter.acquire(foreign, self.root / "tenant.pdf")
        self.assertEqual(tenant.REF_HANDLE_INVALID, caught.exception.support_ref)
        self.assertEqual([], renderer.rendered)


class ForeignHandleTests(AdapterTests):
    def test_a_row_handle_issued_by_another_inventory_is_refused(self) -> None:
        adapter, renderer = self.adapter(tounicode_pdf(LABEL_NEW))
        other, _other_renderer = self.adapter(tounicode_pdf(LABEL_NEW))
        adapter.inventory(50)
        foreign = max(other.inventory(50).candidates, key=lambda item: item.day_ordinal)
        with self.assertRaises(SourceContractError) as caught:
            adapter.acquire(foreign, self.root / "tenant.pdf")
        self.assertEqual(tenant.REF_HANDLE_INVALID, caught.exception.support_ref)
        self.assertEqual([], renderer.rendered)


RENDER_PATH = "/synthetic/bill-view"
PORTAL_URL = "https://portal.invalid/"
# One button of the made-up page: (what it does, its text, left, top), and its label when it has one.
OLD_ROW = [("view", "", 900, 300), ("other", "", 960, 300)]
NEW_ROW = [("view", "view bill", 900, 300), ("other", "", 1000, 300)]
OLD_PREVIEW = [("print", "", 500, 1420), ("download", "", 700, 1420)]
NEW_PREVIEW = [("print", "Print", 800, 60), ("download", "Download", 900, 60), ("other", "Dismiss", 20, 20),
               ("other", "", 1200, 60)]

PORTAL_PAGE = """<!doctype html><title>made-up portal</title>
<style>flt-semantics { position: absolute; display: block; min-width: 40px; height: 40px; }</style>
<flt-semantics role="tab" style="left:20px;top:100px">Tenant Bill</flt-semantics>
<script>
const page = __PAGE__;
const post = (path, body) => fetch(path, {method: "POST", body: JSON.stringify(body)});
const add = (parent, role, text, left, top, label) => {
  const node = document.createElement("flt-semantics");
  node.setAttribute("role", role);
  if (label) node.setAttribute("aria-label", label);
  node.textContent = text;
  node.style.left = left + "px";
  node.style.top = top + "px";
  parent.appendChild(node);
  return node;
};
const act = {
  view: async () => {
    await post(page.renderPath, {request: {billing_rec_index: page.requestedRow}});
    setTimeout(() => buttons(document.body, page.preview), page.previewAfter);
  },
  download: async () => {
    if (page.asksAgain) await post(page.renderPath, {request: {billing_rec_index: page.requestedRow}});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([Uint8Array.from(atob(page.pdf), c => c.charCodeAt(0))]));
    link.download = page.fileName;
    link.click();
  },
  print: () => {},
  other: () => {},
};
const buttons = (parent, list) => list.forEach(([action, text, left, top, label]) => {
  add(parent, "button", text, left, top, label).onclick = () => { post("/clicked/" + action, {}); act[action](); };
});
document.querySelector("[role=tab]").onclick = () => {
  const table = add(document.body, "group", "", 0, 0);
  const row = add(table, "group", "", 0, 0);
  add(row, "text", page.label, 100, 300);
  buttons(row, page.row);
  // The table's own pager: two unnamed icons that are never the preview's download.
  buttons(document.body, [["other", "", 600, page.pagerTop], ["other", "", 660, page.pagerTop]]);
};
</script>"""


@unittest.skipUnless(playwright_api is not None, "Playwright Python package is not installed")
class RenderPageTests(unittest.TestCase):
    """The real renderer in a real browser, on a made-up page with the old or the new portal's buttons."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.clicked: list[str] = []

    def acquire(self, *, row_buttons, preview, requested_row="2", file_name="bill.pdf", pdf_label=LABEL_NEW,
                asks_again=False, pager_top=700, preview_after=700, clock_speed=15,
                timeout_seconds=5) -> str:
        self.clicked.clear()
        self.destination = self.root / f"tenant-{time.monotonic_ns()}.pdf"
        self.pdf = tounicode_pdf("TAX INVOICE", pdf_label)
        html = PORTAL_PAGE.replace("__PAGE__", json.dumps({
            "renderPath": RENDER_PATH, "requestedRow": requested_row, "label": LABEL_NEW, "row": row_buttons,
            "preview": preview, "fileName": file_name, "asksAgain": asks_again, "pagerTop": pager_top,
            "previewAfter": preview_after,
            "pdf": base64.b64encode(self.pdf).decode("ascii"),
        }))
        clicked = self.clicked

        def answer(route) -> None:
            path = route.request.url.removeprefix(PORTAL_URL.rstrip("/"))
            if path.startswith("/clicked/"):
                clicked.append(path.removeprefix("/clicked/"))
            route.fulfill(status=200, content_type="text/html", body=html if path == "/" else "{}")

        class MadeUpPortal(portal_module.PlaywrightPortal):
            def login(self) -> None:
                self.page.route("**/*", answer)
                self.page.goto(PORTAL_URL)

        config = SimpleNamespace(timeout_seconds=timeout_seconds, browser_cache_path=None)
        renderer = tenant.PlaywrightTenantRenderer(config, lambda: ("synthetic.user", "SYNTHETIC-PASSWORD"), RENDER_PATH)
        http, _service = source(self.root, (login_document(), "application/json"),
                                (list_document([row(LABEL_NEW, "2026-08", row_id="2")]), "application/json"))
        adapter = tenant.TenantBillAdapter(http, renderer)
        candidate = adapter.inventory(50).candidates[0]
        # The renderer's own 20 and 30 second waits pass 15 times faster, so a refusal does not hold the suite.
        quick = SimpleNamespace(monotonic=lambda: time.monotonic() * clock_speed)
        with mock.patch.object(portal_module, "PlaywrightPortal", MadeUpPortal), mock.patch.object(tenant, "time", quick):
            return adapter.acquire(candidate, self.destination)

    def refused(self, ref: str, **page) -> None:
        with self.assertRaises(SourceContractError) as caught:
            self.acquire(**page)
        self.assertEqual(ref, caught.exception.support_ref)

    def test_the_bill_comes_from_the_old_and_the_new_portal_page(self) -> None:
        for row_buttons, preview in ((OLD_ROW, OLD_PREVIEW), (NEW_ROW, NEW_PREVIEW), (OLD_ROW, NEW_PREVIEW)):
            with self.subTest(row=row_buttons[0][1], preview=preview[1][1]):
                self.assertEqual(f"{LABEL_NEW}.pdf", self.acquire(row_buttons=row_buttons, preview=preview))
                self.assertEqual(self.pdf, self.destination.read_bytes())
                self.assertEqual(["view", "download"], self.clicked)

    def test_two_unnamed_icons_low_on_the_table_page_are_not_taken_for_the_preview(self) -> None:
        # The preview opens a moment after the row button is pressed; until then only the table page is there.
        # At real speed, so a slow machine cannot use up the wait for "Download" before the preview opens.
        self.assertEqual(f"{LABEL_NEW}.pdf",
                         self.acquire(row_buttons=NEW_ROW, preview=NEW_PREVIEW, pager_top=1300, clock_speed=1))
        self.assertEqual(["view", "download"], self.clicked)

    def test_the_low_icons_are_not_clicked_either_when_the_preview_opens_late(self) -> None:
        # Ten times faster: the preview opens after what the code counts as 25 of its 60 seconds.
        self.assertEqual(f"{LABEL_NEW}.pdf", self.acquire(row_buttons=NEW_ROW, preview=NEW_PREVIEW, pager_top=1300,
                                                          preview_after=2500, clock_speed=10, timeout_seconds=20))
        self.assertEqual(["view", "download"], self.clicked)

    def test_after_view_bill_the_old_unnamed_icons_are_never_clicked(self) -> None:
        self.refused(tenant.REF_RENDER_DOWNLOAD_UNEXPECTED, row_buttons=NEW_ROW, preview=OLD_PREVIEW)
        self.assertEqual(["view"], self.clicked)

    def test_a_row_button_named_only_by_its_label_is_refused_and_not_clicked(self) -> None:
        for label in ("Pay bill", "Download", "view bill"):
            with self.subTest(label=label):
                self.refused(tenant.REF_RENDER_ROW_NOT_VISIBLE,
                             row_buttons=[("other", "", 900, 300, label), *NEW_ROW], preview=NEW_PREVIEW)
                self.assertEqual([], self.clicked)

    def test_a_label_of_spaces_or_next_to_the_known_text_changes_nothing(self) -> None:
        for button in (("view", "view bill", 900, 300, "view bill"), ("view", "", 900, 300, " ")):
            with self.subTest(button=button):
                self.assertEqual(f"{LABEL_NEW}.pdf", self.acquire(row_buttons=[button], preview=NEW_PREVIEW))
                self.assertEqual(["view", "download"], self.clicked)

    def test_any_other_first_button_of_the_row_is_refused_and_not_clicked(self) -> None:
        for text in ("delete bill", "view", "view bills", "pay bill", "Download"):
            with self.subTest(text=text):
                self.refused(tenant.REF_RENDER_ROW_NOT_VISIBLE,
                             row_buttons=[("other", text, 900, 300), *NEW_ROW], preview=NEW_PREVIEW)
                self.assertEqual([], self.clicked)

    def test_any_other_preview_button_is_refused_and_not_clicked(self) -> None:
        previews = {
            "no download": [button for button in NEW_PREVIEW if button[0] != "download"],
            "another name": [("other", "Download all", 900, 60), ("print", "Print", 800, 60)],
            "two downloads": [*NEW_PREVIEW, ("other", "Download", 900, 200)],
            "two downloads over the old pair": [*NEW_PREVIEW, ("other", "Download", 900, 200), *OLD_PREVIEW],
        }
        for name, preview in previews.items():
            with self.subTest(name=name):
                self.refused(tenant.REF_RENDER_DOWNLOAD_UNEXPECTED, row_buttons=NEW_ROW, preview=preview)
                self.assertEqual(["view"], self.clicked)

    def test_the_later_checks_still_hold_on_the_new_page(self) -> None:
        cases = (
            (tenant.REF_RENDER_ROW_MISMATCH, {"requested_row": "1"}),
            (tenant.REF_RENDER_DOWNLOAD_UNEXPECTED, {"asks_again": True}),
            (tenant.REF_RENDER_DOWNLOAD_UNEXPECTED, {"file_name": "report.pdf"}),
            (tenant.REF_PDF_INVOICE_MISMATCH, {"pdf_label": LABEL_OLD}),
        )
        for ref, change in cases:
            with self.subTest(change=change):
                self.refused(ref, row_buttons=NEW_ROW, preview=NEW_PREVIEW, **change)


class DownloadWaitTests(unittest.TestCase):
    def test_a_preview_without_a_download_is_given_up_after_one_deadline(self) -> None:
        clock = SimpleNamespace(now=0.0)

        class EmptyPage:
            def get_by_role(self, *_args, **_kwargs):
                return SimpleNamespace(count=lambda: 0)

            def evaluate(self, _script):
                return []

            def wait_for_timeout(self, milliseconds) -> None:
                clock.now += milliseconds / 1000

        with mock.patch.object(tenant, "time", SimpleNamespace(monotonic=lambda: clock.now)):
            with self.assertRaises(SourceContractError) as caught:
                tenant._download_action(EmptyPage(), 30.0, old_page=True)
        self.assertEqual(tenant.REF_RENDER_DOWNLOAD_UNEXPECTED, caught.exception.support_ref)
        self.assertEqual(30.0, clock.now)


class PdfTextTests(unittest.TestCase):
    def test_text_is_read_through_the_tounicode_map(self) -> None:
        data = tounicode_pdf("Invoice No.", LABEL_NEW)
        self.assertTrue(tenant.pdf_shows_invoice(data, LABEL_NEW))
        self.assertFalse(tenant.pdf_shows_invoice(data, LABEL_OLD))

    def test_an_unmapped_code_inside_the_label_breaks_the_match(self) -> None:
        self.assertTrue(tenant.pdf_shows_invoice(tounicode_pdf(LABEL_NEW), LABEL_NEW))
        self.assertFalse(tenant.pdf_shows_invoice(tounicode_pdf(LABEL_NEW, unmapped_after_first=True), LABEL_NEW))

    def test_raw_bytes_or_an_unknown_code_never_match(self) -> None:
        data = tounicode_pdf("X")
        # The label is in the file bytes but not in any decoded text run.
        self.assertFalse(tenant.pdf_shows_invoice(data + LABEL_NEW.encode("ascii"), LABEL_NEW))
        self.assertFalse(tenant.pdf_shows_invoice(b"%PDF-1.5\n%%EOF\n", LABEL_NEW))


class CredentialTests(unittest.TestCase):
    def test_the_pair_is_read_once_in_memory_and_the_path_is_not_on_the_command_line(self) -> None:
        calls = []

        class Completed:
            returncode = 0
            stdout = json.dumps({"u": "synthetic.user", "p": "SYNTHETIC-PASSWORD"}).encode("utf-8")

        def runner(command, **kwargs):
            calls.append((command, kwargs["env"]["EG_TENANT_CREDENTIAL_PATH"]))
            return Completed()

        load = tenant.dpapi_credentials(Path("C:/private/cred.clixml"), runner=runner)
        self.assertEqual(("synthetic.user", "SYNTHETIC-PASSWORD"), load())
        self.assertEqual(("synthetic.user", "SYNTHETIC-PASSWORD"), load())
        self.assertEqual(1, len(calls))
        command, path = calls[0]
        self.assertNotIn("private", " ".join(command))
        self.assertTrue(path.endswith("cred.clixml"))

    def test_a_failed_reader_is_one_closed_reference_without_its_output(self) -> None:
        class Failed:
            returncode = 1
            stdout = b"SECRET-OUTPUT"

        load = tenant.dpapi_credentials(Path("C:/private/cred.clixml"), runner=lambda command, **kwargs: Failed())
        with self.assertRaises(SourceContractError) as caught:
            load()
        self.assertEqual(tenant.REF_CREDENTIAL_UNAVAILABLE, caught.exception.support_ref)
        self.assertIsNone(caught.exception.__cause__)
        self.assertNotIn("SECRET", str(caught.exception))


class NativeAdmissionTests(unittest.TestCase):
    """The Tenant adapter through the real v4 latest-only admission, on a database whose Tenant stream
    was initialised UNBOUND (the installed UAT database)."""

    def test_the_latest_released_bill_is_admitted_under_its_billing_month(self) -> None:
        from energygrid_bill_downloader.reconcile import admit_latest_offline_v4
        from energygrid_bill_downloader.state import StateV4Store, migrate_state_database_v4
        from fixtures.synthetic_dual_stream import create_v3_database

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "state" / "state.sqlite"
            db.parent.mkdir()
            create_v3_database(db, bound=(Stream.EB_BILL,))
            migrate_state_database_v4(db, apply=True)
            for name in ("archive", "temp"):
                (root / name).mkdir()
            items = [row(LABEL_NEW, "2026-08", row_id="2"), row(LABEL_OLD, "2026-07", row_id="1")]
            http, _service = source(root, (login_document(), "application/json"), (list_document(items), "application/json"))
            renderer = FakeRenderer(tounicode_pdf(LABEL_NEW))
            adapters = {"TENANT_BILL": tenant.TenantBillAdapter(http, renderer)}
            from energygrid_bill_downloader import native_bridge as bridge

            with StateV4Store(db) as state, bridge._session(state, 1_000_000, None):  # v4: no v5 history to verify
                result = admit_latest_offline_v4(adapters=adapters, state=state, archive_root=root / "archive",
                                                 temp_root=root / "temp", run_id=bridge.new_run_id(),
                                                 now_iso="2026-10-15T00:00:01Z", inventory_ceiling=50)
                invoices = state.invoices_for_stream("TENANT_BILL")
            self.assertEqual("ADMITTED", result["TENANT_BILL"]["status"], result)
            self.assertEqual(["2"], renderer.rendered, "only the latest bill is rendered")
            self.assertEqual([f"AUG 2026 - EnergyGrid - Tenant Bill - {LABEL_NEW}.pdf"],
                             [invoice["display_filename"] for invoice in invoices])


if __name__ == "__main__":
    unittest.main()
