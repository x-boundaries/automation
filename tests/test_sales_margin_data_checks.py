"""Offline tests for the sales margin builder's Hub data additions (#246 L8-B).

Customer groups (wholesale, a key account, other) from the private customer list, one brand rule, the
gzipped feed twin, placeholder items, the credit-note flag on no-fee orders and the
changed-since-Final count. Fake data only (tests/fixtures/sales_margin_lines.fake.fixture and
config/sales_margin.example.json); every expected figure is worked out from the fixture by hand.
"""

import gzip
import json
import shutil
import tempfile
import unittest
import zipfile
from decimal import Decimal

from tests.test_sales_margin_build import SETTINGS, BuildRun, TempDirCase, model


def lines_total(rows, month, debtors, field="subtotal"):
    """Sum of a column over the non-fee lines of some customers in one month."""
    return sum(Decimal(r[field]) for r in rows if r["doc_date"].startswith(month) and r["debtor_code"] in debtors
               and r["item_group"] != "FAKE-FEE-GROUP")


class HubDataCompletenessTest(TempDirCase):
    def item_days(self, run):
        return json.loads(gzip.decompress((run.out / "finance" / "sales_item_days.json.gz").read_bytes()))

    def other_build(self, *extra, **kw):
        tmp = tempfile.mkdtemp(prefix="sales_margin_test_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        run = BuildRun(tmp, *extra, **kw)
        self.assertEqual(run.proc.returncode, 0, run.proc.stdout + run.proc.stderr)
        return run

    def test_customer_groups_add_up_to_the_other_channel_they_split(self):
        header, rows = self.fixture_rows()
        # A key-account customer and a customer not on the private list, both in the rest channel.
        wholesale = next(r for r in rows if r["debtor_code"] == "FAKE-DEBTOR-WHOLESALE")
        rows.append(dict(wholesale, doc_no="IV-2611-0501", debtor_code="FAKE-DEBTOR-KEY", company_name="Example Key Account",
                         subtotal="200.00", cost="90.00", qty="4"))
        rows.append(dict(wholesale, doc_no="IV-2611-0502", debtor_code="FAKE-DEBTOR-NEW", company_name="Example New Co",
                         subtotal="33.30", cost="11.10", qty="1"))
        run = self.ok(lines=(self.write_lines("lines.csv", header, rows),))
        groups = run.feed["customer_groups"]
        self.assertEqual([g["name"] for g in groups["groups"]], ["wholesale", "key_account", "other"])
        self.assertEqual((groups["channels"], groups["default_group"]), (["other"], "wholesale"))
        nov = next(m for m in groups["months"] if m["month"] == "2026-11")
        rest = {"FAKE-DEBTOR-WHOLESALE", "FAKE-DEBTOR-WALKIN", "FAKE-DEBTOR-KEY", "FAKE-DEBTOR-NEW"}
        # The groups of the month add up to the rest channel's lines exactly (sales and cost).
        self.assertEqual(sum(Decimal(str(g["sales"])) for g in nov["by_group"].values()),
                         lines_total(rows, "2026-11", rest))
        self.assertEqual(sum(Decimal(str(g["cost"])) for g in nov["by_group"].values()),
                         lines_total(rows, "2026-11", rest, "cost"))
        self.assertEqual(lines_total(rows, "2026-11", rest), Decimal("363.30"))
        self.assertEqual(nov["by_group"]["key_account"]["sales"], 200.0)
        # The new customer takes the default group (wholesale) and is counted as unmatched.
        self.assertEqual(nov["by_group"]["wholesale"]["sales"], 93.3)
        self.assertEqual(nov["by_group"]["other"]["sales"], 70.0)  # the walk-in customer
        self.assertEqual((nov["unmatched"]["customers"], nov["unmatched"]["documents"], nov["unmatched"]["sales"]),
                         (1, 1, 33.3))
        self.assertEqual(run.result["customer_group_unmatched"], 1)
        warning = next(w for w in run.result["warnings"] if "customer_groups" in w)
        self.assertNotIn("FAKE-DEBTOR-NEW", warning)  # counts only, never a customer code or name
        self.assertNotIn("Example New Co", warning)
        # The per-day file: rest-channel rows carry a group index, other channels null, and the
        # groups add up to the channel.
        data = self.item_days(run)
        f = {k: i for i, k in enumerate(data["row_fields"])}
        other = [c["name"] for c in data["channels"]].index("other")
        names = [g["name"] for g in data["customer_groups"]]
        by_group = {}
        for r in data["rows"]:
            if r[f["channel"]] == other:
                self.assertIsNotNone(r[f["customer_group"]])
                key = names[r[f["customer_group"]]]
                by_group[key] = by_group.get(key, 0) + r[f["net_sale"]]
            else:
                self.assertIsNone(r[f["customer_group"]])
        self.assertEqual(by_group, {"wholesale": 9330, "key_account": 20000, "other": 7000})

    def test_without_customer_groups_the_files_keep_their_shape(self):
        run = self.ok(settings=self.settings_with(lambda raw: raw.pop("customer_groups")))
        self.assertEqual(run.feed["customer_groups"], {"groups": [], "channels": [], "default_group": None, "months": []})
        data = self.item_days(run)
        self.assertEqual((data["customer_groups"], data["customer_group_channels"]), ([], []))
        f = data["row_fields"].index("customer_group")
        self.assertEqual({r[f] for r in data["rows"]}, {None})
        self.assertEqual(run.result["customer_group_unmatched"], 0)

    def test_bad_customer_group_settings_are_refused(self):
        changes = (
            lambda cg: cg.update(channels=["marketplace"]),  # the allocated view
            lambda cg: cg.update(channels=["marketplace_location"]),  # an overlay view
            lambda cg: cg.update(default_group="nobody"),
            lambda cg: cg["debtor_codes"].update({"FAKE-X": "nobody"}),
            lambda cg: cg.update(groups=[{"name": "a"}, {"name": "a"}], default_group="a", debtor_codes={}),
            lambda cg: cg.pop("default_group"),
        )
        for change in changes:
            run = self.build(settings=self.settings_with(lambda raw, c=change: c(raw["customer_groups"])))
            self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "settings"), run.result)

    def test_one_brand_rule_item_brand_first_then_labelled_description_prefix(self):
        self.assertEqual(model.brand_label("MONTBELL", "MB_123_Tee"), ("MONTBELL", "item_brand"))
        # G2 L3: one brand whatever case staff keyed it in.
        self.assertEqual(model.brand_label(" Montbell ", "MB_123_Tee"), ("MONTBELL", "item_brand"))
        # A known code gives AutoCount's own brand name, so the item joins that brand's row.
        self.assertEqual(model.brand_label("  ", "IB_200_Leggings"), ("ICEBREAKER", "description"))
        # A prefix that is itself a brand in AutoCount joins that brand too; any other says what is missing.
        self.assertEqual(model.brand_label("", "Fakelight_Torch", {"FAKELIGHT"}), ("FAKELIGHT", "description"))
        self.assertEqual(model.brand_label("", "Fakelight_Torch"), ("FAKELIGHT (brand missing in AutoCount)", "description"))
        self.assertEqual(model.brand_label("", "Commission Fee"), ("Brand missing in AutoCount", "none"))
        header, rows = self.fixture_rows()
        for r in rows:
            if r["item_code"] == "ZP003":
                r["item_brand"] = ""  # no AutoCount brand on any line: the prefix, labelled
            if r["item_code"] == "ZP001":
                # Older lines carry an older or blank brand; the newest non-blank ItemBrand wins
                # for every month, Final ones included.
                r["item_brand"] = "FAKE-NEW-BRAND" if r["doc_date"] >= "2026-11-20" else ("" if r["doc_type"] == "CN" else "ZZ")
        run = self.ok(lines=(self.write_lines("lines.csv", header, rows),))
        oct_items = {(i["platform"], i["item_code"]): i for i in run.month("2026-10")["items"]}
        self.assertEqual((oct_items[("Shopee", "ZP001")]["brand"], oct_items[("Shopee", "ZP001")]["brand_source"]),
                         ("FAKE-NEW-BRAND", "item_brand"))
        self.assertEqual((oct_items[("Shopee", "ZP003")]["brand"], oct_items[("Shopee", "ZP003")]["brand_source"]),
                         ("YY (brand missing in AutoCount)", "description"))
        brands = {(b["platform"], b["brand"]): b for b in run.month("2026-10")["brands"]}
        # ZP001's October sale counts under its newest brand; ZZ is left with ZP002 only.
        self.assertEqual(brands[("Shopee", "FAKE-NEW-BRAND")]["gross"], 100.0)
        self.assertEqual(brands[("Shopee", "ZZ")]["gross"], 20.0)
        self.assertEqual(brands[("Shopee", "YY (brand missing in AutoCount)")]["brand_source"], "description")
        # The same rule in the per-day file and the store figures.
        items = {i[0]: i for i in self.item_days(run)["items"]}
        self.assertEqual((items["ZP001"][3], items["ZP003"][3]), ("FAKE-NEW-BRAND", "YY (brand missing in AutoCount)"))
        store_brands = {b["brand"] for m in run.feed["stores"]["months"] for v in m["views"].values()
                        for b in v["top_brands"]}
        self.assertIn("YY (brand missing in AutoCount)", store_brands)
        self.assertNotIn("YY", store_brands)

    def brands_everywhere(self, run):
        """Every brand word of a build: the feed's items and brands, the per-day file, the store figures."""
        found = {x["brand"] for m in run.feed["months"] for x in m["items"] + m["brands"]}
        found |= {i[3] for i in self.item_days(run)["items"]}
        for period in run.feed["stores"]["months"] + run.feed["stores"]["weeks"]:
            found |= {b["brand"] for v in period["views"].values() for b in v["top_brands"]}
        return found

    def test_a_blank_brand_on_old_lines_takes_the_item_lists_brand(self):
        # #292: a Final month's file keeps the blank brand it was read with. The item list has the brand now.
        header, rows = self.fixture_rows()
        for r in rows:
            if r["item_code"] == "ZP003":
                r.update(item_brand="", item_description="IB_000003_Test Shorts")
            elif r["item_code"] in ("ZP001", "ZP002"):
                r["item_brand"] = "ICEBREAKER"
        lines = (self.write_lines("lines.csv", header, rows),)
        item_list = self.write("item_brands.json", json.dumps({"zp003": " Icebreaker ", "ZP999": "NOT-SOLD"}))
        run = self.ok("--item-brands", item_list, lines=lines)
        oct_items = {(i["platform"], i["item_code"]): i for i in run.month("2026-10")["items"]}
        self.assertEqual((oct_items[("Shopee", "ZP003")]["brand"], oct_items[("Shopee", "ZP003")]["brand_source"]),
                         ("ICEBREAKER", "item_brand"))
        # One brand, one row per platform, and never two names for it anywhere.
        for m in run.feed["months"]:
            rows_of = [(b["platform"], b["brand"]) for b in m["brands"]]
            self.assertEqual(len(rows_of), len(set(rows_of)))
        self.assertEqual({b for b in self.brands_everywhere(run) if b.startswith("IB") or "ICEB" in b.upper()}, {"ICEBREAKER"})
        # Without the item list the known code gives the same one row, still marked as read from the description.
        without = self.other_build(lines=lines)
        self.assertEqual(self.brands_everywhere(without), self.brands_everywhere(run))
        for a, b in zip(without.feed["months"], run.feed["months"]):
            strip = lambda rows: [{k: v for k, v in r.items() if k != "brand_source"} for r in rows]  # noqa: E731
            self.assertEqual(strip(a["brands"]), strip(b["brands"]))
        self.assertEqual({i["brand_source"] for i in without.month("2026-10")["items"] if i["item_code"] == "ZP003"}, {"description"})
        # A brand row says item_brand as soon as one of its items has the brand in AutoCount.
        self.assertEqual({b["brand_source"] for b in without.month("2026-10")["brands"] if b["brand"] == "ICEBREAKER"}, {"item_brand"})

    def test_the_item_lists_brand_wins_over_an_older_one_on_the_lines(self):
        header, rows = self.fixture_rows()
        for r in rows:
            r["item_brand"] = {"ZP001": "OLD-NAME", "ZP002": "KEPT"}.get(r["item_code"], r["item_brand"])
        run = self.ok("--item-brands", self.write("item_brands.json", json.dumps({"ZP001": "NEW-NAME"})),
                      lines=(self.write_lines("lines.csv", header, rows),))
        found = self.brands_everywhere(run)
        self.assertIn("NEW-NAME", found)
        self.assertNotIn("OLD-NAME", found)
        self.assertIn("KEPT", found)  # not in the item list: the newest brand on its lines stands

    def test_a_damaged_item_list_stops_the_build(self):
        for body in ("[1]", "{", json.dumps({"ZP001": 5})):
            with self.subTest(body=body):
                run = self.build("--item-brands", self.write("bad.json", body))
                self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "arguments"))

    def test_the_placeholder_item_reads_unknown_item(self):
        # AutoCount's Default Item: an order line with no matched item, so no brand and no cost.
        header, rows = self.fixture_rows()
        shopee = next(r for r in rows if r["doc_no"] == "IV-2610-0001" and r["item_code"] == "ZP001")
        rows.append(dict(shopee, doc_no="IV-2611-0601", order_id="5601", mp_order_id="261101ZZTEST61",
                         doc_date="2026-11-03", item_code="Fake-Default-Item", item_description="Default Item",
                         subtotal="32.50", cost="0", last_modified="2026-11-03T10:00:00", item_brand="", item_category=""))
        run = self.ok(lines=(self.write_lines("lines.csv", header, rows),))
        unknown = [b for b in run.month("2026-11")["brands"] if b["brand"] == "Unknown item"]
        self.assertEqual([(b["platform"], b["gross"], b["cost"], b["brand_source"]) for b in unknown], [("Shopee", 32.5, 0.0, "none")])
        self.assertIn("Unknown item", self.brands_everywhere(run))
        self.assertNotIn("Brand missing in AutoCount", self.brands_everywhere(run))

    def test_gz_feed_is_the_same_bytes_as_the_json_feed(self):
        run = self.ok()
        finance = run.out / "finance"
        plain = (finance / "sales_margin_feed.json").read_bytes()
        packed = (finance / "sales_margin_feed.json.gz").read_bytes()
        self.assertEqual(gzip.decompress(packed), plain)
        self.assertEqual(packed[4:8], b"\x00\x00\x00\x00", "fixed gzip header time")

    def test_finance_workbooks_do_not_change(self):
        # The workbooks never read the new settings or inputs: same bytes with or without them.
        changed = self.write("changed.json", json.dumps({"2026-10": {"checked": True, "documents": 67}}))
        with_new = self.ok("--changed-since-final", changed)
        plain = self.settings_with(lambda raw: (raw.pop("customer_groups"), raw.pop("placeholder_item_codes")))
        without = self.other_build(settings=plain)
        for month in ("2026-10", "2026-11"):
            books = sorted((with_new.out / "finance" / month).iterdir())
            self.assertEqual(len(books), 2)
            for book in books:
                self.assertEqual(book.read_bytes(), (without.out / "finance" / month / book.name).read_bytes(), book.name)

    def test_the_cost_note_is_beside_every_margin_or_nowhere(self):
        """#520 row 43. The example settings carry a made-up note; the real one is in the private settings."""
        note = json.loads(SETTINGS.read_text(encoding="utf-8"))["cost_note"]
        with_note = self.ok()
        without = self.other_build(settings=self.settings_with(lambda raw: raw.pop("cost_note")))
        self.assertEqual(with_note.feed["cost_note"], note)
        self.assertNotIn("cost_note", without.feed)
        for run, wanted in ((with_note, True), (without, False)):
            books = sorted((run.out / "finance").glob("*/*.xlsx"))
            self.assertEqual(len(books), 2 * len(run.feed["months"]))
            for book in books:
                with zipfile.ZipFile(book) as parts:
                    text = "".join(parts.read(name).decode("utf-8") for name in parts.namelist())
                self.assertEqual(text.count(note), 1 if wanted else 0, book.name)
        # Nothing for the sales team: their files hold no margin.
        self.assertFalse([p for p in (with_note.out / "sales").rglob("*") if p.is_file() and note.encode() in p.read_bytes()])
        for m, other in zip(with_note.feed["months"], without.feed["months"]):
            self.assertEqual(m, other)

    def test_a_cost_note_must_be_one_short_line(self):
        for bad in (5, None, "two\nlines", " padded", "x" * 401):
            with self.subTest(bad=bad), self.assertRaises(model.BuildError) as caught:
                model.load_settings({**json.loads(SETTINGS.read_text(encoding="utf-8")), "cost_note": bad})
            self.assertEqual(caught.exception.failure_class, "settings")

    def test_changed_since_final_is_shown_and_changes_no_figure(self):
        # The VM saw 67 October invoices edited after October went Final (8 Dec 2026, check C10).
        entry = {"checked": True, "since": "2026-11-12T02:40:00", "basis": "recorded", "documents": 67,
                 "by_doc_type": {"CN": 0, "IV": 67}, "last_change": "2026-11-20T15:04:05"}
        with_count = self.ok("--changed-since-final", self.write("changed.json", json.dumps({"2026-10": entry})))
        without = self.other_build()
        self.assertEqual(with_count.month("2026-10")["changed_since_final"], entry)
        self.assertIsNone(with_count.month("2026-11")["changed_since_final"])
        a, b = with_count.feed, without.feed
        for feed in (a, b):
            feed.pop("built_at")
            for m in feed["months"]:
                m.pop("changed_since_final")
        self.assertEqual(a, b)
        run = self.build("--changed-since-final", self.write("bad.json", "[1, 2]"))
        self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "arguments"))

    def test_placeholder_items_are_listed_and_no_fee_orders_say_when_credited(self):
        header, rows = self.fixture_rows()
        shopee = next(r for r in rows if r["doc_no"] == "IV-2610-0001" and r["item_code"] == "ZP001")
        placeholder = dict(shopee, doc_no="IV-2611-0601", order_id="5601", mp_order_id="261101ZZTEST61",
                           doc_date="2026-11-03", item_code="FAKE-DEFAULT-ITEM", item_description="Default Item",
                           subtotal="32.50", cost="0", last_modified="2026-11-03T10:00:00", item_brand="",
                           item_category="")
        rows.append(placeholder)
        run = self.ok(lines=(self.write_lines("lines.csv", header, rows),))
        self.assertEqual([(p["month"], p["channel"], p["doc_no"], p["sales"]) for p in run.feed["placeholder_items"]],
                         [("2026-11", "marketplace", "IV-2611-0601", 32.5)])
        self.assertEqual(run.result["placeholder_item_lines"], 1)
        for m in run.feed["months"]:
            for o in m["issues"]["no_fee_orders"]:
                self.assertIn("credit_note", o)
        nov = {o["doc_no"]: o for o in run.month("2026-11")["issues"]["no_fee_orders"]}
        self.assertFalse(nov["IV-2611-0601"]["credit_note"])
        # A credit note on the same marketplace order turns the flag on (returned or cancelled).
        rows.append(dict(placeholder, doc_type="CN", doc_no="CN-2611-0601", qty="-1", subtotal="-32.50"))
        run = self.ok(lines=(self.write_lines("lines2.csv", header, rows),))
        nov = {o["doc_no"]: o for o in run.month("2026-11")["issues"]["no_fee_orders"]}
        self.assertTrue(nov["IV-2611-0601"]["credit_note"])


if __name__ == "__main__":
    unittest.main()
